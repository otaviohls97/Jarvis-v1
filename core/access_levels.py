"""core/access_levels.py — 5-level hierarchical RBAC definitions for Jarvis.

Each level inherits every permission of the levels below it:
  1. CONSULTA (Guest)           — General Q&A, web search, weather, flights, video summaries.
  2. OPERADOR_LOCAL (Reader)    — Level 1 + local/offline models (Ollama/LM Studio), local
                                  document search/reading, specialist agents in read/analysis mode.
  3. COMUNICACAO (Communicator) — Level 1–2 + external communication (Postiz/Instagram,
                                  WhatsApp via Meowcaller, Telegram), with optional allowlist.
  4. DESENVOLVEDOR (Automation) — Level 1–3 + projects, controlled code execution, LangGraph/
                                  CrewAI multi-agent orchestration, routines & n8n workflows.
  5. ADMIN (Creator)            — Full system access: secretstore/API keys, direct long-term
                                  memory edits, user/RBAC management, paired devices, security
                                  settings, unrestricted computer control (with confirmations
                                  for destructive actions).
"""
from __future__ import annotations

from enum import IntEnum
from typing import Any


class AccessLevel(IntEnum):
    LEVEL_1 = 1
    LEVEL_2 = 2
    LEVEL_3 = 3
    LEVEL_4 = 4
    LEVEL_5 = 5


LEVEL_METADATA: dict[AccessLevel, dict[str, Any]] = {
    AccessLevel.LEVEL_1: {
        "name": "Consulta",
        "code": "LEVEL_1",
        "description": (
            "Perguntas e respostas gerais, buscas na internet, previsão do tempo, "
            "consulta de voos e resumo de vídeos. Sem acesso à memória local, código, "
            "agentes ou controle do sistema."
        ),
        "audited": False,
    },
    AccessLevel.LEVEL_2: {
        "name": "Operador Local",
        "code": "LEVEL_2",
        "description": (
            "Herda Nível 1 + modelos offline (Ollama/LM Studio), busca e leitura de "
            "documentos locais e agentes especialistas em modo leitura/análise."
        ),
        "audited": False,
    },
    AccessLevel.LEVEL_3: {
        "name": "Comunicação Externa",
        "code": "LEVEL_3",
        "description": (
            "Herda Níveis 1–2 + comunicação externa (Instagram via Postiz, WhatsApp "
            "via Meowcaller, Telegram e Chatwoot), respeitando lista opcional de contatos."
        ),
        "audited": True,
    },
    AccessLevel.LEVEL_4: {
        "name": "Desenvolvedor e Automação",
        "code": "LEVEL_4",
        "description": (
            "Herda Níveis 1–3 + criação/gestão de projetos, código controlado, "
            "LangGraph/CrewAI, rotinas e workflows n8n."
        ),
        "audited": True,
    },
    AccessLevel.LEVEL_5: {
        "name": "Criador (Admin Total)",
        "code": "LEVEL_5",
        "description": (
            "Acesso completo ao sistema: cofre de segredos e chaves de API, edição direta "
            "da memória de longo prazo, cadastro/remoção de usuários, dispositivos pareados, "
            "segurança e controle irrestrito do computador (com confirmação para ações destrutivas)."
        ),
        "audited": True,
    },
}

# Minimum required AccessLevel for every action/agent/tool in Jarvis.
# Unknown tools default FAIL-CLOSED to LEVEL_5 (never granted implicitly to lower levels).
TOOL_ACCESS_MAP: dict[str, AccessLevel] = {
    # ── Level 1: public queries & summaries ───────────────────────────────────
    "web_search": AccessLevel.LEVEL_1,
    "weather_report": AccessLevel.LEVEL_1,
    "flight_finder": AccessLevel.LEVEL_1,
    "youtube_video": AccessLevel.LEVEL_1,
    "video_player": AccessLevel.LEVEL_1,
    "general_qa": AccessLevel.LEVEL_1,

    # ── Level 2: local read/analysis & offline models ─────────────────────────
    "local_file_search": AccessLevel.LEVEL_2,
    "file_processor": AccessLevel.LEVEL_2,
    "_document_memory": AccessLevel.LEVEL_2,
    "gpt_researcher": AccessLevel.LEVEL_2,
    "trading_agents": AccessLevel.LEVEL_2,
    "system_monitor": AccessLevel.LEVEL_2,
    "screen_processor": AccessLevel.LEVEL_2,
    "local_llm": AccessLevel.LEVEL_2,
    "ollama": AccessLevel.LEVEL_2,
    "lm_studio": AccessLevel.LEVEL_2,
    # Specialist agents (read/analysis mode at L2)
    "agent:general": AccessLevel.LEVEL_2,
    "agent:researcher": AccessLevel.LEVEL_2,
    "agent:secretary": AccessLevel.LEVEL_2,
    "agent:market": AccessLevel.LEVEL_2,
    "agent:media": AccessLevel.LEVEL_2,
    "agent:sales": AccessLevel.LEVEL_2,
    "agent:marketing": AccessLevel.LEVEL_2,
    "agent:supervisor": AccessLevel.LEVEL_2,
    "background_tasks": AccessLevel.LEVEL_2,
    "background_monitor": AccessLevel.LEVEL_2,
    "recall_memory": AccessLevel.LEVEL_2,

    # ── Level 3: external communication & social posting ──────────────────────
    "send_message": AccessLevel.LEVEL_3,
    "postiz": AccessLevel.LEVEL_3,
    "chatwoot": AccessLevel.LEVEL_3,
    "openclaw_message": AccessLevel.LEVEL_3,
    "telegram_calls": AccessLevel.LEVEL_3,
    "telegram_commands": AccessLevel.LEVEL_3,
    "whatsapp_commands": AccessLevel.LEVEL_3,
    "meowcaller": AccessLevel.LEVEL_3,
    "hotclip": AccessLevel.LEVEL_3,
    "moneyprinter": AccessLevel.LEVEL_3,
    "browser_control": AccessLevel.LEVEL_3,

    # ── Level 4: projects, code execution, orchestration & automation ─────────
    "code_helper": AccessLevel.LEVEL_4,
    "dev_agent": AccessLevel.LEVEL_4,
    "python_coder": AccessLevel.LEVEL_4,
    "team_runner": AccessLevel.LEVEL_4,
    "langgraph_team": AccessLevel.LEVEL_4,
    "crewai_team": AccessLevel.LEVEL_4,
    "n8n_workflow": AccessLevel.LEVEL_4,
    "routines": AccessLevel.LEVEL_4,
    "reminder": AccessLevel.LEVEL_4,
    "proactive": AccessLevel.LEVEL_4,
    "game_updater": AccessLevel.LEVEL_4,

    # ── Level 5: full system control, secrets, memory writes & RBAC admin ─────
    "computer_control": AccessLevel.LEVEL_5,
    "computer_settings": AccessLevel.LEVEL_5,
    "desktop": AccessLevel.LEVEL_5,
    "file_controller": AccessLevel.LEVEL_5,
    "open_app": AccessLevel.LEVEL_5,
    "window_control": AccessLevel.LEVEL_5,
    "secretstore": AccessLevel.LEVEL_5,
    "config_manager": AccessLevel.LEVEL_5,
    "memory_write": AccessLevel.LEVEL_5,
    "memory_delete": AccessLevel.LEVEL_5,
    "rbac_admin": AccessLevel.LEVEL_5,
    "device_admin": AccessLevel.LEVEL_5,
    "voice_id_admin": AccessLevel.LEVEL_5,
}

# Actions inside specialist agents that mutate/act externally require higher levels.
_WRITE_MODES = frozenset({"write", "edit", "delete", "send", "post", "publish", "execute", "run", "create"})


def normalize_level(value: int | str | AccessLevel) -> AccessLevel:
    """Convert raw input (1..5 or enum name) to AccessLevel, raising ValueError if invalid."""
    if isinstance(value, AccessLevel):
        return value
    if isinstance(value, int):
        return AccessLevel(value)
    raw = str(value or "").strip().upper()
    if raw.isdigit():
        return AccessLevel(int(raw))
    if raw in AccessLevel.__members__:
        return AccessLevel[raw]
    raise ValueError(f"Invalid access level: {value!r} (expected 1..5)")


def required_level(tool_name: str, args: dict[str, Any] | None = None) -> AccessLevel:
    """Return the minimum AccessLevel required to invoke `tool_name` with `args`.

    Fail-closed: unknown tools require LEVEL_5.
    Specialist agents (`agent:*`) run in read/analysis mode at LEVEL_2; mutating
    or external-send actions escalate to LEVEL_3 / LEVEL_4.
    """
    key = (tool_name or "").strip().lower()
    if not key:
        return AccessLevel.LEVEL_5

    # Direct match first
    level = TOOL_ACCESS_MAP.get(key)
    if level is None:
        # Handle module-qualified names like "actions.web_search" or "agents/researcher.md"
        short = key.replace("\\", "/").split("/")[-1].split(".")[-1]
        if key.startswith("agents/") or key.startswith("agent:"):
            agent_name = short.removesuffix(".md").removeprefix("agent:")
            level = TOOL_ACCESS_MAP.get(f"agent:{agent_name}", AccessLevel.LEVEL_2)
        else:
            level = TOOL_ACCESS_MAP.get(short, AccessLevel.LEVEL_5)

    # Escalate specialist agent calls when mode asks for external comms or code/execution
    if args and isinstance(args, dict):
        mode = str(args.get("mode") or args.get("action") or "").strip().lower()
        if key.startswith("agent:") and mode in ("send", "post", "publish", "message", "call"):
            level = max(level, AccessLevel.LEVEL_3)
        elif key.startswith("agent:") and mode in ("code", "execute", "run", "create_project", "workflow"):
            level = max(level, AccessLevel.LEVEL_4)
        elif key in ("memory", "long_term_memory") and mode in _WRITE_MODES:
            level = AccessLevel.LEVEL_5
        elif key in ("background_tasks",) and mode in ("cancel", "delete", "kill"):
            level = max(level, AccessLevel.LEVEL_4)

    return level


def can_access(
    user_level: int | AccessLevel,
    tool_name: str,
    args: dict[str, Any] | None = None,
) -> bool:
    """True if `user_level` satisfies the minimum level for `tool_name`."""
    try:
        actual = normalize_level(user_level)
    except ValueError:
        return False
    needed = required_level(tool_name, args)
    return int(actual) >= int(needed)


def is_audited_level(level: int | AccessLevel) -> bool:
    """True for Levels 3, 4, and 5 (all executed actions must be audited)."""
    try:
        return int(normalize_level(level)) >= int(AccessLevel.LEVEL_3)
    except ValueError:
        return True


def check_contact_allowed(
    user_record: dict[str, Any] | None,
    target_contact: str,
) -> bool:
    """Enforce optional Level-3 contact allowlist.

    If `allowed_contacts` is empty or omitted, any contact is allowed for L3+.
    If populated, only matching contacts (case-insensitive substring or exact id) pass.
    Level 5 bypasses contact restrictions.
    """
    if not user_record:
        return False
    try:
        lvl = normalize_level(user_record.get("level", 1))
    except ValueError:
        return False
    if lvl >= AccessLevel.LEVEL_5:
        return True
    allowlist = user_record.get("allowed_contacts")
    if not allowlist:
        return True
    target = (target_contact or "").strip().lower()
    if not target:
        return False
    return any(str(c).strip().lower() == target for c in allowlist if str(c).strip())


def level_info(level: int | AccessLevel) -> dict[str, Any]:
    lv = normalize_level(level)
    meta = LEVEL_METADATA[lv]
    return {
        "level": int(lv),
        "code": meta["code"],
        "name": meta["name"],
        "description": meta["description"],
        "audited": meta["audited"],
    }


def list_levels() -> list[dict[str, Any]]:
    return [level_info(lv) for lv in AccessLevel]
