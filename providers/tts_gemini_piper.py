"""Gemini speech synthesis with a silent, on-device Piper fallback.

Only the text passed to ``speak`` is sent to Gemini. Conversation history,
microphone audio and memory are not included in the synthesis request.
"""
from __future__ import annotations

import asyncio
import re
from importlib.util import find_spec
from typing import AsyncIterator

from . import audio
from .base import DEFAULT_CAPS, Field
from .tts_system import _split

DEFAULT_MODEL = "gemini-2.5-flash-preview-tts"
DEFAULT_VOICE = "Kore"
DEFAULT_LOCAL_VOICE = "en_US-lessac-medium"
_VOICES = ("Achernar", "Achird", "Algenib", "Algieba", "Alnilam", "Aoede",
           "Autonoe", "Callirrhoe", "Charon", "Despina", "Enceladus",
           "Erinome", "Fenrir", "Gacrux", "Iapetus", "Kore", "Laomedeia",
           "Leda", "Orus", "Puck", "Pulcherrima", "Rasalgethi", "Sadachbia",
           "Sadaltager", "Schedar", "Sulafat", "Umbriel", "Vindemiatrix",
           "Zephyr", "Zubenelgenubi")


def _read_attr(obj, name: str, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _response_pcm(response) -> bytes:
    """Extract Gemini's audio part and normalize it to 24 kHz mono PCM."""
    for candidate in _read_attr(response, "candidates", ()) or ():
        content = _read_attr(candidate, "content")
        for part in _read_attr(content, "parts", ()) or ():
            inline = _read_attr(part, "inline_data")
            data = _read_attr(inline, "data")
            if not data:
                continue
            data = bytes(data)
            mime = str(_read_attr(inline, "mime_type", "") or "").lower()
            if data.startswith(b"RIFF"):
                pcm = audio.wav_to_pcm(data, audio.SPEAKER_RATE)
            else:
                match = re.search(r"(?:rate|sample_rate)=(\d+)", mime)
                rate = int(match.group(1)) if match else audio.SPEAKER_RATE
                pcm = audio.resample(data[:len(data) - len(data) % 2],
                                     rate, audio.SPEAKER_RATE)
            if pcm:
                return pcm
    raise RuntimeError("Gemini returned no speech audio")


class GeminiPiperTTS:
    """Use Gemini's TTS while available; switch to Piper locally on failure."""

    def __init__(self, cfg: dict):
        from .tts_piper import PiperTTS
        from memory.config_manager import load_api_keys

        settings = load_api_keys()
        key = str(settings.get("gemini_api_key") or "").strip()
        if settings.get("local_only"):
            key = ""
        self.model = str(cfg.get("model") or DEFAULT_MODEL).strip()
        self.voice = str(cfg.get("voice") or DEFAULT_VOICE).strip()
        self._log = cfg.get("log") or (lambda _msg: None)
        self._cloud_disabled = not key
        self._fallback_reported = False
        self._client = None
        self._types = None
        if key:
            try:
                from google import genai
                from google.genai import types

                self._client = genai.Client(
                    api_key=key,
                    http_options={"timeout": 8_000},
                )
                self._types = types
            except Exception:
                self._cloud_disabled = True
                self._report_fallback("client initialization failed")

        self._local = PiperTTS({
            "voice": str(cfg.get("fallback_voice") or DEFAULT_LOCAL_VOICE).strip(),
            "follow_language": cfg.get("follow_language", "1"),
            "speed": cfg.get("speed", 1.0),
            "log": self._log,
        })
        self.caps = dict(DEFAULT_CAPS)
        self.caps["audio_out"] = True

    def _synthesize(self, text: str) -> bytes:
        types = self._types
        response = self._client.models.generate_content(
            model=self.model,
            contents=text,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(
                            voice_name=self.voice,
                        ),
                    ),
                ),
            ),
        )
        return _response_pcm(response)

    def _report_fallback(self, reason: str) -> None:
        if self._fallback_reported:
            return
        self._fallback_reported = True
        print(f"[TTS] Gemini voice unavailable; using local Piper ({reason[:120]}).")

    async def warmup(self, log=None) -> None:
        if log:
            self._log = log
            self._local._log = log
        try:
            await self._local.warmup(log)
        except Exception as exc:
            self._report_fallback(f"local voice warm-up failed: {exc}")

    async def speak(self, text: str, voice: str = "",
                    language: str = "") -> AsyncIterator[bytes]:
        if voice:
            self.voice = voice
        text = (text or "").strip()
        if not text:
            return

        for sentence in _split(text):
            if not self._cloud_disabled:
                try:
                    pcm = await asyncio.to_thread(self._synthesize, sentence)
                    for piece in audio.chunk(pcm):
                        yield piece
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._cloud_disabled = True
                    self._report_fallback("synthesis failed")

            async for piece in self._local.speak(sentence, language=language):
                yield piece

    def probe(self) -> tuple[bool, str]:
        if self._cloud_disabled:
            return self._local.probe()
        return True, "Gemini TTS configured; Piper fallback is prepared locally."


def _make(cfg: dict) -> GeminiPiperTTS:
    return GeminiPiperTTS(cfg)


def available() -> bool:
    try:
        return find_spec("piper") is not None and find_spec("google.genai") is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def prepare(values: dict, report=None) -> None:
    from .tts_piper import prepare as prepare_piper

    prepare_piper({
        "voice": str((values or {}).get("fallback_voice") or DEFAULT_LOCAL_VOICE),
    }, report)


def choices_for(field_key: str) -> tuple:
    if field_key == "voice":
        return _VOICES
    return ()


PROVIDER = {
    "id": "gemini_piper",
    "kind": "tts",
    "label": "Gemini voice + Piper fallback",
    "hint": "Only answer text goes to Gemini; Piper takes over locally on errors or quota limits",
    "requires": ("piper", "google-genai"),
    "install": "piper-tts",
    "catalog": (
        {"id": "gemini_piper", "label": "Gemini voice + local fallback",
         "note": "reply text sent to Gemini · Piper runs on this computer",
         "local": None, "values": {}},
    ),
    "needs": (
        Field("model", "Gemini TTS model", kind="choice",
              choices=(DEFAULT_MODEL,), default=DEFAULT_MODEL,
              hint="Only the generated answer text is sent"),
        Field("voice", "Gemini voice", kind="choice", choices=_VOICES,
              default=DEFAULT_VOICE, required=False),
        Field("fallback_voice", "Local Piper voice", kind="text",
              default=DEFAULT_LOCAL_VOICE,
              hint="Piper voice id, downloaded before use"),
        Field("follow_language", "Use an installed Piper voice for the spoken language",
              kind="bool", default="1", required=False),
        Field("speed", "Local voice speed", kind="number",
              default=1.0, required=False, advanced=True),
    ),
    "caps": {"audio_out": True},
    "factory": _make,
}
