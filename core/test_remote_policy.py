import re
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import remote_policy

TASK = {"origin": "telegram", "agent": "secretary",
        "telegram_user_id": 123, "telegram_chat_id": 123}
PRINCIPAL = ("telegram", 123, 123)


class RemotePolicyTests(unittest.TestCase):
    def setUp(self):
        self.prompts = []
        self.ready = threading.Event()
        self.allowed = True

        def send(principal, prompt):
            self.prompts.append((principal, prompt))
            self.ready.set()
            return True

        self.send = send
        remote_policy.register_sender("telegram", send, lambda p: self.allowed and p == PRINCIPAL)
        self.addCleanup(remote_policy.unregister_sender, "telegram", send)
        self.settings = patch("core.agent_controls.load_api_keys", return_value={})
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def test_only_explicit_safe_tools_run_without_approval(self):
        self.assertTrue(remote_policy.authorize(TASK, "fetch_page", {"url": "https://example.com"}))
        self.assertTrue(remote_policy.authorize(TASK, "notes", {"action": "read"}))
        self.assertFalse(remote_policy.authorize(TASK, "recall_memory", {}))
        self.assertFalse(remote_policy.authorize(TASK, "recall_agent_memory", {}))
        self.assertFalse(remote_policy.authorize(TASK, "python_coder", {"code": "print(1)"}))
        self.assertFalse(remote_policy.authorize(TASK, "shell", {"command": "ls"}))
        self.assertFalse(remote_policy.authorize(TASK, "file_processor",
                                                 {"action": "extract_text", "file_path": "x"}))
        self.assertFalse(remote_policy.authorize(TASK, "write_file", {"content": "x" * 3000}))
        self.assertEqual(self.prompts, [])

    def test_exact_origin_single_use_approval_and_full_payload(self):
        result = []
        args = {"path": "important.txt", "content": "complete payload"}
        worker = threading.Thread(target=lambda: result.append(
            remote_policy.authorize(TASK, "write_file", args)))
        worker.start()
        self.assertTrue(self.ready.wait(2))
        principal, prompt = self.prompts[0]
        self.assertEqual(principal, PRINCIPAL)
        self.assertIn('"content":"complete payload"', prompt)
        code = re.search(r"/approve ([0-9a-f]{16})", prompt).group(1)
        self.assertFalse(remote_policy.approve(("telegram", 124, 124), code))
        self.assertFalse(remote_policy.approve(("telegram", 123, -1), code))
        self.assertTrue(remote_policy.approve(PRINCIPAL, code))
        self.assertFalse(remote_policy.approve(PRINCIPAL, code))
        worker.join(2)
        self.assertEqual(result, [True])

    def test_revocation_after_prompt_blocks_execution(self):
        result = []
        worker = threading.Thread(target=lambda: result.append(
            remote_policy.authorize(TASK, "write_file", {"path": "report"})))
        worker.start()
        self.assertTrue(self.ready.wait(2))
        code = re.search(r"/approve ([0-9a-f]{16})", self.prompts[0][1]).group(1)
        self.allowed = False
        self.assertTrue(remote_policy.approve(PRINCIPAL, code))
        worker.join(2)
        self.assertEqual(result, [False])

    def test_agent_hearing_revocation_after_prompt_blocks_execution(self):
        state = {"enabled": True, "hearing": True}
        result = []
        with patch("core.agent_controls.settings", side_effect=lambda _name: dict(state)):
            worker = threading.Thread(target=lambda: result.append(
                remote_policy.authorize(TASK, "write_file", {"path": "report"})))
            worker.start()
            self.assertTrue(self.ready.wait(2))
            code = re.search(r"/approve ([0-9a-f]{16})", self.prompts[0][1]).group(1)
            state["hearing"] = False
            self.assertTrue(remote_policy.approve(PRINCIPAL, code))
            worker.join(2)
        self.assertEqual(result, [False])

    def test_no_channel_or_group_principal_fails_closed(self):
        self.assertFalse(remote_policy.authorize({**TASK, "telegram_chat_id": -123},
                                                 "fetch_page", {}))
        self.allowed = False
        self.assertFalse(remote_policy.authorize(TASK, "fetch_page", {}))

    def test_cancelled_wait_and_revoked_agent_never_execute(self):
        stopped = threading.Event()
        result = []
        worker = threading.Thread(target=lambda: result.append(
            remote_policy.authorize(TASK, "write_file", {"content": "data"},
                                    cancelled=stopped.is_set)))
        worker.start()
        self.assertTrue(self.ready.wait(2))
        stopped.set()
        worker.join(2)
        self.assertEqual(result, [False])
        code = re.search(r"/approve ([0-9a-f]{16})", self.prompts[0][1]).group(1)
        self.assertFalse(remote_policy.approve(PRINCIPAL, code))

    def test_approval_is_bound_to_unchanged_complete_payload(self):
        args = {"path": "report", "content": "original"}
        result = []
        worker = threading.Thread(target=lambda: result.append(
            remote_policy.authorize(TASK, "write_file", args)))
        worker.start()
        self.assertTrue(self.ready.wait(2))
        code = re.search(r"/approve ([0-9a-f]{16})", self.prompts[0][1]).group(1)
        args["content"] = "changed"
        self.assertTrue(remote_policy.approve(PRINCIPAL, code))
        worker.join(2)
        self.assertEqual(result, [False])

    def test_long_payload_is_shown_in_full_before_approval(self):
        final = threading.Event()
        prompts = []

        def send(principal, text):
            prompts.append(text)
            if "/approve " in text:
                final.set()
            return True

        remote_policy.register_sender("telegram", send, lambda p: p == PRINCIPAL)
        self.addCleanup(remote_policy.unregister_sender, "telegram", send)
        args = {"path": "report", "content": "A" * 1500}
        result = []
        worker = threading.Thread(target=lambda: result.append(
            remote_policy.authorize(TASK, "write_file", args)))
        worker.start()
        self.assertTrue(final.wait(2))
        self.assertEqual(len(prompts), 3)
        rendered = "".join(p.split(":\n", 1)[1].split("\nApprove all parts", 1)[0]
                           for p in prompts)
        self.assertEqual(json.loads(rendered), {"tool": "write_file", "arguments": args})
        code = re.search(r"/approve ([0-9a-f]{16})", prompts[-1]).group(1)
        self.assertTrue(remote_policy.approve(PRINCIPAL, code))
        worker.join(2)
        self.assertEqual(result, [True])

    def test_calculator_requires_approval_after_untrusted_content(self):
        self.assertTrue(remote_policy.authorize(TASK, "remote_open_calculator", {}, tainted=False))
        self.assertFalse(remote_policy.authorize(TASK, "remote_open_calculator",
                                                 {"app_name": "terminal"}, tainted=False))
        result = []
        worker = threading.Thread(target=lambda: result.append(
            remote_policy.authorize(TASK, "remote_open_calculator", {}, tainted=True)))
        worker.start()
        self.assertTrue(self.ready.wait(2))
        self.assertIn('"tool":"remote_open_calculator"', self.prompts[-1][1])
        code = re.search(r"/approve ([0-9a-f]{16})", self.prompts[-1][1]).group(1)
        self.assertTrue(remote_policy.approve(PRINCIPAL, code))
        worker.join(2)
        self.assertEqual(result, [True])

    def test_gate_is_inside_task_tool_execution_and_composes_with_memory_latch(self):
        from core.tasks.tools import TaskTools
        tools = TaskTools.__new__(TaskTools)
        tools._lock = threading.RLock()
        tools._remote_task = TASK
        tools._remote_tainted = False
        tools._cancelled = lambda: False
        tools._memory_locked = False
        tools.workdir = Path("test-workdir")
        tools.names = ["write_file", "fetch_page"]
        tools._refresh_policy = Mock()
        tools._write = Mock(return_value="written")
        tools._fetch = Mock(return_value="fetched")
        with patch("core.remote_policy.authorize", return_value=False) as authorize:
            self.assertIn("not approved", tools.execute("write_file", {"content": "x"}))
            authorize.assert_called_once()
            tools._write.assert_not_called()
        with patch("core.remote_policy.authorize", return_value=True):
            self.assertEqual(tools.execute("write_file", {"content": "x"}), "written")
            tools._memory_locked = True
            self.assertIn("disabled after a memory read", tools.execute("fetch_page", {}))
            tools._fetch.assert_not_called()

    def test_remote_tools_are_constrained_and_web_taints_later_action(self):
        from core.tasks.tools import TaskTools
        tools = TaskTools.__new__(TaskTools)
        tools._lock = threading.RLock()
        tools._remote_task = TASK
        tools._remote_tainted = False
        tools._cancelled = lambda: False
        tools._memory_locked = False
        tools.workdir = Path("test-workdir")
        tools.names = ["fetch_page", "remote_open_calculator", "remote_system_status"]
        tools._refresh_policy = Mock()
        tools._fetch = Mock(return_value="untrusted page")
        with patch("actions.open_app.open_app", return_value="opened") as opener:
            self.assertEqual(tools.execute("remote_open_calculator", {}), "opened")
            opener.assert_called_once_with({"app_name": "calculator"})
            self.assertEqual(tools.execute("fetch_page", {"url": "https://example.com"}),
                             "untrusted page")
            result = []
            worker = threading.Thread(target=lambda: result.append(
                tools.execute("remote_open_calculator", {})))
            worker.start()
            self.assertTrue(self.ready.wait(2))
            opener.assert_called_once()
            code = re.search(r"/approve ([0-9a-f]{16})", self.prompts[-1][1]).group(1)
            self.assertTrue(remote_policy.approve(PRINCIPAL, code))
            worker.join(2)
            self.assertEqual(result, ["opened"])
            self.assertEqual(opener.call_count, 2)

    def test_phone_reply_requires_approval_and_respects_memory_latch(self):
        from core.tasks.tools import TaskTools
        tools = TaskTools.__new__(TaskTools)
        tools._lock = threading.RLock()
        tools._remote_task = TASK
        tools._remote_tainted = False
        tools._cancelled = lambda: False
        tools._memory_locked = False
        tools.names = ["remote_reply"]
        tools._refresh_policy = Mock()
        result = []
        worker = threading.Thread(target=lambda: result.append(
            tools.execute("remote_reply", {"text": "hello"})))
        worker.start()
        self.assertTrue(self.ready.wait(2))
        self.assertEqual(len(self.prompts), 1)
        self.assertIn('"recipient":"123"', self.prompts[0][1])
        code = re.search(r"/approve ([0-9a-f]{16})", self.prompts[0][1]).group(1)
        self.assertTrue(remote_policy.approve(PRINCIPAL, code))
        worker.join(2)
        self.assertEqual(self.prompts[-1], (PRINCIPAL, "hello"))
        self.assertIn("status=unverified", result[0])
        tools._memory_locked = True
        self.assertIn("disabled after a memory read",
                      tools.execute("remote_reply", {"text": "secret"}))
        self.assertEqual(len(self.prompts), 2)

    def test_output_search_skips_hidden_secrets_and_symlinks(self):
        from core.tasks.tools import TaskTools
        tools = TaskTools.__new__(TaskTools)
        tools.workdir = Path("test-workdir")
        listing = [("test-workdir/files", [".hidden", "session-cache", "normal"],
                    ["report.txt", "api_keys.json", "password.txt", "link"])]
        with patch.object(Path, "is_dir", return_value=True), \
             patch.object(Path, "is_symlink", autospec=True,
                          side_effect=lambda path: path.name == "link"), \
             patch("core.tasks.tools.os.walk", return_value=iter(listing)):
            result = tools._search_outputs({"query": "report"})
            self.assertIn("report.txt", result)
            self.assertEqual(listing[0][1], ["normal"])
