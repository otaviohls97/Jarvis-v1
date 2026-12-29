"""Addresses and same-origin policy for embedded local service panels."""
from __future__ import annotations

from urllib.parse import urlsplit

WEB_SERVICES = {
    "n8n": ("n8n", "http://127.0.0.1:5678"),
    "chatwoot": ("Chatwoot", "http://127.0.0.1:3000"),
    "postiz": ("Postiz", "http://127.0.0.1:4007"),
    "openclaw": ("OpenClaw", "http://127.0.0.1:18789"),
    "gpt_researcher": ("GPT Researcher", "http://127.0.0.1:3000"),
    "moneyprinter": ("MoneyPrinterTurbo", "http://127.0.0.1:8501"),
}


def local_origin(address: str) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(address)
        if (len(address) > 500 or parsed.scheme not in ("http", "https")
                or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment):
            raise ValueError("Use a local HTTP(S) URL without credentials, query or fragment.")
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        if port == 0:
            raise ValueError("Port must be nonzero.")
        return parsed.scheme, parsed.hostname, port
    except ValueError as exc:
        raise ValueError("Use a valid local HTTP(S) URL without credentials, query or fragment.") from exc


def allowed_request(origin: tuple[str, str, int], address: str) -> bool:
    try:
        parsed = urlsplit(address)
        if parsed.scheme in ("about", "data", "blob"):
            return True
        scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
        return (parsed.username is None and parsed.password is None
                and (scheme, parsed.hostname, port) == origin)
    except ValueError:
        return False
