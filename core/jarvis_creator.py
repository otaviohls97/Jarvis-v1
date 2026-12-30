"""core/jarvis_creator.py — Jarvis Creator edition (Gemma-powered PC twin).

Mirrors Jarvis PC's directives, full command catalog, and **Level 5 (Creator)**
permissions while using **Gemma** (``gemma-4-E4B-it-Q4_K_M`` GGUF / local Gemma
endpoint) instead of Ollama.

Supports simultaneous execution alongside Jarvis PC with continuous,
bidirectional Last-Write-Wins (LWW) memory merging via ``memory/memory_merge.py``
(either direct local merge or HTTP ``POST /api/creator/sync``).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from core import access_levels, security_gate
from core.paths import data_dir, memory_dir
from memory import memory_merge

CREATOR_NAME = "Jarvis Creator"
CREATOR_LEVEL = int(access_levels.AccessLevel.LEVEL_5)
DEFAULT_GEMMA_MODEL = "gemma-4-E4B-it-Q4_K_M"
DEFAULT_GEMMA_URL = "http://127.0.0.1:8080"  # llama.cpp / Gemma OpenAI-compatible server (no Ollama)
DEFAULT_GEMMA_GGUF_URL = (
    "https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/resolve/main/gemma-4-E4B-it-Q4_K_M.gguf"
)
DEFAULT_SYNC_INTERVAL_SECS = 5.0

CREATOR_MEMORY_FILE: Path = memory_dir() / "creator_long_term.json"
CREATOR_EVENTS_FILE: Path = memory_dir() / "creator_events.json"
CREATOR_TASKS_FILE: Path = memory_dir() / "creator_tasks.json"
PROMPT_FILE: Path = data_dir() / "core" / "prompt.txt"


def _now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    if os.name == "posix":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    tmp.replace(path)


def _read_json(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def load_pc_directives() -> str:
    """Load the exact system directives used by Jarvis PC (``core/prompt.txt``)."""
    if PROMPT_FILE.is_file():
        try:
            return PROMPT_FILE.read_text(encoding="utf-8")
        except OSError:
            pass
    return (
        "Você é o Jarvis Creator, réplica completa do Jarvis do computador com "
        "permissões de Nível 5, operando com o modelo Gemma e memória sincronizada "
        "em tempo real com o Jarvis PC."
    )


def list_available_commands() -> list[dict[str, Any]]:
    """Return every command/tool available in Jarvis PC with its RBAC level."""
    out: list[dict[str, Any]] = []
    for tool_name, lvl in sorted(access_levels.TOOL_ACCESS_MAP.items()):
        out.append({
            "name": tool_name,
            "required_level": int(lvl),
            "allowed_for_creator": CREATOR_LEVEL >= int(lvl),
        })
    return out


class JarvisCreator:
    """Full-permission Creator twin using Gemma + simultaneous LWW memory sync."""

    def __init__(
        self,
        *,
        gemma_url: str = DEFAULT_GEMMA_URL,
        gemma_model: str = DEFAULT_GEMMA_MODEL,
        sync_url: str = "",
        pairing_key: str = "",
        memory_file: Path | None = None,
        events_file: Path | None = None,
        tasks_file: Path | None = None,
        user_id: str = "creator",
        display_name: str = "Criador",
    ):
        self.gemma_url = (gemma_url or DEFAULT_GEMMA_URL).rstrip("/")
        self.gemma_model = (gemma_model or DEFAULT_GEMMA_MODEL).strip()
        self.backend = "gemma"  # explicitly Gemma instead of Ollama
        self.sync_url = (sync_url or "").rstrip("/")
        self.pairing_key = (pairing_key or "").strip()
        self.memory_file = memory_file or CREATOR_MEMORY_FILE
        self.events_file = events_file or CREATOR_EVENTS_FILE
        self.tasks_file = tasks_file or CREATOR_TASKS_FILE
        self.user_id = user_id
        self.display_name = display_name
        self._lock = threading.RLock()
        self._sync_thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._last_sync_at = ""
        self.session = security_gate.open_session(
            {"user_id": self.user_id, "name": self.display_name, "level": CREATOR_LEVEL},
            auth_method="creator_local",
            client_id="jarvis-creator",
        )

    # ── Memory & Simultaneous LWW Merge ───────────────────────────────────────

    def load_memory(self) -> dict[str, Any]:
        with self._lock:
            data = _read_json(self.memory_file, {})
            merged, _ = memory_merge.merge_memory_dicts(data, {})
            return merged

    def save_memory(self, mem: dict[str, Any]) -> None:
        with self._lock:
            _write_json_atomic(self.memory_file, mem)

    def remember(self, category: str, key: str, value: str, *, updated: str = "") -> dict[str, Any]:
        """Write a fact into Creator memory and return the updated entry."""
        cat = category if category in memory_merge.CATEGORIES else "notes"
        clean_k = str(key or "").strip()
        clean_v = str(value or "").strip()
        if not clean_k or not clean_v:
            raise ValueError("key and value are required")
        ts = updated or _now_iso()
        with self._lock:
            mem = self.load_memory()
            entry = {"value": clean_v, "updated": ts}
            mem.setdefault(cat, {})[clean_k] = entry
            self.save_memory(mem)
        return {"category": cat, "key": clean_k, **entry}

    def load_events(self) -> list[dict[str, Any]]:
        with self._lock:
            data = _read_json(self.events_file, [])
            return data if isinstance(data, list) else []

    def record_event(self, text: str, source: str = "jarvis-creator") -> dict[str, Any]:
        clean = str(text or "").strip()
        if not clean:
            raise ValueError("empty event")
        item = {
            "id": f"cr_{int(time.time() * 1000)}",
            "text": clean[:260],
            "source": source,
            "timestamp": _now_iso(),
        }
        with self._lock:
            events = memory_merge.merge_event_lists(self.load_events(), [item])
            _write_json_atomic(self.events_file, events)
        return item

    def load_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            data = _read_json(self.tasks_file, [])
            return data if isinstance(data, list) else []

    def upsert_task(self, task_id: str, title: str, status: str = "running") -> dict[str, Any]:
        item = {
            "id": str(task_id or f"crt_{int(time.time() * 1000)}"),
            "title": str(title or "").strip()[:200],
            "status": str(status or "running"),
            "agent": "jarvis-creator",
            "updated": _now_iso(),
        }
        with self._lock:
            tasks = memory_merge.merge_task_lists(self.load_tasks(), [item])
            _write_json_atomic(self.tasks_file, tasks)
        return item

    def sync_with_local_pc(self) -> dict[str, Any]:
        """Directly merge memories simultaneously with co-located Jarvis PC."""
        with self._lock:
            local_creator = self.load_memory()
            merged, stats = memory_merge.merge_into_local(local_creator)
            self.save_memory(merged)
            self._last_sync_at = _now_iso()
            digest = memory_merge.compute_memory_digest(merged)
        return {
            "ok": True,
            "mode": "local_direct",
            "digest": digest,
            "stats": stats,
            "synced_at": self._last_sync_at,
        }

    def sync_with_remote_pc(self, *, post_fn: Callable[..., Any] | None = None) -> dict[str, Any]:
        """Simultaneously merge memory, events, and tasks with remote Jarvis PC."""
        if not self.sync_url:
            return self.sync_with_local_pc()

        with self._lock:
            payload = {
                "memory": self.load_memory(),
                "events": self.load_events()[:80],
                "tasks": self.load_tasks()[:80],
                "digest": memory_merge.compute_memory_digest(self.load_memory()),
            }

        endpoint = f"{self.sync_url}/api/creator/sync"
        headers = {"Content-Type": "application/json"}
        if self.pairing_key:
            headers["X-Jarvis-Phone"] = self.pairing_key

        if post_fn is not None:
            data = post_fn(endpoint, payload, headers)
        else:
            import requests
            resp = requests.post(endpoint, json=payload, headers=headers, timeout=15)
            resp.raise_for_status()
            data = resp.json()

        if not isinstance(data, dict) or not data.get("ok"):
            return {"ok": False, "error": "Invalid sync response from Jarvis PC"}

        with self._lock:
            if isinstance(data.get("merged_memory"), dict):
                merged, stats = memory_merge.merge_memory_dicts(self.load_memory(), data["merged_memory"])
                self.save_memory(merged)
            else:
                stats = data.get("stats", {})
            if isinstance(data.get("events"), list):
                merged_ev = memory_merge.merge_event_lists(self.load_events(), data["events"])
                _write_json_atomic(self.events_file, merged_ev)
            if isinstance(data.get("tasks"), list):
                merged_tk = memory_merge.merge_task_lists(self.load_tasks(), data["tasks"])
                _write_json_atomic(self.tasks_file, merged_tk)
            self._last_sync_at = str(data.get("synced_at") or _now_iso())
            digest = memory_merge.compute_memory_digest(self.load_memory())

        return {
            "ok": True,
            "mode": "remote_http",
            "digest": digest,
            "stats": stats,
            "synced_at": self._last_sync_at,
        }

    def sync_once(self) -> dict[str, Any]:
        return self.sync_with_remote_pc() if self.sync_url else self.sync_with_local_pc()

    def start_background_sync(self, interval_secs: float = DEFAULT_SYNC_INTERVAL_SECS) -> None:
        if self._sync_thread is not None and self._sync_thread.is_alive():
            return
        self._stop_evt.clear()
        step = max(1.0, float(interval_secs))

        def _loop() -> None:
            while not self._stop_evt.is_set():
                try:
                    self.sync_once()
                except Exception:
                    pass
                self._stop_evt.wait(step)

        self._sync_thread = threading.Thread(target=_loop, daemon=True, name="jarvis-creator-sync")
        self._sync_thread.start()

    def stop_background_sync(self) -> None:
        self._stop_evt.set()
        if self._sync_thread is not None:
            self._sync_thread.join(timeout=2.0)
            self._sync_thread = None

    # ── Permissions & Commands (full Level 5 parity with Jarvis PC) ───────────

    def authorize_command(self, tool_name: str, args: dict[str, Any] | None = None) -> security_gate.GateDecision:
        return security_gate.authorize(tool_name, args, session=self.session)

    def build_system_prompt(self) -> str:
        directives = load_pc_directives()
        mem = self.load_memory()
        summary_lines = []
        for cat in memory_merge.CATEGORIES:
            bucket = mem.get(cat) or {}
            for k, entry in list(bucket.items())[:6]:
                val = entry.get("value", "") if isinstance(entry, dict) else str(entry)
                if val:
                    summary_lines.append(f"- [{cat}] {k}: {val}")
        mem_block = "\n".join(summary_lines[:24])
        return (
            f"{directives}\n\n"
            f"[EDITION]: {CREATOR_NAME} (Level 5 — full PC command parity)\n"
            f"[LOCAL_ENGINE]: Gemma ({self.gemma_model}) — Ollama disabled\n"
            + (f"\n[SHARED_MERGED_MEMORY]:\n{mem_block}\n" if mem_block else "")
        )

    def ask_gemma(self, prompt: str, *, llm_fn: Callable[..., str] | None = None) -> str:
        """Query local Gemma server (OpenAI-compatible /v1/chat/completions)."""
        clean = str(prompt or "").strip()
        if not clean:
            return ""
        system = self.build_system_prompt()
        if llm_fn is not None:
            return str(llm_fn(clean, system=system, model=self.gemma_model) or "").strip()

        import requests
        resp = requests.post(
            f"{self.gemma_url}/v1/chat/completions",
            json={
                "model": self.gemma_model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": clean},
                ],
                "temperature": 0.4,
            },
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        return str(msg.get("content") or "").strip()

    def status(self) -> dict[str, Any]:
        mem = self.load_memory()
        total = sum(len(mem.get(cat) or {}) for cat in memory_merge.CATEGORIES)
        return {
            "name": CREATOR_NAME,
            "level": CREATOR_LEVEL,
            "backend": self.backend,
            "gemma_model": self.gemma_model,
            "gemma_url": self.gemma_url,
            "gemma_gguf_url": DEFAULT_GEMMA_GGUF_URL,
            "sync_url": self.sync_url or "local_direct",
            "memory_entries": total,
            "memory_digest": memory_merge.compute_memory_digest(mem),
            "commands_count": len(list_available_commands()),
            "last_sync_at": self._last_sync_at,
        }
