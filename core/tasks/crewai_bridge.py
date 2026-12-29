"""Handle a narrow set of CrewAI action requests in the JARVIS process."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from core.tasks import desktop

_REQUEST = re.compile(r"^request-([0-9a-f]{32})\.json$")
MAX_REQUESTS = 6
MAX_MEMORY_REQUESTS = 30


class _Player:
    def write_log(self, text):
        desktop._call("write_log", text)

    def show_content(self, title, text):
        desktop._call("show_content", title, text)


class Bridge:
    def __init__(self, path, log, roles=()):
        self.path = Path(path)
        self.log = log
        self.count = 0
        self.memory_count = 0
        self.roles = frozenset(roles)
        self.memory_read = False

    def poll(self):
        for file in sorted(self.path.glob("request-*.json")):
            match = _REQUEST.fullmatch(file.name)
            if not match:
                continue
            result = "Request refused."
            request = None
            try:
                if file.is_symlink() or file.stat().st_size > 16000:
                    raise ValueError("invalid request file")
                request = json.loads(file.read_text(encoding="utf-8"))
                if not isinstance(request, dict) or not isinstance(request.get("params"), dict):
                    raise ValueError("invalid request")
                elif request.get("action") == "memory":
                    self.memory_count += 1
                    if self.memory_count > MAX_MEMORY_REQUESTS:
                        result = "Memory request limit reached."
                    else:
                        result = self._memory(request.get("role"), request["params"])
                else:
                    self.count += 1
                    if self.count > MAX_REQUESTS:
                        result = "Request limit reached; no action was submitted."
                    elif self.memory_read:
                        result = "Refused: outbound actions are disabled after a memory read."
                    else:
                        result = self._dispatch(request.get("action"), request["params"])
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                self.log(f"[CrewAI] Tool request rejected ({type(exc).__name__}).")
            finally:
                file.unlink(missing_ok=True)
            target = self.path / f"response-{match.group(1)}.json"
            tmp = target.with_suffix(".tmp")
            text = str(result) if isinstance(request, dict) and request.get("action") == "memory" else str(result)[:8000]
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"result": text}, handle, ensure_ascii=False)
            tmp.replace(target)

    def _memory(self, role, params):
        from core import outcome
        from memory import agent_memory

        if role not in self.roles:
            return "Memory request refused: role is not in this team."
        agent_memory.validate_identity(role)
        operation = params.get("operation")
        if operation == "write":
            agent_memory.remember(role, params.get("key"), params.get("text"))
            return "Saved as an unverified agent note."
        if operation == "read_own":
            self.memory_read = True
            return agent_memory.search(role, str(params.get("query") or ""), limit=3,
                                       offset=params.get("offset") or 0)
        if operation == "read_shared":
            self.memory_read = True
            from memory.memory_manager import search_memory
            raw = search_memory(str(params.get("query") or ""), limit=3)
            return outcome.untrusted("shared-memory", raw[:6000])
        return "Memory operation is not allowed."

    @staticmethod
    def _dispatch(name, params):
        if name == "postiz" and params.get("action") == "submit":
            from actions.postiz import postiz
            return postiz(params, player=_Player())
        if name == "openclaw" and params.get("action") == "send":
            from actions.openclaw_message import openclaw_message
            return openclaw_message(params, player=_Player())
        if name == "hotclip" and params.get("action") == "render":
            from actions.hotclip import hotclip
            return hotclip(params, player=_Player())
        return "Tool or operation is not allowed."
