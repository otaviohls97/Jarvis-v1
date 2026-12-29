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
                 "agent_controls": {"secretary": {"voice": True, "piper_voice": "pt_BR-voice-medium"}}}):
            desktop._notify("done", task, "")
        player.speak_agent.assert_called_once_with("secretary", "A result", "pt_BR-voice-medium", "")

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


if __name__ == "__main__":
    unittest.main()
