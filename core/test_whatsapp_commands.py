import unittest
from unittest.mock import Mock, patch

from core.whatsapp_commands import WhatsAppCommandHandler, parse_config

CONFIG = {"enabled": True, "authorized_senders": ["123456789@lid"]}


class WhatsAppCommandsTests(unittest.TestCase):
    def setUp(self):
        self.engine = Mock()
        self.engine.start.return_value = {"id": "t0101abcdef"}
        self.sent = []
        self.config = CONFIG

        def send(lid, text):
            self.sent.append((lid, text))
            return True

        self.handler = WhatsAppCommandHandler(
            self.engine, config_loader=lambda: self.config, send_message=send)
        self.addCleanup(self.handler.close)

    def message(self, text, sender="123456789@lid", message_id="wamid.001"):
        return self.handler.handle_message(sender, message_id, text)

    def test_requires_enabled_config_and_exact_lid_allowlist(self):
        for config in ({**CONFIG, "enabled": False},
                       {**CONFIG, "authorized_senders": ["15551234567"]},
                       {**CONFIG, "authorized_senders": ["123456789@c.us"]},
                       {**CONFIG, "authorized_senders": []}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                parse_config(config)
        self.assertFalse(self.message("/task secretary no", sender="15551234567"))
        self.assertFalse(self.message("/task secretary no", sender="other@lid"))
        self.engine.start.assert_not_called()

    def test_authorized_task_starts_without_task_level_approval(self):
        with patch("core.agent_controls.load_api_keys", return_value={}):
            self.assertTrue(self.message("/task secretary Plan my week"))
        args, kwargs = self.engine.start.call_args
        self.assertEqual(args, ("Plan my week",))
        self.assertEqual(kwargs["agent"], "secretary")
        self.assertEqual(kwargs["origin"], "whatsapp")
        self.assertEqual(kwargs["extra"], {"whatsapp_sender_lid": "123456789@lid"})
        self.assertFalse(self.message("/task secretary Plan my week"))
        self.engine.start.assert_called_once()

    def test_disabled_or_non_hearing_agent_cannot_start(self):
        for index, controls in enumerate(({"enabled": False}, {"hearing": False})):
            with patch("core.agent_controls.load_api_keys", return_value={
                    "agent_controls": {"secretary": controls}}):
                self.message("/task secretary Do this", message_id=f"wamid.{index}")
        self.engine.start.assert_not_called()

    def test_approval_is_dispatched_with_exact_sender(self):
        with patch("core.remote_policy.approve", return_value=True) as approve:
            self.message("/approve 1234567890abcdef")
        approve.assert_called_once_with(("whatsapp", "123456789@lid"), "1234567890abcdef")
        self.assertIn("approved", self.sent[-1][1])

    def test_result_is_available_only_to_originating_account(self):
        self.engine.get.return_value = {"origin": "whatsapp",
                                        "whatsapp_sender_lid": "123456789@lid",
                                        "status": "done", "result": "finished"}
        self.message("/result t0101abcdef")
        self.assertIn("finished", self.sent[-1][1])
        self.engine.get.return_value["whatsapp_sender_lid"] = "999@lid"
        self.message("/result t0101abcdef", message_id="wamid.002")
        self.assertNotIn("finished", self.sent[-1][1])


if __name__ == "__main__":
    unittest.main()
