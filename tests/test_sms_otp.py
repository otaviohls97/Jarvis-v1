"""Tests for core/sms_otp.py — capcom6/android-sms-gateway SMS OTP flow."""
from __future__ import annotations

import json
import re
from unittest.mock import MagicMock, patch

import pytest

from core import security_gate, sms_otp


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    sms_otp.reset_for_test()
    monkeypatch.setattr(security_gate, "AUDIT_LOG_FILE", tmp_path / "security_audit.jsonl")
    yield
    sms_otp.reset_for_test()


def test_normalize_phone_e164():
    assert sms_otp.normalize_phone_e164("(11) 99999-8888") == "+5511999998888"
    assert sms_otp.normalize_phone_e164("+5511988887777") == "+5511988887777"
    with pytest.raises(ValueError):
        sms_otp.normalize_phone_e164("123")


def test_send_otp_queues_for_jarvis_creator_when_no_external_gateway(monkeypatch):
    monkeypatch.delenv("SMS_GATEWAY_URL", raising=False)
    monkeypatch.delenv("SMS_GATEWAY_USER", raising=False)
    monkeypatch.delenv("SMS_GATEWAY_PASS", raising=False)
    res = sms_otp.send_otp("+5511999998888")
    assert res["ok"] is True
    assert res["status"] == "queued_for_creator"
    assert res["provider"] == "jarvis-creator-native"

    pending = sms_otp.list_pending_creator_sms()
    assert len(pending) == 1
    assert pending[0]["phone"] == "+5511999998888"
    m = re.search(r"\b(\d{6})\b", pending[0]["text"])
    assert m is not None

    assert sms_otp.ack_creator_sms(pending[0]["sms_id"], sent=True) is True
    assert sms_otp.list_pending_creator_sms() == []

    ver = sms_otp.verify_otp("+5511999998888", m.group(1))
    assert ver["ok"] is True
    assert ver["verified"] is True


def test_send_and_verify_otp_via_android_sms_gateway(monkeypatch):
    monkeypatch.setenv("SMS_GATEWAY_URL", "http://192.168.1.50:8080")
    monkeypatch.setenv("SMS_GATEWAY_USER", "jarvis")
    monkeypatch.setenv("SMS_GATEWAY_PASS", "supersecret")

    sent_payloads = []

    def _fake_urlopen(req, timeout=12):
        sent_payloads.append(json.loads(req.data.decode("utf-8")))
        assert req.full_url == "http://192.168.1.50:8080/message"
        resp = MagicMock()
        resp.status = 202
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        out = sms_otp.send_otp("11999998888", client_id="companion-test")
    assert out["ok"] is True
    assert out["phone"] == "+5511999998888"
    assert "code" not in out  # never leak OTP code in HTTP response

    # Resend cooldown enforced
    cool = sms_otp.send_otp("+5511999998888")
    assert cool["ok"] is False
    assert cool["status"] == "cooldown"

    text = sent_payloads[0]["textMessage"]["text"]
    assert sent_payloads[0]["phoneNumbers"] == ["+5511999998888"]
    m = re.search(r"\b(\d{6})\b", text)
    assert m is not None
    code = m.group(1)

    # Wrong code fails
    wrong = sms_otp.verify_otp("+5511999998888", "000000" if code != "000000" else "111111")
    assert wrong["ok"] is False
    assert wrong["verified"] is False
    assert wrong["status"] == "invalid_code"

    # Right code succeeds and issues single-use verification token
    ok = sms_otp.verify_otp("+5511999998888", code)
    assert ok["ok"] is True
    assert ok["verified"] is True
    tok = ok["verification_token"]
    assert sms_otp.consume_verification_token(tok, "+5511999998888") == "+5511999998888"
    assert sms_otp.consume_verification_token(tok, "+5511999998888") is None
