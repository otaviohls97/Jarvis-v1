import asyncio
import sys
import types
import unittest
from unittest.mock import Mock, patch

from providers.tts_gemini_piper import GeminiPiperTTS


class LocalVoice:
    def __init__(self, config):
        self.config = config
        self.spoken = []

    async def speak(self, text, language=""):
        self.spoken.append((text, language))
        yield b"local"


class GeminiPiperTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_key_and_local_only_never_create_cloud_client(self):
        client = Mock(side_effect=AssertionError("cloud must not be used"))
        genai = types.ModuleType("google.genai")
        genai.Client = client
        genai.types = types.ModuleType("google.genai.types")
        google = types.ModuleType("google")
        google.genai = genai
        for config in ({}, {"gemini_api_key": "test-key", "local_only": True}):
            with self.subTest(config=config), \
                 patch.dict(sys.modules, {"google": google, "google.genai": genai}), \
                 patch("memory.config_manager.load_api_keys", return_value=config), \
                 patch("providers.tts_piper.PiperTTS", LocalVoice):
                tts = GeminiPiperTTS({"fallback_voice": "pt_BR-voice-medium"})
                chunks = [c async for c in tts.speak("Olá.", language="pt")]
                self.assertEqual(chunks, [b"local"])
                self.assertEqual(tts._local.spoken, [("Olá.", "pt")])
                self.assertEqual(tts._local.config["voice"], "pt_BR-voice-medium")
        client.assert_not_called()

    async def test_client_initialization_error_falls_back_without_logging_error(self):
        genai = types.ModuleType("google.genai")
        genai.Client = Mock(side_effect=RuntimeError("private client details"))
        genai.types = types.ModuleType("google.genai.types")
        google = types.ModuleType("google")
        google.genai = genai
        with patch.dict(sys.modules, {"google": google, "google.genai": genai}), \
             patch("memory.config_manager.load_api_keys", return_value={"gemini_api_key": "test-key"}), \
             patch("providers.tts_piper.PiperTTS", LocalVoice), \
             patch("builtins.print") as output:
            tts = GeminiPiperTTS({"fallback_voice": "pt_BR-voice-medium"})
            self.assertEqual([c async for c in tts.speak("Olá.", language="pt")], [b"local"])
            self.assertNotIn("private client details", str(output.call_args_list))

    async def test_synthesis_request_error_falls_back_without_logging_response(self):
        genai = types.ModuleType("google.genai")
        sdk_types = types.ModuleType("google.genai.types")
        for name in ("GenerateContentConfig", "SpeechConfig", "VoiceConfig",
                     "PrebuiltVoiceConfig"):
            setattr(sdk_types, name, lambda **kwargs: kwargs)
        genai.types = sdk_types
        models = Mock()
        models.generate_content.side_effect = RuntimeError("429 private response")
        genai.Client = Mock(return_value=types.SimpleNamespace(models=models))
        google = types.ModuleType("google")
        google.genai = genai
        with patch.dict(sys.modules, {"google": google, "google.genai": genai}), \
             patch("memory.config_manager.load_api_keys", return_value={"gemini_api_key": "test-key"}), \
             patch("providers.tts_piper.PiperTTS", LocalVoice), \
             patch("builtins.print") as output:
            tts = GeminiPiperTTS({"voice": "Kore", "fallback_voice": "pt_BR-voice-medium"})
            self.assertEqual([c async for c in tts.speak("Olá.", language="pt")], [b"local"])
            request = models.generate_content.call_args.kwargs
            self.assertEqual(request["contents"], "Olá.")
            self.assertEqual(request["config"]["speech_config"]["voice_config"]
                             ["prebuilt_voice_config"]["voice_name"], "Kore")
            self.assertNotIn("private response", str(output.call_args_list))

    async def test_cancellation_does_not_trigger_fallback(self):
        tts = GeminiPiperTTS.__new__(GeminiPiperTTS)
        tts._cloud_disabled = False
        tts._local = LocalVoice({})
        tts._synthesize = Mock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            _ = [c async for c in tts.speak("Olá.", language="pt")]
        self.assertFalse(tts._cloud_disabled)
        self.assertEqual(tts._local.spoken, [])
