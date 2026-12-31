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
MOBILE_EVENTS_FILE: Path = memory_dir() / "phone_events.json"
MOBILE_TASKS_FILE: Path = memory_dir() / "phone_mobile_tasks.json"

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
            has_phone_key=bool(req.headers.get(phone_link.HEADER, "").strip()),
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
        ("/phone_agent.js", "phone_agent.js", "application/javascript", True),
        ("/phone_live.js", "phone_live.js", "application/javascript", True),
        ("/phone_mindmap.js", "phone_mindmap.js", "application/javascript", True),
        ("/phone_headlines.js", "phone_headlines.js", "application/javascript", True),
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
        # Continuous speaker verification & RBAC check
        audio_b64 = str(body.get("voice_audio_b64") or body.get("audio_b64") or "").strip()
        tool_name = str(body.get("tool") or "general_qa").strip() or "general_qa"
        sess = _active_rbac_session(req)
        if audio_b64 or sess is not None:
            import base64
            from core import security_gate, voice_id
            decoded_audio = None
            if audio_b64:
                try:
                    raw = audio_b64.split(",", 1)[1] if "," in audio_b64 else audio_b64
                    audio_bytes = base64.b64decode(raw, validate=True)
                    decoded_audio = voice_id.audio_from_bytes(audio_bytes)
                except Exception:
                    security_gate.audit(
                        "speaker_verify_invalid_audio",
                        user_id=sess.user_id if sess else "",
                        level=sess.level if sess else None,
                        client_id=_client_id(req),
                        allowed=False,
                        detail="Invalid base64 voice audio",
                    )
                    return JSONResponse(
                        {"ok": False, "error": "Invalid voice audio payload"},
                        status_code=400,
                    )
            decision = security_gate.authorize(
                tool_name,
                body.get("args") if isinstance(body.get("args"), dict) else None,
                session=sess,
                client_id=_client_id(req),
                audio=decoded_audio,
                target_contact=str(body.get("target_contact") or ""),
            )
            if not decision.allowed:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": decision.reason,
                        "required_level": decision.required_level,
                        "user_level": decision.user_level,
                        "speaker_verified": decision.speaker_verified,
                        "voice_score": decision.voice_score,
                    },
                    status_code=403,
                )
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

    @router.get("/api/phone/memory/graph")
    async def phone_memory_graph(req: Request, limit: int = 300):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from memory import associative_memory

        cap = max(10, min(1000, int(limit or 300)))
        nodes = associative_memory.nodes_for_ui()[:cap]
        ids = {n["id"] for n in nodes}
        links = [
            lk for lk in associative_memory.links_for_ui(limit=2000)
            if lk.get("source_id") in ids and lk.get("target_id") in ids
        ]
        return JSONResponse({
            "ok": True,
            "nodes": nodes,
            "links": links,
            "stats": {"nodes": len(nodes), "links": len(links)},
        })

    @router.post("/api/phone/memory/learn")
    async def phone_memory_learn(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        role = str(body.get("role") or "user").strip().lower()
        if role not in ("user", "assistant"):
            role = "user"
        text = str(body.get("text") or "").strip()
        session_id = str(body.get("session_id") or "mobile").strip()[:80]
        if not text:
            return JSONResponse({"ok": False, "error": "text is required"}, status_code=400)
        if _contains_sensitive_secret(text):
            return JSONResponse({"ok": True, "skipped": "secret_filtered", "node_id": ""})

        from memory import associative_memory

        node_id = associative_memory.record_turn(role, text[:1200], session_id)
        return JSONResponse({"ok": True, "node_id": node_id, "role": role, "session_id": session_id})

    @router.post("/api/phone/web-search")
    async def phone_web_search(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        query = str(body.get("query") or "").strip()
        if not query:
            return JSONResponse({"ok": False, "error": "query is required"}, status_code=400)
        max_results = max(1, min(8, int(body.get("max_results") or 5)))
        learn = bool(body.get("learn", True))
        session_id = str(body.get("session_id") or "web-search").strip()[:80]

        def _fetch_web_results(q: str, limit: int) -> list[dict[str, str]]:
            import urllib.parse
            import urllib.request

            out: list[dict[str, str]] = []
            # 1. DuckDuckGo Instant Answer API (fast, no key required)
            try:
                url = (
                    "https://api.duckduckgo.com/?q="
                    + urllib.parse.quote_plus(q)
                    + "&format=json&no_html=1&skip_disambig=1"
                )
                r = urllib.request.Request(url, headers={"User-Agent": "Jarvis/1.0"})
                with urllib.request.urlopen(r, timeout=8) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                abstract = str(data.get("AbstractText") or "").strip()
                if abstract:
                    out.append({
                        "title": str(data.get("Heading") or q),
                        "snippet": abstract[:380],
                        "url": str(data.get("AbstractURL") or ""),
                        "source": "duckduckgo",
                    })
                for topic in (data.get("RelatedTopics") or []):
                    if len(out) >= limit:
                        break
                    if isinstance(topic, dict) and topic.get("Text"):
                        out.append({
                            "title": str(topic.get("Text")).split(" - ")[0][:100],
                            "snippet": str(topic.get("Text"))[:280],
                            "url": str(topic.get("FirstURL") or ""),
                            "source": "duckduckgo",
                        })
            except Exception:
                pass

            # 2. Wikipedia PT REST summary fallback when DuckDuckGo returns nothing
            if not out:
                try:
                    wurl = (
                        "https://pt.wikipedia.org/api/rest_v1/page/summary/"
                        + urllib.parse.quote(q.replace(" ", "_"))
                    )
                    r = urllib.request.Request(wurl, headers={"User-Agent": "Jarvis/1.0"})
                    with urllib.request.urlopen(r, timeout=8) as resp:
                        wdata = json.loads(resp.read().decode("utf-8", errors="replace"))
                    extract = str(wdata.get("extract") or "").strip()
                    if extract:
                        page_url = (
                            wdata.get("content_urls", {}).get("desktop", {}).get("page", "")
                            if isinstance(wdata.get("content_urls"), dict)
                            else ""
                        )
                        out.append({
                            "title": str(wdata.get("title") or q),
                            "snippet": extract[:400],
                            "url": str(page_url),
                            "source": "wikipedia-pt",
                        })
                except Exception:
                    pass
            return out[:limit]

        results = await asyncio.to_thread(_fetch_web_results, query, max_results)
        summary = " | ".join(
            f"{r['title']}: {r['snippet']}" for r in results[:3] if r.get("snippet")
        )[:700]
        if not summary:
            summary = f"Não encontrei resultados diretos para '{query}'."

        learned = False
        if learn and results and not _contains_sensitive_secret(f"{query} {summary}"):
            from memory import associative_memory

            associative_memory.record_turn(
                "assistant",
                f"[Pesquisa web: {query}] {summary}"[:1200],
                session_id,
            )
            learned = True

        return JSONResponse({
            "ok": True,
            "query": query,
            "results": results,
            "summary": summary,
            "learned": learned,
        })

    # ── GPS Location Tracking (Creator can view Companion GPS) ────────────────

    LOCATIONS_FILE: Path = memory_dir() / "device_locations.json"
    _headlines_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _read_locations() -> dict[str, dict[str, Any]]:
        with _state_lock:
            if not LOCATIONS_FILE.exists():
                return {}
            try:
                data = json.loads(LOCATIONS_FILE.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

    def _write_locations(locs: dict[str, dict[str, Any]]) -> None:
        with _state_lock:
            LOCATIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = LOCATIONS_FILE.with_name(LOCATIONS_FILE.name + ".tmp")
            tmp.write_text(json.dumps(locs, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(LOCATIONS_FILE)

    def _reverse_geocode_city(lat: float, lon: float) -> tuple[str, str, str]:
        import urllib.request

        try:
            url = (
                f"https://nominatim.openstreetmap.org/reverse?format=jsonv2"
                f"&lat={lat:.6f}&lon={lon:.6f}&accept-language=pt-BR"
            )
            r = urllib.request.Request(url, headers={"User-Agent": "Jarvis/1.0"})
            with urllib.request.urlopen(r, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            addr = data.get("address") if isinstance(data.get("address"), dict) else {}
            city = str(
                addr.get("city") or addr.get("town") or addr.get("municipality")
                or addr.get("village") or addr.get("county") or ""
            ).strip()
            state = str(addr.get("state") or "").strip()
            country = str(addr.get("country") or "").strip()
            return city, state, country
        except Exception:
            return "", "", ""

    @router.post("/api/phone/location")
    async def phone_location_set(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        try:
            lat = float(body["lat"])
            lon = float(body["lon"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "lat and lon are required"}, status_code=400)

        device_id = str(body.get("device_id") or _client_id(req)).strip()[:80]
        app_type = str(body.get("app_type") or "companion").strip().lower()
        if app_type not in ("creator", "companion", "pc"):
            app_type = "companion"
        user_name = str(body.get("user_name") or "").strip()[:80]
        city = str(body.get("city") or "").strip()[:100]
        state = str(body.get("state") or "").strip()[:80]
        country = str(body.get("country") or "").strip()[:80]
        accuracy = float(body.get("accuracy") or 0.0)

        if not city:
            g_city, g_state, g_country = await asyncio.to_thread(_reverse_geocode_city, lat, lon)
            city = city or g_city
            state = state or g_state
            country = country or g_country

        record = {
            "device_id": device_id,
            "app_type": app_type,
            "user_name": user_name,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "city": city,
            "state": state,
            "country": country,
            "accuracy": round(accuracy, 1),
            "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        locs = _read_locations()
        locs[device_id] = record
        _write_locations(locs)
        return JSONResponse({"ok": True, "location": record})

    @router.get("/api/phone/location")
    async def phone_location_get(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        locs = _read_locations()
        cid = _client_id(req)
        rec = locs.get(cid)
        if not rec and locs:
            rec = sorted(locs.values(), key=lambda x: str(x.get("updated_at") or ""), reverse=True)[0]
        return JSONResponse({"ok": True, "location": rec or None})

    @router.get("/api/creator/locations")
    async def creator_locations_get(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        locs = list(_read_locations().values())
        locs.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
        companions = [loc for loc in locs if loc.get("app_type") == "companion"]
        creators = [loc for loc in locs if loc.get("app_type") == "creator"]
        return JSONResponse({
            "ok": True,
            "locations": locs,
            "companions": companions,
            "creators": creators,
            "count": len(locs),
        })

    # ── Session Headlines Briefing (10 headlines: 2x5 categories) ─────────────

    def _fetch_rss_headlines(query: str, limit: int = 2) -> list[dict[str, str]]:
        import urllib.parse
        import urllib.request
        import xml.etree.ElementTree as ET

        url = (
            "https://news.google.com/rss/search?q="
            + urllib.parse.quote_plus(query)
            + "&hl=pt-BR&gl=BR&ceid=BR:pt-419"
        )
        items: list[dict[str, str]] = []
        try:
            r = urllib.request.Request(url, headers={"User-Agent": "Jarvis/1.0"})
            with urllib.request.urlopen(r, timeout=8) as resp:
                raw = resp.read()
            root = ET.fromstring(raw)
            for node in root.findall(".//item")[:limit]:
                title = (node.findtext("title") or "").strip()
                link = (node.findtext("link") or "").strip()
                pub = (node.findtext("pubDate") or "").strip()
                src_el = node.find("source")
                source = (src_el.text or "").strip() if src_el is not None else ""
                if title:
                    items.append({
                        "title": title[:220],
                        "source": source[:80],
                        "link": link,
                        "pubDate": pub,
                    })
        except Exception:
            pass
        return items

    @router.get("/api/phone/headlines")
    async def phone_headlines_get(req: Request, city: str = ""):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        target_city = (city or "").strip()
        if not target_city:
            locs = _read_locations()
            cid = _client_id(req)
            rec = locs.get(cid)
            if not rec and locs:
                rec = sorted(locs.values(), key=lambda x: str(x.get("updated_at") or ""), reverse=True)[0]
            target_city = str((rec or {}).get("city") or "Brasil").strip()

        cache_key = target_city.lower()
        now = time.time()
        cached = _headlines_cache.get(cache_key)
        if cached and (now - cached[0]) < 300.0:
            return JSONResponse(cached[1])

        specs = [
            ("economia_mundial", "Economia Mundial", "economia mundial mercado financeiro global"),
            ("economia_brasil", "Economia no Brasil", "economia Brasil dólar inflação Selic"),
            ("ciencia_tech", "Ciência e Tecnologia", "ciência tecnologia inovação Brasil mundo"),
            ("relacoes_internacionais", "Relações Internacionais", "relações internacionais geopolítica diplomacia"),
            ("local", f"Notícias de {target_city}", f"{target_city} notícias hoje"),
        ]

        results = await asyncio.gather(*[
            asyncio.to_thread(_fetch_rss_headlines, q, 2) for _, _, q in specs
        ])
        categories = []
        speech_parts = [f"Principais manchetes agora (local: {target_city}):"]
        for (cid_key, label, _q), items in zip(specs, results):
            categories.append({"id": cid_key, "label": label, "items": items})
            if items:
                titles = "; ".join(it["title"].split(" - ")[0] for it in items)
                speech_parts.append(f"{label}: {titles}.")

        payload = {
            "ok": True,
            "city": target_city,
            "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "categories": categories,
            "total": sum(len(c["items"]) for c in categories),
            "speech_summary": " ".join(speech_parts),
        }
        _headlines_cache[cache_key] = (now, payload)
        return JSONResponse(payload)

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

    # ── Voice ID (local biometrics stored only on PC) ─────────────────────────

    @router.get("/api/phone/voice-id/status")
    async def phone_voice_id_status(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import voice_id

        return JSONResponse({"ok": True, **voice_id.status()})

    @router.post("/api/phone/voice-id/toggle")
    async def phone_voice_id_toggle(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import voice_id

        return JSONResponse({"ok": True, **voice_id.set_enabled(bool(body.get("enabled")))})

    @router.delete("/api/phone/voice-id")
    async def phone_voice_id_delete(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        from core import voice_id

        removed = voice_id.forget()
        return JSONResponse({"ok": True, "removed": removed, **voice_id.status()})

    if upload_ok:
        @router.post("/api/phone/voice-id/enroll")
        async def phone_voice_id_enroll(req: Request, file: Any = upload_file_default):
            if not _phone_auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if not _origin_ok(req):
                return JSONResponse({"error": "Origin not allowed"}, status_code=403)
            from core import voice_id

            raw = await file.read()
            if not raw:
                return JSONResponse({"ok": False, "error": "Empty audio"}, status_code=400)
            if len(raw) > 10 * 1024 * 1024:
                return JSONResponse({"ok": False, "error": "Audio too large (max 10 MB)"}, status_code=413)
            form = await req.form()
            owner_name = str(form.get("owner_name") or "owner").strip()
            reset = str(form.get("reset") or "").lower() in ("1", "true", "yes")
            try:
                audio = voice_id.audio_from_bytes(raw)
                st = voice_id.enroll(audio, owner_name=owner_name, reset=reset)
                return JSONResponse({"ok": True, **st})
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

        @router.post("/api/phone/voice-id/verify")
        async def phone_voice_id_verify(req: Request, file: Any = upload_file_default):
            if not _phone_auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if not _origin_ok(req):
                return JSONResponse({"error": "Origin not allowed"}, status_code=403)
            from core import voice_id

            raw = await file.read()
            if not raw:
                return JSONResponse({"ok": False, "error": "Empty audio"}, status_code=400)
            try:
                audio = voice_id.audio_from_bytes(raw)
                return JSONResponse({"ok": True, **voice_id.verify(audio)})
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    # ── Bidirectional Memory / Agenda / Tasks Sync (PC <-> Mobile Agent) ──────

    @router.post("/api/phone/sync")
    async def phone_sync_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err

        from core import voice_id
        from memory import memory_manager

        saved_memories = 0
        blocked_secrets = 0
        incoming_memories = body.get("memories") or []
        if isinstance(incoming_memories, list):
            for entry in incoming_memories[:100]:
                if not isinstance(entry, dict):
                    continue
                k = str(entry.get("key") or "").strip()
                v = str(entry.get("value") or "").strip()
                cat = str(entry.get("category") or "notes").strip().lower()
                if not k or not v:
                    continue
                if _contains_sensitive_secret(f"{k} {v}"):
                    blocked_secrets += 1
                    continue
                memory_manager.remember(k, v, category=cat)
                saved_memories += 1

        # Store mobile daily events on PC so Jarvis knows everything done during the day
        incoming_events = body.get("events") or []
        saved_events = 0
        if isinstance(incoming_events, list) and incoming_events:
            existing_events = _read_list_file(MOBILE_EVENTS_FILE)
            seen_ids = {str(e.get("id")) for e in existing_events if e.get("id")}
            for ev in incoming_events[:200]:
                if not isinstance(ev, dict):
                    continue
                ev_text = str(ev.get("text") or "").strip()
                if not ev_text or _contains_sensitive_secret(ev_text):
                    continue
                ev_id = str(ev.get("id") or f"ev_{secrets.token_hex(4)}")
                if ev_id in seen_ids:
                    continue
                seen_ids.add(ev_id)
                existing_events.insert(0, {
                    "id": ev_id,
                    "text": ev_text[:280],
                    "source": str(ev.get("source") or "mobile-agent"),
                    "timestamp": str(ev.get("timestamp") or dt.datetime.now().isoformat(timespec="seconds")),
                })
                saved_events += 1
            if saved_events:
                existing_events = existing_events[:300]
                _write_list_file(MOBILE_EVENTS_FILE, existing_events)
                today_key = f"mobile_day_{dt.date.today().isoformat()}"
                latest_summary = " | ".join(e["text"] for e in existing_events[:5])[:360]
                if latest_summary:
                    memory_manager.remember(today_key, latest_summary, category="notes")

        # Store mobile agent tasks on PC (running & completed)
        incoming_tasks = body.get("mobile_tasks") or []
        saved_mobile_tasks = 0
        if isinstance(incoming_tasks, list) and incoming_tasks:
            existing_mt = {
                str(t.get("id")): t
                for t in _read_list_file(MOBILE_TASKS_FILE)
                if isinstance(t, dict) and t.get("id")
            }
            for mt in incoming_tasks[:150]:
                if not isinstance(mt, dict):
                    continue
                tid = str(mt.get("id") or "").strip() or f"mt_{secrets.token_hex(4)}"
                title = str(mt.get("title") or "").strip()
                if not title or _contains_sensitive_secret(title):
                    continue
                existing_mt[tid] = {
                    "id": tid,
                    "title": title[:200],
                    "status": str(mt.get("status") or "completed"),
                    "agent": str(mt.get("agent") or "gemma-mobile"),
                    "updated": str(mt.get("updated") or dt.datetime.now().isoformat(timespec="seconds")),
                }
                saved_mobile_tasks += 1
            merged_mt = sorted(
                existing_mt.values(),
                key=lambda x: str(x.get("updated") or ""),
                reverse=True,
            )[:200]
            _write_list_file(MOBILE_TASKS_FILE, merged_mt)

        # Build PC -> Mobile snapshot: agenda, running tasks, completed tasks, PC memories
        all_tasks = _list_tasks(50)
        running_tasks = [t for t in all_tasks if t["status"].lower() in ("queued", "running", "pending", "in_progress")]
        completed_tasks = [t for t in all_tasks if t["status"].lower() in ("completed", "done", "succeeded", "finished", "failed")]
        routines = _read_list_file(ROUTINES_FILE)
        pc_memories = _memory_items()
        agenda_items = [
            {
                "id": f"rt:{r.get('id', '')}",
                "title": str(r.get("name") or ""),
                "trigger": str(r.get("trigger") or ""),
                "type": "routine",
            }
            for r in routines[:20]
        ] + [
            {
                "id": f"mem:{m['category']}:{m['key']}",
                "title": f"{m['key']}: {m['value']}",
                "type": "memory_note",
                "updated": m["updated"],
            }
            for m in pc_memories
            if any(w in f"{m['key']} {m['value']}".lower() for w in ("agenda", "reuni", "lembre", "hoje", "amanh", "horário", "compromisso"))
        ][:25]

        return JSONResponse({
            "ok": True,
            "synced_at": dt.datetime.now().isoformat(timespec="seconds"),
            "received": {
                "memories": saved_memories,
                "events": saved_events,
                "mobile_tasks": saved_mobile_tasks,
                "blocked_secrets": blocked_secrets,
            },
            "pc_memories": pc_memories[:120],
            "agenda": agenda_items,
            "running_tasks": running_tasks,
            "completed_tasks": completed_tasks[:30],
            "routines": routines[:30],
            "voice_id": {
                "enabled": voice_id.is_enabled(),
                "enrolled": voice_id.status()["enrolled"],
                "samples": voice_id.status()["samples"],
                "backend": voice_id.backend_name(),
            },
        })

    # ── RBAC 5-level 2FA Auth (Voice ID -> 3 attempts -> BiometricPrompt) ─────

    def _client_id(req: Request) -> str:
        hdr = req.headers.get("x-jarvis-device", "").strip()
        if hdr:
            return hdr[:80]
        client = getattr(req, "client", None)
        return str(getattr(client, "host", "") or "default")[:80]

    def _active_rbac_session(req: Request):
        from core import security_gate
        sess_tok = req.headers.get("x-jarvis-session", "").strip()
        return security_gate.get_session(token=sess_tok, client_id=_client_id(req))

    def _require_level_5(req: Request) -> bool:
        from core import access_levels
        sess = _active_rbac_session(req)
        return bool(sess is not None and sess.level >= int(access_levels.AccessLevel.LEVEL_5))

    @router.post("/api/creator/sync")
    async def creator_sync_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err

        from core import security_gate
        from memory import memory_merge

        incoming_mem = body.get("memory") if isinstance(body.get("memory"), dict) else {}
        # Drop any entry containing secret patterns before merging into PC memory
        sanitized_mem: dict[str, Any] = {}
        for cat in memory_merge.CATEGORIES:
            bucket = incoming_mem.get(cat)
            if not isinstance(bucket, dict):
                continue
            clean_bucket: dict[str, Any] = {}
            for k, entry in bucket.items():
                val = entry.get("value", "") if isinstance(entry, dict) else str(entry or "")
                if _contains_sensitive_secret(f"{k} {val}"):
                    continue
                clean_bucket[str(k)] = entry
            sanitized_mem[cat] = clean_bucket
        if isinstance(incoming_mem.get("sessions"), list):
            sanitized_mem["sessions"] = incoming_mem["sessions"]

        merged_mem, stats = memory_merge.merge_into_local(sanitized_mem)

        incoming_events = [
            ev for ev in (body.get("events") or [])
            if isinstance(ev, dict) and not _contains_sensitive_secret(str(ev.get("text") or ""))
        ]
        merged_events = memory_merge.merge_event_lists(_read_list_file(MOBILE_EVENTS_FILE), incoming_events)
        _write_list_file(MOBILE_EVENTS_FILE, merged_events)

        incoming_tasks = [
            tk for tk in (body.get("tasks") or [])
            if isinstance(tk, dict) and not _contains_sensitive_secret(str(tk.get("title") or ""))
        ]
        merged_tasks = memory_merge.merge_task_lists(_read_list_file(MOBILE_TASKS_FILE), incoming_tasks)
        _write_list_file(MOBILE_TASKS_FILE, merged_tasks)

        digest = memory_merge.compute_memory_digest(merged_mem)
        synced_at = dt.datetime.now().isoformat(timespec="seconds")
        security_gate.audit(
            "creator_memory_sync",
            level=5,
            client_id=_client_id(req),
            allowed=True,
            detail="Simultaneous LWW memory merge with Jarvis Creator",
            meta=stats,
        )
        return JSONResponse({
            "ok": True,
            "merged_memory": merged_mem,
            "events": merged_events[:80],
            "tasks": merged_tasks[:80],
            "digest": digest,
            "stats": stats,
            "synced_at": synced_at,
        })

    # ── Creator identity binding & decisive fingerprint approval ──────────────

    @router.get("/api/creator/status")
    async def creator_status_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import creator_identity

        return JSONResponse({"ok": True, **creator_identity.public_status()})

    @router.post("/api/creator/bind")
    async def creator_bind_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        import base64
        from core import access_levels, creator_identity, security_gate, voice_id

        cid = _client_id(req)
        content_type = (req.headers.get("content-type") or "").lower()
        audio = None
        embedding = None
        user_id = "creator"
        name = "Criador"
        email = creator_identity.DEFAULT_CREATOR_EMAIL
        device_id = cid
        bio_pub = ""
        gemini_key = ""
        challenge = ""
        signature_b64 = ""

        if "multipart/form-data" in content_type:
            form = await req.form()
            user_id = str(form.get("user_id") or "creator").strip()
            name = str(form.get("name") or "Criador").strip()
            email = str(form.get("email") or creator_identity.DEFAULT_CREATOR_EMAIL).strip()
            device_id = str(form.get("device_id") or cid).strip()
            bio_pub = str(form.get("biometric_public_key_pem") or form.get("biometric_public_key") or "").strip()
            gemini_key = str(form.get("gemini_api_key") or form.get("api_key") or "").strip()
            challenge = str(form.get("challenge") or "").strip()
            signature_b64 = str(form.get("signature_b64") or "").strip()
            upload = form.get("file") or form.get("audio")
            if upload is not None and hasattr(upload, "read"):
                raw_bytes = await upload.read()
                if raw_bytes:
                    audio = voice_id.audio_from_bytes(raw_bytes)
            emb_str = str(form.get("embedding") or "").strip()
            if emb_str:
                embedding = json.loads(emb_str)
        else:
            body, err = await _parse_json_object(req)
            if err:
                return err
            user_id = str(body.get("user_id") or "creator").strip()
            name = str(body.get("name") or "Criador").strip()
            email = str(body.get("email") or creator_identity.DEFAULT_CREATOR_EMAIL).strip()
            device_id = str(body.get("device_id") or cid).strip()
            bio_pub = str(body.get("biometric_public_key_pem") or body.get("biometric_public_key") or "").strip()
            gemini_key = str(body.get("gemini_api_key") or body.get("api_key") or "").strip()
            challenge = str(body.get("challenge") or "").strip()
            signature_b64 = str(body.get("signature_b64") or "").strip()
            if body.get("audio_b64"):
                try:
                    raw_bytes = base64.b64decode(str(body["audio_b64"]))
                    audio = voice_id.audio_from_bytes(raw_bytes)
                except Exception:
                    return JSONResponse({"ok": False, "error": "Invalid audio_b64"}, status_code=400)
            if body.get("embedding") is not None:
                embedding = body.get("embedding")

        # Once bound, fail-closed unless caller holds Level 5 session or valid creator fingerprint signature
        if creator_identity.is_bound():
            active = _active_rbac_session(req)
            has_l5 = bool(active is not None and active.level >= int(access_levels.AccessLevel.LEVEL_5))
            has_fp_sig = bool(
                challenge and signature_b64 and creator_identity.verify_creator_signature(challenge, signature_b64)
            )
            if not has_l5 and not has_fp_sig:
                security_gate.audit(
                    "creator_rebind_denied",
                    client_id=cid,
                    allowed=False,
                    detail="Creator already bound; Level 5 or valid fingerprint signature required",
                )
                return JSONResponse(
                    {"ok": False, "error": "Criador já vinculado. Exige sessão Nível 5 ou digital do criador."},
                    status_code=403,
                )

        try:
            result = creator_identity.bind_creator(
                user_id=user_id,
                name=name,
                email=email,
                device_id=device_id,
                audio=audio,
                embedding=embedding,
                biometric_public_key_pem=bio_pub,
                gemini_api_key=gemini_key,
                client_id=cid,
                actor_user_id="creator_apk",
            )
            return JSONResponse({"ok": True, **result})
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @router.post("/api/creator/verify-fingerprint/request")
    async def creator_fp_request_ep(req: Request):
        if not (_is_local_or_admin(req) or _require_level_5(req) or _phone_auth(req)):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import creator_identity

        reason = str(body.get("reason") or "Confirmação de impressão digital solicitada pelo Jarvis PC.").strip()
        action_name = str(body.get("action_name") or body.get("action") or "").strip()
        ttl_secs = float(body.get("ttl_secs") or creator_identity.DEFAULT_FP_TTL_SECS)
        send_email = bool(body.get("send_email", True))
        created = creator_identity.request_fingerprint_verification(
            reason,
            action_name=action_name,
            client_id=_client_id(req),
            ttl_secs=ttl_secs,
            send_email=send_email,
        )
        return JSONResponse({"ok": True, "request": created})

    @router.get("/api/creator/verify-fingerprint/pending")
    async def creator_fp_pending_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import creator_identity

        return JSONResponse({"ok": True, "requests": creator_identity.list_pending_verifications()})

    @router.post("/api/creator/verify-fingerprint/respond")
    async def creator_fp_respond_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import creator_identity

        request_id = str(body.get("request_id") or "").strip()
        approved = bool(body.get("approved"))
        signature_b64 = str(body.get("signature_b64") or body.get("signature") or "").strip()
        if not request_id:
            return JSONResponse({"ok": False, "error": "request_id is required"}, status_code=400)
        res = creator_identity.respond_fingerprint_verification(
            request_id,
            approved=approved,
            signature_b64=signature_b64,
            client_id=_client_id(req),
        )
        code = 200 if res.get("ok") else (404 if res.get("status") == "not_found" else 401)
        return JSONResponse(res, status_code=code)

    @router.get("/api/creator/verify-fingerprint/{request_id}")
    async def creator_fp_status_ep(req: Request, request_id: str):
        if not (_phone_auth(req) or _is_local_or_admin(req)):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import creator_identity

        info = creator_identity.get_verification(request_id)
        if not info:
            return JSONResponse({"ok": False, "error": "Solicitação não encontrada."}, status_code=404)
        return JSONResponse({"ok": True, "request": info})

    # ── Companion access requests (ONLY Levels 1–4, approved by Creator) ──────

    # ── Companion SMS OTP Verification (capcom6/android-sms-gateway) ──────────

    @router.get("/api/companion/otp/status")
    async def companion_otp_status_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import sms_otp

        return JSONResponse(sms_otp.public_status())

    @router.post("/api/companion/otp/send")
    async def companion_otp_send_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import sms_otp

        phone = str(body.get("phone") or "").strip()
        try:
            res = await asyncio.to_thread(sms_otp.send_otp, phone, client_id=_client_id(req))
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        code = 200 if res.get("ok") else (429 if res.get("status") == "cooldown" else 503)
        return JSONResponse(res, status_code=code)

    @router.post("/api/companion/otp/verify")
    async def companion_otp_verify_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import sms_otp

        phone = str(body.get("phone") or "").strip()
        otp_code = str(body.get("code") or "").strip()
        try:
            res = sms_otp.verify_otp(phone, otp_code, client_id=_client_id(req))
        except ValueError as exc:
            return JSONResponse({"ok": False, "verified": False, "error": str(exc)}, status_code=400)
        code = 200 if res.get("ok") else (400 if res.get("status") == "invalid_format" else 401)
        return JSONResponse(res, status_code=code)

    @router.get("/api/creator/sms-queue/pending")
    async def creator_sms_queue_pending_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import sms_otp

        return JSONResponse({"ok": True, "messages": sms_otp.list_pending_creator_sms()})

    @router.post("/api/creator/sms-queue/ack")
    async def creator_sms_queue_ack_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import sms_otp

        sms_id = str(body.get("sms_id") or "").strip()
        if not sms_id:
            return JSONResponse({"ok": False, "error": "sms_id is required"}, status_code=400)
        updated = sms_otp.ack_creator_sms(
            sms_id,
            sent=bool(body.get("sent")),
            error=str(body.get("error") or ""),
        )
        return JSONResponse({"ok": updated, "sms_id": sms_id})

    @router.post("/api/companion/access-request")
    async def companion_access_request_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        import base64
        from core import creator_identity, voice_id

        body, err = await _parse_json_object(req)
        if err:
            return err

        audio = None
        if body.get("audio_b64"):
            try:
                audio = voice_id.audio_from_bytes(base64.b64decode(str(body["audio_b64"])))
            except Exception:
                return JSONResponse({"ok": False, "error": "Invalid audio_b64"}, status_code=400)

        try:
            created = creator_identity.request_companion_access(
                user_id=str(body.get("user_id") or body.get("name") or "companion_user"),
                name=str(body.get("name") or body.get("user_id") or "Usuário"),
                email=str(body.get("email") or "").strip(),
                requested_level=int(body.get("requested_level") or body.get("level") or 1),
                device_id=str(body.get("device_id") or _client_id(req)),
                biometric_public_key_pem=str(body.get("biometric_public_key_pem") or ""),
                audio=audio,
                embedding=body.get("embedding"),
                gemini_api_key=str(body.get("gemini_api_key") or body.get("api_key") or "").strip(),
                send_email=bool(body.get("send_email", True)),
            )
            return JSONResponse({"ok": True, "request": created})
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @router.get("/api/companion/access-request/{request_id}")
    async def companion_access_status_ep(req: Request, request_id: str):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import creator_identity

        info = creator_identity.get_access_request(request_id)
        if not info:
            return JSONResponse({"ok": False, "error": "Solicitação não encontrada."}, status_code=404)
        return JSONResponse({"ok": True, "request": info})

    @router.get("/api/creator/access-requests/pending")
    async def creator_access_pending_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import creator_identity

        return JSONResponse({"ok": True, "requests": creator_identity.list_pending_access_requests()})

    @router.post("/api/creator/access-requests/respond")
    async def creator_access_respond_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import creator_identity

        request_id = str(body.get("request_id") or "").strip()
        if not request_id:
            return JSONResponse({"ok": False, "error": "request_id is required"}, status_code=400)
        granted_raw = body.get("granted_level")
        granted_level = int(granted_raw) if granted_raw is not None else None
        res = creator_identity.respond_companion_access(
            request_id,
            approved=bool(body.get("approved")),
            granted_level=granted_level,
            signature_b64=str(body.get("signature_b64") or body.get("signature") or "").strip(),
            client_id=_client_id(req),
        )
        code = 200 if res.get("ok") else (404 if res.get("status") == "not_found" else (400 if res.get("status") == "invalid_level" else 401))
        return JSONResponse(res, status_code=code)

    # ── Learned screen navigation paths (AccessibilityService) ────────────────

    PATHS_FILE: Path = memory_dir() / "learned_paths.json"

    @router.get("/api/creator/paths")
    async def creator_paths_list_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse({"ok": True, "paths": _read_list_file(PATHS_FILE)})

    @router.post("/api/creator/paths")
    async def creator_paths_save_ep(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err

        incoming = body.get("paths") or []
        if not isinstance(incoming, list):
            return JSONResponse({"ok": False, "error": "paths list expected"}, status_code=400)

        existing = _read_list_file(PATHS_FILE)
        seen = {str(p.get("id")) for p in existing if isinstance(p, dict) and p.get("id")}
        saved = 0
        for item in incoming[:120]:
            if not isinstance(item, dict):
                continue
            app_pkg = str(item.get("app") or "").strip()[:100]
            action = str(item.get("action") or "").strip()[:80]
            target = str(item.get("target") or "").strip()[:160]
            if not app_pkg and not target:
                continue
            if _contains_sensitive_secret(f"{app_pkg} {action} {target}"):
                continue
            pid = str(item.get("id") or f"pth_{secrets.token_hex(4)}")
            if pid in seen:
                continue
            seen.add(pid)
            existing.insert(0, {
                "id": pid,
                "app": app_pkg,
                "action": action,
                "target": target,
                "screen": str(item.get("screen") or "")[:140],
                "timestamp": str(item.get("timestamp") or dt.datetime.now().isoformat(timespec="seconds")),
            })
            saved += 1
        existing = existing[:500]
        _write_list_file(PATHS_FILE, existing)
        return JSONResponse({"ok": True, "saved": saved, "total": len(existing)})

    @router.get("/api/phone/auth/levels")
    async def phone_auth_levels(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import access_levels

        return JSONResponse({"ok": True, "levels": access_levels.list_levels()})

    @router.get("/api/phone/auth/session")
    async def phone_auth_session(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import voice_id

        cid = _client_id(req)
        sess = _active_rbac_session(req)
        attempts = voice_id.get_attempts(cid)
        return JSONResponse({
            "ok": True,
            "authenticated": sess is not None,
            "session": sess.public_view() if sess else None,
            "voice_attempts": attempts,
            "max_voice_attempts": voice_id.MAX_VOICE_ATTEMPTS,
            "fallback_required": attempts >= voice_id.MAX_VOICE_ATTEMPTS,
            "users_count": voice_id.user_count(),
        })

    @router.post("/api/phone/auth/enroll")
    async def phone_auth_enroll(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        import base64
        from core import access_levels, security_gate, voice_id

        # Require Level 5 session unless bootstrapping the very first user (creator)
        existing_count = voice_id.user_count()
        active = _active_rbac_session(req)
        if existing_count > 0 and (active is None or active.level < int(access_levels.AccessLevel.LEVEL_5)):
            security_gate.audit(
                "enroll_denied",
                user_id=active.user_id if active else "",
                level=active.level if active else None,
                client_id=_client_id(req),
                allowed=False,
                detail="Only Level 5 can enroll new users",
            )
            return JSONResponse({"ok": False, "error": "Apenas Nível 5 pode cadastrar usuários."}, status_code=403)

        content_type = (req.headers.get("content-type") or "").lower()
        audio = None
        embedding = None
        user_id = ""
        name = ""
        level_raw: Any = 1
        bio_pub = ""
        contacts_raw: Any = None
        reset = False
        user_api_key = ""

        if "multipart/form-data" in content_type:
            form = await req.form()
            user_id = str(form.get("user_id") or form.get("name") or "").strip()
            name = str(form.get("name") or user_id).strip()
            level_raw = form.get("level") if form.get("level") is not None else 5 if existing_count == 0 else 1
            bio_pub = str(form.get("biometric_public_key_pem") or form.get("biometric_public_key") or "").strip()
            user_api_key = str(form.get("gemini_api_key") or form.get("api_key") or "").strip()
            raw_contacts = str(form.get("allowed_contacts") or "").strip()
            if raw_contacts:
                contacts_raw = [c.strip() for c in raw_contacts.split(",") if c.strip()]
            reset = str(form.get("reset") or "").lower() in ("1", "true", "yes")
            upload = form.get("file") or form.get("audio")
            if upload is not None and hasattr(upload, "read"):
                raw_bytes = await upload.read()
                if raw_bytes:
                    audio = voice_id.audio_from_bytes(raw_bytes)
            emb_str = str(form.get("embedding") or "").strip()
            if emb_str:
                embedding = json.loads(emb_str)
        else:
            body, err = await _parse_json_object(req)
            if err:
                return err
            user_id = str(body.get("user_id") or body.get("name") or "").strip()
            name = str(body.get("name") or user_id).strip()
            level_raw = body.get("level") if body.get("level") is not None else (5 if existing_count == 0 else 1)
            bio_pub = str(body.get("biometric_public_key_pem") or body.get("biometric_public_key") or "").strip()
            user_api_key = str(body.get("gemini_api_key") or body.get("api_key") or "").strip()
            if isinstance(body.get("allowed_contacts"), list):
                contacts_raw = body.get("allowed_contacts")
            reset = bool(body.get("reset"))
            if body.get("audio_b64"):
                try:
                    raw_bytes = base64.b64decode(str(body["audio_b64"]))
                    audio = voice_id.audio_from_bytes(raw_bytes)
                except Exception:
                    return JSONResponse({"ok": False, "error": "Invalid audio_b64"}, status_code=400)
            if body.get("embedding") is not None:
                embedding = body.get("embedding")

        if not user_id:
            return JSONResponse({"ok": False, "error": "user_id/name is required"}, status_code=400)
        try:
            # First bootstrapped user is forced to Level 5 (Creator)
            target_level = 5 if existing_count == 0 else int(access_levels.normalize_level(level_raw))
            created = voice_id.enroll_user(
                user_id,
                name=name or user_id,
                level=target_level,
                audio=audio,
                embedding=embedding,
                biometric_public_key_pem=bio_pub,
                allowed_contacts=contacts_raw,
                created_by=active.user_id if active else "bootstrap",
                reset=reset,
            )
            if user_api_key:
                security_gate.set_user_gemini_key(
                    created["user_id"],
                    user_api_key,
                    actor_user_id=active.user_id if active else "bootstrap",
                    client_id=_client_id(req),
                )
            security_gate.audit(
                "user_enrolled",
                user_id=created["user_id"],
                level=created["level"],
                client_id=_client_id(req),
                allowed=True,
                detail=f"Enrolled by {active.user_id if active else 'bootstrap'}",
                meta={"has_api_key": security_gate.has_user_gemini_key(created["user_id"])},
            )
            return JSONResponse({
                "ok": True,
                "user": created,
                "has_api_key": security_gate.has_user_gemini_key(created["user_id"]),
            })
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @router.post("/api/phone/auth/voice-login")
    async def phone_auth_voice_login(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        import base64
        from core import security_gate, voice_id

        cid = _client_id(req)
        content_type = (req.headers.get("content-type") or "").lower()
        raw_audio = b""
        if "multipart/form-data" in content_type:
            form = await req.form()
            upload = form.get("file") or form.get("audio")
            if upload is not None and hasattr(upload, "read"):
                raw_audio = await upload.read()
        else:
            body, err = await _parse_json_object(req)
            if err:
                return err
            if body.get("audio_b64"):
                try:
                    raw_audio = base64.b64decode(str(body["audio_b64"]))
                except Exception:
                    return JSONResponse({"ok": False, "error": "Invalid audio_b64"}, status_code=400)

        if not raw_audio:
            return JSONResponse({"ok": False, "error": "Audio sample required"}, status_code=400)

        try:
            audio = voice_id.audio_from_bytes(raw_audio)
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

        res = voice_id.identify_voice(audio)
        if res.get("matched") and res.get("user_id"):
            rec = voice_id.get_user(res["user_id"])
            if rec:
                sess = security_gate.open_session(rec, auth_method="voice_id", client_id=cid)
                return JSONResponse({
                    "ok": True,
                    "authenticated": True,
                    "session_token": sess.token,
                    "session": sess.public_view(),
                    "score": res.get("score"),
                    "attempts": 0,
                    "fallback_required": False,
                })

        attempts = voice_id.record_voice_failure(cid)
        fallback_needed = attempts >= voice_id.MAX_VOICE_ATTEMPTS
        challenge = security_gate.issue_challenge(cid) if fallback_needed else ""
        security_gate.audit(
            "voice_login_failed",
            client_id=cid,
            allowed=False,
            detail=f"Attempt {attempts}/{voice_id.MAX_VOICE_ATTEMPTS}: {res.get('reason')}",
            meta={"score": res.get("score"), "fallback_required": fallback_needed},
        )
        return JSONResponse(
            {
                "ok": False,
                "authenticated": False,
                "reason": res.get("reason", "speaker_mismatch"),
                "score": res.get("score"),
                "threshold": res.get("threshold"),
                "attempts": attempts,
                "max_attempts": voice_id.MAX_VOICE_ATTEMPTS,
                "remaining_attempts": max(0, voice_id.MAX_VOICE_ATTEMPTS - attempts),
                "fallback_required": fallback_needed,
                "challenge": challenge,
            },
            status_code=401,
        )

    @router.post("/api/phone/auth/biometric-fallback")
    async def phone_auth_biometric_fallback(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        body, err = await _parse_json_object(req)
        if err:
            return err
        from core import security_gate, voice_id

        cid = _client_id(req)
        user_id = str(body.get("user_id") or "").strip()
        challenge = str(body.get("challenge") or "").strip()
        signature_b64 = str(body.get("signature_b64") or body.get("signature") or "").strip()

        if not user_id or not challenge or not signature_b64:
            security_gate.audit(
                "biometric_fallback_failed",
                user_id=user_id,
                client_id=cid,
                allowed=False,
                detail="Missing user_id, challenge, or signature (fail-closed)",
            )
            return JSONResponse(
                {"ok": False, "error": "user_id, challenge e assinatura biométrica são obrigatórios."},
                status_code=400,
            )

        rec = voice_id.get_user(user_id)
        if not rec or not rec.get("biometric_public_key_pem"):
            security_gate.audit(
                "biometric_fallback_failed",
                user_id=user_id,
                client_id=cid,
                allowed=False,
                detail="User or biometric public key not registered",
            )
            return JSONResponse(
                {"ok": False, "error": "Usuário ou chave biométrica não cadastrada."},
                status_code=401,
            )

        if not security_gate.consume_challenge(cid, challenge):
            security_gate.audit(
                "biometric_fallback_failed",
                user_id=user_id,
                level=int(rec.get("level", 1)),
                client_id=cid,
                allowed=False,
                detail="Invalid or expired biometric challenge",
            )
            return JSONResponse(
                {"ok": False, "error": "Desafio biométrico inválido ou expirado."},
                status_code=401,
            )

        if not voice_id.verify_biometric_signature(rec["biometric_public_key_pem"], challenge, signature_b64):
            security_gate.audit(
                "biometric_fallback_failed",
                user_id=user_id,
                level=int(rec.get("level", 1)),
                client_id=cid,
                allowed=False,
                detail="Invalid Android Keystore biometric signature",
            )
            return JSONResponse(
                {"ok": False, "error": "Assinatura biométrica inválida."},
                status_code=401,
            )

        sess = security_gate.open_session(rec, auth_method="biometric_fallback", client_id=cid)
        return JSONResponse({
            "ok": True,
            "authenticated": True,
            "session_token": sess.token,
            "session": sess.public_view(),
        })

    @router.post("/api/phone/auth/api-key")
    async def phone_auth_api_key(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        from core import access_levels, security_gate, voice_id

        sess = _active_rbac_session(req)
        if sess is None:
            security_gate.audit(
                "byok_key_update_denied",
                client_id=_client_id(req),
                allowed=False,
                detail="No active RBAC session for BYOK update",
            )
            return JSONResponse(
                {"ok": False, "error": "Autentique-se antes de configurar sua chave de API."},
                status_code=401,
            )

        body, err = await _parse_json_object(req)
        if err:
            return err

        target_uid = voice_id.sanitize_user_id(str(body.get("user_id") or sess.user_id))
        if not target_uid:
            return JSONResponse({"ok": False, "error": "user_id inválido."}, status_code=400)

        # Only Level 5 can set/remove another user's BYOK key
        if target_uid != sess.user_id and sess.level < int(access_levels.AccessLevel.LEVEL_5):
            security_gate.audit(
                "byok_key_update_denied",
                user_id=sess.user_id,
                level=sess.level,
                client_id=_client_id(req),
                allowed=False,
                detail=f"Attempted to modify another user's key ({target_uid})",
            )
            return JSONResponse(
                {"ok": False, "error": "Você só pode gerenciar a própria chave de API."},
                status_code=403,
            )

        api_key = str(body.get("gemini_api_key") or body.get("api_key") or "").strip()
        remove = bool(body.get("delete") or body.get("remove")) or (
            ("gemini_api_key" in body or "api_key" in body) and not api_key
        )
        try:
            if remove:
                security_gate.delete_user_gemini_key(
                    target_uid,
                    actor_user_id=sess.user_id,
                    client_id=_client_id(req),
                )
            else:
                if not api_key:
                    return JSONResponse({"ok": False, "error": "Informe uma gemini_api_key válida."}, status_code=400)
                security_gate.set_user_gemini_key(
                    target_uid,
                    api_key,
                    actor_user_id=sess.user_id,
                    client_id=_client_id(req),
                )
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

        backend = security_gate.resolve_execution_backend(sess) if target_uid == sess.user_id else None
        return JSONResponse({
            "ok": True,
            "user_id": target_uid,
            "has_api_key": security_gate.has_user_gemini_key(target_uid),
            "api_key_source": backend["api_key_source"] if backend else ("byok" if security_gate.has_user_gemini_key(target_uid) else "missing_byok"),
            "execution_mode": backend["provider"] if backend else None,
        })

    @router.post("/api/phone/auth/lock")
    async def phone_auth_lock(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        from core import security_gate

        sess_tok = req.headers.get("x-jarvis-session", "").strip()
        locked = security_gate.lock_session(token=sess_tok, client_id=_client_id(req), reason="manual_lock")
        return JSONResponse({"ok": True, "locked": locked, "authenticated": False})

    @router.get("/api/phone/auth/users")
    async def phone_auth_users(req: Request):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import voice_id

        if voice_id.user_count() > 0 and not _require_level_5(req):
            return JSONResponse({"ok": False, "error": "Apenas Nível 5 pode listar usuários."}, status_code=403)
        return JSONResponse({"ok": True, "users": voice_id.list_users()})

    @router.delete("/api/phone/auth/users/{user_id}")
    async def phone_auth_delete_user(req: Request, user_id: str):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        if not _origin_ok(req):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        from core import security_gate, voice_id

        if not _require_level_5(req):
            return JSONResponse({"ok": False, "error": "Apenas Nível 5 pode remover usuários."}, status_code=403)
        deleted = voice_id.delete_user(user_id)
        if deleted:
            security_gate.delete_user_gemini_key(
                user_id,
                actor_user_id=(_active_rbac_session(req).user_id if _active_rbac_session(req) else "admin"),
                client_id=_client_id(req),
            )
        security_gate.audit(
            "user_deleted",
            user_id=user_id,
            level=5,
            client_id=_client_id(req),
            allowed=deleted,
            detail="User removal by Level 5 admin",
        )
        return JSONResponse({"ok": True, "deleted": deleted})

    @router.get("/api/phone/auth/audit")
    async def phone_auth_audit(req: Request, limit: int = 80):
        if not _phone_auth(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core import security_gate

        if not _require_level_5(req):
            return JSONResponse({"ok": False, "error": "Apenas Nível 5 pode acessar o log de auditoria."}, status_code=403)
        return JSONResponse({"ok": True, "entries": security_gate.read_audit_log(limit)})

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
