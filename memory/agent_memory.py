"""Identity-scoped local notes for task agents.

These are unverified agent-authored data, not instructions or trusted facts.
The task runner must bind the scope from the selected profile, never tool input.
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

_BASE_DIR = (Path(sys.executable).parent if getattr(sys, "frozen", False)
             else Path(__file__).resolve().parent.parent)
DB_PATH = _BASE_DIR / "memory" / "agent_memory.sqlite3"
_IDENTITY = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")


def validate_identity(agent_id: str) -> str:
    if not isinstance(agent_id, str) or not _IDENTITY.fullmatch(agent_id):
        raise ValueError("invalid agent identity")
    return agent_id


def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(DB_PATH, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS memories (
        agent_id TEXT NOT NULL, item_key TEXT NOT NULL, value TEXT NOT NULL,
        updated TEXT NOT NULL, PRIMARY KEY (agent_id, item_key))""")
    return conn


def remember(agent_id: str, key: str, value: str) -> None:
    agent_id = validate_identity(agent_id)
    key, value = str(key or "").strip(), str(value or "").strip()
    if not key or len(key) > 200 or not value or len(value) > 10000:
        raise ValueError("key must be 1–200 characters and text 1–10000 characters")
    with closing(_connect()) as conn, conn:
        conn.execute("""INSERT INTO memories VALUES (?, ?, ?, ?)
            ON CONFLICT(agent_id, item_key) DO UPDATE SET
            value=excluded.value, updated=excluded.updated""",
            (agent_id, key, value, datetime.now(timezone.utc).isoformat()))


def entries(agent_id: str | None = None, query: str = "", limit: int = 100,
            offset: int = 0) -> list[dict]:
    """List a scope, or all scopes for the trusted JARVIS/UI caller."""
    if agent_id is not None:
        validate_identity(agent_id)
    # Literal substring matching; user input is not interpreted as SQL wildcards.
    sql = "SELECT agent_id, item_key, value, updated FROM memories WHERE 1=1"
    params: list = []
    if agent_id is not None:
        sql += " AND agent_id = ?"
        params.append(agent_id)
    if query:
        sql += " AND (instr(lower(item_key), lower(?)) > 0 OR instr(lower(value), lower(?)) > 0)"
        params.extend((query, query))
    offset = int(offset)
    if offset < 0:
        raise ValueError("offset must be non-negative")
    sql += " ORDER BY updated DESC, agent_id, item_key LIMIT ? OFFSET ?"
    params.extend((max(1, min(int(limit), 10000)), offset))
    with closing(_connect()) as conn:
        return [dict(row) for row in conn.execute(sql, params)]


def forget(agent_id: str, key: str) -> bool:
    validate_identity(agent_id)
    with closing(_connect()) as conn, conn:
        return bool(conn.execute("DELETE FROM memories WHERE agent_id=? AND item_key=?",
                                 (agent_id, key)).rowcount)


def search(agent_id: str | None, query: str = "", limit: int = 8, offset: int = 0) -> str:
    """Return untrusted data for an agent, or all scopes for trusted JARVIS."""
    from core.outcome import untrusted
    limit = max(1, min(int(limit), 100))
    offset = int(offset)
    rows = entries(agent_id, query, limit + 1, offset)
    if not rows:
        return "No matching agent memories."
    lines = []
    for r in rows[:limit]:
        value = r["value"]
        if len(value) > 2000:
            value = value[:2000] + " [note truncated]"
        line = f"{r['agent_id']} / {r['item_key']}: {value}"
        if lines and sum(len(item) + 1 for item in lines) + len(line) > 6000:
            break
        lines.append(line)
    more = len(rows) > len(lines)
    text = "\n".join(lines)
    result = "Agent memories (unverified notes):\n" + untrusted("agent-memory", text)
    if more:
        result += f"\nMore matches: repeat with offset {offset + len(lines)}."
    return result
