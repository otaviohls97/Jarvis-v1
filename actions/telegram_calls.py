"""Jarvis actions for explicitly authorized Telegram group voice-chat controls."""
from __future__ import annotations

TOOL = {
    "name": "telegram_group_call",
    "description": (
        "Check Telegram group voice-call status, list group calls connected to Jarvis, send a local audio "
        "file to a group call, or leave one. Sending audio and leaving require the user's "
        "on-screen confirmation. This does not record, transcribe, or support ordinary "
        "one-to-one calls. Telegram account login is done locally in Jarvis."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "list", "send_audio", "leave"],
                "description": "Operation to perform."
            },
            "chat_id": {
                "type": "INTEGER",
                "description": "Negative numeric Telegram group/channel chat ID."
            },
            "filename": {
                "type": "STRING",
                "description": "Audio filename in Jarvis's memory/telegram_call_media folder."
            }
        },
        "required": ["action"]
    },
    "tier": "extra",
    "brief": "Control a Telegram group voice chat; audio send and leave need confirmation.",
}


def _confirmation(action, chat_id, filename, run):
    from core import confirm

    title = ("Send audio to Telegram group voice chat"
             if action == "send_audio" else "Leave Telegram group voice chat")
    detail = (f"Chat ID: {chat_id}\nAudio file: {filename}\n"
              "The file will be transmitted to people in this Telegram voice chat."
              if action == "send_audio"
              else f"Chat ID: {chat_id}\nJarvis will leave this active group voice chat.")
    return confirm.request(
        key="telegram-group-call",
        title=title,
        detail=detail,
        run=run,
    )


def run(parameters: dict, **_context) -> str:
    operation = parameters.get("action")
    from core.telegram_calls import TelegramCallsError, service

    calls = service()
    try:
        if operation == "status":
            return f"Telegram group-call session: {calls.status}."
        if operation == "list":
            active = calls.group_calls()
            if not active:
                return "Jarvis is not connected to any Telegram group voice chats."
            return "Group voice chats connected to Jarvis: " + ", ".join(map(str, active)) + "."
        if operation == "send_audio":
            chat_id = parameters.get("chat_id")
            filename = parameters.get("filename")
            if not isinstance(filename, str):
                raise TelegramCallsError("Provide an audio filename from Jarvis's call-media folder.")
            if calls.status != "connected":
                raise TelegramCallsError("Connect a Telegram account in Jarvis first.")
            # Resolve and validate before presenting the confirmation so the
            # human sees the exact local file that the action would transmit.
            from core.telegram_calls import _media_path, _validate_chat_id, check_media_dependencies
            chat_id = _validate_chat_id(chat_id)
            _media_path(filename, calls.media_dir)
            check_media_dependencies()
            return _confirmation(
                operation, chat_id, filename,
                lambda: calls.play_audio(chat_id, filename))
        if operation == "leave":
            from core.telegram_calls import _validate_chat_id
            chat_id = _validate_chat_id(parameters.get("chat_id"))
            if calls.status != "connected":
                raise TelegramCallsError("Connect a Telegram account in Jarvis first.")
            return _confirmation(operation, chat_id, "", lambda: calls.leave(chat_id))
        return "Unknown Telegram group-call action."
    except TelegramCallsError as exc:
        return f"Telegram call action did not complete: {exc}"
    except Exception as exc:
        return (f"Telegram call action did not complete cleanly ({type(exc).__name__}); "
                "check call status before retrying.")


TOOL["handler"] = run
