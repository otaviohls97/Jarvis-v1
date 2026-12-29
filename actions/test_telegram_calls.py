import unittest
from unittest.mock import Mock, patch

from actions import telegram_calls
from core.telegram_calls import TelegramCallsError


class TelegramCallsActionTests(unittest.TestCase):
    def test_private_one_to_one_call_is_refused_before_any_side_effect(self):
        with patch("core.telegram_calls.service") as service:
            result = telegram_calls.run({"action": "leave", "chat_id": 123})
        self.assertIn("one-to-one calls are not supported", result)
        service.return_value.leave.assert_not_called()

    def test_send_audio_is_not_performed_until_interface_confirmation(self):
        fake = Mock()
        fake.media_dir = "memory/telegram_call_media"
        fake.status = "connected"
        confirmation = "User confirmation is pending."
        with patch("core.telegram_calls.service", return_value=fake), \
                patch("core.telegram_calls._media_path"), \
                patch("core.telegram_calls.check_media_dependencies"), \
                patch("core.confirm.request", return_value=confirmation) as request:
            result = telegram_calls.run({
                "action": "send_audio", "chat_id": -100123, "filename": "speech.ogg"})
        self.assertEqual(result, confirmation)
        request.assert_called_once()
        fake.play_audio.assert_not_called()
        self.assertEqual(request.call_args.kwargs["detail"],
                         "Chat ID: -100123\nAudio file: speech.ogg\n"
                         "The file will be transmitted to people in this Telegram voice chat.")

    def test_unknown_action_does_not_touch_the_service(self):
        with patch("core.telegram_calls.service"):
            result = telegram_calls.run({"action": "record"})
        self.assertEqual(result, "Unknown Telegram group-call action.")


if __name__ == "__main__":
    unittest.main()
