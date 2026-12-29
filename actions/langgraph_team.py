"""Start an in-process LangGraph team using JARVIS background task profiles."""
from __future__ import annotations

import threading

from core import outcome
from core.tasks import desktop
from core.team_workflow import execute, team_lock, validate


def langgraph_team(parameters: dict, player=None) -> str:
    args = parameters or {}
    task, agents = args.get("task"), args.get("agents")
    try:
        from langgraph.graph import StateGraph  # noqa: F401
        from langsmith import tracing_context  # noqa: F401
        engine = desktop.ensure()
        validate(engine, task, agents)
    except (ImportError, ValueError) as exc:
        return outcome.failed("langgraph_team", f"cannot start: {exc}")
    if not team_lock.acquire(blocking=False):
        return outcome.failed("langgraph_team", "a team workflow is already running")

    def notify(text):
        try:
            if player:
                player.show_content("LANGGRAPH TEAM", text[:12000])
                return
        except RuntimeError as exc:
            print(f"[LangGraph team] Panel unavailable: {type(exc).__name__}")
        print(f"[LangGraph team] {text[:12000]}")

    def work():
        try:
            state = execute(engine, task, agents, notify)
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
        threading.Thread(target=work, daemon=True, name="langgraph-team").start()
    except RuntimeError as exc:
        team_lock.release()
        return outcome.failed("langgraph_team", f"could not start worker ({type(exc).__name__})")
    return outcome.started("langgraph_team", note=(
        "Agents are working independently; a supervisor will synthesize their results. "
        "Check TASKS for individual task status."))


TOOL = {
    "name": "langgraph_team",
    "description": ("Coordinate 1–4 enabled JARVIS agent profiles in a local LangGraph workflow; "
                    "a supervisor synthesizes their background task results. Use for multi-role "
                    "projects, not for external actions or transactions. The configured task "
                    "model and web tools may send data externally."),
    "brief": "Run a multi-agent project with a supervisor using LangGraph.",
    "tier": "extra",
    "behavior": "NON_BLOCKING",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "task": {"type": "STRING"},
            "agents": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["task", "agents"],
    },
    "handler": langgraph_team,
}
