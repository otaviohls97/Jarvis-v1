"""Local episodic memory and a lightweight similarity graph."""
from __future__ import annotations

import re
import sqlite3
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from unicodedata import normalize

_BASE_DIR = (
    Path(sys.executable).parent if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
DB_PATH = _BASE_DIR / "memory" / "associative.sqlite3"
_lock = threading.RLock()
_STOP_WORDS = set(
    "a o os as um uma uns umas de da do das dos em no na nos nas por para "
    "com sem sobre que se e ou mas como mais menos muito pouco eu tu voce "
    "voces ele ela eles elas meu minha meus minhas seu sua seus suas isto "
    "isso aquilo the a an and or but if then than this that these those of "
    "in on at to for from with without about is are was were be been being "
    "you your i we they he she it me my our their his her as by".split()
)


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[^\W_]+", normalize("NFKC", text or "").casefold())
    filtered = [word for word in words if len(word) > 2 and word not in _STOP_WORDS]
    return set((filtered or [word for word in words if len(word) > 2])[:400])


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS nodes (
            id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            item_key TEXT NOT NULL,
            value TEXT NOT NULL,
            updated TEXT NOT NULL,
            session_id TEXT NOT NULL DEFAULT '',
            term_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS terms (
            node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
            term TEXT NOT NULL,
            PRIMARY KEY (node_id, term)
        );
        CREATE INDEX IF NOT EXISTS terms_by_term ON terms(term);
        CREATE INDEX IF NOT EXISTS nodes_by_session ON nodes(session_id, updated);
        CREATE TABLE IF NOT EXISTS links (
            source_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
            target_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            similarity REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (source_id, target_id, kind)
        );
        """
    )
    return conn


def _link(conn: sqlite3.Connection, first: str, second: str,
          kind: str, similarity: float) -> None:
    source, target = sorted((first, second))
    conn.execute(
        "INSERT OR REPLACE INTO links(source_id, target_id, kind, similarity) "
        "VALUES (?, ?, ?, ?)",
        (source, target, kind, similarity),
    )


def _upsert_node(conn: sqlite3.Connection, node_id: str, category: str,
                 key: str, value: str, updated: str, session_id: str = "") -> None:
    terms = _tokens(f"{key} {value}")
    old = conn.execute(
        "SELECT category, item_key, value, updated, session_id "
        "FROM nodes WHERE id = ?", (node_id,)
    ).fetchone()
    if old and tuple(old) == (category, key, value, updated, session_id):
        return

    conn.execute(
        "INSERT INTO nodes(id, category, item_key, value, updated, session_id, term_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET category=excluded.category, "
        "item_key=excluded.item_key, value=excluded.value, updated=excluded.updated, "
        "session_id=excluded.session_id, term_count=excluded.term_count",
        (node_id, category, key, value, updated, session_id, len(terms)),
    )
    conn.execute("DELETE FROM links WHERE source_id = ? OR target_id = ?", (node_id, node_id))
    conn.execute("DELETE FROM terms WHERE node_id = ?", (node_id,))
    conn.executemany(
        "INSERT INTO terms(node_id, term) VALUES (?, ?)",
        ((node_id, term) for term in terms),
    )

    if terms:
        placeholders = ",".join("?" for _ in terms)
        candidates = conn.execute(
            f"SELECT n.id, n.term_count, COUNT(*) AS common "
            f"FROM nodes n JOIN terms t ON t.node_id = n.id "
            f"WHERE t.term IN ({placeholders}) AND n.id != ? "
            "GROUP BY n.id",
            (*terms, node_id),
        ).fetchall()
        scored = []
        for candidate in candidates:
            total = len(terms) + candidate["term_count"]
            similarity = (2 * candidate["common"] / total) if total else 0
            if similarity >= 0.12:
                scored.append((similarity, candidate["id"]))
        for similarity, other_id in sorted(scored, reverse=True)[:8]:
            _link(conn, node_id, other_id, "similar", similarity)

    if session_id and category == "conversation":
        previous = conn.execute(
            "SELECT id FROM nodes WHERE session_id = ? AND category = 'conversation' "
            "AND id != ? ORDER BY updated DESC LIMIT 1",
            (session_id, node_id),
        ).fetchone()
        if previous:
            _link(conn, node_id, previous["id"], "same-session", 1.0)


def sync_facts(facts: list[tuple[str, str, str, str]]) -> None:
    with _lock, _connect() as conn:
        for category, key, value, updated in facts:
            _upsert_node(
                conn, f"fact:{category}:{key}", category, key, value,
                updated or datetime.now().isoformat(),
            )


def replace_facts(facts: list[tuple[str, str, str, str]]) -> None:
    desired = {f"fact:{category}:{key}" for category, key, _value, _updated in facts}
    with _lock, _connect() as conn:
        existing = conn.execute(
            "SELECT id FROM nodes WHERE id LIKE 'fact:%'"
        ).fetchall()
        for row in existing:
            if row["id"] not in desired:
                conn.execute("DELETE FROM nodes WHERE id = ?", (row["id"],))
        for category, key, value, updated in facts:
            _upsert_node(
                conn, f"fact:{category}:{key}", category, key, value,
                updated or datetime.now().isoformat(),
            )


def sync_fact(category: str, key: str, value: str, updated: str = "") -> None:
    sync_facts([(category, key, value, updated)])


def record_turn(role: str, text: str, session_id: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    role = role.strip().lower()
    if role not in {"user", "assistant"}:
        raise ValueError(f"Unsupported conversation role: {role}")
    now = datetime.now().isoformat(timespec="microseconds")
    node_id = f"turn:{uuid.uuid4().hex}"
    with _lock, _connect() as conn:
        _upsert_node(conn, node_id, "conversation", role, text, now, session_id)
    return node_id


def delete_node(node_id: str) -> None:
    with _lock, _connect() as conn:
        conn.execute("DELETE FROM nodes WHERE id = ?", (node_id,))


def nodes_for_ui() -> list[dict]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT id, category, item_key AS key, value, updated "
            "FROM nodes ORDER BY updated DESC, id"
        ).fetchall()
    return [dict(row) for row in rows]


def links_for_ui(limit: int = 10000) -> list[dict]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT source_id, target_id, kind, similarity FROM links "
            "ORDER BY similarity DESC LIMIT ?",
            (max(0, limit),),
        ).fetchall()
    return [dict(row) for row in rows]


def has_conversations() -> bool:
    with _lock, _connect() as conn:
        return conn.execute(
            "SELECT 1 FROM nodes WHERE category = 'conversation' LIMIT 1"
        ).fetchone() is not None


def search(query: str, limit: int = 8) -> list[dict]:
    terms = _tokens(query)
    with _lock, _connect() as conn:
        if not terms:
            rows = conn.execute(
                "SELECT id, category, item_key AS key, value, updated, 1.0 AS score "
                "FROM nodes ORDER BY updated DESC, id LIMIT ?",
                (max(1, limit),),
            ).fetchall()
            return [dict(row) for row in rows]

        placeholders = ",".join("?" for _ in terms)
        matches = conn.execute(
            f"SELECT n.id, n.category, n.item_key AS key, n.value, n.updated, "
            f"n.term_count, COUNT(*) AS common "
            f"FROM nodes n JOIN terms t ON t.node_id = n.id "
            f"WHERE t.term IN ({placeholders}) GROUP BY n.id",
            tuple(terms),
        ).fetchall()
    ranked = []
    for row in matches:
        score = row["common"] / ((len(terms) * row["term_count"]) ** 0.5)
        item = dict(row)
        item["score"] = score
        ranked.append(item)
    ranked.sort(key=lambda item: item["updated"], reverse=True)
    ranked.sort(key=lambda item: item["score"], reverse=True)
    return ranked[:max(1, limit)]
