"""core/security_gate.py — Central RBAC + continuous Voice ID middleware & audit log.

Every tool call from Gemini Live, local models, or the mobile companion app
passes through ``authorize()`` before execution:
1. Confirms an active authenticated session exists (NO automatic inactivity
   timeout — sessions stay open indefinitely until manual lock or user switch).
2. Confirms continuous speaker verification against the active session's
   enrolled voiceprint in ``models/voice/``.
3. Confirms the user's ``AccessLevel`` (1–5) satisfies ``required_level(tool, args)``.
4. For Level 3 external communication tools, enforces optional ``allowed_contacts``.
5. Adopts **fail-closed** behavior whenever identity, voice, or level cannot be
   verified.

Audit log (``logs/security_audit.jsonl``, mode ``0600``, gitignored):
- Records active sessions, login attempts, voice failures, biometric fallback
  triggers/results, manual locks, denied requests, and ALL actions executed at
  Levels 3, 4, and 5.
- Never stores raw audio, passwords, API keys, session tokens, or signatures.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core import access_levels, voice_id
from core.paths import data_dir

AUDIT_LOG_FILE: Path = data_dir() / "logs" / "security_audit.jsonl"
USER_KEYS_FILE: Path = data_dir() / "config" / "user_api_keys.json"
CHALLENGE_TTL_SECS = 300  # 5 minutes to complete a triggered fallback prompt

_REDACT_KEYS = frozenset({
    "password", "senha", "token", "secret", "api_key", "gemini_api_key", "api_hash", "bot_token",
    "signature", "signature_b64", "audio", "voice_audio", "voice_audio_b64",
    "embedding", "pin", "cvv", "otp", "authorization", "x-jarvis-phone",
})

_EXTERNAL_COMMS_TOOLS = frozenset({
    "send_message", "postiz", "chatwoot", "openclaw_message",
    "telegram_calls", "telegram_commands", "whatsapp_commands", "meowcaller",
})


@dataclass
class AuthSession:
    token: str
    user_id: str
    name: str
    level: int
    auth_method: str  # "voice_id" | "biometric_fallback"
    client_id: str = "default"
    allowed_contacts: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: dt.datetime.now().isoformat(timespec="seconds"))

    def public_view(self) -> dict[str, Any]:
        backend = resolve_execution_backend(self)
        return {
            "active": True,
            "user_id": self.user_id,
            "name": self.name,
            "level": int(self.level),
            "level_info": access_levels.level_info(self.level),
            "auth_method": self.auth_method,
            "client_id": self.client_id,
            "allowed_contacts": list(self.allowed_contacts),
            "created_at": self.created_at,
            "auto_timeout": False,
            "has_api_key": has_user_gemini_key(self.user_id),
            "api_key_source": backend["api_key_source"],
            "execution_mode": backend["provider"],
        }


_lock = threading.RLock()
_sessions_by_token: dict[str, AuthSession] = {}
_active_token_by_client: dict[str, str] = {}
_challenges: dict[str, tuple[str, float]] = {}  # client_id -> (challenge_nonce, expires_at)


# ── Local sanitized audit logging ─────────────────────────────────────────────

def _sanitize_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    if not meta or not isinstance(meta, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in meta.items():
        lk = str(k).lower()
        if lk in _REDACT_KEYS:
            out[k] = "[REDACTED]"
        elif isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v[:180] if isinstance(v, str) else v
        elif isinstance(v, dict):
            out[k] = _sanitize_meta(v)
        elif isinstance(v, list):
            out[k] = [str(item)[:80] for item in v[:10]]
        else:
            out[k] = str(v)[:120]
    return out


def audit(
    event: str,
    *,
    user_id: str = "",
    level: int | None = None,
    client_id: str = "",
    allowed: bool | None = None,
    detail: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append one sanitized JSONL entry to the local security audit log."""
    entry: dict[str, Any] = {
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "event": str(event),
    }
    if user_id:
        entry["user_id"] = str(user_id)
    if level is not None:
        entry["level"] = int(level)
    if client_id:
        entry["client_id"] = str(client_id)[:80]
    if allowed is not None:
        entry["allowed"] = bool(allowed)
    if detail:
        entry["detail"] = str(detail)[:240]
    sanitized = _sanitize_meta(meta)
    if sanitized:
        entry["meta"] = sanitized

    with _lock:
        try:
            AUDIT_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(entry, ensure_ascii=False) + "\n"
            fd = os.open(
                AUDIT_LOG_FILE,
                os.O_APPEND | os.O_CREAT | os.O_WRONLY,
                0o600,
            )
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass
    return entry


def read_audit_log(limit: int = 100) -> list[dict[str, Any]]:
    """Return the most recent `limit` audit entries, newest first."""
    with _lock:
        if not AUDIT_LOG_FILE.exists():
            return []
        try:
            lines = AUDIT_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
    cap = max(1, min(500, int(limit)))
    entries: list[dict[str, Any]] = []
    for raw in reversed(lines[-cap:]):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                entries.append(parsed)
        except ValueError:
            continue
    return entries


# ── Session lifecycle (NO automatic inactivity timeout) ───────────────────────

def open_session(
    user_record: dict[str, Any],
    *,
    auth_method: str,
    client_id: str = "default",
) -> AuthSession:
    """Create or switch the active indefinite session for `user_record`."""
    cid = str(client_id or "default")
    uid = str(user_record["user_id"])
    lv = int(access_levels.normalize_level(user_record["level"]))
    token = secrets.token_urlsafe(32)
    sess = AuthSession(
        token=token,
        user_id=uid,
        name=str(user_record.get("name") or uid),
        level=lv,
        auth_method=auth_method,
        client_id=cid,
        allowed_contacts=list(user_record.get("allowed_contacts") or []),
    )
    with _lock:
        old_tok = _active_token_by_client.pop(cid, None)
        if old_tok:
            _sessions_by_token.pop(old_tok, None)
        _sessions_by_token[token] = sess
        _active_token_by_client[cid] = token
        _challenges.pop(cid, None)
    voice_id.reset_attempts(cid)
    audit(
        "session_opened",
        user_id=uid,
        level=lv,
        client_id=cid,
        allowed=True,
        detail=f"Authenticated via {auth_method}",
    )
    return sess


def get_session(
    *,
    token: str = "",
    client_id: str = "",
) -> AuthSession | None:
    """Return active session by bearer token or client_id (never expires by idle time)."""
    with _lock:
        if token:
            sess = _sessions_by_token.get(token.strip())
            if sess is not None:
                return sess
        if client_id:
            tok = _active_token_by_client.get(client_id)
            if tok:
                return _sessions_by_token.get(tok)
    return None


def lock_session(
    *,
    token: str = "",
    client_id: str = "",
    reason: str = "manual_lock",
) -> bool:
    """Manually lock/end the active session."""
    removed: AuthSession | None = None
    with _lock:
        if token and token in _sessions_by_token:
            removed = _sessions_by_token.pop(token)
            if _active_token_by_client.get(removed.client_id) == token:
                _active_token_by_client.pop(removed.client_id, None)
        elif client_id and client_id in _active_token_by_client:
            tok = _active_token_by_client.pop(client_id)
            removed = _sessions_by_token.pop(tok, None)
        if client_id:
            _challenges.pop(client_id, None)
    if removed is not None:
        voice_id.reset_attempts(removed.client_id)
        audit(
            "session_locked",
            user_id=removed.user_id,
            level=removed.level,
            client_id=removed.client_id,
            detail=reason,
        )
        return True
    return False


def clear_all_sessions() -> None:
    """Clear all in-memory sessions and challenges (used in tests or emergency lock)."""
    with _lock:
        _sessions_by_token.clear()
        _active_token_by_client.clear()
        _challenges.clear()


# ── Biometric fallback challenge management ───────────────────────────────────

def issue_challenge(client_id: str) -> str:
    """Issue a fresh one-time challenge nonce for Android Keystore signing."""
    cid = str(client_id or "default")
    nonce = f"jarvis-bio-{secrets.token_urlsafe(24)}"
    with _lock:
        _challenges[cid] = (nonce, time.monotonic() + CHALLENGE_TTL_SECS)
    audit(
        "biometric_fallback_triggered",
        client_id=cid,
        detail="Challenge issued after voice authentication failures",
    )
    return nonce


def consume_challenge(client_id: str, presented: str) -> bool:
    """Verify and consume a single-use challenge nonce (fail-closed)."""
    cid = str(client_id or "default")
    if not presented:
        return False
    with _lock:
        entry = _challenges.get(cid)
        if not entry:
            return False
        nonce, expires_at = entry
        if time.monotonic() > expires_at:
            _challenges.pop(cid, None)
            return False
        if not secrets.compare_digest(nonce, str(presented).strip()):
            return False
        _challenges.pop(cid, None)
        return True


# ── Central tool authorization middleware ─────────────────────────────────────

@dataclass
class GateDecision:
    allowed: bool
    reason: str
    required_level: int
    user_id: str = ""
    user_level: int = 0
    speaker_verified: bool = False
    voice_score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "required_level": self.required_level,
            "user_id": self.user_id,
            "user_level": self.user_level,
            "speaker_verified": self.speaker_verified,
            "voice_score": self.voice_score,
        }


def authorize(
    tool_name: str,
    args: dict[str, Any] | None = None,
    *,
    session: AuthSession | None = None,
    token: str = "",
    client_id: str = "",
    audio: Any = None,
    speaker_verified: bool | None = None,
    target_contact: str = "",
    requires_remote_api: bool = False,
) -> GateDecision:
    """Authorize a tool call from Gemini Live, local models, or mobile app.

    Behavior is strictly **fail-closed**:
    - No active session -> DENIED
    - Speaker mismatch or missing verification when audio is supplied -> DENIED
    - User level < required level for tool -> DENIED
    - Level 3 contact outside user's allowlist -> DENIED
    - All denials and all Level 3/4/5 executions are written to the audit log.
    """
    needed = int(access_levels.required_level(tool_name, args))
    active = session or get_session(token=token, client_id=client_id)

    if active is None:
        audit(
            "tool_denied",
            client_id=client_id,
            allowed=False,
            detail=f"No active session for tool '{tool_name}' (requires L{needed})",
            meta={"tool": tool_name, "required_level": needed},
        )
        return GateDecision(
            allowed=False,
            reason="no_active_session",
            required_level=needed,
        )

    # Continuous speaker verification
    v_score: float | None = None
    verified = False
    if audio is not None:
        try:
            v_res = voice_id.verify_user_voice(active.user_id, audio)
            v_score = v_res.get("score")
            verified = bool(v_res.get("verified"))
            if not verified:
                audit(
                    "speaker_verification_failed",
                    user_id=active.user_id,
                    level=active.level,
                    client_id=active.client_id,
                    allowed=False,
                    detail=f"Voice mismatch blocked '{tool_name}' ({v_res.get('reason')})",
                    meta={"tool": tool_name, "score": v_score},
                )
                return GateDecision(
                    allowed=False,
                    reason=str(v_res.get("reason") or "speaker_mismatch"),
                    required_level=needed,
                    user_id=active.user_id,
                    user_level=active.level,
                    speaker_verified=False,
                    voice_score=v_score,
                )
        except Exception:
            audit(
                "speaker_verification_error",
                user_id=active.user_id,
                level=active.level,
                client_id=active.client_id,
                allowed=False,
                detail=f"Fail-closed: voice check errored on '{tool_name}'",
                meta={"tool": tool_name},
            )
            return GateDecision(
                allowed=False,
                reason="speaker_verification_error",
                required_level=needed,
                user_id=active.user_id,
                user_level=active.level,
                speaker_verified=False,
            )
    elif speaker_verified is False:
        audit(
            "speaker_unverified_denied",
            user_id=active.user_id,
            level=active.level,
            client_id=active.client_id,
            allowed=False,
            detail=f"Unverified speaker blocked '{tool_name}'",
            meta={"tool": tool_name},
        )
        return GateDecision(
            allowed=False,
            reason="speaker_not_verified",
            required_level=needed,
            user_id=active.user_id,
            user_level=active.level,
            speaker_verified=False,
        )
    else:
        # Session was already authenticated via Voice ID or Keystore biometric fallback
        verified = True

    # RBAC level check
    if active.level < needed:
        audit(
            "tool_denied",
            user_id=active.user_id,
            level=active.level,
            client_id=active.client_id,
            allowed=False,
            detail=f"Insufficient level L{active.level} < L{needed} for '{tool_name}'",
            meta={"tool": tool_name, "required_level": needed},
        )
        return GateDecision(
            allowed=False,
            reason=f"insufficient_level (requires L{needed}, user has L{active.level})",
            required_level=needed,
            user_id=active.user_id,
            user_level=active.level,
            speaker_verified=verified,
            voice_score=v_score,
        )

    # Optional Level-3 contact allowlist enforcement
    short_tool = (tool_name or "").strip().lower().replace("\\", "/").split("/")[-1].split(".")[-1]
    contact = target_contact or (
        str((args or {}).get("contact") or (args or {}).get("recipient") or (args or {}).get("to") or "").strip()
    )
    if short_tool in _EXTERNAL_COMMS_TOOLS and contact and active.allowed_contacts:
        user_rec = {"level": active.level, "allowed_contacts": active.allowed_contacts}
        if not access_levels.check_contact_allowed(user_rec, contact):
            audit(
                "contact_denied",
                user_id=active.user_id,
                level=active.level,
                client_id=active.client_id,
                allowed=False,
                detail=f"Contact not in allowlist for '{short_tool}'",
                meta={"tool": short_tool, "contact": contact},
            )
            return GateDecision(
                allowed=False,
                reason="contact_not_allowed",
                required_level=needed,
                user_id=active.user_id,
                user_level=active.level,
                speaker_verified=verified,
                voice_score=v_score,
            )

    # BYOK isolation: block remote Google API calls when user has no own key
    # and is not Level 5 (and cannot fall back to local models for this action)
    if requires_remote_api:
        backend = resolve_execution_backend(active)
        if backend["provider"] == "blocked":
            audit(
                "byok_key_required_denied",
                user_id=active.user_id,
                level=active.level,
                client_id=active.client_id,
                allowed=False,
                detail=f"Remote API blocked for '{tool_name}': no BYOK gemini_api_key configured",
                meta={"tool": tool_name, "execution_mode": backend["provider"]},
            )
            return GateDecision(
                allowed=False,
                reason="byok_api_key_required",
                required_level=needed,
                user_id=active.user_id,
                user_level=active.level,
                speaker_verified=verified,
                voice_score=v_score,
            )

    # Audit every executed action at Levels 3, 4, and 5
    if access_levels.is_audited_level(needed):
        audit(
            "tool_allowed",
            user_id=active.user_id,
            level=active.level,
            client_id=active.client_id,
            allowed=True,
            detail=f"Authorized '{tool_name}' (L{needed})",
            meta={"tool": tool_name, "required_level": needed, "args": args or {}},
        )

    return GateDecision(
        allowed=True,
        reason="authorized",
        required_level=needed,
        user_id=active.user_id,
        user_level=active.level,
        speaker_verified=verified,
        voice_score=v_score,
    )


# ── Per-user BYOK Gemini API keys (encrypted via core/secretstore.py) ─────────

def _user_key_slot(user_id: str) -> str:
    uid = voice_id.sanitize_user_id(user_id)
    if not uid:
        raise ValueError("Invalid user_id")
    return f"user_keys.{uid}.gemini_api_key"


def _load_user_keys_store() -> dict[str, Any]:
    if not USER_KEYS_FILE.exists():
        return {"user_keys": {}}
    try:
        data = json.loads(USER_KEYS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("user_keys"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"user_keys": {}}


def _save_user_keys_store(data: dict[str, Any]) -> None:
    USER_KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = USER_KEYS_FILE.with_name(USER_KEYS_FILE.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    if os.name == "posix":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    tmp.replace(USER_KEYS_FILE)


def set_user_gemini_key(
    user_id: str,
    api_key: str,
    *,
    actor_user_id: str = "",
    client_id: str = "",
) -> bool:
    """Encrypt and store a user's personal Gemini API key under user_keys.<user_id>.gemini_api_key."""
    from core import secretstore

    uid = voice_id.sanitize_user_id(user_id)
    cleaned = str(api_key or "").strip()
    if not uid:
        raise ValueError("user_id inválido")
    if len(cleaned) < 12 or any(ch.isspace() for ch in cleaned):
        raise ValueError("Formato de gemini_api_key inválido")

    slot = _user_key_slot(uid)
    protected = secretstore.protect(cleaned, slot)
    with _lock:
        store = _load_user_keys_store()
        bucket = store.setdefault("user_keys", {}).setdefault(uid, {})
        bucket["gemini_api_key"] = protected
        bucket["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
        _save_user_keys_store(store)

    audit(
        "byok_key_updated",
        user_id=uid,
        client_id=client_id,
        allowed=True,
        detail="Per-user Gemini API key stored (encrypted)",
        meta={"actor": actor_user_id or uid, "encrypted": secretstore.is_protected(protected)},
    )
    return True


def delete_user_gemini_key(
    user_id: str,
    *,
    actor_user_id: str = "",
    client_id: str = "",
) -> bool:
    """Remove a user's personal BYOK Gemini API key from the encrypted store."""
    uid = voice_id.sanitize_user_id(user_id)
    if not uid:
        return False
    removed = False
    with _lock:
        store = _load_user_keys_store()
        uk = store.get("user_keys", {})
        if uid in uk:
            del uk[uid]
            _save_user_keys_store(store)
            removed = True
    if removed:
        audit(
            "byok_key_removed",
            user_id=uid,
            client_id=client_id,
            allowed=True,
            detail="Per-user Gemini API key removed",
            meta={"actor": actor_user_id or uid},
        )
    return removed


def has_user_gemini_key(user_id: str) -> bool:
    """Return True if a non-empty personal BYOK key is stored for `user_id`."""
    uid = voice_id.sanitize_user_id(user_id)
    if not uid:
        return False
    with _lock:
        store = _load_user_keys_store()
        entry = store.get("user_keys", {}).get(uid)
        return bool(isinstance(entry, dict) and str(entry.get("gemini_api_key") or "").strip())


def _get_user_gemini_key(user_id: str) -> str:
    from core import secretstore

    uid = voice_id.sanitize_user_id(user_id)
    if not uid:
        return ""
    with _lock:
        store = _load_user_keys_store()
        entry = store.get("user_keys", {}).get(uid)
    if not isinstance(entry, dict):
        return ""
    stored = str(entry.get("gemini_api_key") or "").strip()
    if not stored:
        return ""
    return secretstore.reveal(stored, _user_key_slot(uid)).strip()


def resolve_gemini_api_key(
    session_or_user_id: AuthSession | str | None,
    *,
    level: int | None = None,
) -> tuple[str | None, str]:
    """Dynamically resolve the Gemini API key for the active user session.

    Returns ``(api_key, source)`` where ``source`` is one of:
    - ``"byok"``: user's own encrypted key from ``user_keys.<user_id>.gemini_api_key``
    - ``"creator_primary"``: creator's main key (ONLY allowed for Level 5)
    - ``"missing_byok"``: no own key and user is Level 1–4 (never falls back to creator's key)
    """
    if isinstance(session_or_user_id, AuthSession):
        uid = session_or_user_id.user_id
        user_level = int(session_or_user_id.level)
    else:
        uid = str(session_or_user_id or "").strip()
        if level is None and uid:
            rec = voice_id.get_user(uid)
            user_level = int(rec.get("level", 1)) if rec else 0
        else:
            user_level = int(level or 0)

    if uid:
        personal = _get_user_gemini_key(uid)
        if personal:
            return personal, "byok"

    if user_level >= int(access_levels.AccessLevel.LEVEL_5):
        try:
            from memory import config_manager
            primary = str(config_manager.get_gemini_key() or "").strip()
        except Exception:
            primary = ""
        if primary:
            return primary, "creator_primary"
        return None, "missing_primary"

    return None, "missing_byok"


def resolve_execution_backend(session: AuthSession | None) -> dict[str, Any]:
    """Decide whether a session runs on Gemini (BYOK/creator), local models, or is blocked."""
    if session is None:
        return {"provider": "blocked", "api_key_source": "no_session", "reason": "no_active_session"}
    key, source = resolve_gemini_api_key(session)
    if key:
        return {"provider": "gemini", "api_key_source": source, "reason": "authorized"}
    if int(session.level) >= int(access_levels.AccessLevel.LEVEL_2):
        return {
            "provider": "local",
            "api_key_source": source,
            "reason": "no_byok_key_fallback_local",
        }
    return {
        "provider": "blocked",
        "api_key_source": source,
        "reason": "byok_api_key_required",
    }

