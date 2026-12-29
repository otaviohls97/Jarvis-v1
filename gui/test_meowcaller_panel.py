import unittest
from unittest.mock import patch
import threading

from PyQt6.QtWidgets import QApplication, QMessageBox
from gui.meowcaller_panel import MeowCallerCallsPanel, parse_allowlist


class AllowlistTest(unittest.TestCase):
    def test_exact_lids_only(self):
        self.assertEqual(parse_allowlist(" 123@lid\n456@lid \n"), ["123@lid", "456@lid"])
        self.assertEqual(parse_allowlist(""), [])
        for value in ("123", "123@s.whatsapp.net", "１２３@lid", "123@lid,456@lid",
                      "1" * 21 + "@lid", "\n".join(["1@lid"] * 101)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_allowlist(value)


class CallsPanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_explicit_accept_and_call_lifecycle(self):
        panel = MeowCallerCallsPanel()
        panel._event({"event": "incoming", "id": "call", "peer": "123@lid"})
        self.assertTrue(panel._answer.isEnabled())
        with patch.object(panel, "_send") as send, patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ):
            panel._accept()
            send.assert_not_called()
        with patch.object(panel, "_send") as send, patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            panel._accept()
            send.assert_called_once_with({"action": "answer", "id": "call"})
        panel._event({"event": "answered", "id": "call"})
        self.assertTrue(panel._hangup.isEnabled())
        panel._event({"event": "ended", "id": "call", "reason": "ended"})
        self.assertFalse(panel._answer.isEnabled())
        self.assertFalse(panel._hangup.isEnabled())
        panel.shutdown()

    def test_pairing_qr_stays_inside_panel_and_clears(self):
        panel = MeowCallerCallsPanel()
        panel._event({"event": "qr", "code": "test-secret", "seconds": 1})
        self.assertFalse(panel._qr.pixmap().isNull())
        panel._event({"event": "qr_clear"})
        self.assertTrue(panel._qr.pixmap().isNull())
        panel.shutdown()

    def test_text_events_and_replies_only_while_connected(self):
        received = []
        done = threading.Event()

        class Handler:
            def __init__(self, _engine, _player, send_message=None):
                self.send_message = send_message

            def handle_message(self, *args):
                received.append(args)
                done.set()

            def close(self):
                pass

        panel = MeowCallerCallsPanel()
        with patch("core.whatsapp_runtime.get", return_value=(object(), None)), patch(
            "core.whatsapp_commands.WhatsAppCommandHandler", Handler
        ), patch.object(panel, "_send") as send:
            self.assertTrue(panel._start_messages())
            self.assertFalse(panel._queue_text("123@lid", "reply"))
            panel._event({"event": "messaging_ready"})
            panel._event({"event": "message", "sender": "123@lid", "id": "id", "text": "/task a b"})
            self.assertTrue(done.wait(2))
            self.assertEqual(received, [("123@lid", "id", "/task a b")])
            self.assertTrue(panel._queue_text("123@lid", "reply"))
            send.assert_called_with({"action": "send", "target": "123@lid", "text": "reply"})
            panel.shutdown()
            self.assertFalse(panel._queue_text("123@lid", "reply"))


if __name__ == "__main__":
    unittest.main()
