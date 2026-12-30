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
        from cryptography.exceptions import InvalidTag
        with self.assertRaises((InvalidTag, ValueError)):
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
            ("/phone.css", "text/css"),
            ("/phone.js", "javascript"),
            ("/manifest.webmanifest", "application/manifest+json"),
            ("/sw.js", "javascript"),
            ("/icon.svg", "image/svg+xml"),
        ):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, route)
            self.assertIn(expected_ct, resp.headers.get("content-type", ""))

    def test_phone_api_rejects_missing_or_wrong_key(self):
        for method, path in (
            ("get", "/api/phone/status"),
            ("get", "/api/phone/memory"),
            ("get", "/api/phone/history"),
            ("get", "/api/phone/routines"),
            ("get", "/api/phone/taught"),
            ("get", "/api/phone/brief"),
            ("get", "/api/phone/tasks"),
        ):
            self.assertEqual(getattr(self.client, method)(path).status_code, 401, path)
            self.assertEqual(
                getattr(self.client, method)(path, headers={"X-Jarvis-Phone": "wrong"}).status_code,
                401,
                path,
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
        self.assertEqual(st.json()["memory_location"], "jarvis-pc")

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

    def test_memory_routines_taught_history_and_brief_all_on_pc(self):
        from dashboard import phone_api
        from memory import memory_manager

        tmp = Path(self._tmp.name)
        key = phone_link.pair()
        headers = {"X-Jarvis-Phone": key}

        with mock.patch.object(memory_manager, "MEMORY_PATH", tmp / "long_term.json"), \
             mock.patch.object(memory_manager, "_sync_associative_memory", return_value=None), \
             mock.patch.object(phone_api, "ROUTINES_FILE", tmp / "routines.json"), \
             mock.patch.object(phone_api, "TAUGHT_FILE", tmp / "taught.json"):
            # Memory save blocks secrets
            bad = self.client.post(
                "/api/phone/memory",
                headers=headers,
                json={"category": "notes", "key": "api", "value": "sk-1234567890abcdefghijklmnop"},
            )
            self.assertEqual(bad.status_code, 400)

            # Memory CRUD
            ok = self.client.post(
                "/api/phone/memory",
                headers=headers,
                json={"category": "notes", "key": "estacionamento", "value": "nível 3"},
            )
            self.assertEqual(ok.status_code, 200)
            listed = self.client.get("/api/phone/memory?q=nível", headers=headers)
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(len(listed.json()["items"]), 1)
            self.assertEqual(listed.json()["items"][0]["key"], "estacionamento")

            # Routines CRUD + run
            rt = self.client.post(
                "/api/phone/routines",
                headers=headers,
                json={"name": "Cinema", "trigger": "modo cinema", "steps": ["volume 40", "abrir Netflix"]},
            )
            self.assertEqual(rt.status_code, 200)
            rid = rt.json()["routine"]["id"]
            ran = self.client.post(f"/api/phone/routines/{rid}/run", headers=headers)
            self.assertEqual(ran.status_code, 200)
            self.assertEqual(ran.json()["steps"], 2)
            self.assertEqual(self.srv._command_queue.get_nowait(), "volume 40")
            self.assertEqual(self.srv._command_queue.get_nowait(), "abrir Netflix")

            # Taught tasks CRUD + secret rejection + run
            bad_tt = self.client.post(
                "/api/phone/taught",
                headers=headers,
                json={"name": "Login", "steps": ["digitar senha: mysecretpassword"]},
            )
            self.assertEqual(bad_tt.status_code, 400)

            tt = self.client.post(
                "/api/phone/taught",
                headers=headers,
                json={"name": "Tema escuro", "app": "Configurações", "steps": "Abrir Aparência\nAtivar escuro"},
            )
            self.assertEqual(tt.status_code, 200)
            tid = tt.json()["task"]["id"]
            self.assertEqual(self.client.post(f"/api/phone/taught/{tid}/run", headers=headers).status_code, 200)
            self.assertIn("Tema escuro", self.srv._command_queue.get_nowait())

            # Brief reflects PC-stored counts
            brief = self.client.get("/api/phone/brief", headers=headers)
            self.assertEqual(brief.status_code, 200)
            self.assertEqual(brief.json()["counts"]["memories"], 1)
            self.assertEqual(brief.json()["counts"]["routines"], 1)
            self.assertEqual(brief.json()["counts"]["taught"], 1)

            # History sync & clear
            self.srv._history.append({"type": "jarvis", "text": "Olá!"})
            h = self.client.get("/api/phone/history", headers=headers)
            self.assertEqual(h.status_code, 200)
            self.assertEqual(h.json()["history"][0]["text"], "Olá!")
            self.assertEqual(self.client.delete("/api/phone/history", headers=headers).status_code, 200)
            self.assertEqual(self.srv._history, [])

            # Cleanup deletes
            self.assertEqual(self.client.delete("/api/phone/memory/notes/estacionamento", headers=headers).status_code, 200)
            self.assertEqual(self.client.delete(f"/api/phone/routines/{rid}", headers=headers).status_code, 200)
            self.assertEqual(self.client.delete(f"/api/phone/taught/{tid}", headers=headers).status_code, 200)

    def test_languages_endpoint_syncs_all_voice_languages(self):
        from core import language as conv_lang, speech_languages
        from memory import config_manager

        key = phone_link.pair()
        headers = {"X-Jarvis-Phone": key}
        self.assertEqual(self.client.get("/api/phone/languages").status_code, 401)

        with mock.patch.object(config_manager, "update_config") as mock_upd, \
             mock.patch.object(config_manager, "load_api_keys", return_value={"ui_language": "pt"}), \
             mock.patch.object(conv_lang, "_set") as mock_set:
            res = self.client.get("/api/phone/languages", headers=headers)
            self.assertEqual(res.status_code, 200)
            codes = [item["code"] for item in res.json()["languages"]]
            self.assertEqual(len(codes), len(speech_languages.DEFAULT_CODES))
            self.assertIn("pt", codes)
            self.assertIn("en", codes)
            self.assertIn("es", codes)
            self.assertIn("ja", codes)

            # Reject unsupported code
            self.assertEqual(
                self.client.post("/api/phone/language", headers=headers, json={"code": "zz"}).status_code,
                400,
            )

            # Valid code updates BOTH ui_language and conversation_language
            upd = self.client.post("/api/phone/language", headers=headers, json={"code": "es"})
            self.assertEqual(upd.status_code, 200)
            mock_upd.assert_called_once_with(ui_language="es", conversation_language="es")
            mock_set.assert_called_once_with("es", sure=True)

    def test_phone_agent_static_route_and_bidirectional_sync(self):
        from dashboard import phone_api
        from memory import memory_manager

        self.assertEqual(self.client.get("/phone_agent.js").status_code, 200)

        tmp = Path(self._tmp.name)
        key = phone_link.pair()
        headers = {"X-Jarvis-Phone": key}
        self.assertEqual(self.client.post("/api/phone/sync", json={}).status_code, 401)

        fake_tasks = [
            {"id": "t1", "agent": "researcher", "status": "running", "prompt": "Pesquisar IA"},
            {"id": "t2", "agent": "secretary", "status": "completed", "prompt": "Resumo da reunião"},
        ]
        with mock.patch.object(memory_manager, "MEMORY_PATH", tmp / "long_term.json"), \
             mock.patch.object(memory_manager, "_sync_associative_memory", return_value=None), \
             mock.patch.object(phone_api, "ROUTINES_FILE", tmp / "routines.json"), \
             mock.patch.object(phone_api, "MOBILE_EVENTS_FILE", tmp / "events.json"), \
             mock.patch.object(phone_api, "MOBILE_TASKS_FILE", tmp / "mtasks.json"), \
             mock.patch.object(phone_api, "_list_tasks", return_value=fake_tasks):
            # Seed a PC routine/agenda item
            self.client.post(
                "/api/phone/routines",
                headers=headers,
                json={"name": "Reunião matinal", "trigger": "agenda", "steps": ["resumo"]},
            )
            res = self.client.post(
                "/api/phone/sync",
                headers=headers,
                json={
                    "memories": [
                        {"category": "notes", "key": "cafe", "value": "sem açúcar"},
                        {"category": "notes", "key": "secret", "value": "sk-1234567890abcdefghijklmnop"},
                    ],
                    "events": [
                        {"id": "ev1", "text": "Respondeu lembrete no celular via Gemma", "source": "gemma-mobile"},
                    ],
                    "mobile_tasks": [
                        {"id": "mt1", "title": "Anotar compra", "status": "completed", "agent": "gemma-mobile"},
                    ],
                },
            )
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data["received"]["memories"], 1)
            self.assertEqual(data["received"]["blocked_secrets"], 1)
            self.assertEqual(data["received"]["events"], 1)
            self.assertEqual(data["received"]["mobile_tasks"], 1)
            self.assertEqual(len(data["running_tasks"]), 1)
            self.assertEqual(len(data["completed_tasks"]), 1)
            self.assertTrue(any(a["title"] == "Reunião matinal" for a in data["agenda"]))
            self.assertTrue(any(m["key"] == "cafe" for m in data["pc_memories"]))

    def test_voice_id_api_enroll_verify_toggle_and_delete(self):
        import io
        import math
        import wave
        import numpy as np
        from core import voice_id

        tmp = Path(self._tmp.name) / "voiceid"
        key = phone_link.pair()
        headers = {"X-Jarvis-Phone": key}

        def _wav(f0: float) -> bytes:
            t = np.arange(16000, dtype=np.float32) / 16000.0
            sig = 0.4 * np.sin(2 * math.pi * f0 * t) * (0.55 + 0.45 * np.sin(2 * math.pi * 3.0 * t))
            pcm = np.clip(sig * 32767.0, -32768, 32767).astype("<i2").tobytes()
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(pcm)
            return buf.getvalue()

        with mock.patch.object(voice_id, "VOICEID_DIR", tmp), \
             mock.patch.object(voice_id, "PRINT_FILE", tmp / "owner.npy"), \
             mock.patch.object(voice_id, "META_FILE", tmp / "meta.json"), \
             mock.patch.object(voice_id, "MODEL_FILE", tmp / "missing.onnx"):
            st = self.client.get("/api/phone/voice-id/status", headers=headers)
            self.assertEqual(st.status_code, 200)
            self.assertFalse(st.json()["enrolled"])

            en = self.client.post(
                "/api/phone/voice-id/enroll",
                headers=headers,
                files={"file": ("owner.wav", _wav(140.0), "audio/wav")},
            )
            self.assertEqual(en.status_code, 200)
            self.assertTrue(en.json()["enrolled"])
            self.assertTrue(en.json()["enabled"])

            vf = self.client.post(
                "/api/phone/voice-id/verify",
                headers=headers,
                files={"file": ("check.wav", _wav(140.0), "audio/wav")},
            )
            self.assertEqual(vf.status_code, 200)
            self.assertTrue(vf.json()["verified"])

            tg = self.client.post("/api/phone/voice-id/toggle", headers=headers, json={"enabled": False})
            self.assertEqual(tg.status_code, 200)
            self.assertFalse(tg.json()["enabled"])

            dl = self.client.delete("/api/phone/voice-id", headers=headers)
            self.assertEqual(dl.status_code, 200)
            self.assertFalse(dl.json()["enrolled"])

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

    def test_invalid_json_and_empty_snapshot_return_400_not_500(self):
        key = phone_link.pair()
        headers = {"X-Jarvis-Phone": key, "Content-Type": "application/json"}
        self.assertEqual(
            self.client.post("/api/phone/command", headers=headers, content=b"{bad json").status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/phone/tunnel", headers=headers, content=b"[]").status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/login", headers={"Content-Type": "application/json"}, content=b"oops").status_code,
            400,
        )
        empty_snap = self.client.post(
            "/api/phone/snapshot",
            headers={"X-Jarvis-Phone": key},
            files={"file": ("empty.jpg", b"", "image/jpeg")},
        )
        self.assertEqual(empty_snap.status_code, 400)

    def test_sw_and_phone_page_disable_stale_http_cache(self):
        self.assertEqual(self.client.get("/phone").headers.get("cache-control"), "no-cache")
        self.assertEqual(self.client.get("/phone.css").headers.get("cache-control"), "no-cache")
        self.assertEqual(self.client.get("/phone.js").headers.get("cache-control"), "no-cache")
        self.assertEqual(self.client.get("/sw.js").headers.get("cache-control"), "no-cache")

    def test_rapid_snapshots_do_not_overwrite_each_other(self):
        key = phone_link.pair()
        headers = {"X-Jarvis-Phone": key}
        r1 = self.client.post(
            "/api/phone/snapshot",
            headers=headers,
            files={"file": ("same.jpg", b"AAA", "image/jpeg")},
        )
        r2 = self.client.post(
            "/api/phone/snapshot",
            headers=headers,
            files={"file": ("same.jpg", b"BBB", "image/jpeg")},
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertNotEqual(r1.json()["filename"], r2.json()["filename"])

    def test_rbac_auth_enroll_voice_login_fallback_lock_and_audit(self):
        import base64
        import io
        import math
        import wave
        import numpy as np
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from core import security_gate, voice_id

        def make_wav(f0: float) -> bytes:
            sr = 16000
            t = np.arange(int(sr * 1.4), dtype=np.float32) / sr
            sig = (
                0.50 * np.sin(2 * math.pi * f0 * t)
                + 0.25 * np.sin(2 * math.pi * (2 * f0) * t)
                + 0.12 * np.sin(2 * math.pi * (3 * f0) * t)
            )
            env = 0.55 + 0.45 * np.sin(2 * math.pi * 3.0 * t)
            pcm = np.clip(sig * env * 0.45 * 32767.0, -32768, 32767).astype("<i2").tobytes()
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm)
            return buf.getvalue()

        tmp = Path(self._tmp.name)
        vdir = tmp / "models" / "voice"
        key = phone_link.pair()
        hdr = {"X-Jarvis-Phone": key}

        priv = ec.generate_private_key(ec.SECP256R1())
        pub_pem = priv.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")

        owner_wav = make_wav(130.0)
        rng = np.random.default_rng(99)
        noise_pcm = np.clip(rng.normal(0, 0.35, int(16000 * 1.4)) * 32767.0, -32768, 32767).astype("<i2").tobytes()
        nbuf = io.BytesIO()
        with wave.open(nbuf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(noise_pcm)
        stranger_wav = nbuf.getvalue()

        with mock.patch.object(voice_id, "VOICEID_DIR", vdir), \
             mock.patch.object(voice_id, "USERS_FILE", tmp / "config" / "rbac_users.json"), \
             mock.patch.object(voice_id, "MODEL_FILE", vdir / "missing.onnx"), \
             mock.patch.object(security_gate, "AUDIT_LOG_FILE", tmp / "logs" / "audit.jsonl"):
            security_gate.clear_all_sessions()

            # Bootstrap first user -> forced to Level 5
            enr = self.client.post(
                "/api/phone/auth/enroll",
                headers=hdr,
                files={"file": ("owner.wav", owner_wav, "audio/wav")},
                data={
                    "name": "Criador",
                    "level": "2",  # forced to 5 on bootstrap
                    "biometric_public_key_pem": pub_pem,
                },
            )
            self.assertEqual(enr.status_code, 200, enr.text)
            self.assertEqual(enr.json()["user"]["level"], 5)

            # Without L5 session, enrolling another user is denied
            denied_enr = self.client.post(
                "/api/phone/auth/enroll",
                headers=hdr,
                files={"file": ("g.wav", stranger_wav, "audio/wav")},
                data={"name": "Guest", "level": "1"},
            )
            self.assertEqual(denied_enr.status_code, 403)

            # 3 failed voice login attempts -> returns challenge for biometric fallback
            challenge = ""
            for attempt in (1, 2, 3):
                r = self.client.post(
                    "/api/phone/auth/voice-login",
                    headers=hdr,
                    files={"file": ("bad.wav", stranger_wav, "audio/wav")},
                )
                self.assertEqual(r.status_code, 401, r.text)
                if attempt < 3:
                    self.assertFalse(r.json().get("fallback_required"))
                else:
                    self.assertTrue(r.json().get("fallback_required"))
                    challenge = r.json()["challenge"]
            self.assertTrue(bool(challenge))

            # Sign challenge with EC P-256 key (simulating Android Keystore BiometricPrompt)
            sig_b64 = base64.b64encode(
                priv.sign(challenge.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
            ).decode("ascii")
            fb = self.client.post(
                "/api/phone/auth/biometric-fallback",
                headers=hdr,
                json={"user_id": enr.json()["user"]["user_id"], "challenge": challenge, "signature_b64": sig_b64},
            )
            self.assertEqual(fb.status_code, 200, fb.text)
            sess_tok = fb.json()["session_token"]
            self.assertEqual(fb.json()["session"]["level"], 5)

            auth_hdr = {**hdr, "X-Jarvis-Session": sess_tok}

            # Continuous speaker verification rejects stranger voice on /api/phone/command
            bad_cmd = self.client.post(
                "/api/phone/command",
                headers=auth_hdr,
                json={"text": "abrir arquivos", "voice_audio_b64": base64.b64encode(stranger_wav).decode("ascii")},
            )
            self.assertEqual(bad_cmd.status_code, 403)

            # Matching speaker passes
            ok_cmd = self.client.post(
                "/api/phone/command",
                headers=auth_hdr,
                json={"text": "status", "voice_audio_b64": base64.b64encode(owner_wav).decode("ascii")},
            )
            self.assertEqual(ok_cmd.status_code, 200, ok_cmd.text)

            # Audit log contains recorded events
            aud = self.client.get("/api/phone/auth/audit", headers=auth_hdr)
            self.assertEqual(aud.status_code, 200)
            self.assertGreaterEqual(len(aud.json()["entries"]), 1)

            # Per-user BYOK API key endpoint
            with mock.patch.object(security_gate, "USER_KEYS_FILE", tmp / "config" / "user_api_keys.json"):
                k_save = self.client.post(
                    "/api/phone/auth/api-key",
                    headers=auth_hdr,
                    json={"gemini_api_key": "AIzaTestByokKeyFromPhone12345"},
                )
                self.assertEqual(k_save.status_code, 200, k_save.text)
                self.assertTrue(k_save.json()["has_api_key"])
                self.assertEqual(k_save.json()["api_key_source"], "byok")
                self.assertNotIn("AIzaTestByokKeyFromPhone12345", k_save.text)

                raw_store = (tmp / "config" / "user_api_keys.json").read_text(encoding="utf-8")
                self.assertNotIn("AIzaTestByokKeyFromPhone12345", raw_store)

                k_del = self.client.post(
                    "/api/phone/auth/api-key",
                    headers=auth_hdr,
                    json={"delete": True},
                )
                self.assertEqual(k_del.status_code, 200)
                self.assertFalse(k_del.json()["has_api_key"])

            # Manual lock ends session
            lk = self.client.post("/api/phone/auth/lock", headers=auth_hdr)
            self.assertEqual(lk.status_code, 200)
            st = self.client.get("/api/phone/auth/session", headers=auth_hdr)
            self.assertFalse(st.json()["authenticated"])


if __name__ == "__main__":
    unittest.main()
