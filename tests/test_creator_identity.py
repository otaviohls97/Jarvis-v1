"""Tests for core/creator_identity.py — Creator binding & decisive fingerprint flow."""
from __future__ import annotations

import base64
from unittest.mock import patch

import numpy as np
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from core import creator_identity, security_gate, voice_id


def _gen_ec_keypair():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return priv, pub_pem


def _sign(priv, challenge: str) -> str:
    sig = priv.sign(challenge.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(sig).decode("ascii")


def _fake_audio() -> np.ndarray:
    t = np.linspace(0, 1.5, int(voice_id.SR * 1.5), endpoint=False)
    wave = 0.25 * np.sin(2 * np.pi * 165 * t) + 0.1 * np.sin(2 * np.pi * 330 * t)
    return wave.astype(np.float32)


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(creator_identity, "CREATOR_IDENTITY_FILE", tmp_path / "creator_identity.json")
    monkeypatch.setattr(voice_id, "VOICEID_DIR", tmp_path / "voice")
    monkeypatch.setattr(voice_id, "USERS_FILE", tmp_path / "rbac_users.json")
    monkeypatch.setattr(security_gate, "AUDIT_LOG_FILE", tmp_path / "security_audit.jsonl")
    monkeypatch.setattr(security_gate, "USER_KEYS_FILE", tmp_path / "user_api_keys.json")
    creator_identity.reset_requests_for_test()
    with voice_id._lock:
        voice_id._attempts.clear()
    yield tmp_path
    creator_identity.reset_requests_for_test()


def test_bind_creator_and_default_email(isolated_env):
    priv, pem = _gen_ec_keypair()
    res = creator_identity.bind_creator(
        user_id="creator",
        name="Otavio",
        audio=_fake_audio(),
        biometric_public_key_pem=pem,
        gemini_api_key="AIzaSyTESTCREATORKEY1234567890",
        device_id="pixel-creator",
    )
    info = res["creator"]
    assert info["bound"] is True
    assert info["level"] == 5
    assert info["email"] == "otaviolocatelli@gmail.com"
    assert info["has_voice_id"] is True
    assert info["has_biometric_key"] is True
    assert info["has_gemini_api_key"] is True
    assert "AIzaSy" not in str(info)
    assert creator_identity.verify_creator_signature("hello-nonce", _sign(priv, "hello-nonce")) is True


def test_fingerprint_verification_approve_and_fail_closed(isolated_env):
    priv, pem = _gen_ec_keypair()
    other_priv, _ = _gen_ec_keypair()
    creator_identity.bind_creator(
        user_id="creator",
        name="Otavio",
        biometric_public_key_pem=pem,
        gemini_api_key="AIzaSyTESTCREATORKEY9999999999",
    )

    with patch.object(
        creator_identity,
        "send_fingerprint_email_notification",
        return_value={"sent": True, "status": "sent", "to": "otaviolocatelli@gmail.com"},
    ) as mail_mock:
        req = creator_identity.request_fingerprint_verification(
            "Autorizar alteração crítica no PC",
            action_name="secret_change",
        )
        mail_mock.assert_called_once()
        assert mail_mock.call_args.args[0] == "otaviolocatelli@gmail.com"

    assert req["status"] == "pending"
    assert req["email_to"] == "otaviolocatelli@gmail.com"
    assert req["email_status"] == "sent"
    pending = creator_identity.list_pending_verifications()
    assert len(pending) == 1 and pending[0]["request_id"] == req["request_id"]

    # Wrong key -> fail-closed rejection
    bad = creator_identity.respond_fingerprint_verification(
        req["request_id"],
        approved=True,
        signature_b64=_sign(other_priv, req["challenge"]),
    )
    assert bad["ok"] is False
    assert bad["approved"] is False
    assert bad["status"] == "rejected"

    # Valid key -> approved
    req2 = creator_identity.request_fingerprint_verification(
        "Confirmar exclusão",
        action_name="delete_file",
        send_email=False,
    )
    good = creator_identity.respond_fingerprint_verification(
        req2["request_id"],
        approved=True,
        signature_b64=_sign(priv, req2["challenge"]),
    )
    assert good["ok"] is True
    assert good["approved"] is True
    assert creator_identity.get_verification(req2["request_id"])["status"] == "approved"
    assert creator_identity.list_pending_verifications() == []


def test_companion_access_request_levels_and_creator_approval(isolated_env):
    priv, pem = _gen_ec_keypair()
    other_priv, _ = _gen_ec_keypair()
    comp_priv, comp_pem = _gen_ec_keypair()

    # Bind Creator at Level 5
    creator_identity.bind_creator(
        user_id="creator",
        name="Otavio",
        biometric_public_key_pem=pem,
        gemini_api_key="AIzaSyCREATORKEY000000000000",
    )

    # Companion CANNOT request Level 5
    with pytest.raises(ValueError, match="1 a 4"):
        creator_identity.request_companion_access(
            user_id="ana",
            name="Ana",
            email="ana@gmail.com",
            requested_level=5,
            biometric_public_key_pem=comp_pem,
            gemini_api_key="AIzaSyANAKEY0000000000000000",
            send_email=False,
        )

    # Companion requires Google email
    with pytest.raises(ValueError, match="Google"):
        creator_identity.request_companion_access(
            user_id="ana",
            name="Ana",
            email="",
            requested_level=2,
            send_email=False,
        )

    # Valid Companion Level 3 request
    req = creator_identity.request_companion_access(
        user_id="ana",
        name="Ana",
        email="ana@gmail.com",
        requested_level=3,
        biometric_public_key_pem=comp_pem,
        gemini_api_key="AIzaSyANAKEY0000000000000000",
        send_email=False,
    )
    assert req["status"] == "pending"
    assert req["requested_level"] == 3
    pending = creator_identity.list_pending_access_requests()
    assert len(pending) == 1
    challenge = pending[0]["challenge"]

    # Wrong signature -> fail-closed
    bad = creator_identity.respond_companion_access(
        req["request_id"],
        approved=True,
        granted_level=2,
        signature_b64=_sign(other_priv, challenge),
    )
    assert bad["ok"] is False
    assert bad["status"] == "unauthorized"

    # Creator cannot grant Level 5 to Companion
    bad_lv = creator_identity.respond_companion_access(
        req["request_id"],
        approved=True,
        granted_level=5,
        signature_b64=_sign(priv, challenge),
    )
    assert bad_lv["ok"] is False
    assert bad_lv["status"] == "invalid_level"

    # Creator approves at adjusted Level 2 with valid fingerprint signature
    ok = creator_identity.respond_companion_access(
        req["request_id"],
        approved=True,
        granted_level=2,
        signature_b64=_sign(priv, challenge),
    )
    assert ok["ok"] is True
    assert ok["approved"] is True
    assert ok["user"]["level"] == 2
    assert security_gate.has_user_gemini_key("ana") is True
    assert creator_identity.get_access_request(req["request_id"])["granted_level"] == 2
    assert creator_identity.list_pending_access_requests() == []
