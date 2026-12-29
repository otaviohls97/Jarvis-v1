import contextlib
import io
import subprocess
import unittest
from unittest.mock import patch

import setup


class WhisperSetupTests(unittest.TestCase):
    def test_setup_downloads_and_loads_base_model(self):
        with patch.object(setup, "_run") as run:
            self.assertTrue(setup._install_whisper_model())
        command = run.call_args.args[1]
        self.assertEqual(command[:2], [setup.sys.executable, "-c"])
        self.assertIn("WhisperModel('base'", command[2])

    def test_failed_download_is_reported_with_retry_command(self):
        with patch.object(setup, "_run",
                          side_effect=subprocess.CalledProcessError(1, "whisper")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(setup._install_whisper_model())
        self.assertIn("not ready", output.getvalue())
        self.assertIn("Retry", output.getvalue())

    def test_windows_setup_reports_n8n_failure_and_other_pending_integrations(self):
        with patch.object(setup, "OS", "Windows"), \
             patch.object(setup, "_check_python"), patch.object(setup, "_run"), \
             patch.object(setup, "_install_whisper_model", return_value=True), \
             patch.object(setup, "_install_telegram_calls", return_value=True), \
             patch.object(setup, "_check_assets"), \
             patch.object(setup, "_install_n8n", return_value=False), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            setup.main()
        self.assertIn("missing components", output.getvalue())
        self.assertIn("WhatsApp group and outbound calls are not integrated", output.getvalue())

    def test_telegram_dependencies_are_attempted_and_missing_media_tools_reported(self):
        with patch.object(setup, "_run") as run, \
             patch.object(setup.shutil, "which", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(setup._install_telegram_calls())
        self.assertIn("requirements-telegram-calls.txt", run.call_args.args[1][-1])
        self.assertIn("ffprobe", output.getvalue())

    def test_telegram_install_failure_does_not_abort_setup(self):
        with patch.object(setup, "_run",
                          side_effect=subprocess.CalledProcessError(1, "pip")), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(setup._install_telegram_calls())
        self.assertIn("rest of JARVIS can still run", output.getvalue())


if __name__ == "__main__":
    unittest.main()
