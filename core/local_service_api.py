"""Small loopback-only HTTP client for locally hosted integration APIs."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

import requests

MAX_RESPONSE = 1_000_000


class APIError(RuntimeError):
    pass


def settings(name: str, default_url: str) -> tuple[str, str, dict]:
    from memory.config_manager import load_api_keys

    cfg = load_api_keys().get(name) or {}
    if not isinstance(cfg, dict):
        raise APIError(f"{name} configuration must be an object")
    base = str(cfg.get("base_url") or default_url).strip().rstrip("/")
    try:
        parsed = urlsplit(base)
        if (len(base) > 150 or parsed.scheme not in ("http", "https")
                or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
                or parsed.username or parsed.password or parsed.path
                or parsed.query or parsed.fragment):
            raise APIError(f"{name} base_url must be a loopback URL without a path")
        _ = parsed.port
    except ValueError as exc:
        raise APIError(f"{name} base_url is invalid") from exc
    token = cfg.get("api_key")
    if (not isinstance(token, str) or not token or len(token) > 1024
            or any(ord(char) < 33 or ord(char) > 126 for char in token)):
        raise APIError(f"{name} API key is missing or invalid")
    return base, token, cfg


def get_json(base: str, path: str, headers: dict, params: dict | None = None):
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(base + path, headers=headers, params=params,
                             timeout=(3, 10), allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    raise APIError(f"local service returned HTTP {response.status_code}")
                chunks, size = [], 0
                for chunk in response.iter_content(chunk_size=8192):
                    size += len(chunk)
                    if size > MAX_RESPONSE:
                        raise APIError("local service response exceeds the size limit")
                    chunks.append(chunk)
        return json.loads(b"".join(chunks))
    except requests.RequestException as exc:
        raise APIError(f"local service request failed ({type(exc).__name__})") from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise APIError("local service returned invalid JSON") from exc


def post(base: str, path: str, headers: dict, body: dict) -> str:
    """A network failure or HTTP response cannot prove an operation did not run."""
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(base + path, headers=headers, json=body,
                                    timeout=(3, 15), allow_redirects=False, stream=True)
            try:
                return f"HTTP {response.status_code}"
            finally:
                response.close()
    except requests.RequestException as exc:
        return f"request failed ({type(exc).__name__})"
