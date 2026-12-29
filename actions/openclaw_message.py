"""Send approved text to configured WhatsApp or Telegram destinations."""
from __future__ import annotations

import json
import re
import uuid

from core import confirm, outcome
from core.local_service_api import APIError, post, settings

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
_PHONE = re.compile(r"^\+[1-9][0-9]{6,14}$")
_TELEGRAM_TARGET = re.compile(r"^-?[0-9]{1,20}$")


def openclaw_message(parameters: dict, player=None) -> str:
    args = parameters or {}
    action = str(args.get("action") or "").strip().lower()
    try:
        base, token, cfg = settings("openclaw", "http://127.0.0.1:18789")
        recipients = cfg.get("recipients") or {}
        if not isinstance(recipients, dict):
            raise APIError("OpenClaw recipients must map local aliases to WhatsApp or Telegram targets")
        normalized = {}
        for name, recipient in recipients.items():
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise APIError("OpenClaw recipient aliases must contain letters, digits, _ or -")
            if isinstance(recipient, str) and _PHONE.fullmatch(recipient):
                normalized[name] = ("whatsapp", recipient)
            elif (isinstance(recipient, dict)
                  and set(recipient) == {"channel", "target"}
                  and recipient.get("channel") in ("whatsapp", "telegram")
                  and isinstance(recipient.get("target"), str)):
                channel, target = recipient["channel"], recipient["target"]
                valid = (_PHONE.fullmatch(target) if channel == "whatsapp"
                         else _TELEGRAM_TARGET.fullmatch(target))
                if valid:
                    normalized[name] = (channel, target)
                else:
                    raise APIError(f"OpenClaw recipient {name} has an invalid {channel} target")
            else:
                raise APIError(
                    "OpenClaw recipients must map aliases to E.164 numbers or "
                    "{channel, target} entries")
        if action == "recipients":
            if not normalized:
                raise APIError("no OpenClaw recipients are configured")
            return outcome.done("openclaw_message", configured=", ".join(sorted(normalized)),
                                note="configured only; account and delivery not checked")
        if action != "send":
            raise APIError("action must be recipients or send")
        alias = str(args.get("recipient") or "").strip()
        destination = normalized.get(alias)
        if not destination:
            raise APIError("recipient is not in the local OpenClaw allowlist")
        channel, target = destination
        message = args.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 400:
            raise APIError("message must contain 1–400 characters")
        shown = json.dumps(message, ensure_ascii=True)
        if len(shown) > 400:
            raise APIError("message is too large to display for approval")
        if confirm.pending_title():
            return outcome.ask("openclaw_message", "another confirmation is already pending")
        body = {"tool": "message", "action": "send",
                "args": {"channel": channel, "target": target, "message": message},
                "idempotencyKey": str(uuid.uuid4())}

        def send():
            result = post(base, "/tools/invoke", {"Authorization": f"Bearer {token}"}, body)
            return outcome.unverified("openclaw_message", "request returned " + result
                                      + f"; {channel} delivery is not confirmed, check before retrying",
                                      recipient=alias, channel=channel)

        def report(result):
            if player:
                player.write_log(f"SYS: {result}")
            else:
                print(f"[OpenClaw] {result}")

        return confirm.request(key="openclaw_message", title=f"Send {channel.title()} text",
                               detail=f"Channel: {channel}\nRecipient: {alias} ({target})\n"
                                      f"Message: {shown}",
                               run=send, report=report)
    except APIError as exc:
        return outcome.failed("openclaw_message", str(exc))


TOOL = {
    "name": "openclaw_message",
    "description": (
        "Send WhatsApp or Telegram text through a configured local OpenClaw gateway, only to "
        "a locally allowlisted recipient alias (including an explicitly configured Telegram "
        "chat/group ID). The recipient list is configuration, not proof the gateway is "
        "connected. Sending needs on-screen approval; delivery is not verified. "
        "It does not receive messages, process inbound group commands or place calls."
    ),
    "brief": "Send approved WhatsApp or Telegram text through OpenClaw.",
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
