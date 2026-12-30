"""core/creator_identity.py — Creator binding & decisive fingerprint approval.

Links the **Jarvis Creator** Android APK to this PC on first initialization:
- Binds the creator's identity, email (default ``otaviolocatelli@gmail.com``),
  Level 5 Voice ID profile (``models/voice/``), Android Keystore EC P-256
  biometric public key, and Gemini Live API key (stored via ``secretstore``).
- Whenever the PC requires decisive fingerprint confirmation for a sensitive
  operation, it creates a cryptographic challenge request that:
  1. Queues a notification for the Jarvis Creator Android app
     (``GET /api/creator/verify-fingerprint/pending``).
  2. Attempts to send an email alert to ``otaviolocatelli@gmail.com`` (or the
     bound creator email) when SMTP settings are configured.
- Adopts **fail-closed** behavior: unverified, rejected, or expired challenges
  never approve an action.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import smtplib
import threading
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from core import access_levels, security_gate, voice_id
from core.paths import config_dir

DEFAULT_CREATOR_EMAIL = "otaviolocatelli@gmail.com"
CREATOR_IDENTITY_FILE: Path = config_dir() / "creator_identity.json"
DEFAULT_FP_TTL_SECS = 300.0  # 5 minutes

_lock = threading.RLock()
_fp_requests: dict[str, dict[str, Any]] = {}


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


# ── Creator Binding ───────────────────────────────────────────────────────────

def load_binding() -> dict[str, Any]:
    with _lock:
        data = _read_json(CREATOR_IDENTITY_FILE, {})
        if not isinstance(data, dict):
            return {}
        return data


def is_bound() -> bool:
    b = load_binding()
    return bool(b.get("bound") and b.get("user_id"))


def creator_email() -> str:
    b = load_binding()
    em = str(b.get("email") or "").strip()
    return em or DEFAULT_CREATOR_EMAIL


def public_status() -> dict[str, Any]:
    b = load_binding()
    uid = str(b.get("user_id") or "")
    pending_count = len(list_pending_verifications())
    if not b.get("bound") or not uid:
        return {
            "bound": False,
            "user_id": "",
            "name": "",
            "email": DEFAULT_CREATOR_EMAIL,
            "level": 5,
            "device_id": "",
            "has_voice_id": False,
            "has_biometric_key": False,
            "has_gemini_api_key": False,
            "bound_at": "",
            "pending_verifications": pending_count,
        }
    return {
        "bound": True,
        "user_id": uid,
        "name": str(b.get("name") or uid),
        "email": str(b.get("email") or DEFAULT_CREATOR_EMAIL),
        "level": int(access_levels.AccessLevel.LEVEL_5),
        "device_id": str(b.get("device_id") or ""),
        "has_voice_id": bool(b.get("has_voice_id")),
        "has_biometric_key": bool(b.get("has_biometric_key")),
        "has_gemini_api_key": security_gate.has_user_gemini_key(uid) or bool(b.get("has_gemini_api_key")),
        "bound_at": str(b.get("bound_at") or ""),
        "pending_verifications": pending_count,
    }


def bind_creator(
    *,
    user_id: str = "creator",
    name: str = "Criador",
    email: str = DEFAULT_CREATOR_EMAIL,
    device_id: str = "jarvis-creator-android",
    audio: Any = None,
    embedding: Any = None,
    biometric_public_key_pem: str = "",
    gemini_api_key: str = "",
    client_id: str = "",
    actor_user_id: str = "creator_bootstrap",
    reset_voice: bool = True,
) -> dict[str, Any]:
    """Bind the Creator's voice, fingerprint public key, email, and Gemini key.

    Called by the Jarvis Creator APK immediately after first-launch onboarding.
    """
    clean_uid = voice_id.sanitize_user_id(user_id or "creator")
    clean_name = str(name or "Criador").strip()[:80] or "Criador"
    clean_email = str(email or DEFAULT_CREATOR_EMAIL).strip() or DEFAULT_CREATOR_EMAIL
    clean_device = str(device_id or "jarvis-creator-android").strip()[:100]
    clean_pem = str(biometric_public_key_pem or "").strip()
    clean_key = str(gemini_api_key or "").strip()

    if not clean_pem and audio is None and embedding is None:
        raise ValueError("Envie ao menos a chave biométrica (digital) ou a amostra de voz do criador.")

    if audio is not None or embedding is not None:
        enrolled = voice_id.enroll_user(
            clean_uid,
            name=clean_name,
            level=int(access_levels.AccessLevel.LEVEL_5),
            audio=audio,
            embedding=embedding,
            biometric_public_key_pem=clean_pem,
            created_by=actor_user_id,
            reset=reset_voice,
        )
    else:
        users = voice_id._read_users_raw()
        users[clean_uid] = {
            "user_id": clean_uid,
            "name": clean_name,
            "level": int(access_levels.AccessLevel.LEVEL_5),
            "voice_profile": "",
            "samples": 0,
            "backend": voice_id.backend_name(),
            "biometric_public_key_pem": clean_pem,
            "allowed_contacts": [],
            "created_by": actor_user_id,
            "updated_at": _now_iso(),
        }
        voice_id._write_users_raw(users)
        enrolled = {
            "user_id": clean_uid,
            "name": clean_name,
            "level": int(access_levels.AccessLevel.LEVEL_5),
            "samples": 0,
            "has_biometric_key": bool(clean_pem),
            "allowed_contacts": [],
        }

    if clean_key:
        security_gate.set_user_gemini_key(
            enrolled["user_id"],
            clean_key,
            actor_user_id=actor_user_id,
            client_id=client_id or clean_device,
        )

    record = {
        "bound": True,
        "user_id": enrolled["user_id"],
        "name": clean_name,
        "email": clean_email,
        "device_id": clean_device,
        "level": int(access_levels.AccessLevel.LEVEL_5),
        "has_voice_id": bool(enrolled.get("samples", 0) > 0 or audio is not None or embedding is not None),
        "has_biometric_key": bool(clean_pem or enrolled.get("has_biometric_key")),
        "has_gemini_api_key": security_gate.has_user_gemini_key(enrolled["user_id"]),
        "bound_at": _now_iso(),
    }
    with _lock:
        _write_json_atomic(CREATOR_IDENTITY_FILE, record)

    sess = security_gate.open_session(
        enrolled,
        auth_method="creator_onboarding",
        client_id=client_id or clean_device,
    )
    security_gate.audit(
        "creator_bound",
        user_id=enrolled["user_id"],
        level=5,
        client_id=client_id or clean_device,
        allowed=True,
        detail=f"Creator bound via Jarvis Creator APK ({clean_email})",
        meta={
            "has_voice_id": record["has_voice_id"],
            "has_biometric_key": record["has_biometric_key"],
            "has_gemini_api_key": record["has_gemini_api_key"],
        },
    )
    return {
        "creator": public_status(),
        "user": enrolled,
        "session_token": sess.token,
        "session": sess.public_view(),
    }


def verify_creator_signature(challenge: str, signature_b64: str) -> bool:
    """Verify an EC P-256 signature against the bound creator's fingerprint key."""
    b = load_binding()
    uid = str(b.get("user_id") or "")
    if not uid:
        return False
    rec = voice_id.get_user(uid)
    pem = str((rec or {}).get("biometric_public_key_pem") or "").strip()
    if not pem:
        return False
    return voice_id.verify_biometric_signature(pem, challenge, signature_b64)


# ── Email Notification Helper ─────────────────────────────────────────────────

def send_fingerprint_email_notification(
    target_email: str,
    *,
    request_id: str,
    reason: str,
    action_name: str = "",
) -> dict[str, Any]:
    """Send a decisive fingerprint verification alert email via SMTP if configured."""
    host = os.environ.get("JARVIS_SMTP_HOST") or os.environ.get("SMTP_HOST") or ""
    if not host:
        return {"sent": False, "status": "smtp_not_configured", "to": target_email}

    port = int(os.environ.get("JARVIS_SMTP_PORT") or os.environ.get("SMTP_PORT") or "587")
    user = os.environ.get("JARVIS_SMTP_USER") or os.environ.get("SMTP_USER") or ""
    password = os.environ.get("JARVIS_SMTP_PASS") or os.environ.get("SMTP_PASS") or ""
    sender = os.environ.get("JARVIS_SMTP_FROM") or user or "jarvis@localhost"
    use_ssl = (os.environ.get("JARVIS_SMTP_SSL") or "").lower() in ("1", "true", "yes")

    msg = EmailMessage()
    msg["Subject"] = f"[Jarvis] Confirmação de impressão digital necessária ({request_id})"
    msg["From"] = sender
    msg["To"] = target_email
    action_line = f"Ação solicitada: {action_name}\n" if action_name else ""
    msg.set_content(
        "Olá,\n\n"
        "O servidor Jarvis no PC solicitou confirmação decisiva por impressão digital.\n\n"
        f"{action_line}"
        f"Motivo: {reason}\n"
        f"ID da solicitação: {request_id}\n"
        f"Horário: {_now_iso()}\n\n"
        "Abra a notificação no aplicativo Jarvis Creator no seu celular para confirmar "
        "com a impressão digital ou recusar esta ação.\n"
    )

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=10) as smtp:
                if user and password:
                    smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as smtp:
                smtp.starttls()
                if user and password:
                    smtp.login(user, password)
                smtp.send_message(msg)
        return {"sent": True, "status": "sent", "to": target_email}
    except Exception as exc:
        return {"sent": False, "status": f"error:{type(exc).__name__}", "to": target_email}


# ── Decisive Fingerprint Verification Requests ────────────────────────────────

def _prune_expired_locked(now: float | None = None) -> None:
    cur = time.time() if now is None else now
    for req in _fp_requests.values():
        if req.get("status") == "pending" and cur > float(req.get("expires_at") or 0.0):
            req["status"] = "expired"
            req["resolved_at"] = _now_iso()


def _public_request(req: dict[str, Any], *, include_challenge: bool = True) -> dict[str, Any]:
    out = {
        "request_id": req["request_id"],
        "reason": req["reason"],
        "action_name": req.get("action_name", ""),
        "status": req["status"],
        "created_at": req["created_at"],
        "expires_at": req["expires_at"],
        "resolved_at": req.get("resolved_at", ""),
        "email_to": req.get("email_to", DEFAULT_CREATOR_EMAIL),
        "email_status": req.get("email_status", ""),
        "app_notified": True,
    }
    if include_challenge and req["status"] == "pending":
        out["challenge"] = req["challenge"]
    return out


def request_fingerprint_verification(
    reason: str,
    *,
    action_name: str = "",
    client_id: str = "pc",
    ttl_secs: float = DEFAULT_FP_TTL_SECS,
    send_email: bool = True,
) -> dict[str, Any]:
    """Create a decisive fingerprint verification request for Creator app + email."""
    clean_reason = str(reason or "Confirmação biométrica solicitada pelo Jarvis PC.").strip()[:280]
    clean_action = str(action_name or "").strip()[:120]
    req_id = f"fp_{secrets.token_hex(6)}"
    challenge = secrets.token_urlsafe(24)
    now = time.time()
    target_email = creator_email()

    email_res = {"sent": False, "status": "skipped", "to": target_email}
    if send_email:
        email_res = send_fingerprint_email_notification(
            target_email,
            request_id=req_id,
            reason=clean_reason,
            action_name=clean_action,
        )

    record = {
        "request_id": req_id,
        "challenge": challenge,
        "reason": clean_reason,
        "action_name": clean_action,
        "client_id": str(client_id or "pc")[:80],
        "status": "pending",
        "created_at": _now_iso(),
        "expires_at": now + max(15.0, float(ttl_secs)),
        "resolved_at": "",
        "email_to": target_email,
        "email_status": str(email_res.get("status") or ""),
    }
    with _lock:
        _prune_expired_locked(now)
        _fp_requests[req_id] = record

    security_gate.audit(
        "fingerprint_challenge_requested",
        user_id=str(load_binding().get("user_id") or ""),
        level=5,
        client_id=record["client_id"],
        allowed=None,
        detail=clean_reason,
        meta={"request_id": req_id, "action": clean_action, "email_status": record["email_status"]},
    )
    return _public_request(record, include_challenge=True)


def list_pending_verifications() -> list[dict[str, Any]]:
    with _lock:
        _prune_expired_locked()
        items = [
            _public_request(r, include_challenge=True)
            for r in _fp_requests.values()
            if r.get("status") == "pending"
        ]
    items.sort(key=lambda x: x["created_at"], reverse=True)
    return items


def get_verification(request_id: str) -> dict[str, Any] | None:
    with _lock:
        _prune_expired_locked()
        rec = _fp_requests.get(str(request_id or "").strip())
        if not rec:
            return None
        return _public_request(rec, include_challenge=False)


def respond_fingerprint_verification(
    request_id: str,
    *,
    approved: bool,
    signature_b64: str = "",
    client_id: str = "",
) -> dict[str, Any]:
    """Resolve a pending fingerprint challenge (fail-closed on invalid signature)."""
    rid = str(request_id or "").strip()
    with _lock:
        _prune_expired_locked()
        rec = _fp_requests.get(rid)
        if not rec:
            return {"ok": False, "error": "Solicitação não encontrada.", "status": "not_found"}
        if rec["status"] != "pending":
            return {"ok": False, "error": f"Solicitação já finalizada ({rec['status']}).", "status": rec["status"]}
        challenge = rec["challenge"]

    uid = str(load_binding().get("user_id") or "")
    if not approved:
        with _lock:
            rec["status"] = "rejected"
            rec["resolved_at"] = _now_iso()
        security_gate.audit(
            "fingerprint_challenge_rejected",
            user_id=uid,
            level=5,
            client_id=client_id,
            allowed=False,
            detail="Explicitly rejected on Jarvis Creator app",
            meta={"request_id": rid},
        )
        return {"ok": True, "request": _public_request(rec, include_challenge=False), "approved": False}

    # Fail-closed cryptographic verification of Android Keystore EC P-256 signature
    if not signature_b64 or not verify_creator_signature(challenge, signature_b64):
        with _lock:
            rec["status"] = "rejected"
            rec["resolved_at"] = _now_iso()
        security_gate.audit(
            "fingerprint_challenge_rejected",
            user_id=uid,
            level=5,
            client_id=client_id,
            allowed=False,
            detail="Invalid biometric signature (fail-closed)",
            meta={"request_id": rid},
        )
        return {
            "ok": False,
            "error": "Assinatura biométrica inválida (fail-closed).",
            "status": "rejected",
            "approved": False,
        }

    with _lock:
        rec["status"] = "approved"
        rec["resolved_at"] = _now_iso()
    security_gate.audit(
        "fingerprint_challenge_approved",
        user_id=uid,
        level=5,
        client_id=client_id,
        allowed=True,
        detail="Approved via Android Keystore fingerprint signature",
        meta={"request_id": rid},
    )
    return {"ok": True, "request": _public_request(rec, include_challenge=False), "approved": True}


def reset_requests_for_test() -> None:
    with _lock:
        _fp_requests.clear()
