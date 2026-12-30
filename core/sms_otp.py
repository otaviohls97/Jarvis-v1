"""core/sms_otp.py — SMS OTP verification powered by capcom6/android-sms-gateway.

Supports both modes of SMS Gateway for Android (https://github.com/capcom6/android-sms-gateway):
- **Local Server mode**: ``SMS_GATEWAY_URL=http://<device_ip>:8080`` (no account required)
- **Cloud Server mode**: ``SMS_GATEWAY_URL=https://api.sms-gate.app/3rdparty/v1``

Security guarantees:
- Generates cryptographic 6-digit codes via ``secrets.randbelow``.
- Stores ONLY salted SHA-256 hashes (never plaintext codes on disk or in logs).
- Enforces 5-minute TTL, 60-second resend cooldown, and max 5 verification attempts.
- **Fail-closed**: if the SMS gateway is not configured or unreachable, returns an
  explicit error instead of faking delivery or exposing the OTP code.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from core import security_gate

DEFAULT_CLOUD_URL = "https://api.sms-gate.app/3rdparty/v1"
OTP_TTL_SECS = 300.0
RESEND_COOLDOWN_SECS = 60.0
MAX_VERIFY_ATTEMPTS = 5
VERIFICATION_TOKEN_TTL_SECS = 3600.0  # 1 hour to complete onboarding

_lock = threading.RLock()
_otps: dict[str, dict[str, Any]] = {}  # phone_e164 -> record
_verified_tokens: dict[str, dict[str, Any]] = {}  # token -> {phone, expires_at}


def normalize_phone_e164(raw: str, default_country_code: str = "55") -> str:
    """Normalize a phone number to E.164 format (defaults to Brazil +55)."""
    s = str(raw or "").strip()
    if not s:
        raise ValueError("Número de telefone obrigatório.")
    has_plus = s.startswith("+")
    digits = re.sub(r"\D+", "", s)
    if not digits:
        raise ValueError("Número de telefone inválido.")
    if has_plus:
        if len(digits) < 10 or len(digits) > 15:
            raise ValueError("Número internacional inválido (use formato +5511999998888).")
        return f"+{digits}"
    # Brazilian local numbers (DDD + 8 or 9 digits)
    if len(digits) in (10, 11):
        return f"+{default_country_code}{digits}"
    if 12 <= len(digits) <= 15:
        return f"+{digits}"
    raise ValueError("Número inválido. Use DDD + número (ex.: +5511999998888).")


def _mask_phone(phone: str) -> str:
    if len(phone) <= 6:
        return "***"
    return f"{phone[:4]}****{phone[-3:]}"


def _hash_code(code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode("utf-8")).hexdigest()


def gateway_config() -> dict[str, Any]:
    """Read capcom6/android-sms-gateway configuration from environment variables."""
    url = (os.environ.get("SMS_GATEWAY_URL") or "").strip().rstrip("/")
    user = (os.environ.get("SMS_GATEWAY_USER") or "").strip()
    password = (os.environ.get("SMS_GATEWAY_PASS") or "").strip()
    mode = (os.environ.get("SMS_GATEWAY_MODE") or ("cloud" if "sms-gate.app" in url else "local")).strip().lower()
    if not url and mode == "cloud" and user and password:
        url = DEFAULT_CLOUD_URL
    configured = bool(url and user and password)
    return {
        "configured": configured,
        "mode": mode,
        "url": url,
        "user": user,
        "password": password,
        "provider": "capcom6/android-sms-gateway",
    }


def public_status() -> dict[str, Any]:
    cfg = gateway_config()
    return {
        "ok": True,
        "configured": cfg["configured"],
        "mode": cfg["mode"],
        "provider": cfg["provider"],
        "has_url": bool(cfg["url"]),
    }


def _send_sms_via_gateway(phone_e164: str, text: str) -> dict[str, Any]:
    """Dispatch an SMS using capcom6/android-sms-gateway REST API."""
    cfg = gateway_config()
    if not cfg["configured"]:
        return {
            "sent": False,
            "status": "gateway_not_configured",
            "error": (
                "Gateway SMS não configurado. Defina SMS_GATEWAY_URL, SMS_GATEWAY_USER e "
                "SMS_GATEWAY_PASS (capcom6/android-sms-gateway)."
            ),
        }

    base = cfg["url"]
    endpoint = base if base.endswith("/message") else f"{base}/message"
    payload = {
        "textMessage": {"text": text},
        "phoneNumbers": [phone_e164],
    }
    raw_auth = f"{cfg['user']}:{cfg['password']}".encode("utf-8")
    auth_hdr = "Basic " + base64.b64encode(raw_auth).decode("ascii")
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": auth_hdr,
            "User-Agent": "Jarvis/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            status_code = getattr(resp, "status", resp.getcode())
            if 200 <= status_code < 300:
                return {"sent": True, "status": "sent", "provider": cfg["provider"]}
            return {"sent": False, "status": f"http_{status_code}", "error": f"Gateway retornou HTTP {status_code}."}
    except urllib.error.HTTPError as exc:
        return {"sent": False, "status": f"http_{exc.code}", "error": f"Gateway SMS retornou HTTP {exc.code}."}
    except Exception as exc:
        return {"sent": False, "status": f"error:{type(exc).__name__}", "error": "Não foi possível conectar ao gateway SMS."}


def send_otp(raw_phone: str, *, client_id: str = "") -> dict[str, Any]:
    """Generate a 6-digit OTP and send it to `raw_phone` via android-sms-gateway."""
    phone = normalize_phone_e164(raw_phone)
    now = time.time()

    with _lock:
        prev = _otps.get(phone)
        if prev and (now - float(prev.get("sent_at") or 0.0)) < RESEND_COOLDOWN_SECS:
            wait_s = int(RESEND_COOLDOWN_SECS - (now - float(prev["sent_at"]))) + 1
            return {
                "ok": False,
                "status": "cooldown",
                "retry_after": wait_s,
                "error": f"Aguarde {wait_s}s antes de reenviar o código SMS.",
            }

    code = f"{secrets.randbelow(1_000_000):06d}"
    salt = secrets.token_hex(16)
    message = f"Jarvis: seu código de verificação é {code}. Válido por 5 minutos."

    dispatch = _send_sms_via_gateway(phone, message)
    if not dispatch.get("sent"):
        security_gate.audit(
            "sms_otp_send_failed",
            client_id=client_id,
            allowed=False,
            detail=f"SMS OTP dispatch failed for {_mask_phone(phone)}: {dispatch.get('status')}",
        )
        return {
            "ok": False,
            "status": dispatch.get("status", "send_failed"),
            "error": dispatch.get("error", "Falha ao enviar SMS."),
            "phone": phone,
        }

    with _lock:
        _otps[phone] = {
            "hash": _hash_code(code, salt),
            "salt": salt,
            "sent_at": now,
            "expires_at": now + OTP_TTL_SECS,
            "attempts": 0,
        }

    security_gate.audit(
        "sms_otp_sent",
        client_id=client_id,
        allowed=True,
        detail=f"SMS OTP sent to {_mask_phone(phone)} via {dispatch.get('provider')}",
    )
    return {
        "ok": True,
        "status": "sent",
        "phone": phone,
        "expires_in": int(OTP_TTL_SECS),
        "provider": dispatch.get("provider", "capcom6/android-sms-gateway"),
    }


def verify_otp(raw_phone: str, code: str, *, client_id: str = "") -> dict[str, Any]:
    """Verify a 6-digit SMS OTP code (fail-closed on mismatch, expiry, or lockout)."""
    phone = normalize_phone_e164(raw_phone)
    clean_code = re.sub(r"\D+", "", str(code or ""))
    if len(clean_code) != 6:
        return {"ok": False, "verified": False, "status": "invalid_format", "error": "Informe o código de 6 dígitos."}

    now = time.time()
    with _lock:
        rec = _otps.get(phone)
        if not rec:
            return {"ok": False, "verified": False, "status": "not_found", "error": "Solicite um código SMS primeiro."}
        if now > float(rec["expires_at"]):
            _otps.pop(phone, None)
            return {"ok": False, "verified": False, "status": "expired", "error": "Código expirado. Solicite um novo SMS."}
        if int(rec["attempts"]) >= MAX_VERIFY_ATTEMPTS:
            _otps.pop(phone, None)
            return {"ok": False, "verified": False, "status": "locked", "error": "Muitas tentativas. Solicite um novo SMS."}

        rec["attempts"] = int(rec["attempts"]) + 1
        expected = rec["hash"]
        actual = _hash_code(clean_code, rec["salt"])
        if not hmac.compare_digest(expected, actual):
            rem = max(0, MAX_VERIFY_ATTEMPTS - rec["attempts"])
            if rem == 0:
                _otps.pop(phone, None)
            security_gate.audit(
                "sms_otp_failed",
                client_id=client_id,
                allowed=False,
                detail=f"Invalid SMS OTP for {_mask_phone(phone)} (remaining={rem})",
            )
            return {
                "ok": False,
                "verified": False,
                "status": "invalid_code",
                "remaining_attempts": rem,
                "error": f"Código incorreto. Tentativas restantes: {rem}.",
            }

        # Valid code -> consume OTP and issue short-lived verification token
        _otps.pop(phone, None)
        token = secrets.token_urlsafe(24)
        _verified_tokens[token] = {"phone": phone, "expires_at": now + VERIFICATION_TOKEN_TTL_SECS}

    security_gate.audit(
        "sms_otp_verified",
        client_id=client_id,
        allowed=True,
        detail=f"Phone verified via SMS OTP: {_mask_phone(phone)}",
    )
    return {
        "ok": True,
        "verified": True,
        "status": "verified",
        "phone": phone,
        "verification_token": token,
    }


def consume_verification_token(token: str, expected_phone: str = "") -> str | None:
    """Validate and consume a phone verification token; returns E.164 phone or None."""
    tok = str(token or "").strip()
    if not tok:
        return None
    now = time.time()
    with _lock:
        rec = _verified_tokens.pop(tok, None)
    if not rec or now > float(rec["expires_at"]):
        return None
    phone = str(rec["phone"])
    if expected_phone:
        try:
            if normalize_phone_e164(expected_phone) != phone:
                return None
        except ValueError:
            return None
    return phone


def reset_for_test() -> None:
    with _lock:
        _otps.clear()
        _verified_tokens.clear()
