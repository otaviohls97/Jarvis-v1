"""Loopback HTTP helpers for opt-in local agent services."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import requests

MAX_RESPONSE = 1_000_000
_SAFE_TOKEN = re.compile(r"^[\x21-\x7e]{1,1024}$")


class LocalAgentError(RuntimeError):
    pass


def service_config(name: str, default_url: str) -> tuple[str, str, dict]:
    from memory.config_manager import load_api_keys

    config = load_api_keys().get(name) or {}
    if not isinstance(config, dict):
        raise LocalAgentError(f"{name} configuration must be an object")
    base = str(config.get("base_url") or default_url).strip().rstrip("/")
    try:
        parsed = urlsplit(base)
        if (len(base) > 500 or parsed.scheme not in ("http", "https")
                or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment):
            raise LocalAgentError(f"{name} base_url must be a loopback HTTP(S) URL")
        _ = parsed.port
    except ValueError as exc:
        raise LocalAgentError(f"{name} base_url is invalid") from exc
    token = config.get("api_key", "")
    if token is None:
        token = ""
    if not isinstance(token, str) or (token and not _SAFE_TOKEN.fullmatch(token)):
        raise LocalAgentError(f"{name} API key is invalid")
    return base, token, config


def request_json(name: str, method: str, base: str, path: str,
                 token: str = "", body: dict | None = None,
                 timeout: tuple[int, int] = (3, 20)):
    headers = {"Accept": "application/json"}
    if token:
        headers["X-API-Key"] = token
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.request(method, base + path, headers=headers, json=body,
                                 timeout=timeout, allow_redirects=False, stream=True) as response:
                if response.status_code not in (200, 201, 202):
                    raise LocalAgentError(f"{name} returned HTTP {response.status_code}")
                chunks, size = [], 0
                for chunk in response.iter_content(chunk_size=8192):
                    size += len(chunk)
                    if size > MAX_RESPONSE:
                        raise LocalAgentError(f"{name} response exceeds the size limit")
                    chunks.append(chunk)
        value = json.loads(b"".join(chunks))
        if not isinstance(value, dict):
            raise LocalAgentError(f"{name} returned an unexpected response")
        return value
    except requests.RequestException as exc:
        raise LocalAgentError(f"{name} request failed ({type(exc).__name__})") from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise LocalAgentError(f"{name} returned invalid JSON") from exc
