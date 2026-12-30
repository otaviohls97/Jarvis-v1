"""Pure-Python runner replacing the legacy CrewAI subprocess worker."""
from __future__ import annotations

import threading
import time

from core import agent_controls
from core.team_workflow import ROLES, execute


def run(engine, task, flags):
    tid = task["id"]
    if flags["halt"]:
        return
    if flags["cancel"] or flags["finish"]:
        engine._finish(tid, "cancelled")
        return
    roles = task.get("crewai_agents") or task.get("team_agents")
    if (not isinstance(roles, list) or not 1 <= len(roles) <= 4
            or any(not isinstance(role, str) or role not in ROLES for role in roles)
            or len(set(roles)) != len(roles)):
        engine._finish(tid, "failed", error="Invalid team agent selection")
        return
    profiles = engine.agents()
    for role in [*roles, "supervisor"]:
        if role not in profiles or not agent_controls.settings(role)["enabled"]:
            engine._finish(tid, "failed", error=f"Team agent unavailable or disabled: {role}")
            return

    now = engine._clock()
    engine.store.mutate(tid, lambda x: x.update(status="running", started=x.get("started") or now))
    if not task.get("started"):
        engine._notify("started", tid, "")
    engine._event(tid, "state", f"Pure-Python team running with {len(roles)} specialists; zero external telemetry")
    start = time.monotonic()
    budget_secs = max(1.0, float(task["budget"]["minutes"] * 60 - task["used"]["seconds"]))
    cancel_event = threading.Event()

    def _check_cancel():
        if flags["halt"] or flags["cancel"] or flags["finish"]:
            cancel_event.set()
        return cancel_event.is_set()

    try:
        state = execute(
            engine,
            task["task"],
            roles,
            lambda msg: engine._event(tid, "progress", msg[:240]),
            timeout=budget_secs,
            mode=str(task.get("team_mode") or "sequential"),
            cancel_event=type("_FlagEvt", (), {"is_set": staticmethod(_check_cancel)})(),
        )
        used = task["used"]["seconds"] + time.monotonic() - start
        engine._account(tid, used, task["used"]["rounds"])
        if flags["halt"]:
            return
        if flags["cancel"] or flags["finish"]:
            engine._finish(tid, "cancelled")
            return
        if state.get("error"):
            engine._finish(tid, "failed", error=str(state["error"]))
            return
        text = str(state.get("result") or "").strip()
        if not text:
            engine._finish(tid, "failed", error="Team supervisor returned an empty report")
            return
        engine._complete(tid, text)
    except Exception as exc:
        engine._finish(tid, "failed", error=f"Team workflow failed: {type(exc).__name__}")
