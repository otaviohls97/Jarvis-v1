"""Tests for core.voice_id local voice biometrics."""
from __future__ import annotations

import io
import math
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from core import voice_id


def _synth_voice(f0: float, seconds: float = 1.4, sr: int = 16000) -> np.ndarray:
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    # Harmonic stack simulating distinct vocal tract pitch & timbre
    sig = (
        0.50 * np.sin(2 * math.pi * f0 * t)
        + 0.25 * np.sin(2 * math.pi * (2 * f0) * t)
        + 0.12 * np.sin(2 * math.pi * (3 * f0) * t)
        + 0.06 * np.sin(2 * math.pi * (5 * f0) * t)
    )
    # Amplitude envelope so VAD sees natural speech bursts
    env = 0.55 + 0.45 * np.sin(2 * math.pi * 3.0 * t)
    return (sig * env * 0.45).astype(np.float32)


def _to_wav_bytes(audio: np.ndarray, sr: int = 16000) -> bytes:
    pcm = np.clip(audio * 32767.0, -32768, 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


class VoiceIdTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name) / "voiceid"
        self._patches = [
            mock.patch.object(voice_id, "VOICEID_DIR", d),
            mock.patch.object(voice_id, "PRINT_FILE", d / "owner.npy"),
            mock.patch.object(voice_id, "META_FILE", d / "meta.json"),
            mock.patch.object(voice_id, "MODEL_FILE", d / "missing.onnx"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_enroll_verify_same_vs_different_speaker_and_forget(self):
        owner = _synth_voice(130.0)
        other = _synth_voice(340.0)

        st0 = voice_id.status()
        self.assertFalse(st0["enrolled"])
        self.assertFalse(st0["enabled"])
        self.assertTrue(voice_id.verify(other)["verified"])  # inactive passes through

        st1 = voice_id.enroll(owner, owner_name="Otavio")
        self.assertTrue(st1["enrolled"])
        self.assertTrue(st1["enabled"])
        self.assertEqual(st1["samples"], 1)

        # Second enrollment merges sample count
        st2 = voice_id.enroll(_synth_voice(132.0), owner_name="Otavio")
        self.assertEqual(st2["samples"], 2)

        res_owner = voice_id.verify(_synth_voice(131.0))
        res_other = voice_id.verify(other)
        self.assertTrue(res_owner["verified"], res_owner)
        self.assertGreater(res_owner["score"], res_other["score"])

        # Short clips are allowed through so commands like "sim"/"parar" work
        short = _synth_voice(340.0, seconds=0.25)
        res_short = voice_id.verify(short)
        self.assertTrue(res_short["verified"])
        self.assertEqual(res_short["reason"], "clip_too_short")

        # Disable & re-enable
        voice_id.set_enabled(False)
        self.assertFalse(voice_id.is_enabled())
        voice_id.set_enabled(True)
        self.assertTrue(voice_id.is_enabled())

        # Forget removes print
        self.assertTrue(voice_id.forget())
        self.assertFalse(voice_id.status()["enrolled"])

    def test_wav_decoding_roundtrip(self):
        audio = _synth_voice(180.0, seconds=1.0)
        wav = _to_wav_bytes(audio)
        decoded = voice_id.audio_from_bytes(wav)
        self.assertEqual(decoded.dtype, np.float32)
        self.assertAlmostEqual(len(decoded), len(audio), delta=2)

    def test_enroll_rejects_too_short_clip(self):
        with self.assertRaises(ValueError):
            voice_id.enroll(_synth_voice(150.0, seconds=0.2))

    def test_multi_user_identify_attempts_and_ecdsa_signature(self):
        import base64
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        d = Path(self._tmp.name)
        users_file = d / "config" / "rbac_users.json"
        with mock.patch.object(voice_id, "USERS_FILE", users_file):
            priv = ec.generate_private_key(ec.SECP256R1())
            pub_pem = priv.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            ).decode("ascii")

            owner_v = _synth_voice(125.0)
            guest_v = _synth_voice(260.0)
            stranger_v = np.random.default_rng(77).normal(0, 0.35, len(owner_v)).astype(np.float32)

            voice_id.enroll_user(
                "creator",
                name="Criador",
                level=5,
                audio=owner_v,
                biometric_public_key_pem=pub_pem,
            )
            voice_id.enroll_user("guest", name="Convidado", level=1, audio=guest_v)
            self.assertEqual(voice_id.user_count(), 2)

            ident = voice_id.identify_voice(owner_v)
            self.assertTrue(ident["matched"], ident)
            self.assertEqual(ident["user_id"], "creator")

            ident_guest = voice_id.identify_voice(guest_v)
            self.assertTrue(ident_guest["matched"], ident_guest)
            self.assertEqual(ident_guest["user_id"], "guest")

            self.assertFalse(voice_id.verify_user_voice("creator", stranger_v)["verified"])

            # 3-attempt counter triggers fallback on 3rd failure
            cid = "dev-test"
            voice_id.reset_attempts(cid)
            self.assertEqual(voice_id.record_voice_failure(cid), 1)
            self.assertFalse(voice_id.requires_biometric_fallback(cid))
            self.assertEqual(voice_id.record_voice_failure(cid), 2)
            self.assertFalse(voice_id.requires_biometric_fallback(cid))
            self.assertEqual(voice_id.record_voice_failure(cid), 3)
            self.assertTrue(voice_id.requires_biometric_fallback(cid))

            # ECDSA P-256 signature verification
            challenge = "jarvis-challenge-123"
            sig_der = priv.sign(challenge.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
            sig_b64 = base64.b64encode(sig_der).decode("ascii")
            self.assertTrue(voice_id.verify_biometric_signature(pub_pem, challenge, sig_b64))
            self.assertFalse(voice_id.verify_biometric_signature(pub_pem, "wrong-challenge", sig_b64))

            self.assertTrue(voice_id.delete_user("guest"))
            self.assertEqual(voice_id.user_count(), 1)


if __name__ == "__main__":
    unittest.main()
