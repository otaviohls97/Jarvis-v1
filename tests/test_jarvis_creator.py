"""Unit & integration tests for Jarvis Creator and simultaneous LWW memory merge."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from core import jarvis_creator, phone_link, security_gate
from dashboard import phone_api, server as dash_server
from memory import memory_manager, memory_merge


class MemoryMergeTests(unittest.TestCase):
    def test_lww_merge_preserves_both_sides_and_picks_newer_timestamp(self):
        pc_mem = {
            "identity": {"name": {"value": "Otavio", "updated": "2026-12-30T10:00:00"}},
            "projects": {"jarvis": {"value": "v1 pc", "updated": "2026-12-30T10:00:00"}},
            "notes": {"pc_only": {"value": "from pc", "updated": "2026-12-30T09:00:00"}},
        }
        creator_mem = {
            "projects": {"jarvis": {"value": "v1 creator newer", "updated": "2026-12-30T11:30:00"}},
            "notes": {"creator_only": {"value": "from creator", "updated": "2026-12-30T11:00:00"}},
            "sessions": [{"date": "2026-12-30", "summary": "Synced session"}],
        }
        merged, stats = memory_merge.merge_memory_dicts(pc_mem, creator_mem)
        self.assertEqual(merged["identity"]["name"]["value"], "Otavio")
        self.assertEqual(merged["notes"]["pc_only"]["value"], "from pc")
        self.assertEqual(merged["notes"]["creator_only"]["value"], "from creator")
        self.assertEqual(merged["projects"]["jarvis"]["value"], "v1 creator newer")
        self.assertEqual(stats["added_from_remote"], 1)
        self.assertEqual(stats["updated_from_remote"], 1)
        self.assertEqual(stats["merged_sessions"], 1)

    def test_event_and_task_merge_deduplication(self):
        ev = memory_merge.merge_event_lists(
            [{"id": "e1", "text": "one", "timestamp": "2026-12-30T10:00:00"}],
            [
                {"id": "e1", "text": "one", "timestamp": "2026-12-30T10:00:00"},
                {"id": "e2", "text": "two", "timestamp": "2026-12-30T12:00:00"},
            ],
        )
        self.assertEqual([e["id"] for e in ev], ["e2", "e1"])

        tasks = memory_merge.merge_task_lists(
            [{"id": "t1", "title": "old", "status": "running", "updated": "2026-12-30T10:00:00"}],
            [{"id": "t1", "title": "new", "status": "done", "updated": "2026-12-30T12:00:00"}],
        )
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "done")


class JarvisCreatorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._patches = [
            mock.patch.object(memory_manager, "MEMORY_PATH", self.tmp / "long_term.json"),
            mock.patch.object(memory_manager, "_sync_associative_memory", return_value=None),
            mock.patch.object(security_gate, "AUDIT_LOG_FILE", self.tmp / "audit.jsonl"),
            mock.patch.object(phone_link, "KEY_FILE", self.tmp / "phone.key"),
            mock.patch.object(phone_link, "PORT_FILE", self.tmp / "phone.port"),
            mock.patch.object(phone_api, "MOBILE_EVENTS_FILE", self.tmp / "events.json"),
            mock.patch.object(phone_api, "MOBILE_TASKS_FILE", self.tmp / "tasks.json"),
            mock.patch.object(dash_server, "UPLOADS_DIR", self.tmp / "uploads"),
        ]
        (self.tmp / "uploads").mkdir(parents=True, exist_ok=True)
        for p in self._patches:
            p.start()
        security_gate.clear_all_sessions()

    def tearDown(self):
        security_gate.clear_all_sessions()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_creator_uses_gemma_and_has_full_level_5_parity(self):
        creator = jarvis_creator.JarvisCreator(
            memory_file=self.tmp / "creator_mem.json",
            events_file=self.tmp / "creator_events.json",
            tasks_file=self.tmp / "creator_tasks.json",
        )
        st = creator.status()
        self.assertEqual(st["backend"], "gemma")
        self.assertEqual(st["gemma_model"], "gemma-4-E4B-it-Q4_K_M")
        self.assertEqual(st["level"], 5)

        cmds = jarvis_creator.list_available_commands()
        self.assertTrue(len(cmds) > 0)
        self.assertTrue(all(c["allowed_for_creator"] for c in cmds))
        self.assertTrue(creator.authorize_command("secretstore").allowed)
        self.assertTrue(creator.authorize_command("file_controller").allowed)
        self.assertTrue(creator.authorize_command("team_runner").allowed)

        reply = creator.ask_gemma(
            "Oi",
            llm_fn=lambda prompt, *, system, model: f"gemma:{model}:{prompt}",
        )
        self.assertEqual(reply, "gemma:gemma-4-E4B-it-Q4_K_M:Oi")

    def test_simultaneous_local_and_http_creator_sync(self):
        # PC writes one fact
        memory_manager.save_memory({
            "identity": {},
            "preferences": {"theme": {"value": "indigo", "updated": "2026-12-30T10:00:00"}},
            "projects": {},
            "relationships": {},
            "wishes": {},
            "notes": {"from_pc": {"value": "pc note", "updated": "2026-12-30T10:00:00"}},
        })

        creator = jarvis_creator.JarvisCreator(
            memory_file=self.tmp / "creator_mem.json",
            events_file=self.tmp / "creator_events.json",
            tasks_file=self.tmp / "creator_tasks.json",
        )
        creator.remember("notes", "from_creator", "creator note", updated="2026-12-30T10:05:00")
        creator.remember("preferences", "theme", "cyan", updated="2026-12-30T11:00:00")

        # Simultaneous direct merge
        res = creator.sync_with_local_pc()
        self.assertTrue(res["ok"])
        self.assertEqual(creator.load_memory()["notes"]["from_pc"]["value"], "pc note")
        self.assertEqual(memory_manager.load_memory()["notes"]["from_creator"]["value"], "creator note")
        self.assertEqual(memory_manager.load_memory()["preferences"]["theme"]["value"], "cyan")

        # Remote HTTP endpoint /api/creator/sync
        srv = dash_server.DashboardServer()
        srv._command_queue = asyncio.Queue()
        client = TestClient(srv._build_app(), base_url="http://127.0.0.1:8000")

        # Rejects unauthenticated
        self.assertEqual(client.post("/api/creator/sync", json={"memory": {}}).status_code, 401)

        key = phone_link.pair()
        hdr = {"X-Jarvis-Phone": key}
        resp = client.post(
            "/api/creator/sync",
            headers=hdr,
            json={
                "memory": {
                    "notes": {
                        "http_note": {"value": "via http", "updated": "2026-12-30T12:00:00"},
                        "leak": {"value": "sk-1234567890abcdefghijklmnop", "updated": "2026-12-30T12:00:00"},
                    }
                },
                "events": [{"id": "ce1", "text": "Creator event", "timestamp": "2026-12-30T12:00:00"}],
                "tasks": [{"id": "ct1", "title": "Creator task", "status": "done", "updated": "2026-12-30T12:00:00"}],
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["ok"])
        # Secret pattern filtered out before merging
        self.assertNotIn("leak", body["merged_memory"]["notes"])
        self.assertEqual(body["merged_memory"]["notes"]["http_note"]["value"], "via http")
        self.assertEqual(body["merged_memory"]["notes"]["from_pc"]["value"], "pc note")
        self.assertEqual(body["events"][0]["id"], "ce1")
        self.assertEqual(body["tasks"][0]["id"], "ct1")


if __name__ == "__main__":
    unittest.main()
