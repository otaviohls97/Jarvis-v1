"""Tests for core.phone_link (pairing keys, fragment URLs, origin guards, tunnels)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import phone_link


class PhoneLinkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self._tmp.name)
        self._patches = [
            mock.patch.object(phone_link, "KEY_FILE", self.cfg / "phone.key"),
            mock.patch.object(phone_link, "PORT_FILE", self.cfg / "phone.port"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_pair_verify_rotate_and_unpair_lifecycle(self):
        self.assertFalse(phone_link.paired())
        self.assertFalse(phone_link.verify("anything"))

        key1 = phone_link.pair()
        self.assertTrue(phone_link.paired())
        self.assertEqual(phone_link.pair(), key1)  # idempotent
        self.assertTrue(phone_link.verify(key1))
        self.assertFalse(phone_link.verify(key1 + "x"))
        if sys.platform != "win32":
            self.assertEqual(os.stat(phone_link.KEY_FILE).st_mode & 0o777, 0o600)

        key2 = phone_link.rotate_key()
        self.assertNotEqual(key1, key2)
        self.assertFalse(phone_link.verify(key1))
        self.assertTrue(phone_link.verify(key2))

        phone_link.unpair()
        self.assertFalse(phone_link.paired())
        self.assertFalse(phone_link.verify(key2))

    def test_pairing_url_uses_fragment_not_query_string(self):
        url = phone_link.pairing_url("https://my-pc.tailnet.ts.net/", "secret-123")
        self.assertEqual(url, "https://my-pc.tailnet.ts.net/phone#key=secret-123")
        self.assertNotIn("?key=", url)

    def test_host_of_and_is_local_guards(self):
        self.assertEqual(phone_link.host_of("127.0.0.1:8000"), "127.0.0.1")
        self.assertEqual(phone_link.host_of("[::1]:8001"), "[::1]")
        self.assertEqual(phone_link.host_of("MY-PC.TS.NET"), "my-pc.ts.net")

        self.assertTrue(phone_link.is_local({"host": "127.0.0.1:8000"}))
        self.assertTrue(phone_link.is_local({"host": "localhost:8000"}))
        self.assertFalse(phone_link.is_local({"host": "127.0.0.1:8000", "x-forwarded-for": "100.64.0.1"}))
        self.assertFalse(phone_link.is_local({"host": "127.0.0.1:8000", "tailscale-user-login": "user@example.com"}))
        self.assertFalse(phone_link.is_local({"host": "127.0.0.1:8000", "cf-connecting-ip": "1.2.3.4"}))
        self.assertFalse(phone_link.is_local({"host": "my-pc.ts.net"}))

    def test_phone_origin_allowed(self):
        self.assertTrue(phone_link.phone_origin_allowed(None, "127.0.0.1:8000"))
        self.assertTrue(phone_link.phone_origin_allowed("https://my-pc.ts.net", "my-pc.ts.net"))
        self.assertTrue(phone_link.phone_origin_allowed("https://my-pc.tailnet.ts.net", "127.0.0.1:8000", relayed=True))
        self.assertTrue(phone_link.phone_origin_allowed("https://abc-xyz.trycloudflare.com", "127.0.0.1:8000", relayed=True))
        self.assertFalse(phone_link.phone_origin_allowed("https://evil.example.com", "127.0.0.1:8000", relayed=True))
        self.assertFalse(phone_link.phone_origin_allowed("http://my-pc.tailnet.ts.net", "127.0.0.1:8000", relayed=True))

    def test_serve_tailscale_handles_missing_and_ready_states(self):
        with mock.patch.object(phone_link, "_tailscale_exe", return_value=None):
            self.assertEqual(phone_link.serve_tailscale(8000)["state"], "not_installed")

        serve_json = json.dumps({
            "Web": {"my-pc.tailnet.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}}}
        })
        status_json = json.dumps({"Self": {"DNSName": "my-pc.tailnet.ts.net."}})
        def fake_ts(*args, **kwargs):
            if args[:2] == ("serve", "status"):
                return serve_json
            if args[:2] == ("status", "--json"):
                return status_json
            return ""

        with mock.patch.object(phone_link, "_tailscale_exe", return_value="/usr/bin/tailscale"), \
             mock.patch.object(phone_link, "tailscale", side_effect=fake_ts):
            res = phone_link.serve_tailscale(8000)
            self.assertEqual(res["state"], "ready")
            self.assertEqual(res["url"], "https://my-pc.tailnet.ts.net")

    def test_serve_tailscale_refuses_to_clobber_another_app(self):
        serve_json = json.dumps({
            "Web": {"my-pc.tailnet.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}
        })
        with mock.patch.object(phone_link, "_tailscale_exe", return_value="/usr/bin/tailscale"), \
             mock.patch.object(phone_link, "tailscale", return_value=serve_json), \
             mock.patch.object(phone_link, "_port_in_use", return_value=True):
            res = phone_link.serve_tailscale(8000)
            self.assertEqual(res["state"], "taken")

    def test_parse_cloudflared_url(self):
        log = "INFO Requesting new quick Tunnel...\nINF +  https://cool-breeze-42.trycloudflare.com  +\n"
        self.assertEqual(
            phone_link.parse_cloudflared_url(log),
            "https://cool-breeze-42.trycloudflare.com",
        )
        self.assertEqual(phone_link.parse_cloudflared_url("no url here"), "")


if __name__ == "__main__":
    unittest.main()
