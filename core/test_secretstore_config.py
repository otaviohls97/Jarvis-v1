"""Tests for core.secretstore integration in memory.config_manager."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import oskey, secretstore
from memory import config_manager


class SecretStoreConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.cfg_dir = self.tmp_path / "config"
        self.cfg_file = self.cfg_dir / "api_keys.json"
        self.key_bytes = b"\x42" * 32
        self._patches = [
            mock.patch.object(config_manager, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(config_manager, "CONFIG_FILE", self.cfg_file),
            mock.patch.object(oskey, "key", return_value=self.key_bytes),
        ]
        for p in self._patches:
            p.start()
        secretstore._opened.clear()
        secretstore.os_key = True

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        secretstore._opened.clear()
        self._tmp.cleanup()

    def test_save_and_load_encrypts_gemini_key_on_disk(self):
        config_manager.save_api_keys("AIza-super-secret-value")
        raw = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        stored = raw["gemini_api_key"]
        self.assertTrue(secretstore.is_protected(stored))
        self.assertNotIn("AIza-super-secret-value", stored)
        self.assertEqual(config_manager.get_gemini_key(), "AIza-super-secret-value")
        if sys.platform != "win32":
            self.assertEqual(os.stat(self.cfg_file).st_mode & 0o777, 0o600)

    def test_nested_telegram_and_provider_secrets_are_protected(self):
        config_manager.update_config(
            telegram_commands={"enabled": True, "bot_token": "123456:ABCDEF_secret_token"},
            providers={"openai": {"api_key": "sk-proj-secret", "model": "gpt-4o"}},
            assistant_name="JARVIS",
        )
        raw = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        self.assertTrue(secretstore.is_protected(raw["telegram_commands"]["bot_token"]))
        self.assertTrue(secretstore.is_protected(raw["providers"]["openai"]["api_key"]))
        self.assertEqual(raw["providers"]["openai"]["model"], "gpt-4o")
        self.assertEqual(raw["assistant_name"], "JARVIS")

        loaded = config_manager.load_api_keys()
        self.assertEqual(loaded["telegram_commands"]["bot_token"], "123456:ABCDEF_secret_token")
        self.assertEqual(loaded["providers"]["openai"]["api_key"], "sk-proj-secret")

    def test_protect_stored_secrets_upgrades_plaintext_file_idempotently(self):
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_file.write_text(
            json.dumps({
                "gemini_api_key": "AIza-plain-key",
                "telegram_commands": {"bot_token": "999999:PLAIN_token"},
                "assistant_name": "JARVIS",
            }),
            encoding="utf-8",
        )
        # Backward compatible read before migration
        self.assertEqual(config_manager.get_gemini_key(), "AIza-plain-key")

        # First migration encrypts 2 fields
        self.assertEqual(config_manager.protect_stored_secrets(), 2)
        raw = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        self.assertTrue(secretstore.is_protected(raw["gemini_api_key"]))
        self.assertTrue(secretstore.is_protected(raw["telegram_commands"]["bot_token"]))

        # Second migration is a no-op
        self.assertEqual(config_manager.protect_stored_secrets(), 0)
        self.assertEqual(config_manager.get_gemini_key(), "AIza-plain-key")
        self.assertEqual(
            config_manager.load_api_keys()["telegram_commands"]["bot_token"],
            "999999:PLAIN_token",
        )

    def test_updating_unrelated_setting_preserves_protected_secret(self):
        config_manager.save_api_keys("AIza-keep-me")
        before = json.loads(self.cfg_file.read_text(encoding="utf-8"))["gemini_api_key"]
        config_manager.update_config(assistant_name="FRIDAY")
        after = json.loads(self.cfg_file.read_text(encoding="utf-8"))["gemini_api_key"]
        self.assertEqual(before, after)
        self.assertEqual(config_manager.get_gemini_key(), "AIza-keep-me")

    def test_secret_bound_to_setting_name_cannot_be_transplanted(self):
        config_manager.save_api_keys("AIza-bound-key")
        raw = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        raw["openai_api_key"] = raw["gemini_api_key"]
        self.cfg_file.write_text(json.dumps(raw), encoding="utf-8")
        loaded = config_manager.load_api_keys()
        self.assertEqual(loaded["gemini_api_key"], "AIza-bound-key")
        self.assertEqual(loaded["openai_api_key"], "")

    def test_os_key_false_leaves_plaintext_readable_and_writable(self):
        secretstore.os_key = False
        config_manager.save_api_keys("AIza-server-mode")
        raw = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        self.assertEqual(raw["gemini_api_key"], "AIza-server-mode")
        self.assertEqual(config_manager.get_gemini_key(), "AIza-server-mode")


if __name__ == "__main__":
    unittest.main()
