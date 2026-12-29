"""Handle a narrow set of CrewAI action requests in the JARVIS process."""
from __future__ import annotations

import json
import re
from pathlib import Path

from core.tasks import desktop

_REQUEST = re.compile(r"^request-([0-9a-f]{32})\.json$")
MAX_REQUESTS = 6


class _Player:
    def write_log(self, text):
        desktop._call("write_log", text)

    def show_content(self, title, text):
        desktop._call("show_content", title, text)


class Bridge:
    def __init__(self, path, log):
        self.path = Path(path)
        self.log = log
        self.count = 0

    def poll(self):
        for file in sorted(self.path.glob("request-*.json")):
            match = _REQUEST.fullmatch(file.name)
            if not match:
                continue
            result = "Request refused."
            try:
                if file.is_symlink() or file.stat().st_size > 16000:
                    raise ValueError("invalid request file")
                request = json.loads(file.read_text(encoding="utf-8"))
                self.count += 1
                if self.count > MAX_REQUESTS:
                    result = "Request limit reached; no action was submitted."
                elif not isinstance(request, dict) or not isinstance(request.get("params"), dict):
                    raise ValueError("invalid request")
                else:
                    result = self._dispatch(request.get("action"), request["params"])
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                self.log(f"[CrewAI] Tool request rejected ({type(exc).__name__}).")
            finally:
                file.unlink(missing_ok=True)
            target = self.path / f"response-{match.group(1)}.json"
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps({"result": str(result)[:8000]}, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(target)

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
