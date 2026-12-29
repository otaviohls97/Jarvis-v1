"""Per-profile controls shared by the task engine and the interface."""
from __future__ import annotations

from memory.config_manager import load_api_keys, update_config


def settings(name: str) -> dict:
    config = load_api_keys().get("agent_controls") or {}
    item = config.get(name, {}) if isinstance(config, dict) else {}
    item = item if isinstance(item, dict) else {}
    return {
        "enabled": item.get("enabled", True) is True,
        "voice": item.get("voice", True) is True,
        "hearing": item.get("hearing", True) is True,
        "piper_voice": str(item.get("piper_voice") or ""),
        "gemini_voice": str(item.get("gemini_voice") or ""),
    }


def save(name: str, enabled: bool, voice: bool, hearing: bool, piper_voice: str,
         gemini_voice: str = "") -> None:
    if not name or not all(c.isascii() and (c.isalnum() or c in "_-") for c in name):
        raise ValueError("invalid agent name")
    if piper_voice and (len(piper_voice) > 160 or not all(
            c.isascii() and (c.isalnum() or c in "_-") for c in piper_voice)):
        raise ValueError("invalid Piper voice")
    if gemini_voice:
        from providers.tts_gemini_piper import _VOICES
        from providers.tts_piper import installed
        if gemini_voice not in _VOICES or piper_voice not in installed():
            raise ValueError("a Gemini voice requires a valid installed Piper fallback")
    config = load_api_keys().get("agent_controls") or {}
    if not isinstance(config, dict):
        raise ValueError("agent_controls configuration must be an object")
    config[name] = {"enabled": bool(enabled), "voice": bool(voice),
                    "hearing": bool(hearing), "piper_voice": piper_voice,
                    "gemini_voice": gemini_voice}
    update_config(agent_controls=config)
