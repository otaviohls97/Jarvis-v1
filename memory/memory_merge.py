"""memory/memory_merge.py — Simultaneous LWW memory merge engine.

Allows **Jarvis PC** and **Jarvis Creator** (plus the mobile companion) to run
simultaneously while sharing and continuously merging each other's memory
without losing updates written on either side.

Strategy: Last-Write-Wins (LWW) per ``(category, key)`` using ISO timestamps.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

CATEGORIES = ("identity", "preferences", "projects", "relationships", "wishes", "notes")


def _empty_memory() -> dict[str, Any]:
    return {cat: {} for cat in CATEGORIES}


def _normalize_entry(entry: Any) -> dict[str, str]:
    if isinstance(entry, dict):
        return {
            "value": str(entry.get("value") or "").strip(),
            "updated": str(entry.get("updated") or "").strip(),
        }
    return {"value": str(entry or "").strip(), "updated": ""}


def _pick_newer(local_entry: dict[str, str], remote_entry: dict[str, str]) -> tuple[dict[str, str], str]:
    """Return ``(winning_entry, source)`` where source is 'local' or 'remote'."""
    lt = local_entry.get("updated", "")
    rt = remote_entry.get("updated", "")
    if rt and (not lt or rt > lt):
        return remote_entry, "remote"
    if lt and (not rt or lt > rt):
        return local_entry, "local"
    # Same or missing timestamps: prefer non-empty, then remote only if strictly richer
    lv = local_entry.get("value", "")
    rv = remote_entry.get("value", "")
    if not lv and rv:
        return remote_entry, "remote"
    if len(rv) > len(lv) and rv != lv:
        return remote_entry, "remote"
    return local_entry, "local"


def merge_memory_dicts(
    local_mem: dict[str, Any] | None,
    remote_mem: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Merge two Jarvis memory dictionaries using Last-Write-Wins per key.

    Returns ``(merged_memory, stats)``.
    """
    base = _empty_memory()
    local = local_mem if isinstance(local_mem, dict) else {}
    remote = remote_mem if isinstance(remote_mem, dict) else {}

    stats = {
        "added_from_remote": 0,
        "updated_from_remote": 0,
        "kept_local": 0,
        "total_entries": 0,
        "merged_sessions": 0,
    }

    for cat in CATEGORIES:
        l_bucket = local.get(cat) if isinstance(local.get(cat), dict) else {}
        r_bucket = remote.get(cat) if isinstance(remote.get(cat), dict) else {}
        all_keys = sorted(set(l_bucket.keys()) | set(r_bucket.keys()))
        merged_bucket: dict[str, dict[str, str]] = {}
        for key in all_keys:
            has_l = key in l_bucket
            has_r = key in r_bucket
            if has_l and not has_r:
                entry = _normalize_entry(l_bucket[key])
                if entry["value"]:
                    merged_bucket[str(key)] = entry
                    stats["kept_local"] += 1
            elif has_r and not has_l:
                entry = _normalize_entry(r_bucket[key])
                if entry["value"]:
                    merged_bucket[str(key)] = entry
                    stats["added_from_remote"] += 1
            else:
                le = _normalize_entry(l_bucket[key])
                re = _normalize_entry(r_bucket[key])
                winner, source = _pick_newer(le, re)
                if winner["value"]:
                    merged_bucket[str(key)] = winner
                    if source == "remote" and (winner["value"] != le["value"] or winner["updated"] != le["updated"]):
                        stats["updated_from_remote"] += 1
                    else:
                        stats["kept_local"] += 1
        base[cat] = merged_bucket
        stats["total_entries"] += len(merged_bucket)

    # Preserve and deduplicate session summaries if present on either side
    sessions_seen: set[tuple[str, str]] = set()
    merged_sessions: list[dict[str, Any]] = []
    for src in (local.get("sessions"), remote.get("sessions")):
        if not isinstance(src, list):
            continue
        for item in src:
            if not isinstance(item, dict):
                continue
            date = str(item.get("date") or "").strip()
            summary = str(item.get("summary") or "").strip()
            if not summary:
                continue
            sig = (date, summary)
            if sig not in sessions_seen:
                sessions_seen.add(sig)
                merged_sessions.append(copy.deepcopy(item))
    if merged_sessions:
        merged_sessions.sort(key=lambda s: str(s.get("date") or ""), reverse=True)
        base["sessions"] = merged_sessions[:120]
        stats["merged_sessions"] = len(base["sessions"])

    return base, stats


def compute_memory_digest(memory: dict[str, Any] | None) -> str:
    """Return a deterministic SHA-256 digest of the canonical memory state."""
    canonical = json.dumps(memory or _empty_memory(), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def merge_event_lists(
    local_events: list[dict[str, Any]] | None,
    remote_events: list[dict[str, Any]] | None,
    *,
    limit: int = 250,
) -> list[dict[str, Any]]:
    """Deduplicate and merge daily event lists, newest first."""
    by_id: dict[str, dict[str, Any]] = {}
    for src in (local_events or [], remote_events or []):
        for item in src:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            eid = str(item.get("id") or hashlib.sha256(f"{item.get('timestamp','')}|{text}".encode("utf-8")).hexdigest()[:12])
            if eid not in by_id:
                row = dict(item)
                row["id"] = eid
                by_id[eid] = row
    merged = list(by_id.values())
    merged.sort(key=lambda e: str(e.get("timestamp") or ""), reverse=True)
    return merged[: max(1, limit)]


def merge_task_lists(
    local_tasks: list[dict[str, Any]] | None,
    remote_tasks: list[dict[str, Any]] | None,
    *,
    limit: int = 150,
) -> list[dict[str, Any]]:
    """Merge task lists using LWW per task id based on ``updated`` timestamp."""
    by_id: dict[str, dict[str, Any]] = {}
    for src in (local_tasks or [], remote_tasks or []):
        for item in src:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("id") or "").strip()
            if not tid:
                continue
            prev = by_id.get(tid)
            if prev is None or str(item.get("updated") or "") >= str(prev.get("updated") or ""):
                by_id[tid] = dict(item)
    merged = list(by_id.values())
    merged.sort(key=lambda t: str(t.get("updated") or ""), reverse=True)
    return merged[: max(1, limit)]


def merge_into_local(remote_mem: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """Merge ``remote_mem`` into the PC's ``long_term.json`` via ``memory_manager``."""
    from memory import memory_manager

    current = memory_manager.load_memory()
    merged, stats = merge_memory_dicts(current, remote_mem)
    if compute_memory_digest(merged) != compute_memory_digest(current):
        memory_manager.save_memory(merged)
    return merged, stats
