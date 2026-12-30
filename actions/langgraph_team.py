"""Compatibility wrapper delegating to the pure-Python core/team_workflow.py."""
from __future__ import annotations

import threading

from core import outcome
from core.tasks import desktop
from core.team_workflow import execute, team_lock, validate


def langgraph_team(parameters: dict, player=None) -> str:
    args = parameters or {}
    task, agents = args.get("task"), args.get("agents")
    mode = str(args.get("mode") or "parallel")
    try:
        engine = desktop.ensure()
        validate(engine, task, agents)
    except (ImportError, ValueError) as exc:
        return outcome.failed("langgraph_team", f"cannot start: {exc}")
    if not team_lock.acquire(blocking=False):
        return outcome.failed("langgraph_team", "a team workflow is already running")

    def notify(text):
        try:
            if player:
                player.show_content("MULTI-AGENT TEAM", text[:12000])
                return
        except RuntimeError as exc:
            print(f"[Team workflow] Panel unavailable: {type(exc).__name__}")
        print(f"[Team workflow] {text[:12000]}")

    def work():
        try:
            state = execute(engine, task, agents, notify, mode=mode)
            if state.get("error"):
                notify("Team workflow stopped: " + state["error"])
            elif state.get("result"):
                notify("Supervisor report:\n\n" + state["result"])
            else:
                notify("Team workflow stopped: supervisor returned an empty report.")
        except Exception as exc:
            notify(f"Team workflow failed ({type(exc).__name__}); check TASKS for started work.")
        finally:
            team_lock.release()

    try:
        threading.Thread(target=work, daemon=True, name="jarvis-team-compat").start()
    except RuntimeError as exc:
        team_lock.release()
        return outcome.failed("langgraph_team", f"could not start worker ({type(exc).__name__})")
    return outcome.started("langgraph_team", note=(
        "Agents are working locally in pure Python; a supervisor will synthesize their results. "
        "Check TASKS for individual task status."))


TOOL = {
    "name": "langgraph_team",
    "description": (
        "Compatibility alias for team_runner: coordinate 1–4 enabled JARVIS agent profiles "
        "using the built-in pure-Python orchestrator with a supervisor."
    ),
    "brief": "Run a multi-agent project with a supervisor (built-in orchestrator).",
    "tier": "extra",
    "behavior": "NON_BLOCKING",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "task": {"type": "STRING"},
            "agents": {"type": "ARRAY", "items": {"type": "STRING"}},
            "mode": {"type": "STRING"},
        },
        "required": ["task", "agents"],
    },
    "handler": langgraph_team,
}
