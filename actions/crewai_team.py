"""Start a restricted CrewAI team as a JARVIS background task."""
from __future__ import annotations

from importlib.util import find_spec

from core import outcome
from core.tasks import desktop
from core.team_workflow import validate


def crewai_team(parameters: dict, player=None) -> str:
    args = parameters or {}
    task, agents = args.get("task"), args.get("agents")
    if find_spec("crewai") is None:
        return outcome.failed("crewai_team", "CrewAI is not installed; run the JARVIS setup")
    try:
        engine = desktop.ensure()
        validate(engine, task, agents)
        item = engine.start(task.strip(), agent="general", origin="crewai_team",
                            deliver="panel", extra={"crewai_agents": agents[:]})
    except ValueError as exc:
        return outcome.failed("crewai_team", str(exc))
    return outcome.started("crewai_team", task_id=item["id"],
                           note="CrewAI is running in a background task; check TASKS for its report.")


TOOL = {
    "name": "crewai_team",
    "description": ("Run a CrewAI team with 1–4 enabled JARVIS profiles and a supervisor. "
                    "It can request approved Postiz publication, OpenClaw messages, or HotClip "
                    "exports through existing confirmation gates. It cannot run arbitrary code, "
                    "browse the web or access shared memory. The model provider may receive "
                    "the task and reports."),
    "brief": "Run a restricted CrewAI team as a background task.",
    "tier": "extra",
    "behavior": "NON_BLOCKING",
    "parameters": {
        "type": "OBJECT",
        "properties": {"task": {"type": "STRING"},
                       "agents": {"type": "ARRAY", "items": {"type": "STRING"}}},
        "required": ["task", "agents"],
    },
    "handler": crewai_team,
}
