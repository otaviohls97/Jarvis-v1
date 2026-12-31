"""core/phone_link.py — private internet pairing for the JARVIS phone web app.

Inspired by OpenUltron's phone link architecture, adapted for Mark-LVIII:
- Your PC keeps the models, tools, files, history, and API keys.
- Your phone connects from anywhere over the internet via a private encrypted
  tunnel — either Tailscale Serve (``https://<pc>.<tailnet>.ts.net``, preferred)
  or an optional Cloudflare Quick Tunnel (``https://*.trycloudflare.com``).
- Requests carrying ``X-Jarvis-Phone`` are verified in constant time against a
  revocable key in ``config/phone.key`` (mode ``0600`` on POSIX, gitignored).
- Pairing links carry the key after ``#`` (URL fragment) so browsers never send
  it in HTTP requests, proxy logs, or Referer headers.

CLI usage:
    python -m core.phone_link status
    python -m core.phone_link pair [--tailscale | --cloudflared] [--port 8000]
    python -m core.phone_link unpair
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.paths import config_dir, data_dir

HEADER = "x-jarvis-phone"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})

KEY_FILE: Path = config_dir() / "phone.key"
PORT_FILE: Path = config_dir() / "phone.port"

_CLOUDFLARE_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)
_TAILSCALE_AUTH_RE = re.compile(r"https://login\.tailscale\.com/[\w./?=&%-]+")
_LOCAL_PROXY_RE = re.compile(r"(?:127\.0\.0\.1|localhost):(\d+)/?$")

_cf_lock = threading.RLock()
_cf_proc: subprocess.Popen | None = None
_cf_url: str = ""
_cf_port: int | None = None
_cf_log_path: Path | None = None


# ── Key management ────────────────────────────────────────────────────────────

def paired() -> bool:
    try:
        return KEY_FILE.exists() and bool(KEY_FILE.read_text(encoding="utf-8").strip())
    except OSError:
        return False


def _write_key_file(value: str) -> None:
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = KEY_FILE.with_name(KEY_FILE.name + ".tmp")
    tmp.write_text(value, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, KEY_FILE)


def pair() -> str:
    """Return the current pairing key, generating one if none exists."""
    if KEY_FILE.exists():
        existing = KEY_FILE.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    token = secrets.token_urlsafe(24)
    _write_key_file(token)
    return token


def rotate_key() -> str:
    """Replace the pairing key immediately, locking out previously paired phones."""
    token = secrets.token_urlsafe(24)
    _write_key_file(token)
    return token


def verify(token: str | None) -> bool:
    """Constant-time verification of a phone pairing key."""
    if not token or not KEY_FILE.exists():
        return False
    try:
        expected = KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not expected:
        return False
    return secrets.compare_digest(token.strip(), expected)


def unpair() -> None:
    """Revoke the pairing key and stop tunnels managed by JARVIS."""
    KEY_FILE.unlink(missing_ok=True)
    port = _served_port()
    PORT_FILE.unlink(missing_ok=True)
    stop_cloudflared()
    if port:
        try:
            handlers = _tailscale_handlers()
            if list(handlers) == ["/"] and _local_port(handlers) == port:
                tailscale("serve", "--https=443", "off")
        except (OSError, ValueError):
            pass


def pairing_url(base_url: str, key: str | None = None) -> str:
    """Build a mobile setup link carrying the pairing key in the URL fragment."""
    clean = (base_url or "").rstrip("/")
    tok = key if key is not None else pair()
    return f"{clean}/phone#key={tok}"


# ── Host & origin safety ──────────────────────────────────────────────────────

def host_of(header: str | None) -> str:
    """Extract Host header without its port (``[::1]:8001`` -> ``[::1]``)."""
    host = (header or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end != -1 else host
    return host.split(":", 1)[0]


def is_local(headers: Any) -> bool:
    """True only for direct loopback requests not forwarded by a tunnel/proxy."""
    def _get(name: str) -> str:
        val = headers.get(name) if hasattr(headers, "get") else None
        return str(val or "").strip()

    return (
        host_of(_get("host")) in LOCAL_HOSTS
        and not _get("x-forwarded-for")
        and not _get("tailscale-user-login")
        and not _get("cf-connecting-ip")
    )


def phone_origin_allowed(
    origin: str | None,
    host: str | None,
    *,
    relayed: bool = False,
    has_phone_key: bool = False,
) -> bool:
    """Check whether a browser Origin matches this PC's own address or tunnel."""
    if not origin:
        return True
    if origin in ("null", "file://") and has_phone_key:
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    origin_host = (parsed.hostname or "").lower()
    if not origin_host:
        return False
    req_host = host_of(host)
    if parsed.scheme in ("http", "https") and req_host and origin_host == req_host.strip("[]"):
        return True
    if relayed and parsed.scheme == "https":
        if origin_host.endswith(".ts.net") or origin_host.endswith(".trycloudflare.com"):
            return True
    return False


# ── Tailscale Serve (private internet HTTPS, zero port forwarding) ────────────

def _tailscale_exe() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def tailscale(*args: str, timeout: float = 8.0) -> str:
    """Run the Tailscale CLI and return its combined output."""
    exe = _tailscale_exe()
    if not exe:
        raise FileNotFoundError("tailscale is not installed")
    try:
        proc = subprocess.run(
            [exe, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if (not args or args[-1] != "--json") else subprocess.DEVNULL,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (proc.stdout or b"").decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        return (exc.stdout or b"").decode("utf-8", "replace")


def _tailscale_handlers() -> dict[str, Any]:
    raw = tailscale("serve", "status", "--json") or "{}"
    status_data = json.loads(raw) or {}
    for host, web in (status_data.get("Web") or {}).items():
        if host.endswith(":443"):
            return web.get("Handlers") or {}
    if "443" in (status_data.get("TCP") or {}):
        return {"tcp": {}}
    return {}


def _tailscale_dns_name() -> str:
    try:
        raw = tailscale("status", "--json") or "{}"
        info = json.loads(raw) or {}
        dns = str(((info.get("Self") or {}).get("DNSName")) or "").rstrip(".")
        return dns
    except (OSError, ValueError, TypeError):
        return ""


def _local_port(handlers: dict[str, Any]) -> int | None:
    proxy = str((handlers.get("/") or {}).get("Proxy") or "")
    match = _LOCAL_PROXY_RE.search(proxy)
    return int(match.group(1)) if match else None


def _served_port() -> int | None:
    try:
        return int(PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def serve_tailscale(port: int) -> dict[str, Any]:
    """Expose local ``port`` privately on this user's tailnet over HTTPS.

    Returns a dict with ``state`` in:
    ``"ready"`` | ``"allow"`` | ``"taken"`` | ``"not_installed"`` | ``"manual"``.
    """
    if not _tailscale_exe():
        return {"state": "not_installed"}
    try:
        handlers = _tailscale_handlers()
        current = _local_port(handlers)
        if current != port:
            stale = current is not None and (current == _served_port() or not _port_in_use(current))
            if handlers and not stale:
                return {"state": "taken"}
            output = tailscale("serve", "--bg", str(port), timeout=10)
            if _local_port(_tailscale_handlers()) != port:
                match = _TAILSCALE_AUTH_RE.search(output)
                if match:
                    return {"state": "allow", "url": match.group(0)}
                return {"state": "manual", "detail": output.strip()[:240]}
        PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        PORT_FILE.write_text(str(port), encoding="utf-8")
        dns = _tailscale_dns_name()
        return {
            "state": "ready",
            "url": f"https://{dns}" if dns else "",
            "port": port,
        }
    except (OSError, ValueError, AttributeError) as exc:
        return {"state": "manual", "detail": str(exc)}


def stop_tailscale() -> bool:
    """Turn off Tailscale Serve if it was pointed at JARVIS's recorded port."""
    port = _served_port()
    if not port or not _tailscale_exe():
        return False
    try:
        handlers = _tailscale_handlers()
        if list(handlers) == ["/"] and _local_port(handlers) == port:
            tailscale("serve", "--https=443", "off")
            PORT_FILE.unlink(missing_ok=True)
            return True
    except (OSError, ValueError):
        return False
    return False


def tailscale_status() -> dict[str, Any]:
    if not _tailscale_exe():
        return {"installed": False, "active": False, "url": "", "port": None}
    try:
        handlers = _tailscale_handlers()
        port = _local_port(handlers)
        dns = _tailscale_dns_name()
        return {
            "installed": True,
            "active": port is not None,
            "url": f"https://{dns}" if (port and dns) else "",
            "dns_name": dns,
            "port": port,
        }
    except (OSError, ValueError):
        return {"installed": True, "active": False, "url": "", "port": None}


# ── Cloudflare Quick Tunnel (optional fallback without Tailscale) ─────────────

def parse_cloudflared_url(text: str) -> str:
    match = _CLOUDFLARE_URL_RE.search(text or "")
    return match.group(0) if match else ""


def start_cloudflared(port: int, timeout: float = 20.0) -> dict[str, Any]:
    """Start a temporary HTTPS Cloudflare Quick Tunnel to ``127.0.0.1:<port>``."""
    global _cf_proc, _cf_url, _cf_port, _cf_log_path
    exe = shutil.which("cloudflared")
    if not exe:
        return {"state": "not_installed"}
    with _cf_lock:
        if _cf_proc is not None and _cf_proc.poll() is None and _cf_port == port and _cf_url:
            return {"state": "ready", "url": _cf_url, "port": port}
        stop_cloudflared()
        log_dir = data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        _cf_log_path = log_dir / "cloudflared.log"
        log_fh = open(_cf_log_path, "w+", encoding="utf-8")
        try:
            _cf_proc = subprocess.Popen(
                [exe, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            _cf_port = port
        except Exception as exc:
            log_fh.close()
            _cf_proc = None
            _cf_port = None
            return {"state": "error", "detail": str(exc)}
        finally:
            # Child inherits the fd; closing our handle avoids leaking descriptors
            if not log_fh.closed:
                log_fh.close()

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _cf_proc.poll() is not None:
                return {"state": "error", "detail": "cloudflared exited before publishing a URL"}
            try:
                content = _cf_log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                content = ""
            url = parse_cloudflared_url(content)
            if url:
                _cf_url = url
                return {"state": "ready", "url": url, "port": port}
            time.sleep(0.25)
        return {"state": "pending", "detail": f"Check {_cf_log_path} for the tunnel URL"}


def stop_cloudflared() -> bool:
    global _cf_proc, _cf_url, _cf_port
    with _cf_lock:
        proc = _cf_proc
        _cf_proc = None
        _cf_url = ""
        _cf_port = None
    if proc is None:
        return False
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    return True


def cloudflared_status() -> dict[str, Any]:
    with _cf_lock:
        proc = _cf_proc
        url = _cf_url
        port = _cf_port
    running = proc is not None and proc.poll() is None
    return {
        "installed": shutil.which("cloudflared") is not None,
        "active": running and bool(url),
        "url": url if running else "",
        "port": port if running else None,
    }


def status() -> dict[str, Any]:
    """Combined status summary safe to expose to the desktop UI / paired phone."""
    ts = tailscale_status()
    cf = cloudflared_status()
    public_url = ts["url"] or cf["url"]
    return {
        "paired": paired(),
        "public_url": public_url,
        "transport": "tailscale" if ts["url"] else ("cloudflared" if cf["url"] else "lan"),
        "tailscale": ts,
        "cloudflared": cf,
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage JARVIS remote phone pairing and internet tunnels.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show pairing and tunnel status.")
    p_pair = sub.add_parser("pair", help="Ensure a pairing key exists and optionally start a tunnel.")
    p_pair.add_argument("--port", type=int, default=8000, help="Local dashboard port (default: 8000).")
    p_pair.add_argument("--tailscale", action="store_true", help="Expose via Tailscale Serve (private HTTPS).")
    p_pair.add_argument("--cloudflared", action="store_true", help="Expose via Cloudflare Quick Tunnel.")
    sub.add_parser("unpair", help="Revoke pairing key and stop managed tunnels.")
    args = parser.parse_args(argv)

    if args.cmd == "status":
        print(json.dumps(status(), indent=2))
        return 0
    if args.cmd == "unpair":
        unpair()
        print("Phone unpaired and managed tunnels stopped.")
        return 0
    if args.cmd == "pair":
        key = pair()
        base_url = f"http://127.0.0.1:{args.port}"
        if args.tailscale:
            res = serve_tailscale(args.port)
            print("Tailscale:", json.dumps(res))
            if res.get("url"):
                base_url = res["url"]
        elif args.cloudflared:
            res = start_cloudflared(args.port)
            print("Cloudflare Tunnel:", json.dumps(res))
            if res.get("url"):
                base_url = res["url"]
        print(f"Pairing key: {key}")
        print(f"Pairing URL: {pairing_url(base_url, key)}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(_main())
