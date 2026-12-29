"""Install and start JARVIS's local n8n container without touching other containers."""
from __future__ import annotations

import http.client
import json
import os
import platform
import subprocess
import time

IMAGE = "docker.n8n.io/n8nio/n8n:3.7.6"
CONTAINER = "jarvis-n8n"
VOLUME = "jarvis_n8n_data"
LABEL = "org.jarvis.integration"


class ServiceError(RuntimeError):
    pass


def _docker(*args: str, timeout: int = 30) -> str:
    command = ["docker"]
    env = os.environ.copy()
    if platform.system() == "Windows":
        # Do not let a selected remote Docker context install on another host.
        for key in ("DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
            env.pop(key, None)
        command.extend(["--host", "npipe:////./pipe/dockerDesktopLinuxEngine"])
    try:
        proc = subprocess.run([*command, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except FileNotFoundError as exc:
        raise ServiceError("Docker Desktop is not installed or docker is not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise ServiceError(f"Docker command timed out: {args[0]}") from exc
    if proc.returncode:
        detail = (proc.stderr or proc.stdout).strip().replace("\n", " ")[:250]
        raise ServiceError(f"Docker {args[0]} failed: {detail or proc.returncode}")
    return proc.stdout.strip()


def _daemon() -> None:
    _docker("info", "--format", "{{.ServerVersion}}", timeout=15)


def _existing(kind: str, name: str) -> bool:
    values = _docker(kind, "ls", "--format", "{{.Name}}" if kind == "volume" else "{{.Names}}")
    return name in values.splitlines()


def _container() -> dict | None:
    if not _existing("container", CONTAINER):
        return None
    try:
        result = json.loads(_docker("container", "inspect", CONTAINER))
        data = result[0]
        labels = data["Config"].get("Labels") or {}
        bindings = data["HostConfig"].get("PortBindings") or {}
        mounts = data["Mounts"]
        if (labels.get(LABEL) != "n8n" or data["Config"]["Image"] != IMAGE
                or bindings.get("5678/tcp") != [{"HostIp": "127.0.0.1", "HostPort": "5678"}]
                or not any(m.get("Type") == "volume" and m.get("Name") == VOLUME
                           and m.get("Destination") == "/home/node/.n8n" for m in mounts)):
            raise ServiceError("existing jarvis-n8n container is not the expected JARVIS container")
        return data
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise ServiceError("could not verify the n8n container configuration") from exc


def _ensure_volume() -> None:
    if _existing("volume", VOLUME):
        try:
            data = json.loads(_docker("volume", "inspect", VOLUME))[0]
            if (data.get("Labels") or {}).get(LABEL) != "n8n":
                raise ServiceError("existing jarvis_n8n_data volume does not belong to JARVIS")
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise ServiceError("could not verify the n8n data volume") from exc
    else:
        _docker("volume", "create", "--label", f"{LABEL}=n8n", VOLUME)


def _healthy() -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", 5678, timeout=2)
    try:
        connection.request("GET", "/healthz")
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def status() -> str:
    try:
        _daemon()
        data = _container()
        if data is None:
            return "not installed by JARVIS"
        if not data["State"]["Running"]:
            return "installed, stopped"
        return "running and responding" if _healthy() else "running, not yet responding"
    except (ServiceError, KeyError, TypeError) as exc:
        return f"unavailable: {exc}"


def start(install: bool = False, wait_seconds: float = 90) -> str:
    """Install only on setup; ordinary startup never pulls or creates containers."""
    _daemon()
    data = _container()
    if data is None:
        if not install:
            return "not installed by JARVIS"
        _docker("pull", IMAGE, timeout=1200)
        _ensure_volume()
        _docker(
            "run", "--detach", "--name", CONTAINER,
            "--label", f"{LABEL}=n8n",
            "--publish", "127.0.0.1:5678:5678",
            "--volume", f"{VOLUME}:/home/node/.n8n",
            "--env", "N8N_DIAGNOSTICS_ENABLED=false",
            "--env", "N8N_VERSION_NOTIFICATIONS_ENABLED=false",
            "--env", "N8N_TEMPLATES_ENABLED=false",
            IMAGE, timeout=120,
        )
    elif not data.get("State", {}).get("Running"):
        _docker("start", CONTAINER, timeout=120)
    deadline = time.monotonic() + wait_seconds
    while True:
        if _healthy():
            return "running and responding at http://127.0.0.1:5678"
        if time.monotonic() >= deadline:
            raise ServiceError("n8n did not become ready; inspect Docker Desktop and container logs")
        time.sleep(2)
