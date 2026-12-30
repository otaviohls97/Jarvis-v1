"""Tests for core.security_gate middleware, indefinite sessions, and audit log."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from core import security_gate, voice_id


def _synth_voice(f0: float, seconds: float = 1.4, sr: int = 16000) -> np.ndarray:
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    sig = (
        0.50 * np.sin(2 * math.pi * f0 * t)
        + 0.25 * np.sin(2 * math.pi * (2 * f0) * t)
        + 0.12 * np.sin(2 * math.pi * (3 * f0) * t)
        + 0.06 * np.sin(2 * math.pi * (5 * f0) * t)
    )
    env = 0.55 + 0.45 * np.sin(2 * math.pi * 3.0 * t)
    return (sig * env * 0.45).astype(np.float32)


class SecurityGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name)
        vdir = d / "models" / "voice"
        self._patches = [
            mock.patch.object(voice_id, "VOICEID_DIR", vdir),
            mock.patch.object(voice_id, "USERS_FILE", d / "config" / "rbac_users.json"),
            mock.patch.object(voice_id, "MODEL_FILE", vdir / "missing.onnx"),
            mock.patch.object(security_gate, "AUDIT_LOG_FILE", d / "logs" / "security_audit.jsonl"),
        ]
        for p in self._patches:
            p.start()
        security_gate.clear_all_sessions()

    def tearDown(self):
        security_gate.clear_all_sessions()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_fail_closed_without_session(self):
        dec = security_gate.authorize("web_search")
        self.assertFalse(dec.allowed)
        self.assertIn("session", dec.reason.lower())

    def test_indefinite_session_rbac_contact_and_continuous_speaker_check(self):
        alice_voice = _synth_voice(130.0)
        rng = np.random.default_rng(42)
        intruder_voice = (rng.normal(0, 0.35, len(alice_voice))).astype(np.float32)
        user_rec = voice_id.enroll_user(
            "alice",
            name="Alice",
            level=3,
            audio=alice_voice,
            allowed_contacts=["Bob"],
        )

        sess = security_gate.open_session(
            user_rec,
            auth_method="voice_id",
            client_id="phone-1",
        )
        # Session remains active indefinitely (never expires by idle time)
        self.assertIsNotNone(security_gate.get_session(token=sess.token))

        # Level 1 & 3 allowed
        self.assertTrue(security_gate.authorize("web_search", session=sess).allowed)
        self.assertTrue(
            security_gate.authorize("send_message", session=sess, target_contact="bob").allowed
        )
        # Disallowed contact rejected
        d_contact = security_gate.authorize("send_message", session=sess, target_contact="mallory")
        self.assertFalse(d_contact.allowed)
        # Higher level rejected
        d_lvl = security_gate.authorize("code_helper", session=sess)
        self.assertFalse(d_lvl.allowed)
        # Continuous speaker verification rejects intruder voice
        d_spk = security_gate.authorize("web_search", session=sess, audio=intruder_voice)
        self.assertFalse(d_spk.allowed)
        # Same speaker passes
        d_ok = security_gate.authorize("web_search", session=sess, audio=alice_voice)
        self.assertTrue(d_ok.allowed)

        # Manual lock ends session immediately
        self.assertTrue(security_gate.lock_session(token=sess.token))
        self.assertIsNone(security_gate.get_session(token=sess.token))

    def test_single_use_challenge_and_sanitized_audit_log(self):
        ch = security_gate.issue_challenge("phone-1")
        self.assertTrue(security_gate.consume_challenge("phone-1", ch))
        # Replay must fail
        self.assertFalse(security_gate.consume_challenge("phone-1", ch))

        security_gate.audit(
            "test_event",
            user_id="alice",
            level=5,
            allowed=True,
            meta={"token": "super-secret-value", "action": "ok"},
        )
        entries = security_gate.read_audit_log(limit=20)
        self.assertTrue(len(entries) >= 1)
        self.assertEqual(entries[0]["event"], "test_event")
        self.assertNotIn("super-secret-value", str(entries[0]))


if __name__ == "__main__":
    unittest.main()
