import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memory import agent_memory


ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(importlib.util.find_spec("PyQt6"), "PyQt6 is not installed")
class AgentMemoryOverlayTests(unittest.TestCase):
    def test_agent_note_is_visible_as_plain_text_and_can_be_deleted(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QLabel
        from gui.overlays import MemoryOverlay

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            with patch.object(agent_memory, "DB_PATH", Path(folder) / "memory.sqlite3"), \
                    patch("memory.memory_manager.all_entries_for_ui", return_value=[]), \
                    patch("memory.memory_manager.memory_links_for_ui", return_value=[]):
                agent_memory.remember("alice", "project", "<b>note</b>")
                overlay = MemoryOverlay()
                labels = overlay.findChildren(QLabel)
                note = next(label for label in labels if "<b>note</b>" in label.text())
                self.assertIn("alice / project", note.text())
                self.assertEqual(note.textFormat(), Qt.TextFormat.PlainText)
                overlay._forget_agent("alice", "project")
                self.assertEqual(agent_memory.entries("alice"), [])
                app.processEvents()
                overlay.close()
