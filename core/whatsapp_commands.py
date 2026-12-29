"""Unwired, approval-gated handling for verified WhatsApp text events.

No WhatsApp messaging transport is provided by this module. The separate
MeowCaller calls sidecar does not supply message events or replies. This module
never opens WhatsApp Web or stores session material; media is not supported.
"""
from __future__ import annotations

import re
import threading
import time

_LID = re.compile(r"^[0-9]{1,20}@lid$")
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,512}$")
_TASK_ID = re.compile(r"^t[0-9a-f]{10}$")
_MAX_SEEN = 10_000


def parse_config(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("WhatsApp configuration must be an object")
    if raw.get("enabled") is not True:
        raise ValueError("WhatsApp inbound is disabled")
    senders = raw.get("authorized_senders")
    if not isinstance(senders, list) or not senders:
        raise ValueError("at least one authorized WhatsApp linked-device ID is required")
    if any(not isinstance(item, str) or not _LID.fullmatch(item) for item in senders):
        raise ValueError("authorized WhatsApp senders must be exact @lid identifiers")
    return {"authorized_senders": frozenset(senders)}


class WhatsAppCommandHandler:
    """Consume trusted text events from a future messaging integration.

    A future transport must authenticate its local IPC, pass the verified
    sender's exact @lid, filter non-text and forwarded messages, reject stale
    events and provide durable replay prevention across restarts. Phone-number
    IDs and unverified data are not accepted as authenticated senders.
    ``send_message(lid, text)`` must send replies through that transport.
    """

    def __init__(self, engine, player=None, config_loader=None, send_message=None):
        if config_loader is None:
            from memory.config_manager import load_api_keys
            config_loader = lambda: load_api_keys().get("whatsapp_commands") or {}
        self.engine, self.player = engine, player
        self.config_loader = config_loader
        self.send_message = send_message
        self._lock = threading.Lock()
        self._seen = {}
        self._remote_sender = self._send_approval
        if send_message is not None:
            from core import remote_policy
            remote_policy.register_sender("whatsapp", self._remote_sender, self._authorized)

    def close(self):
        from core import remote_policy
        remote_policy.unregister_sender("whatsapp", self._remote_sender)

    def _authorized(self, principal):
        config = self._config()
        return bool(config and len(principal) == 2 and principal[0] == "whatsapp"
                    and principal[1] in config["authorized_senders"])

    def _send_approval(self, principal, text):
        return self._authorized(principal) and self._reply(principal[1], text)

    def log(self, message):
        if self.player:
            self.player.write_log(message)
        else:
            print(message)

    def _config(self):
        try:
            return parse_config(self.config_loader())
        except (ValueError, TypeError):
            return None

    def _reply(self, lid: str, text: str):
        if not self._authorized(("whatsapp", lid)):
            return False
        if self.send_message is None:
            self.log("ERR: WhatsApp reply unavailable — messaging transport is not wired.")
            return False
        try:
            return self.send_message(lid, text[:1000]) is True
        except Exception as exc:
            self.log(f"ERR: WhatsApp reply failed — {type(exc).__name__}")
            return False

    def _claim(self, message_id: str) -> bool:
        with self._lock:
            if message_id in self._seen:
                return False
            self._seen[message_id] = time.monotonic()
            if len(self._seen) > _MAX_SEEN:
                self._seen.pop(next(iter(self._seen)))
            return True

    def handle_message(self, sender_lid: str, message_id: str, text: str) -> bool:
        """Handle one verified text event; return whether an authorized event was consumed."""
        config = self._config()
        if (not config or not isinstance(sender_lid, str) or not _LID.fullmatch(sender_lid)
                or sender_lid not in config["authorized_senders"]
                or not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id)
                or not isinstance(text, str) or len(text) > 4000):
            return False
        if not self._claim(message_id):
            return False
        self._process_text(sender_lid, text)
        return True

    def _process_text(self, sender_lid: str, text: str):
        pieces = text.strip().split(maxsplit=2)
        if not pieces:
            return
        command = pieces[0].lower()
        if command == "/task" and len(pieces) == 3:
            agent, task = pieces[1].lower(), pieces[2].strip()
            if not task or len(task) > 3000:
                self._reply(sender_lid, "Task text must contain 1–3000 characters.")
                return
            from core.agent_controls import settings
            controls = settings(agent)
            if not controls["enabled"] or not controls["hearing"]:
                self._reply(sender_lid, "This agent is disabled or not accepting remote tasks.")
                return
            try:
                result = self.engine.start(
                    task, agent=agent, deliver="panel", origin="whatsapp",
                    extra={"whatsapp_sender_lid": sender_lid})
            except ValueError as exc:
                self._reply(sender_lid, f"Task declined: {str(exc)[:200]}")
                return
            self._reply(sender_lid, f"Task received: {result['id']} ({agent}).")
            self.log(f"SYS: WhatsApp task queued — {result['id']} ({agent})")
            return
        if command in ("/status", "/result") and len(pieces) == 2:
            tid = pieces[1]
            task = self.engine.get(tid) if _TASK_ID.fullmatch(tid) else None
            if (not task or task.get("origin") != "whatsapp"
                    or task.get("whatsapp_sender_lid") != sender_lid):
                self._reply(sender_lid, "Task not found for this account.")
                return
            if command == "/result" and task.get("status") == "done":
                result = str(task.get("result") or "")
                suffix = "\n[Result truncated; see Jarvis panel.]" if len(result) > 800 else ""
                self._reply(sender_lid, f"{tid}\n{result[:800]}{suffix}")
            else:
                self._reply(sender_lid, f"{tid}: {task.get('status', 'unknown')}")
            return
        if command != "/approve" or len(pieces) != 2:
            return
        from core import remote_policy
        accepted = remote_policy.approve(("whatsapp", sender_lid), pieces[1])
        self._reply(sender_lid, "Action approved." if accepted else
                    "Approval is invalid or expired.")
