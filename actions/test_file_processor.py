import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions import file_processor


class MinerUIntegrationTests(unittest.TestCase):
    def test_missing_optional_cli_reports_setup_instructions(self):
        with patch.dict(os.environ, {"JARVIS_MINERU_KIT": ""}), \
                patch.object(file_processor.shutil, "which", return_value=None):
            result = file_processor._process_with_mineru(Path("scan.pdf"))
        self.assertIn("MinerU is not installed", result)
        self.assertIn("3.11", result)

    def test_parser_runs_locally_and_saves_markdown(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "report.pdf"
            source.write_bytes(b"pdf")

            def parse(command, **_kwargs):
                Path(command[4]).write_text("# Parsed locally", encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch.dict(os.environ, {"JARVIS_MINERU_KIT": ""}), \
                    patch.object(file_processor.shutil, "which",
                                 return_value="mineru-kit"), \
                    patch.object(file_processor.subprocess, "run", side_effect=parse) as run:
                result = file_processor._process_with_mineru(source)

            self.assertTrue((Path(temp_dir) / "report_mineru.md").is_file())
            self.assertIn("parsed the document locally", result)
            self.assertEqual(run.call_args.args[0][1:2], ["parse"])
            self.assertIn("--tier", run.call_args.args[0])

    def test_parser_does_not_overwrite_existing_markdown(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "report.pdf"
            source.write_bytes(b"pdf")
            output = Path(temp_dir) / "report_mineru.md"
            output.write_text("keep", encoding="utf-8")

            with patch.dict(os.environ, {"JARVIS_MINERU_KIT": ""}), \
                    patch.object(file_processor.shutil, "which",
                                 return_value="mineru-kit"), \
                    patch.object(file_processor.subprocess, "run") as run:
                result = file_processor._process_with_mineru(source)

            self.assertIn("already exists", result)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
