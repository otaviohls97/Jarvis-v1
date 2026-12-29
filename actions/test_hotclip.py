import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions import hotclip


class HotClipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cli, self.video, self.cuts, self.subs = [
            root / name for name in ("cli.cjs", "video.mp4", "cuts.json", "subs.srt")]
        for path in (self.cli, self.video, self.cuts, self.subs):
            path.touch()
        self.out = root / "output"
        self.cfg = {"hotclip": {"cli_path": str(self.cli)}}
        self.params = {"action": "render", "video": str(self.video), "clips": str(self.cuts),
                       "subtitles": str(self.subs), "output": str(self.out)}

    def test_render_requires_approval_and_passes_paths_as_arguments(self):
        pending = {}
        def capture(**kw):
            pending.update(kw)
            return "pending"
        def run(command, **kw):
            self.assertFalse(kw["shell"])
            self.assertEqual(command[2:], ["clip", str(self.video), "--captions-only",
                             "--clips", str(self.cuts), "--subtitles", str(self.subs),
                             "--out", str(self.out)])
            self.out.mkdir()
            (self.out / "clip.mp4").touch()
            return SimpleNamespace(returncode=0)

        with patch.object(hotclip, "load_api_keys", return_value=self.cfg), \
             patch.object(hotclip.shutil, "which", return_value="/usr/bin/node"), \
             patch.object(hotclip.confirm, "pending_title", return_value=""), \
             patch.object(hotclip.confirm, "request", side_effect=capture), \
             patch.object(hotclip.subprocess, "run", side_effect=run) as execute:
            self.assertEqual(hotclip.hotclip(self.params), "pending")
            execute.assert_not_called()
            self.assertIn("status=done", pending["run"]())

    def test_rejects_missing_inputs_and_existing_output(self):
        with patch.object(hotclip, "load_api_keys", return_value=self.cfg), \
             patch.object(hotclip.shutil, "which", return_value="/usr/bin/node"), \
             patch.object(hotclip.confirm, "request") as gate:
            self.assertIn("status=failed", hotclip.hotclip({**self.params, "video": "https://example.com/a.mp4"}))
            self.out.mkdir()
            self.assertIn("status=failed", hotclip.hotclip(self.params))
            gate.assert_not_called()

    def test_reports_failure_timeout_and_missing_output(self):
        with patch.object(hotclip.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
            self.assertIn("status=failed", hotclip._execute(["node"], self.out))
        with patch.object(hotclip.subprocess, "run", side_effect=subprocess.TimeoutExpired("node", 1)):
            self.assertIn("status=unverified", hotclip._execute(["node"], self.out))
        with patch.object(hotclip.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            self.assertIn("status=unverified", hotclip._execute(["node"], self.out))


if __name__ == "__main__":
    unittest.main()
