"""Tests for dashboard.auth helpers and the mobile PWA / phone API endpoints."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from core import phone_link
from dashboard import auth, server as dash_server


class DashboardAuthTests(unittest.TestCase):
    def test_aes_gcm_roundtrip_and_tamper_rejection(self):
        key = auth.derive_key("TESTKEY9")
        enc = auth.encrypt_payload(key, "open spotify")
        self.assertEqual(auth.decrypt_payload(key, enc), "open spotify")

        import base64
        raw = bytearray(base64.b64decode(enc))
        raw[-1] ^= 0x01
        tampered = base64.b64encode(bytes(raw)).decode("ascii")
        with self.assertRaises(Exception):
            auth.decrypt_payload(key, tampered)

    def test_login_throttle_backoff_and_clear(self):
        t = auth.LoginThrottle()
        for _ in range(t.FREE_TRIES):
            self.assertEqual(t.record_failure("10.0.0.1"), 0.0)
        self.assertGreater(t.record_failure("10.0.0.1"), 0.0)
        self.assertGreater(t.blocked_for("10.0.0.1"), 0.0)
        t.clear("10.0.0.1")
        self.assertEqual(t.blocked_for("10.0.0.1"), 0.0)


class DashboardPhoneApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self._patches = [
            mock.patch.object(phone_link, "KEY_FILE", tmp / "phone.key"),
            mock.patch.object(phone_link, "PORT_FILE", tmp / "phone.port"),
            mock.patch.object(dash_server, "UPLOADS_DIR", tmp / "uploads"),
        ]
        (tmp / "uploads").mkdir(parents=True, exist_ok=True)
        for p in self._patches:
            p.start()
        self.srv = dash_server.DashboardServer()
        self.srv._command_queue = asyncio.Queue()
        self.client = TestClient(self.srv._build_app(), base_url="http://127.0.0.1:8000")

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_pwa_shell_routes_load_without_key(self):
        for route, expected_ct in (
            ("/phone", "text/html"),
            ("/manifest.webmanifest", "application/manifest+json"),
            ("/sw.js", "javascript"),
            ("/icon.svg", "image/svg+xml"),
        ):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, route)
            self.assertIn(expected_ct, resp.headers.get("content-type", ""))

    def test_phone_api_rejects_missing_or_wrong_key(self):
        self.assertEqual(self.client.get("/api/phone/status").status_code, 401)
        self.assertEqual(
            self.client.get("/api/phone/status", headers={"X-Jarvis-Phone": "wrong"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post("/api/phone/command", json={"text": "hi"}).status_code,
            401,
        )

    def test_pair_status_command_snapshot_and_unpair_flow(self):
        pair_resp = self.client.post("/api/phone/pair")
        self.assertEqual(pair_resp.status_code, 200)
        key = pair_resp.json()["key"]
        self.assertIn("#key=" + key, pair_resp.json()["url"])

        headers = {"X-Jarvis-Phone": key}
        st = self.client.get("/api/phone/status", headers=headers)
        self.assertEqual(st.status_code, 200)
        self.assertTrue(st.json()["paired"])

        cmd = self.client.post("/api/phone/command", headers=headers, json={"text": "status"})
        self.assertEqual(cmd.status_code, 200)
        self.assertEqual(self.srv._command_queue.get_nowait(), "status")

        snap = self.client.post(
            "/api/phone/snapshot",
            headers=headers,
            files={"file": ("cam.jpg", b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")},
            data={"question": "What is this?"},
        )
        self.assertEqual(snap.status_code, 200)
        queued = self.srv._command_queue.get_nowait()
        self.assertIn("What is this?", queued)
        self.assertIn("[Phone image:", queued)

        # Remote forwarded request cannot pair/unpair without admin bearer token
        relayed_hdr = {"X-Forwarded-For": "100.64.0.9"}
        self.assertEqual(self.client.post("/api/phone/pair", headers=relayed_hdr).status_code, 403)
        self.assertEqual(self.client.post("/api/phone/unpair", headers=relayed_hdr).status_code, 403)

        # Local unpair revokes access immediately
        self.assertEqual(self.client.post("/api/phone/unpair").status_code, 200)
        self.assertEqual(self.client.get("/api/phone/status", headers=headers).status_code, 401)

    def test_phone_command_rejects_evil_relayed_origin(self):
        key = phone_link.pair()
        resp = self.client.post(
            "/api/phone/command",
            headers={
                "X-Jarvis-Phone": key,
                "X-Forwarded-For": "100.64.0.9",
                "Origin": "https://evil.example.com",
            },
            json={"text": "run something"},
        )
        self.assertEqual(resp.status_code, 403)


if __name__ == "__main__":
    unittest.main()
