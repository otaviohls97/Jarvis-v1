"""Fail-closed, per-tool authorization for remotely originated tasks."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

_SAFE = frozenset({"search_web", "web_search", "fetch_page",
                   "remote_system_status", "remote_search_outputs"})
_APPROVABLE = frozenset({"write_file", "remote_open_calculator", "remote_reply"})
_TIMEOUT = 300
_MAX_DISPLAY = 2800
_CHUNK = 700
_lock = threading.Lock()
_senders = {}
_pending = {}


@dataclass
class _Approval:
    principal: tuple
    deadline: float
    digest: str
    event: threading.Event = field(default_factory=threading.Event)
    accepted: bool = False


def register_sender(origin, send, authorized):
    """Register callbacks for sending a prompt and checking current authorization."""
    with _lock:
        _senders[origin] = (send, authorized)


def unregister_sender(origin, send):
    with _lock:
        if _senders.get(origin, (None,))[0] is send:
            _senders.pop(origin, None)


def principal_for(task):
    origin = task.get("origin")
    if origin == "telegram":
        user, chat = task.get("telegram_user_id"), task.get("telegram_chat_id")
        if type(user) is int and type(chat) is int and user > 0 and chat == user:
            return (origin, user, chat)
    elif origin == "whatsapp":
        lid = task.get("whatsapp_sender_lid")
        if isinstance(lid, str) and re.fullmatch(r"[0-9]{1,20}@lid", lid):
            return (origin, lid)
    return None


def agent_allowed(task):
    from core.agent_controls import settings
    controls = settings(task.get("agent", ""))
    return controls["enabled"] and controls["hearing"]


def _authorized(principal):
    with _lock:
        transport = _senders.get(principal[0])
    if transport is None:
        return False
    try:
        return transport[1](principal) is True
    except Exception:
        return False


def send_reply(task, text):
    """Send only to the same currently authorized account that originated the task."""
    principal = principal_for(task)
    if principal is None or not agent_allowed(task) or not _authorized(principal):
        return False
    with _lock:
        transport = _senders.get(principal[0])
    try:
        return bool(transport and transport[0](principal, text) is True)
    except Exception:
        return False


def _render(name, args):
    return json.dumps({"tool": name, "arguments": args}, ensure_ascii=True,
                      sort_keys=True, separators=(",", ":"), allow_nan=False)


def authorize(task, name, args, cancelled=None, tainted=False):
    """Require one phone approval for each non-allowlisted tool invocation."""
    principal = principal_for(task)
    cancelled = cancelled or (lambda: False)
    if principal is None or cancelled() or not agent_allowed(task) or not _authorized(principal):
        return False
    if name == "remote_open_calculator" and args:
        return False
    if (name in _SAFE or (name == "remote_open_calculator" and not tainted)
            or (name == "notes" and str(args.get("action") or "read") == "read")):
        return True
    # Unreviewed tools may hide effective arguments or do work not described
    # by their input, so we cannot honestly show their complete action.
    if name not in _APPROVABLE:
        return False
    try:
        rendered = _render(name, args)
    except (TypeError, ValueError, RecursionError):
        return False
    # Never ask for approval to a truncated or ambiguous payload.
    if len(rendered) > _MAX_DISPLAY:
        return False
    digest = hashlib.sha256(rendered.encode("ascii")).hexdigest()
    code = secrets.token_hex(8)
    chunks = [rendered[i:i + _CHUNK] for i in range(0, len(rendered), _CHUNK)]
    prompts = [f"Action SHA256 {digest}\nPart {i + 1}/{len(chunks)}:\n{chunk}"
               for i, chunk in enumerate(chunks)]
    prompts[-1] += f"\nApprove all parts within 5 minutes: /approve {code}"
    request = _Approval(principal, time.monotonic() + _TIMEOUT, digest)
    with _lock:
        transport = _senders.get(principal[0])
        if transport is None or len(_pending) >= 100:
            return False
        _pending[code] = request
    try:
        try:
            sent = all(transport[0](principal, prompt) is True for prompt in prompts)
        except Exception:
            sent = False
        if sent is not True:
            return False
        while not request.event.wait(0.25):
            if cancelled() or time.monotonic() > request.deadline:
                return False
        try:
            unchanged = secrets.compare_digest(
                request.digest, hashlib.sha256(_render(name, args).encode("ascii")).hexdigest())
        except (TypeError, ValueError, RecursionError):
            unchanged = False
        return (request.accepted and unchanged and not cancelled()
                and time.monotonic() <= request.deadline
                and agent_allowed(task) and _authorized(principal))
    finally:
        with _lock:
            _pending.pop(code, None)


def approve(principal, code):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9a-f]{16}", code):
        return False
    with _lock:
        request = _pending.get(code)
        if (request is None or request.principal != principal or request.accepted
                or time.monotonic() > request.deadline):
            return False
        request.accepted = True
        request.event.set()
        return True
