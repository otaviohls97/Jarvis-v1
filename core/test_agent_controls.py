import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import agent_controls
from core.tasks import desktop
from core.tasks.engine import TaskEngine

ROOT = Path(__file__).resolve().parent.parent


class AgentControlsTests(unittest.TestCase):
    def test_disabled_profile_rejects_new_tasks_and_pauses_queued_tasks(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(agent_controls, "load_api_keys", return_value={}) as config:
            path = Path(tmp)
            engine = TaskEngine(path / "tasks", path / "reports", [ROOT / "agents"],
                                autostart=False)
            task = engine.start("A task", agent="secretary")
            config.return_value = {"agent_controls": {"secretary": {"enabled": False}}}
            with self.assertRaisesRegex(ValueError, "disabled"):
                engine.start("Another task", agent="secretary")
            engine._dispatch()
            self.assertEqual(engine.get(task["id"])["status"], "queued")
            self.assertFalse(engine._workers)

    def test_voice_setting_controls_task_notification(self):
        player = Mock()
        task = {"title": "Plan", "task": "Plan", "agent": "secretary",
                "deliver": "voice", "result": "A result"}
        with patch.object(desktop, "_player", player), \
             patch.object(agent_controls, "load_api_keys", return_value={
                 "agent_controls": {"secretary": {"voice": False}}}):
            desktop._notify("done", task, "")
        player.show_content.assert_called_once()
        player.request_say.assert_not_called()
        with patch.object(desktop, "_player", player), \
             patch.object(agent_controls, "load_api_keys", return_value={
                 "agent_controls": {"secretary": {"voice": True, "piper_voice": "pt_BR-voice-medium",
                                                  "gemini_voice": "Kore"}}}):
            desktop._notify("done", task, "")
        player.speak_agent.assert_called_once_with("secretary", "A result", "pt_BR-voice-medium", "Kore")

    def test_completion_without_profile_voice_uses_language_aware_jarvis(self):
        player = Mock()
        with patch.object(desktop, "_player", player), \
             patch.object(agent_controls, "load_api_keys", return_value={}):
            desktop._notify("done", {"agent": "secretary", "deliver": "voice",
                                     "result": "Resultado"}, "")
        player.speak_agent.assert_not_called()
        self.assertIn("Speak in the user's language", player.request_say.call_args.args[0])

    def test_gemini_voice_requires_installed_local_fallback(self):
        with patch.object(agent_controls, "load_api_keys", return_value={}), \
             patch.object(agent_controls, "update_config") as update, \
             patch("providers.tts_piper.installed", return_value=["pt_BR-voice-medium"]):
            with self.assertRaises(ValueError):
                agent_controls.save("sales", True, True, True, "", "Kore")
            with self.assertRaises(ValueError):
                agent_controls.save("sales", True, True, True, "missing", "Kore")
            agent_controls.save("sales", True, True, True, "pt_BR-voice-medium", "Kore")
            self.assertEqual(update.call_args.kwargs["agent_controls"]["sales"]["gemini_voice"], "Kore")

    def test_delivery_privacy_for_completion_and_failure(self):
        config = {"agent_controls": {"secretary": {
            "voice": True, "piper_voice": "pt_BR-voice-medium", "gemini_voice": "Kore"}}}
        for event in ("done", "failed"):
            for deliver, origin in (("silent", "desk"), ("panel", "desk"),
                                    ("voice", "telegram"), ("panel", "telegram")):
                with self.subTest(event=event, deliver=deliver, origin=origin):
                    player = Mock()
                    task = {"title": "Plan", "agent": "secretary", "result": "Private result",
                            "error": "Private error", "deliver": deliver, "origin": origin}
                    with patch.object(desktop, "_player", player), \
                         patch.object(agent_controls, "load_api_keys", return_value=config):
                        desktop._notify(event, task, "")
                    player.speak_agent.assert_not_called()
                    player.request_say.assert_not_called()
                    if deliver == "silent":
                        player.show_content.assert_not_called()

    def test_failure_uses_language_aware_jarvis_not_agent_voice(self):
        task = {"title": "Plano", "agent": "secretary", "deliver": "voice",
                "error": "failed"}
        player = Mock()
        with patch.object(desktop, "_player", player), \
             patch.object(agent_controls, "load_api_keys", return_value={
                 "agent_controls": {"secretary": {"voice": True,
                                                 "piper_voice": "pt_BR-voice-medium"}}}):
            desktop._notify("failed", task, "")
        player.speak_agent.assert_not_called()
        self.assertIn("in their language", player.request_say.call_args.args[0])

    def test_disabled_voice_suppresses_failure_speech(self):
        player = Mock()
        with patch.object(desktop, "_player", player), \
             patch.object(agent_controls, "load_api_keys", return_value={
                 "agent_controls": {"secretary": {"voice": False}}}):
            desktop._notify("failed", {"agent": "secretary", "deliver": "voice"}, "")
        player.request_say.assert_not_called()
        player.speak_agent.assert_not_called()


if __name__ == "__main__":
    unittest.main()
