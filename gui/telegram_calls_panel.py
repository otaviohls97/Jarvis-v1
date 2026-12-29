"""Local-only GUI controls for signing in to and managing Telegram group calls."""
from __future__ import annotations

import re
import threading
from pathlib import Path

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from core.telegram_calls import TelegramCallsError, service


class TelegramCallsPanel(QWidget):
    _result = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._service = service()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("TELEGRAM GROUP CALLS"))
        form = QFormLayout()
        self._api_id = QLineEdit()
        self._api_id.setPlaceholderText("Numeric API ID")
        self._api_hash = QLineEdit()
        self._api_hash.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_hash.setPlaceholderText("API hash (used only in this process)")
        self._phone = QLineEdit()
        self._phone.setPlaceholderText("+countrycode...")
        self._code = QLineEdit()
        self._code.setEchoMode(QLineEdit.EchoMode.Password)
        self._code.setPlaceholderText("Telegram sign-in code")
        self._password = QLineEdit()
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.setPlaceholderText("Optional two-step verification password")
        for label, field in (
            ("API ID", self._api_id), ("API hash", self._api_hash),
            ("Phone", self._phone), ("Sign-in code", self._code),
            ("2-step password", self._password),
        ):
            form.addRow(label, field)
        layout.addLayout(form)

        row = QHBoxLayout()
        self._connect = QPushButton("REQUEST LOCAL SIGN-IN")
        self._connect.clicked.connect(self._request_code)
        self._verify = QPushButton("VERIFY CODE")
        self._verify.clicked.connect(self._verify_code)
        self._disconnect = QPushButton("DISCONNECT")
        self._disconnect.clicked.connect(self._disconnect_session)
        for button in (self._connect, self._verify, self._disconnect):
            row.addWidget(button)
        layout.addLayout(row)

        self._chat_id = QLineEdit()
        self._chat_id.setPlaceholderText("Negative group/channel chat ID")
        self._audio = QLineEdit()
        self._audio.setReadOnly(True)
        browse = QPushButton("CHOOSE AUDIO")
        browse.clicked.connect(self._choose_audio)
        media_row = QHBoxLayout()
        media_row.addWidget(self._audio)
        media_row.addWidget(browse)
        layout.addWidget(self._chat_id)
        layout.addLayout(media_row)
        call_row = QHBoxLayout()
        send = QPushButton("CONFIRM & SEND AUDIO")
        send.clicked.connect(self._send_audio)
        leave = QPushButton("CONFIRM & LEAVE CALL")
        leave.clicked.connect(self._leave_call)
        call_row.addWidget(send)
        call_row.addWidget(leave)
        layout.addLayout(call_row)

        self._notice = QLabel(
            "PyTgCalls controls group/channel voice chats only. Sign-in is handled locally; "
            "the session file stays under memory/telegram_calls. Audio is sent only after "
            "this interface's confirmation. Jarvis does not record or transcribe calls.")
        self._notice.setWordWrap(True)
        layout.addWidget(self._notice)
        self._status = QLabel(f"Status: {self._service.status}")
        layout.addWidget(self._status)
        self._result.connect(self._show_result)

    def _background(self, label, operation):
        self._notice.setText(f"{label}…")

        def worker():
            try:
                result = operation()
            except TelegramCallsError as exc:
                result = str(exc)
            except Exception as exc:
                result = f"Operation failed ({type(exc).__name__})."
            self._result.emit(label, result)

        threading.Thread(target=worker, name="telegram-calls-ui", daemon=True).start()

    def _request_code(self):
        api_id = self._api_id.text().strip()
        if not re.fullmatch(r"[1-9][0-9]{0,9}", api_id):
            self._notice.setText("Enter the numeric API ID from my.telegram.org.")
            return
        api_hash = self._api_hash.text().strip()
        phone = self._phone.text().strip()
        self._background("Sign-in", lambda: self._service.begin_login(
            int(api_id), api_hash, phone))

    def _verify_code(self):
        code = self._code.text().strip()
        password = self._password.text()
        self._background("Verification", lambda: self._service.submit_code(code, password))

    def _disconnect_session(self):
        self._background("Disconnect", self._service.disconnect)

    def _choose_audio(self):
        try:
            self._service.media_dir.mkdir(parents=True, exist_ok=True)
            root = self._service.media_dir.resolve()
        except OSError:
            self._notice.setText("Jarvis's local call-media folder could not be opened.")
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Choose local audio for the group call",
            str(root),
            "Audio (*.mp3 *.m4a *.ogg *.opus *.wav *.flac)")
        if filename:
            path = Path(filename).resolve()
            if path.parent != root or not path.is_file():
                self._notice.setText(
                    "Choose audio from Jarvis's memory/telegram_call_media folder.")
                return
            self._audio.setText(path.name)

    def _send_audio(self):
        try:
            chat_id = int(self._chat_id.text().strip())
            from core.telegram_calls import _media_path, _validate_chat_id, check_media_dependencies
            chat_id = _validate_chat_id(chat_id)
            filename = self._audio.text().strip()
            _media_path(filename, self._service.media_dir)
            check_media_dependencies()
        except (ValueError, TelegramCallsError) as exc:
            self._notice.setText(str(exc))
            return
        answer = QMessageBox.question(
            self, "Send audio into Telegram",
            f"Send {filename} into Telegram group voice chat {chat_id}?\n\n"
            "Everyone in that voice chat may hear it. This does not record the call.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._background("Send audio", lambda: self._service.play_audio(chat_id, filename))

    def _leave_call(self):
        try:
            chat_id = int(self._chat_id.text().strip())
            from core.telegram_calls import _validate_chat_id
            chat_id = _validate_chat_id(chat_id)
        except (ValueError, TelegramCallsError) as exc:
            self._notice.setText(str(exc))
            return
        answer = QMessageBox.question(
            self, "Leave Telegram group call",
            f"Leave group voice chat {chat_id}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._background("Leave call", lambda: self._service.leave(chat_id))

    def _show_result(self, label, result):
        self._status.setText(f"Status: {self._service.status}")
        self._notice.setText(result)
        if label == "Sign-in" and self._service.status == "awaiting_code":
            self._code.setFocus()
        if self._service.status == "awaiting_password":
            self._code.clear()
            self._password.setFocus()
        if self._service.status in ("awaiting_code", "connected"):
            self._api_hash.clear()
        if self._service.status == "connected":
            self._code.clear()
            self._password.clear()

    def shutdown(self):
        self._service.shutdown()
