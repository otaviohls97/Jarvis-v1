"""dashboard/auth.py — crypto helpers and login rate limiting for the dashboard."""
from __future__ import annotations

import base64
import hashlib
import secrets
import string
import time

KEY_CHARS = [c for c in (string.ascii_uppercase + string.digits)
             if c not in ("O", "I", "L", "0", "1")]

AES_SALT = b"JARVIS-DASHBOARD-v1"
KDF_ROUNDS = 200_000


def generate_pairing_code(length: int = 8) -> str:
    """Generate a human-readable pairing code free of ambiguous characters."""
    return "".join(secrets.choice(KEY_CHARS) for _ in range(length))


def derive_key(session_key: str) -> bytes:
    """Pairing key -> 32-byte AES-256 key via PBKDF2-HMAC-SHA256."""
    return hashlib.pbkdf2_hmac(
        "sha256", session_key.encode("utf-8"), AES_SALT, KDF_ROUNDS, dklen=32
    )


def encrypt_payload(aes_key: bytes, plaintext: str) -> str:
    """Encrypt plaintext to base64(nonce[12] || ciphertext || tag) with AES-256-GCM."""
    import os
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    ct = AESGCM(aes_key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ct).decode("ascii")


def decrypt_payload(aes_key: bytes, enc_b64: str) -> str:
    """Decrypt base64(nonce[12] || ciphertext || tag) with AES-256-GCM."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw = base64.b64decode(enc_b64)
    if len(raw) < 13:
        raise ValueError("ciphertext too short to contain a nonce")
    nonce, payload = raw[:12], raw[12:]
    return AESGCM(aes_key).decrypt(nonce, payload, None).decode("utf-8")


class LoginThrottle:
    """Thread-safe per-client exponential backoff for failed pairing attempts."""

    FREE_TRIES = 5
    BASE_SECONDS = 5
    MAX_SECONDS = 300
    FORGET_AFTER = 1800

    def __init__(self) -> None:
        import threading
        self._lock = threading.Lock()
        self._state: dict[str, tuple[int, float, float]] = {}

    def _prune(self, now: float) -> None:
        stale = [k for k, (_, _, last) in self._state.items()
                 if now - last > self.FORGET_AFTER]
        for k in stale:
            del self._state[k]

    def blocked_for(self, who: str) -> float:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            rec = self._state.get(who)
            if not rec:
                return 0.0
            _, until, _ = rec
            return max(0.0, until - now)

    def record_failure(self, who: str) -> float:
        now = time.monotonic()
        with self._lock:
            count, _, _ = self._state.get(who, (0, 0.0, now))
            count += 1
            over = count - self.FREE_TRIES
            wait = 0.0 if over <= 0 else min(
                self.MAX_SECONDS, self.BASE_SECONDS * (2 ** (over - 1))
            )
            self._state[who] = (count, now + wait, now)
            return wait

    def clear(self, who: str) -> None:
        with self._lock:
            self._state.pop(who, None)
