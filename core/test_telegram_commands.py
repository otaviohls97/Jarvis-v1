import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.telegram_commands import TelegramListener, parse_config

TOKEN = "123456:" + "a" * 25
CONFIG = {
    "enabled": True,
    "bot_token": TOKEN,
    "authorized_pairs": [{"user_id": "123", "chat_id": "123"}],
}


def message(text="/task secretary Plan my week", user=123, chat=123, date=101, **fields):
    return {"message": {"from": {"id": user, "is_bot": False},
                        "chat": {"id": chat}, "date": date, "text": text, **fields}}


class TelegramCommandsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = Mock()
        self.engine.start.return_value = {"id": "t0101abcdef"}
        self.listener = TelegramListener(TOKEN, {(123, 123)}, self.engine, None,
                                         Path(self.tmp.name) / "cursor.sqlite3")
        self.listener.since = 100
        self.listener.username = "jarvistestbot"
        self.listener._send_private = Mock()

    def process(self, update, config=CONFIG, agent_cfg=None):
        with patch("core.telegram_commands.load_api_keys", return_value={"telegram_commands": config}), \
             patch("core.agent_controls.load_api_keys", return_value=agent_cfg or {}):
            self.listener._process(update)

    def test_requires_exact_sender_chat_fresh_message_and_no_forwards(self):
        for update in (message(user=999), message(chat=-457), message(date=99),
                       message(forward_origin={"type": "user"}),
                       message(sender_chat={"id": -456}),
                       {"message": {"from": {"id": 123, "is_bot": True},
                                    "chat": {"id": 123}, "date": 101,
                                    "text": "/task secretary Hello"}}):
            self.process(update)
        self.engine.start.assert_not_called()
        self.listener._send_private.assert_not_called()

    def test_authorized_task_is_queued_only_to_restricted_engine(self):
        self.process(message("/task@jarvistestbot secretary Plan my week"))
        args, kwargs = self.engine.start.call_args
        self.assertEqual(args, ("Plan my week",))
        self.assertEqual(kwargs["agent"], "secretary")
        self.assertEqual(kwargs["origin"], "telegram")
        self.assertEqual(kwargs["extra"], {"telegram_user_id": 123, "telegram_chat_id": 123})
        self.assertEqual(self.listener._send_private.call_args.args[0], 123)
        self.process(message("/task@anotherbot secretary Ignore"))
        self.engine.start.assert_called_once()

    def test_revocation_and_agent_hearing_disable_are_enforced(self):
        self.process(message(), {**CONFIG, "enabled": False})
        self.process(message(), {**CONFIG, "authorized_pairs": [{"user_id": "123", "chat_id": "124"}]})
        self.process(message(), agent_cfg={"agent_controls": {"secretary": {"hearing": False}}})
        self.engine.start.assert_not_called()
        self.assertIn("desativada", self.listener._send_private.call_args.args[1])

    def test_group_task_is_refused_even_when_group_is_allowlisted(self):
        config = {**CONFIG, "authorized_pairs": [{"user_id": "123", "chat_id": "-456"}]}
        self.listener.allowed.add((123, -456))
        self.process(message(chat=-456), config)
        self.engine.start.assert_not_called()
        self.assertIn("privada", self.listener._send_private.call_args.args[1])

    def test_phone_approval_requires_exact_authorized_private_chat(self):
        with patch("core.remote_policy.approve", return_value=True) as approve:
            self.process(message("/approve 1234567890abcdef"))
        approve.assert_called_once_with(("telegram", 123, 123), "1234567890abcdef")

    def test_result_belongs_to_exact_user_and_origin_chat(self):
        self.engine.get.return_value = {
            "origin": "telegram", "telegram_user_id": 123, "telegram_chat_id": 123,
            "status": "done", "result": "A finished report"}
        self.process(message("/result t0101abcdef"))
        self.assertIn("A finished report", self.listener._send_private.call_args.args[1])
        self.engine.get.return_value["telegram_user_id"] = 124
        self.process(message("/result t0101abcdef"))
        self.assertNotIn("A finished report", self.listener._send_private.call_args.args[1])

    def test_update_cursor_is_persistent_and_prevents_replay(self):
        self.listener._api = Mock(return_value={"id": 42, "username": "jarvistestbot"})
        bot_id, offset = self.listener._init_cursor()
        self.assertEqual(offset, 0)
        self.assertTrue(self.listener._claim(bot_id, 10))
        self.assertFalse(self.listener._claim(bot_id, 10))
        self.assertFalse(self.listener._claim(bot_id, 9))
        self.assertEqual(self.listener._init_cursor()[1], 11)

    def test_invalid_configuration_fails_closed(self):
        for config in ({}, {**CONFIG, "bot_token": "bad"},
                       {**CONFIG, "authorized_pairs": []},
                       {**CONFIG, "authorized_pairs": [{"user_id": "0", "chat_id": "-456"}]}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                parse_config(config)

    def test_polling_processes_update_once_and_stops(self):
        update = {"update_id": 10, **message(date=4102444800)}
        calls = []

        def api(method, payload):
            calls.append(method)
            if method == "getMe":
                return {"id": 42, "username": "jarvistestbot"}
            if method == "getUpdates" and calls.count("getUpdates") == 1:
                return [update, update]
            self.listener.stop_event.set()
            return []

        self.listener._api = api
        with patch("core.telegram_commands.load_api_keys", return_value={"telegram_commands": CONFIG}), \
             patch("core.agent_controls.load_api_keys", return_value={}):
            self.listener.run()
        self.engine.start.assert_called_once()
        self.assertEqual(self.listener.status, "stopped")
        self.assertEqual(self.listener._init_cursor()[1], 11)

    def test_conflicting_polling_consumer_stops(self):
        def api(method, payload):
            if method == "getMe":
                return {"id": 42, "username": "jarvistestbot"}
            raise RuntimeError("Telegram returned HTTP 409")
        self.listener._api = api
        self.listener.run()
        self.assertIn("HTTP 409", self.listener.status)
        self.engine.start.assert_not_called()

    def test_connection_errors_do_not_expose_token(self):
        import requests
        from core.telegram_commands import TelegramListener
        with patch("core.telegram_commands.requests.Session") as session:
            session.return_value.__enter__.return_value.post.side_effect = \
                requests.ConnectionError(f"https://api.telegram.org/bot{TOKEN}/getMe")
            with self.assertRaises(RuntimeError) as raised:
                TelegramListener._api(self.listener, "getMe", {})
        self.assertNotIn(TOKEN, str(raised.exception))

    def test_voice_requires_authorized_confirmation_before_task(self):
        self.engine.agents.return_value = {"secretary": object()}
        voice = {"voice": {"file_id": "file1", "file_size": 1024, "duration": 3},
                 "caption": "/task secretary"}
        update = message(**voice)
        del update["message"]["text"]
        config = {**CONFIG, "voice_enabled": True}
        self.listener._api = Mock(return_value={"file_path": "voice/file_1.oga"})
        with patch("core.telegram_voice.download", return_value=b"audio"), \
             patch("core.telegram_voice.LocalVoiceTranscriber") as transcriber:
            transcriber.return_value.transcribe.return_value = "Plan my week"
            self.process(update, config)
            self.engine.start.assert_not_called()
            code = self.listener._pending_voice[(123, 123)][1]
            self.assertIn("Plan my week", self.listener._send_private.call_args.args[1])
            self.process(message(f"/confirm {code}", user=124), config)
            self.engine.start.assert_not_called()
            self.process(message(f"/confirm {code}"), config)
            self.engine.start.assert_called_once()
            self.assertEqual(self.engine.start.call_args.args, ("Plan my week",))
            self.process(message(f"/confirm {code}"), config)
            self.engine.start.assert_called_once()

    def test_voice_disabled_or_revoked_does_not_run_task(self):
        self.engine.agents.return_value = {"secretary": object()}
        update = message(voice={"file_id": "file1", "file_size": 1, "duration": 1},
                         caption="/task secretary")
        del update["message"]["text"]
        with patch("core.telegram_voice.download") as download:
            self.process(update)
            download.assert_not_called()
        self.listener._pending_voice[(123, 123)] = (float("inf"), "1234567890abcdef",
                                                       "/task secretary Plan")
        self.process(message("/confirm 1234567890abcdef"), CONFIG)
        self.engine.start.assert_not_called()

    def test_voice_rejects_oversized_and_bad_confirmation(self):
        self.engine.agents.return_value = {"secretary": object()}
        update = message(voice={"file_id": "file1", "file_size": 1, "duration": 61},
                         caption="/task secretary")
        del update["message"]["text"]
        with patch("core.telegram_voice.download") as download:
            self.process(update, {**CONFIG, "voice_enabled": True})
            download.assert_not_called()
        self.listener._pending_voice[(123, 123)] = (float("inf"), "1234567890abcdef",
                                                       "/task secretary Plan")
        self.process(message("/confirm não"), {**CONFIG, "voice_enabled": True})
        self.engine.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
