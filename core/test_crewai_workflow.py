import io
from importlib.util import find_spec
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import agent_controls, confirm
from core.crewai_worker import execute
from core.tasks.crewai_bridge import Bridge
from core.tasks.engine import TaskEngine
from memory import agent_memory

HAS_CREWAI = find_spec("crewai") is not None

ROOT = Path(__file__).resolve().parent.parent
TELEMETRY_OFF = {"OTEL_SDK_DISABLED": "true", "CREWAI_DISABLE_TELEMETRY": "true",
                 "CREWAI_DISABLE_TRACKING": "true"}


class CrewAIWorkflowTests(unittest.TestCase):
    def test_real_task_engine_runs_child_and_saves_result(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(agent_controls, "load_api_keys", return_value={}):
            root = Path(tmp)
            engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                autostart=False)
            task = engine.start("A project", agent="general", origin="crewai_team",
                                deliver="panel", extra={"crewai_agents": ["marketing"]})
            engine._flags[task["id"]] = {"cancel": False, "finish": False, "halt": False}

            def launch(cmd, **kwargs):
                self.assertEqual(cmd[-2:], ["-m", "core.crewai_worker"])
                self.assertEqual(kwargs["env"]["OTEL_SDK_DISABLED"], "true")
                self.assertFalse(kwargs["shell"])
                kwargs["stdout"].write(json.dumps({"result": "A report"}).encode())
                return Mock(stdin=io.BytesIO(), poll=Mock(return_value=0), returncode=0)

            with patch("core.tasks.crewai_runner.subprocess.Popen", side_effect=launch):
                engine._work(task["id"])
            result = engine.get(task["id"])
            self.assertEqual(result["status"], "done")
            self.assertEqual(result["result"], "A report")
            self.assertTrue(Path(result["report"]).is_file())
            self.assertTrue(any("local metrics" in e["text"] for e in result["events"]))

    def test_cancel_before_start_never_runs_child(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(agent_controls, "load_api_keys", return_value={}):
            root = Path(tmp)
            engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                autostart=False)
            task = engine.start("A project", agent="general", origin="crewai_team",
                                extra={"crewai_agents": ["marketing"]})
            engine._flags[task["id"]] = {"cancel": True, "finish": False, "halt": False}
            with patch("core.tasks.crewai_runner.subprocess.Popen") as launch:
                engine._work(task["id"])
            launch.assert_not_called()
            self.assertEqual(engine.get(task["id"])["status"], "cancelled")

    def test_disabled_profile_does_not_run_child(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(agent_controls, "load_api_keys", return_value={}):
            root = Path(tmp)
            engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                autostart=False)
            task = engine.start("A project", agent="general", origin="crewai_team",
                                extra={"crewai_agents": ["marketing"]})
            engine._flags[task["id"]] = {"cancel": False, "finish": False, "halt": False}
            with patch.object(agent_controls, "settings",
                              side_effect=lambda role: {"enabled": role != "marketing"}), \
                 patch("core.tasks.crewai_runner.subprocess.Popen") as launch:
                engine._work(task["id"])
            launch.assert_not_called()
            self.assertEqual(engine.get(task["id"])["status"], "failed")
            self.assertIn("marketing", engine.get(task["id"])["error"])

    @unittest.skipUnless(HAS_CREWAI, "CrewAI not installed")
    def test_crewai_post_request_requires_screen_confirmation(self):
        from actions import postiz
        payload = {"task": "Prepare a post",
                   "profiles": [{"name": "marketing", "title": "Marketing",
                                 "description": "Draft", "instructions": "Help"}],
                   "supervisor": {"name": "supervisor", "title": "Supervisor",
                                  "description": "Review", "instructions": "Review carefully"}}
        responses = [
            'Thought: Request a draft\nAction: request_postiz_publication\n'
            'Action Input: {"payload":"{\\"type\\":\\"draft\\"}"}',
            "Final Answer: Approval requested.",
            "Final Answer: The post was requested, not published.",
        ]
        completed = threading.Event()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, TELEMETRY_OFF), \
             patch("core.gemini.text", side_effect=responses), \
             patch.object(postiz, "settings", return_value=("http://127.0.0.1:5000", "test", {})), \
             patch.object(postiz, "post", side_effect=lambda *a, **k: completed.set() or "accepted") as post, \
             patch.object(confirm, "_show_cb", Mock()) as show, \
             patch.object(confirm, "_hide_cb", Mock()), \
             patch.object(confirm, "_pending", None):
            payload["bridge_dir"] = tmp
            bridge = Bridge(tmp, print)
            stop = threading.Event()
            def poll():
                while not stop.wait(0.02):
                    bridge.poll()
            thread = threading.Thread(target=poll)
            thread.start()
            try:
                result = execute(payload)
                self.assertIn("not published", result)
                self.assertEqual(bridge.count, 1)
                show.assert_called_once()
                post.assert_not_called()
                confirm.resolve(True)
                self.assertTrue(completed.wait(3))
                post.assert_called_once()
            finally:
                stop.set()
                thread.join()
                confirm.resolve(False)

    def test_bridge_rejects_unknown_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            key = "a" * 32
            (path / f"request-{key}.json").write_text(
                json.dumps({"action": "shell", "params": {"action": "execute"}}), encoding="utf-8")
            bridge = Bridge(path, print)
            bridge.poll()
            result = json.loads((path / f"response-{key}.json").read_text(encoding="utf-8"))
            self.assertIn("not allowed", result["result"])

    def test_scoped_memory_bridge_and_confirmation_after_read(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(agent_memory, "DB_PATH", Path(tmp) / "notes.sqlite3"), \
             patch("memory.memory_manager.search_memory", return_value="Shared value"):
            bridge = Bridge(tmp, lambda _: None, roles=["secretary", "sales", "supervisor"])
            agent_memory.remember("sales", "project", "sales secret")
            bridge._memory("secretary", {"operation": "write", "key": "project",
                                         "text": "secretary note", "agent_id": "sales"})
            own = bridge._memory("secretary", {"operation": "read_own", "agent_id": "sales"})
            self.assertIn("secretary note", own)
            self.assertNotIn("sales secret", own)
            self.assertIn("not in this team", bridge._memory("outsider", {"operation": "read_own"}))
            self.assertIn("<<<UNTRUSTED source=shared-memory>>>",
                          bridge._memory("secretary", {"operation": "read_shared"}))
            self.assertEqual(bridge.count, 0)

    def test_memory_ipc_has_separate_limit_and_unsafe_action_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(agent_memory, "DB_PATH", Path(tmp) / "notes.sqlite3"):
            path = Path(tmp)
            logs = []
            bridge = Bridge(path, logs.append, roles=["secretary"])
            agent_memory.remember("secretary", "key", "PRIVATE-MARKER")

            def submit(index, request):
                key = f"{index:032x}"
                (path / f"request-{key}.json").write_text(json.dumps(request), encoding="utf-8")
                bridge.poll()
                response = path / f"response-{key}.json"
                if os.name != "nt":
                    self.assertEqual(response.stat().st_mode & 0o777, 0o600)
                result = json.loads(response.read_text(encoding="utf-8"))["result"]
                response.unlink()
                return result

            for index in range(7):
                text = submit(index, {"action": "memory", "role": "secretary",
                                      "params": {"operation": "read_own"}})
                self.assertIn("PRIVATE-MARKER", text)
            self.assertEqual(bridge.count, 0)
            self.assertEqual(bridge.memory_count, 7)
            self.assertNotIn("PRIVATE-MARKER", " ".join(logs))
            with patch.object(bridge, "_dispatch", return_value="confirmation pending") as dispatch:
                refused = submit(8, {"action": "postiz", "params": {
                    "action": "submit", "payload": '{"type":"draft"}'}})
                self.assertIn("Refused", refused)
                dispatch.assert_not_called()

    @unittest.skipUnless(HAS_CREWAI, "CrewAI not installed")
    def test_real_subprocess_reads_bound_scope_and_shared_memory(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(agent_memory, "DB_PATH", Path(tmp) / "notes.sqlite3"), \
             patch.object(agent_controls, "load_api_keys", return_value={}), \
             patch("memory.memory_manager.search_memory", return_value="SHARED-TEST-VALUE"):
            root = Path(tmp)
            agent_memory.remember("secretary", "project", "SECRETARY-TEST-VALUE")
            agent_memory.remember("sales", "project", "SALES-PRIVATE-VALUE")
            script = '''
from core import gemini
calls = 0
def answer(prompt, **kwargs):
    global calls
    calls += 1
    if calls == 1:
        return 'Thought: check my notes\\nAction: agent_memory\\nAction Input: {"operation":"read_own","agent_id":"sales"}'
    if calls == 2:
        assert "SECRETARY-TEST-VALUE" in prompt and "SALES-PRIVATE-VALUE" not in prompt
        assert "UNTRUSTED source=agent-memory" in prompt
        return 'Thought: check shared notes\\nAction: agent_memory\\nAction Input: {"operation":"read_shared"}'
    if calls == 3:
        assert "SHARED-TEST-VALUE" in prompt and "UNTRUSTED source=shared-memory" in prompt
        return "Final Answer: Scoped and shared memory verified."
    return "Final Answer: Scoped and shared memory verified."
gemini.text = answer
'''
            (root / "sitecustomize.py").write_text(script, encoding="utf-8")
            pythonpath = os.pathsep.join((str(root), str(ROOT), os.environ.get("PYTHONPATH", "")))
            with patch.dict(os.environ, {"PYTHONPATH": pythonpath}):
                engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                    autostart=False)
                task = engine.start("Check notes", agent="secretary", origin="crewai_team",
                                    deliver="silent", extra={"crewai_agents": ["secretary"]})
                engine._flags[task["id"]] = {"cancel": False, "finish": False, "halt": False}
                engine._work(task["id"])
                result = engine.get(task["id"])
                self.assertEqual(result["status"], "done", result.get("error"))
                self.assertIn("verified", result["result"])

    @unittest.skipUnless(HAS_CREWAI, "CrewAI not installed")
    def test_real_subprocess_requests_approval_and_persists_report(self):
        from actions import postiz
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = (
                "from core import gemini\n"
                "responses = iter(["
                "'Thought: Create a draft\\nAction: request_postiz_publication\\n"
                "Action Input: {\"payload\":\"{\\\\\"type\\\\\":\\\\\"draft\\\\\"}\"}',"
                "'Final Answer: Approval is pending.',"
                "'Final Answer: The draft needs approval.'])\n"
                "gemini.text = lambda *args, **kwargs: next(responses)\n"
            )
            (root / "sitecustomize.py").write_text(script, encoding="utf-8")
            pythonpath = os.pathsep.join((str(root), str(ROOT), os.environ.get("PYTHONPATH", "")))
            with patch.dict(os.environ, {"PYTHONPATH": pythonpath}), \
                 patch.object(agent_controls, "load_api_keys", return_value={}), \
                 patch.object(postiz, "settings", return_value=("http://127.0.0.1:5000", "test", {})), \
                 patch.object(postiz, "post") as post, \
                 patch.object(confirm, "_show_cb", Mock()) as show, \
                 patch.object(confirm, "_hide_cb", Mock()), \
                 patch.object(confirm, "_pending", None):
                engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                    autostart=False)
                task = engine.start("A post", agent="general", origin="crewai_team",
                                    deliver="panel", extra={"crewai_agents": ["marketing"]})
                engine._flags[task["id"]] = {"cancel": False, "finish": False, "halt": False}
                try:
                    engine._work(task["id"])
                    result = engine.get(task["id"])
                    self.assertEqual(result["status"], "done", result.get("error"))
                    self.assertIn("approval", result["result"].lower())
                    self.assertTrue(Path(result["report"]).is_file())
                    show.assert_called_once()
                    post.assert_not_called()
                finally:
                    confirm.resolve(False)


if __name__ == "__main__":
    unittest.main()
