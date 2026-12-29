import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core import python_coder as coder


class PythonCoderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd()
        self.path = self.root / "python_coder_test_fixture.py"
        if self.path.exists():
            self.fail("fixture already exists")
        self.path.write_text("x = 1\n", encoding="utf-8")
        self.controls = patch("core.agent_controls.settings", return_value={"enabled": True})
        self.controls.start()
        self.addCleanup(self.controls.stop)
        self.addCleanup(self.path.unlink, missing_ok=True)

    def test_rejects_sensitive_and_escaping_paths(self):
        for path in ("../outside.py", ".env", ".hidden/code.py", "config/api_keys.json", "secrets.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                coder._read(self.root, path)

    def test_proposal_and_explicit_apply(self):
        class Message:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Agent:
            def __init__(self, tools, model, **kwargs):
                assert not tools and kwargs["add_base_tools"] is False
                self.model = model
            def run(self, task):
                msg = self.model.generate([])
                return msg.tool_calls[0].function.arguments["answer"]
        smol = types.ModuleType("smolagents")
        smol.ToolCallingAgent = Agent
        models = types.ModuleType("smolagents.models")
        models.ChatMessage = models.ChatMessageToolCall = models.ChatMessageToolCallFunction = Message
        response = types.SimpleNamespace(text="x = 2\n")
        with patch.dict(sys.modules, {"smolagents": smol, "smolagents.models": models}), \
             patch("core.gemini.call", return_value=response) as call, \
             patch("memory.config_manager.get_coding_provider", return_value="test-model"):
            proposal = coder.propose(self.root, self.path.name, "Change x")
        self.assertIn("-x = 1", proposal.diff)
        self.assertIn("+x = 2", proposal.diff)
        self.assertEqual(self.path.read_text(), "x = 1\n")
        self.assertEqual(call.call_args.kwargs["provider"], "test-model")
        coder.apply(proposal)
        self.assertEqual(self.path.read_text(), "x = 2\n")

    def test_changed_file_is_not_overwritten(self):
        proposal = coder.Proposal(self.root, self.path.name, "x = 1\n", "x = 2\n", "diff")
        self.path.write_text("x = 3\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            coder.apply(proposal)
        self.assertEqual(self.path.read_text(), "x = 3\n")

    def test_missing_optional_dependency_is_nonfatal(self):
        with patch.dict(sys.modules, {"smolagents": None}), \
             patch("core.gemini.call") as call:
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                coder.propose(self.root, self.path.name, "change it")
            call.assert_not_called()
        self.assertEqual(self.path.read_text(), "x = 1\n")

    def test_symlink_rejected(self):
        link = self.root / "python_coder_test_symlink.py"
        if link.exists() or link.is_symlink():
            self.fail("symlink fixture already exists")
        try:
            link.symlink_to(self.path)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.addCleanup(link.unlink, missing_ok=True)
        with self.assertRaises(ValueError):
            coder._read(self.root, link.name)

    def test_hardlink_rejected(self):
        other = self.root / "python_coder_test_link.py"
        if other.exists():
            self.fail("link fixture already exists")
        try:
            other.hardlink_to(self.path)
        except OSError:
            self.skipTest("hard links unavailable")
        self.addCleanup(other.unlink, missing_ok=True)
        with self.assertRaises(ValueError):
            coder._read(self.root, self.path.name)


if __name__ == "__main__":
    unittest.main()
