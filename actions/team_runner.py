"""Unified pure-Python multi-agent team runner action for JARVIS."""
from __future__ import annotations

import threading
from typing import Any

from core import outcome
from core.tasks import desktop
from core.team_workflow import (
    DEFAULT_MAX_ITERATIONS,
    WAIT_SECONDS,
    execute,
    team_lock,
    validate,
)


def run_team(
    parameters: dict[str, Any] | None,
    player: Any = None,
    *,
    tool_name: str = "team_runner",
    panel_title: str = "MULTI-AGENT TEAM",
    default_mode: str = "parallel",
) -> str:
    """Validate and launch a local pure-Python multi-agent workflow."""
    args = parameters or {}
    task = args.get("task")
    agents = args.get("agents")
    mode = str(args.get("mode") or default_mode).strip().lower()
    if mode not in ("parallel", "sequential", "supervisor"):
        mode = default_mode
    timeout = float(args.get("timeout") or WAIT_SECONDS)
    max_iterations = int(args.get("max_iterations") or DEFAULT_MAX_ITERATIONS)
    session = args.get("session")

    try:
        engine = desktop.ensure()
        validate(engine, task, agents)
    except (ImportError, ValueError) as exc:
        return outcome.failed(tool_name, f"cannot start: {exc}")

    if not team_lock.acquire(blocking=False):
        return outcome.failed(tool_name, "a team workflow is already running")

    def notify(text: str) -> None:
        try:
            if player:
                player.show_content(panel_title, text[:12000])
                return
        except RuntimeError as exc:
            print(f"[{panel_title}] Panel unavailable: {type(exc).__name__}")
        print(f"[{panel_title}] {text[:12000]}")

    def work() -> None:
        try:
            state = execute(
                engine,
                task,
                agents,
                notify,
                timeout=timeout,
                mode=mode,
                session=session,
                max_iterations=max_iterations,
            )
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
        threading.Thread(target=work, daemon=True, name="jarvis-team-runner").start()
    except RuntimeError as exc:
        team_lock.release()
        return outcome.failed(tool_name, f"could not start worker ({type(exc).__name__})")

    return outcome.started(
        tool_name,
        note=(
            f"Multi-agent team running locally ({mode}); a supervisor will synthesize "
            "the results. Check TASKS for individual task status."
        ),
    )


def team_runner(parameters: dict[str, Any], player: Any = None) -> str:
    return run_team(parameters, player=player, tool_name="team_runner")


TOOL = {
    "name": "team_runner",
    "description": (
        "Coordinate 1–4 enabled JARVIS agent profiles using the built-in pure-Python "
        "orchestrator (sequential, parallel, or supervisor handoff). Respects RBAC, BYOK "
        "keys, timeouts, cancellation, and local execution logs with zero external telemetry."
    ),
    "brief": "Run a local multi-agent team coordinated by a supervisor.",
    "tier": "extra",
    "behavior": "NON_BLOCKING",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "task": {"type": "STRING"},
            "agents": {"type": "ARRAY", "items": {"type": "STRING"}},
            "mode": {"type": "STRING", "enum": ["parallel", "sequential", "supervisor"]},
        },
        "required": ["task", "agents"],
    },
    "handler": team_runner,
}
