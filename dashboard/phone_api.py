"""dashboard/phone_api.py — OpenUltron-parity mobile companion API backed by JARVIS PC.

Design rule: ALL memory, conversation history, routines, taught tasks, and AI
execution stay on the JARVIS PC. The mobile app is a thin, revocable remote
client that never stores API keys or permanent memories on the phone.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from core import phone_link
from core.paths import memory_dir

_state_lock = threading.RLock()

ROUTINES_FILE: Path = memory_dir() / "phone_routines.json"
TAUGHT_FILE: Path = memory_dir() / "phone_taught.json"

_SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|pk|AIza|ghp|gho|xoxb|xoxp)[-_A-Za-z0-9]{12,}\b"),
    re.compile(r"\b(?:\d[ -]*?){13,19}\b"),  # credit card numbers
    re.compile(r"\b(?:senha|password|pin|cvv|otp|código de verificação)\s*[:=]?\s*\S{3,}", re.I),
)


def _contains_sensitive_secret(text: str) -> bool:
    return any(p.search(text or "") for p in _SECRET_PATTERNS)


def _read_list_file(path: Path) -> list[dict[str, Any]]:
    with _state_lock:
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []


def _write_list_file(path: Path, items: list[dict[str, Any]]) -> None:
    with _state_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


async def _parse_json_object(req: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        body = await req.json()
    except Exception:
        return None, JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    if not isinstance(body, dict):
        return None, JSONResponse({"ok": False, "error": "JSON object expected"}, status_code=400)
    return body, None


def _memory_items(query: str = "") -> list[dict[str, Any]]:
    from memory import memory_manager

    raw = memory_manager.load_memory()
    q = (query or "").strip().lower()
    items: list[dict[str, Any]] = []
    for category in ("identity", "preferences", "projects", "relationships", "wishes", "notes"):
        bucket = raw.get(category)
        if not isinstance(bucket, dict):
            continue
        for key, entry in bucket.items():
            value = entry.get("value", "") if isinstance(entry, dict) else str(entry)
            updated = entry.get("updated", "") if isinstance(entry, dict) else ""
            row = {
                "category": category,
                "key": str(key),
                "value": str(value),
                "updated": str(updated),
            }
            if q and q not in f"{category} {key} {value}".lower():
                continue
            items.append(row)
    items.sort(key=lambda r: r.get("updated", ""), reverse=True)
    return items


def _system_metrics() -> dict[str, Any]:
    info: dict[str, Any] = {}
    try:
        import psutil

        info["cpu_percent"] = round(psutil.cpu_percent(interval=None), 1)
        vm = psutil.virtual_memory()
        info["ram_percent"] = round(vm.percent, 1)
        info["ram_used_gb"] = round((vm.total - vm.available) / (1024 ** 3), 1)
        info["ram_total_gb"] = round(vm.total / (1024 ** 3), 1)
        disk = psutil.disk_usage("/")
        info["disk_percent"] = round(disk.percent, 1)
        batt = psutil.sensors_battery()
        if batt is not None:
            info["battery_percent"] = round(batt.percent, 1)
            info["power_plugged"] = bool(batt.power_plugged)
    except Exception:
        pass
    return info


def _list_tasks(limit: int = 25) -> list[dict[str, Any]]:
    try:
        from core.tasks.store import TaskStore

        store = TaskStore()
        rows = store.list() if hasattr(store, "list") else []
        out = []
        for t in rows[:limit]:
            if isinstance(t, dict):
                out.append({
                    "id": str(t.get("id", "")),
                    "agent": str(t.get("agent", "")),
                    "status": str(t.get("status", "")),
                    "prompt": str(t.get("prompt", t.get("task", "")))[:160],
                    "updated": str(t.get("updated_at", t.get("created_at", ""))),
                })
        return out
    except Exception:
        return []


def build_morning_brief() -> dict[str, Any]:
    now = dt.datetime.now()
    memories = _memory_items()
    routines = _read_list_file(ROUTINES_FILE)
    taught = _read_list_file(TAUGHT_FILE)
    tasks = _list_tasks(10)
    metrics = _system_metrics()
    parts = [
        f"Hoje é {now.strftime('%d/%m/%Y')}, {now.strftime('%H:%M')}.",
    ]
    if "cpu_percent" in metrics:
        parts.append(
            f"PC: CPU {metrics['cpu_percent']}%, RAM {metrics['ram_percent']}%, disco {metrics['disk_percent']}%."
        )
    if "battery_percent" in metrics:
        plugged = "na tomada" if metrics.get("power_plugged") else "na bateria"
        parts.append(f"Bateria do PC: {metrics['battery_percent']}% ({plugged}).")
    parts.append(
        f"Memória no Jarvis: {len(memories)} notas, {len(routines)} rotinas e {len(taught)} tarefas ensinadas."
    )
    if tasks:
        active = sum(1 for t in tasks if t["status"] in ("queued", "running", "pending"))
        parts.append(f"Tarefas em segundo plano: {active} ativa(s) de {len(tasks)} recente(s).")
    return {
        "ok": True,
        "date": now.isoformat(timespec="seconds"),
        "summary": " ".join(parts),
        "metrics": metrics,
        "counts": {
            "memories": len(memories),
            "routines": len(routines),
            "taught": len(taught),
            "tasks": len(tasks),
        },
        "tasks": tasks,
    }


def _safe_filename(raw: str) -> str:
    name = Path(raw).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ")
    return name or "upload"


def build_phone_router(
    server: Any,
    *,
    static_dir: Path,
    uploads_dir_getter: Callable[[], Path],
    auth_fn: Callable[[Request], bool],
    upload_ok: bool,
    upload_file_default: Any,
    port: int,
    secure_port: int,
) -> APIRouter:
    router = APIRouter()

    def _phone_auth(req: Request) -> bool:
        key = req.headers.get(phone_link.HEADER, "").strip()
        if key and phone_link.verify(key):
            return True
        return auth_fn(req)

    def _is_local_or_admin(req: Request) -> bool:
        if phone_link.is_local(req.headers):
            return True
        return auth_fn(req)

    def _origin_ok(req: Request) -> bool:
        return phone_link.phone_origin_allowed(
            req.headers.get("origin"),
            req.headers.get("host"),
            relayed=not phone_link.is_local(req.headers),
        )

    async def _enqueue(text: str) -> None:
        if getattr(server, "_command_queue", None) is not None:
            await server._command_queue.put(text)
        cb = getattr(server, "_wake_callback", None)
        if cb:
            cb()

    # ── Static PWA shell (public so it can load and ask for the pairing key) ──

    @router.get("/phone", response_class=HTMLResponse)
    async def phone_page():
        path = static_dir / "phone.html"
        if path.exists():
            return HTMLResponse(
                path.read_text(encoding="utf-8"),
                headers={"Cache-Control": "no-cache"},
            )
        return HTMLResponse("Phone UI not found", status_code=404)

    for route, filename, media_type, no_cache in (
        ("/phone.css", "phone.css", "text/css", True),
        ("/phone.js", "phone.js", "application/javascript", True),
        ("/manifest.webmanifest", "manifest.webmanifest", "application/manifest+json", False),
        ("/sw.js", "sw.js", "application/javascript", True),
        ("/icon.svg", "icon.svg", "image/svg+xml", False),
    ):
        def _make_static(fname: str = filename, mtype: str = media_type, nc: bool = no_cache):
            async def _handler():
                path = static_dir / fname
                if path.exists():
                    headers = {"Cache-Control": "no-cache"} if nc else None
                    return FileResponse(str(path), media_type=mtype, headers=headers)
                return JSONResponse({"error": "Not found"}, status_code=404)
            return _handler

        router.get(route)(_make_static())

    # ── Connection status, pairing & tunnels ──────────────────────────────────

    @router.get("/api/phone/status")
    async def phone_status_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        info = phone_link.status()
        return JSONResponse({
            "ok": True,
            "paired": info["paired"],
            "transport": info["transport"],
            "public_url": info["public_url"],
            "clients": len(getattr(server, "_clients", ())),
            "memory_location": "jarvis-pc",
        })

    @router.post("/api/phone/pair")
    async def phone_pair_ep(req: Request):
        if not _is_local_or_admin(req):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        key = phone_link.pair()
        info = phone_link.status()
        base_url = info["public_url"] or server.get_url()
        return JSONResponse({
            "ok": True,
            "key": key,
            "url": phone_link.pairing_url(base_url, key),
            "transport": info["transport"],
        })

    @router.post("/api/phone/unpair")
    async def phone_unpair_ep(req: Request):
        if not _is_local_or_admin(req):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        phone_link.unpair()
        for ws_client in list(getattr(server, "_clients", ())):
            try:
                await ws_client.close(code=4001)
            except Exception:
                pass
        return JSONResponse({"ok": True, "paired": False})

    @router.post("/api/phone/tunnel")
    async def phone_tunnel_ep(req: Request):
        if not _is_local_or_admin(req):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        provider = str(body.get("provider") or "tailscale").strip().lower()
        action = str(body.get("action") or "start").strip().lower()
        target_port = secure_port if server._ssl_enabled() else port
        if action == "stop":
            stopped = (
                phone_link.stop_cloudflared()
                if provider == "cloudflared"
                else phone_link.stop_tailscale()
            )
            return JSONResponse({"ok": True, "stopped": stopped})
        if provider == "cloudflared":
            res = await asyncio.get_running_loop().run_in_executor(
                None, phone_link.start_cloudflared, target_port
            )
        else:
            res = await asyncio.get_running_loop().run_in_executor(
                None, phone_link.serve_tailscale, target_port
            )
        return JSONResponse({"ok": res.get("state") == "ready", **res})

    # ── Commands & synced conversation history (all kept on Jarvis PC) ────────

    @router.post("/api/phone/command")
    async def phone_command_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        text = str(body.get("text") or "").strip()
        if not text:
            return JSONResponse({"ok": False, "error": "Empty command"}, status_code=400)
        await _enqueue(text)
        return JSONResponse({"ok": True})

    @router.get("/api/phone/history")
    async def phone_history_get(req: Request, limit: int = 80):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        hist = list(getattr(server, "_history", ()))
        cap = max(1, min(300, int(limit)))
        return JSONResponse({"ok": True, "history": hist[-cap:]})

    @router.delete("/api/phone/history")
    async def phone_history_clear(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        if hasattr(server, "_history") and isinstance(server._history, list):
            server._history.clear()
        return JSONResponse({"ok": True})

    # ── Memory (100% stored in Jarvis PC long_term.json) ──────────────────────

    @router.get("/api/phone/memory")
    async def phone_memory_list(req: Request, q: str = ""):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse({"ok": True, "items": _memory_items(q)})

    @router.post("/api/phone/memory")
    async def phone_memory_add(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        key = str(body.get("key") or "").strip()
        value = str(body.get("value") or "").strip()
        category = str(body.get("category") or "notes").strip().lower()
        if not key or not value:
            return JSONResponse({"ok": False, "error": "key and value are required"}, status_code=400)
        if _contains_sensitive_secret(f"{key} {value}"):
            return JSONResponse(
                {"ok": False, "error": "Senhas, códigos, tokens e cartões não são salvos na memória."},
                status_code=400,
            )
        from memory import memory_manager

        msg = memory_manager.remember(key, value, category=category)
        return JSONResponse({"ok": True, "message": msg, "category": category, "key": key, "value": value})

    @router.delete("/api/phone/memory/{category}/{key}")
    async def phone_memory_delete(req: Request, category: str, key: str):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        from memory import memory_manager

        msg = memory_manager.forget(key, category=category)
        return JSONResponse({"ok": True, "message": msg})

    # ── Routines (stored on Jarvis PC) ────────────────────────────────────────

    @router.get("/api/phone/routines")
    async def phone_routines_list(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse({"ok": True, "routines": _read_list_file(ROUTINES_FILE)})

    @router.post("/api/phone/routines")
    async def phone_routines_save(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        name = str(body.get("name") or "").strip()
        trigger = str(body.get("trigger") or name).strip()
        raw_steps = body.get("steps")
        if isinstance(raw_steps, str):
            steps = [s.strip() for s in raw_steps.splitlines() if s.strip()]
        elif isinstance(raw_steps, list):
            steps = [str(s).strip() for s in raw_steps if str(s).strip()]
        else:
            steps = []
        if not name or not steps:
            return JSONResponse({"ok": False, "error": "name and steps are required"}, status_code=400)
        items = _read_list_file(ROUTINES_FILE)
        rid = str(body.get("id") or "").strip() or f"rt_{secrets.token_hex(4)}"
        record = {
            "id": rid,
            "name": name,
            "trigger": trigger,
            "steps": steps,
            "updated": dt.datetime.now().isoformat(timespec="seconds"),
        }
        items = [r for r in items if r.get("id") != rid]
        items.insert(0, record)
        _write_list_file(ROUTINES_FILE, items)
        return JSONResponse({"ok": True, "routine": record})

    @router.delete("/api/phone/routines/{routine_id}")
    async def phone_routines_delete(req: Request, routine_id: str):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        items = _read_list_file(ROUTINES_FILE)
        kept = [r for r in items if r.get("id") != routine_id]
        _write_list_file(ROUTINES_FILE, kept)
        return JSONResponse({"ok": True, "deleted": len(kept) < len(items)})

    @router.post("/api/phone/routines/{routine_id}/run")
    async def phone_routines_run(req: Request, routine_id: str):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        items = _read_list_file(ROUTINES_FILE)
        found = next((r for r in items if r.get("id") == routine_id), None)
        if not found:
            return JSONResponse({"ok": False, "error": "Routine not found"}, status_code=404)
        steps = list(found.get("steps") or [])
        for step in steps:
            await _enqueue(str(step))
        return JSONResponse({"ok": True, "ran": found.get("name"), "steps": len(steps)})

    # ── Taught tasks / Pilot macros (stored on Jarvis PC) ─────────────────────

    @router.get("/api/phone/taught")
    async def phone_taught_list(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse({"ok": True, "tasks": _read_list_file(TAUGHT_FILE)})

    @router.post("/api/phone/taught")
    async def phone_taught_save(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        name = str(body.get("name") or "").strip()
        app_name = str(body.get("app") or "").strip()
        raw_steps = body.get("steps")
        if isinstance(raw_steps, str):
            steps = [s.strip() for s in raw_steps.splitlines() if s.strip()]
        elif isinstance(raw_steps, list):
            steps = [str(s).strip() for s in raw_steps if str(s).strip()]
        else:
            steps = []
        if not name or not steps:
            return JSONResponse({"ok": False, "error": "name and steps are required"}, status_code=400)
        if _contains_sensitive_secret(" ".join(steps)):
            return JSONResponse(
                {"ok": False, "error": "Não é permitido ensinar passos contendo senhas, códigos ou cartões."},
                status_code=400,
            )
        items = _read_list_file(TAUGHT_FILE)
        tid = str(body.get("id") or "").strip() or f"tt_{secrets.token_hex(4)}"
        record = {
            "id": tid,
            "name": name,
            "app": app_name,
            "steps": steps,
            "updated": dt.datetime.now().isoformat(timespec="seconds"),
        }
        items = [t for t in items if t.get("id") != tid]
        items.insert(0, record)
        _write_list_file(TAUGHT_FILE, items)
        return JSONResponse({"ok": True, "task": record})

    @router.delete("/api/phone/taught/{task_id}")
    async def phone_taught_delete(req: Request, task_id: str):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        items = _read_list_file(TAUGHT_FILE)
        kept = [t for t in items if t.get("id") != task_id]
        _write_list_file(TAUGHT_FILE, kept)
        return JSONResponse({"ok": True, "deleted": len(kept) < len(items)})

    @router.post("/api/phone/taught/{task_id}/run")
    async def phone_taught_run(req: Request, task_id: str):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        items = _read_list_file(TAUGHT_FILE)
        found = next((t for t in items if t.get("id") == task_id), None)
        if not found:
            return JSONResponse({"ok": False, "error": "Taught task not found"}, status_code=404)
        steps_text = "; ".join(found.get("steps") or [])
        app_part = f" no app {found['app']}" if found.get("app") else ""
        await _enqueue(f"Execute a tarefa ensinada '{found['name']}'{app_part}: {steps_text}")
        return JSONResponse({"ok": True, "ran": found.get("name")})

    # ── System & voice language (all supported voice-command languages) ───────

    @router.get("/api/phone/languages")
    async def phone_languages_get(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import speech_languages
        from memory.config_manager import load_api_keys

        cfg = load_api_keys()
        current = speech_languages.code(
            cfg.get("ui_language") or cfg.get("conversation_language") or "pt"
        ) or "pt"
        opts = [
            {"code": code, "name": label}
            for label, code in speech_languages.options(ui=current)
        ]
        return JSONResponse({"ok": True, "current": current, "languages": opts})

    @router.post("/api/phone/language")
    async def phone_language_set(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import language as conv_lang, speech_languages
        from memory.config_manager import update_config

        code = speech_languages.code(body.get("code"))
        if not code or code not in speech_languages.available():
            return JSONResponse({"ok": False, "error": "Unsupported language code"}, status_code=400)
        update_config(ui_language=code, conversation_language=code)
        conv_lang._set(code, sure=True)
        return JSONResponse({
            "ok": True,
            "current": code,
            "name": speech_languages.name(code, ui=code),
        })

    # ── Morning brief & background tasks ──────────────────────────────────────

    @router.get("/api/phone/brief")
    async def phone_brief_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse(build_morning_brief())

    @router.get("/api/phone/tasks")
    async def phone_tasks_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse({"ok": True, "tasks": _list_tasks()})

    # ── Vision snapshot upload ────────────────────────────────────────────────

    if upload_ok:
        @router.post("/api/phone/snapshot")
        async def phone_snapshot_ep(req: Request, file: Any = upload_file_default):
            if not _phone_auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            form = await req.form()
            question = str(form.get("question") or "").strip()
            safe = _safe_filename(getattr(file, "filename", None) or "phone_snapshot.jpg")
            up_dir = uploads_dir_getter()
            dest = up_dir / f"phone_{time.time_ns()}_{secrets.token_hex(3)}_{safe}"
            data = await file.read()
            if not data:
                return JSONResponse({"ok": False, "error": "Empty image"}, status_code=400)
            if len(data) > 25 * 1024 * 1024:
                return JSONResponse({"error": "Image too large (max 25 MB)"}, status_code=413)
            up_dir.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            prompt = question or "Analyze this image sent from my phone."
            await _enqueue(f"[Phone image: {dest}] {prompt}")
            return JSONResponse({"ok": True, "filename": dest.name, "size": len(data)})

    return router
