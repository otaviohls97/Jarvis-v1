"""Compatibility wrapper delegating to the pure-Python core/team_workflow.py."""
from __future__ import annotations

from actions.team_runner import run_team


def crewai_team(parameters: dict, player=None) -> str:
    """Delegate legacy crewai_team calls to the built-in pure-Python orchestrator."""
    return run_team(
        parameters,
        player=player,
        tool_name="crewai_team",
        panel_title="MULTI-AGENT TEAM",
        default_mode="sequential",
    )


TOOL = {
    "name": "crewai_team",
    "description": (
        "Compatibility alias for team_runner: coordinate 1–4 enabled JARVIS agent profiles "
        "using the built-in pure-Python orchestrator (sequential/parallel/supervisor) "
        "without external CrewAI dependencies."
    ),
    "brief": "Run a sequential multi-agent team (built-in orchestrator).",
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
    "handler": crewai_team,
}
