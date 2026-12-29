"""Send a WhatsApp text through a configured local OpenClaw gateway."""
from __future__ import annotations

import json
import re
import uuid

from core import confirm, outcome
from core.local_service_api import APIError, post, settings

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
_PHONE = re.compile(r"^\+[1-9][0-9]{6,14}$")


def openclaw_message(parameters: dict, player=None) -> str:
    args = parameters or {}
    action = str(args.get("action") or "").strip().lower()
    try:
        base, token, cfg = settings("openclaw", "http://127.0.0.1:18789")
        recipients = cfg.get("recipients") or {}
        if (not isinstance(recipients, dict)
                or any(not isinstance(name, str) or not _NAME.fullmatch(name)
                       or not isinstance(phone, str) or not _PHONE.fullmatch(phone)
                       for name, phone in recipients.items())):
            raise APIError("OpenClaw recipients must map aliases to E.164 phone numbers")
        if action == "recipients":
            if not recipients:
                raise APIError("no OpenClaw recipients are configured")
            return outcome.done("openclaw_message", configured=", ".join(sorted(recipients)),
                                note="configured only; account and delivery not checked")
        if action != "send":
            raise APIError("action must be recipients or send")
        alias = str(args.get("recipient") or "").strip()
        phone = recipients.get(alias)
        if not phone:
            raise APIError("recipient is not in the local OpenClaw allowlist")
        message = args.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 400:
            raise APIError("message must contain 1–400 characters")
        shown = json.dumps(message, ensure_ascii=True)
        if len(shown) > 400:
            raise APIError("message is too large to display for approval")
        if confirm.pending_title():
            return outcome.ask("openclaw_message", "another confirmation is already pending")
        body = {"tool": "message", "action": "send",
                "args": {"channel": "whatsapp", "target": phone, "message": message},
                "idempotencyKey": str(uuid.uuid4())}

        def send():
            result = post(base, "/tools/invoke", {"Authorization": f"Bearer {token}"}, body)
            return outcome.unverified("openclaw_message", "request returned " + result
                                      + "; WhatsApp delivery is not confirmed, check before retrying",
                                      recipient=alias)

        def report(result):
            if player:
                player.write_log(f"SYS: {result}")
            else:
                print(f"[OpenClaw] {result}")

        return confirm.request(key="openclaw_message", title="Send WhatsApp text",
                               detail=f"Recipient: {alias} ({phone})\nMessage: {shown}",
                               run=send, report=report)
    except APIError as exc:
        return outcome.failed("openclaw_message", str(exc))


TOOL = {
    "name": "openclaw_message",
    "description": (
        "Send WhatsApp text through a configured local OpenClaw gateway, only to a locally "
        "allowlisted recipient alias. The recipient list is configuration, not proof the "
        "gateway is connected. Sending needs on-screen approval; delivery is not verified. "
        "This tool does not receive messages, call phones or handle groups."
    ),
    "brief": "Send WhatsApp text through OpenClaw to an approved recipient, after confirmation.",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["recipients", "send"]},
            "recipient": {"type": "STRING", "description": "Configured recipient alias"},
            "message": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": openclaw_message,
}
