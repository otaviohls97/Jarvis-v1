"""Desktop-only review interface for the optional Python coding agent."""
from __future__ import annotations

import threading
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from core import agent_controls, python_coder
from gui.style import btn_css


class _Signals(QObject):
    completed = pyqtSignal(object, str)


class PythonCoderPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._proposal = None
        self._busy = False
        self._signals = _Signals(self)
        self._signals.completed.connect(self._finished)
        layout = QVBoxLayout(self)
        title = QLabel("PYTHON CODER — smolagents (optional)")
        layout.addWidget(title)
        warning = QLabel("Choose one Python file and review its entire diff before applying. "
                         "The request, selected file path and full file contents are sent to your configured "
                         "coding model; cloud providers and fallback providers receive them externally. "
                         "Never select files containing secrets. No commands, commits or pushes are run.")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        self._enabled = QCheckBox("Enable Python coder")
        self._enabled.setChecked(agent_controls.settings("python_coder")["enabled"])
        self._enabled.toggled.connect(self._save_enabled)
        layout.addWidget(self._enabled)
        row = QHBoxLayout()
        self._project = QLineEdit()
        self._project.setReadOnly(True)
        self._project.setPlaceholderText("Choose a project folder")
        button = QPushButton("PROJECT…")
        button.clicked.connect(self._choose_project)
        row.addWidget(self._project, 1)
        row.addWidget(button)
        layout.addLayout(row)
        row = QHBoxLayout()
        self._file = QLineEdit()
        self._file.setReadOnly(True)
        self._file.setPlaceholderText("Choose a Python file inside the project")
        button = QPushButton("FILE…")
        button.clicked.connect(self._choose_file)
        row.addWidget(self._file, 1)
        row.addWidget(button)
        layout.addLayout(row)
        self._instruction = QPlainTextEdit()
        self._instruction.setPlaceholderText("Describe the change")
        self._instruction.setMaximumHeight(100)
        self._instruction.textChanged.connect(self._invalidate)
        layout.addWidget(self._instruction)
        self._generate = QPushButton("PROPOSE DIFF")
        self._generate.setStyleSheet(btn_css("primary"))
        self._generate.clicked.connect(self._start)
        layout.addWidget(self._generate)
        self._diff = QPlainTextEdit()
        self._diff.setReadOnly(True)
        self._diff.setPlaceholderText("The complete proposed diff appears here.")
        layout.addWidget(self._diff, 1)
        self._apply = QPushButton("APPLY REVIEWED DIFF…")
        self._apply.setEnabled(False)
        self._apply.clicked.connect(self._approve)
        layout.addWidget(self._apply)
        self._notice = QLabel("Optional install: pip install -r requirements-python-coder.txt")
        self._notice.setWordWrap(True)
        layout.addWidget(self._notice)

    def _save_enabled(self, value):
        try:
            old = agent_controls.settings("python_coder")
            agent_controls.save("python_coder", value, old["voice"], old["hearing"],
                                old["piper_voice"], old["gemini_voice"])
            if not value:
                self._invalidate()
        except (ValueError, OSError, TypeError) as exc:
            self._notice.setText(f"Could not save setting: {exc}")

    def _invalidate(self):
        self._proposal = None
        self._diff.clear()
        self._apply.setEnabled(False)

    def _choose_project(self):
        path = QFileDialog.getExistingDirectory(self, "Choose project folder")
        if path:
            self._invalidate()
            self._project.setText(path)
            self._file.clear()

    def _choose_file(self):
        if not self._project.text():
            self._notice.setText("Choose a project folder first.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose Python file", self._project.text(), "Python files (*.py)")
        if path:
            try:
                relative = str(Path(path).relative_to(Path(self._project.text())))
                python_coder._target(Path(self._project.text()), relative)
            except (ValueError, OSError) as exc:
                self._notice.setText(str(exc))
                return
            self._invalidate()
            self._file.setText(relative)

    def _start(self):
        if self._busy:
            return
        root, file, instruction = self._project.text(), self._file.text(), self._instruction.toPlainText()
        if not root or not file:
            self._notice.setText("Choose a project and Python file first.")
            return
        self._invalidate()
        self._busy = True
        self._generate.setEnabled(False)
        self._notice.setText("Generating proposal; no files will be changed.")
        def work():
            try:
                proposal = python_coder.propose(Path(root), file, instruction)
                self._signals.completed.emit((proposal, root, file, instruction), "")
            except Exception as exc:
                self._signals.completed.emit(None, str(exc))
        threading.Thread(target=work, daemon=True, name="python-coder").start()

    def _finished(self, result, error):
        self._busy = False
        self._generate.setEnabled(True)
        if error:
            self._notice.setText(f"Could not propose a change: {error}")
            return
        proposal, root, file, instruction = result
        if (root, file, instruction) != (self._project.text(), self._file.text(), self._instruction.toPlainText()) or not self._enabled.isChecked():
            self._notice.setText("Inputs changed; proposal discarded.")
            return
        self._proposal = proposal
        self._diff.setPlainText(proposal.diff)
        self._apply.setEnabled(True)
        self._notice.setText("Review the complete diff, then explicitly approve to apply.")

    def _approve(self):
        proposal = self._proposal
        if proposal is None:
            return
        answer = QMessageBox.question(self, "Apply reviewed diff?", f"Apply the displayed diff to {proposal.relative}?",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            python_coder.apply(proposal)
        except (OSError, ValueError, UnicodeError) as exc:
            self._notice.setText(f"Not applied: {exc}")
            return
        self._invalidate()
        self._notice.setText("Applied the reviewed change.")
