import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QMessageBox
from core.python_coder import Proposal
from gui.python_coder_panel import PythonCoderPanel


class PythonCoderPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        controls = patch("core.agent_controls.settings", return_value={"enabled": True})
        controls.start()
        self.addCleanup(controls.stop)
        self.panel = PythonCoderPanel()
        self.addCleanup(self.panel.close)
        self.panel._project.setText("/project")
        self.panel._file.setText("a.py")
        self.panel._instruction.setPlainText("change it")
        self.proposal = Proposal(Path("/project"), "a.py", "a\n", "b\n", "-a\n+b\n")

    def test_requires_confirmation_and_preserves_full_diff(self):
        panel = self.panel
        panel._finished((self.proposal, "/project", "a.py", "change it"), "")
        self.assertEqual(panel._diff.toPlainText(), "-a\n+b\n")
        with patch("gui.python_coder_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.No), \
             patch("core.python_coder.apply") as apply:
            panel._approve()
            apply.assert_not_called()
        with patch("gui.python_coder_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), \
             patch("core.python_coder.apply") as apply:
            panel._approve()
            apply.assert_called_once_with(self.proposal)
        self.assertFalse(panel._apply.isEnabled())

    def test_stale_inputs_discard_proposal(self):
        self.panel._instruction.setPlainText("different")
        self.panel._finished((self.proposal, "/project", "a.py", "change it"), "")
        self.assertFalse(self.panel._apply.isEnabled())
        self.assertIsNone(self.panel._proposal)


if __name__ == "__main__":
    unittest.main()
