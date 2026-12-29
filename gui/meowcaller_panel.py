"""Native, opt-in controls for the separate MeowCaller linked device."""
from __future__ import annotations

import io
import json
import logging
import os
from pathlib import Path
import queue
import re
import sys
import threading

from PyQt6.QtCore import QCoreApplication, QProcess, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from gui.style import btn_css
from memory.config_manager import load_api_keys, update_config

_log = logging.getLogger(__name__)


def default_bridge_path():
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        name = "jarvis-meowcaller.exe"
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
        name = "jarvis-meowcaller"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        name = "jarvis-meowcaller"
    return root / "Jarvis" / "meowcaller" / "bin" / name


def parse_allowlist(text):
    ids = [line.strip() for line in text.splitlines() if line.strip()]
    if len(ids) > 100 or any(
        not re.fullmatch(r"[0-9]{1,20}@lid", item, flags=re.ASCII) for item in ids
    ):
        raise ValueError("Enter at most 100 exact numeric @lid identifiers, one per line.")
    return ids


class MeowCallerCallsPanel(QWidget):
    """Add as a Jarvis tab; call shutdown() when the main window exits."""
    _outbound = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._process = QProcess(self)
        self._process.readyReadStandardOutput.connect(self._read_output)
        self._process.readyReadStandardError.connect(self._read_stderr)
        self._process.errorOccurred.connect(self._process_error)
        self._process.finished.connect(self._finished)
        self._buffer = bytearray()
        self._pending = ""
        self._last_error = ""
        self._handler = None
        self._message_queue = None
        self._message_stop = None
        self._send_lock = threading.Lock()
        self._messaging_ready = False
        self._outbound.connect(self._send_text_on_ui)
        self._qr_timer = QTimer(self)
        self._qr_timer.setSingleShot(True)
        self._qr_timer.timeout.connect(self._clear_qr)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("WHATSAPP CALLS — EXPERIMENTAL"))
        warning = QLabel(
            "Unofficial MeowCaller linked device; live calls are unverified. "
            "The same linked device handles opt-in commands and calls. Only allowlisted "
            "numeric @lid identities can ring. Group, video and outbound calls are disabled. "
            "Text: /task agent text, /status task_id, /result task_id, /approve code. "
            "Accepting opens your microphone and speaker and sends live audio. "
            "No calls are recorded by Jarvis. Treat the pairing QR as a secret."
        )
        warning.setWordWrap(True)
        layout.addWidget(warning)
        self._path = QLineEdit(str(default_bridge_path()))
        self._path.setPlaceholderText("Path to built jarvis-meowcaller executable")
        layout.addWidget(self._path)
        self._allowlist = QPlainTextEdit()
        self._allowlist.setPlaceholderText("Exact caller IDs, one per line, e.g. 123456789@lid")
        self._allowlist.setMaximumHeight(90)
        config = load_api_keys().get("whatsapp_commands") or {}
        if not isinstance(config, dict):
            config = {}
        senders = config.get("authorized_senders")
        if isinstance(senders, list):
            self._allowlist.setPlainText("\n".join(str(s) for s in senders))
        layout.addWidget(self._allowlist)
        self._text_enabled = QCheckBox("Enable allowlisted WhatsApp text commands and replies")
        self._text_enabled.setChecked(config.get("enabled") is True)
        layout.addWidget(self._text_enabled)
        self._identity = QLabel("Your linked account @lid will appear after pairing.")
        self._identity.setWordWrap(True)
        self._identity.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._identity)
        row = QHBoxLayout()
        self._start = self._button("CONNECT", self._connect, "primary")
        self._stop = self._button("DISCONNECT", self.shutdown)
        self._answer = self._button("ACCEPT", self._accept, "primary")
        self._reject = self._button("REJECT", self._decline)
        self._hangup = self._button("HANG UP", self._hang_up)
        for button in (self._start, self._stop, self._answer, self._reject, self._hangup):
            row.addWidget(button)
        layout.addLayout(row)
        self._qr = QLabel()
        self._qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._qr)
        self._notice = QLabel("Build the sidecar separately, enter trusted caller IDs, and connect.")
        self._notice.setWordWrap(True)
        layout.addWidget(self._notice)
        layout.addStretch()
        self._set_state(False)
        app = QCoreApplication.instance()
        if app:
            app.aboutToQuit.connect(self.shutdown)

    @staticmethod
    def _button(text, callback, kind="dim"):
        button = QPushButton(text)
        button.setStyleSheet(btn_css(kind))
        button.clicked.connect(callback)
        return button

    def _set_state(self, running, pending=False, active=False):
        self._start.setEnabled(not running)
        self._path.setEnabled(not running)
        self._allowlist.setEnabled(not running)
        self._text_enabled.setEnabled(not running)
        self._stop.setEnabled(running)
        self._answer.setEnabled(running and pending)
        self._reject.setEnabled(running and pending)
        self._hangup.setEnabled(running and active)

    def _connect(self):
        try:
            allowed = parse_allowlist(self._allowlist.toPlainText())
        except ValueError as exc:
            self._notice.setText(str(exc))
            return
        if self._text_enabled.isChecked() and not allowed:
            self._notice.setText("Add at least one trusted @lid to enable text commands.")
            return
        path = self._path.text().strip()
        if not path or not Path(path).is_file():
            self._notice.setText("Sidecar executable not found. Build it first.")
            return
        try:
            update_config(whatsapp_commands={
                "enabled": self._text_enabled.isChecked(), "authorized_senders": allowed})
        except (OSError, ValueError, TypeError) as exc:
            self._notice.setText(f"Could not save WhatsApp settings: {exc}")
            return
        if self._text_enabled.isChecked() and not self._start_messages():
            return
        self._buffer.clear()
        self._last_error = ""
        self._process.start(path, [])
        if not self._process.waitForStarted(2000):
            self._stop_messages()
            self._notice.setText("Could not start the sidecar.")
            return
        self._set_state(True)
        self._notice.setText("Connecting; pairing may be required.")
        self._send({"action": "start", "allowlist": allowed,
                    "messaging": self._text_enabled.isChecked()})

    def _start_messages(self):
        from core import whatsapp_runtime
        from core.whatsapp_commands import WhatsAppCommandHandler
        engine, player = whatsapp_runtime.get()
        if engine is None:
            self._notice.setText("Task engine is unavailable; text commands cannot start.")
            return False
        self._message_queue = queue.Queue(maxsize=32)
        self._message_stop = threading.Event()
        self._handler = WhatsAppCommandHandler(engine, player, send_message=self._queue_text)
        messages, stop, handler = self._message_queue, self._message_stop, self._handler

        def worker():
            while not stop.is_set():
                try:
                    item = messages.get(timeout=0.25)
                except queue.Empty:
                    continue
                if not stop.is_set():
                    try:
                        handler.handle_message(*item)
                    except Exception:
                        _log.exception("WhatsApp command handling failed")

        threading.Thread(target=worker, name="whatsapp-commands", daemon=True).start()
        return True

    def _stop_messages(self):
        with self._send_lock:
            self._messaging_ready = False
        if self._message_stop:
            self._message_stop.set()
        if self._handler:
            self._handler.close()
        self._handler = self._message_stop = self._message_queue = None

    def _queue_text(self, lid, text):
        with self._send_lock:
            if not self._messaging_ready:
                return False
        self._outbound.emit(lid, text)
        return True

    def _send_text_on_ui(self, lid, text):
        with self._send_lock:
            ready = self._messaging_ready
        if ready:
            self._send({"action": "send", "target": lid, "text": text})

    def _send(self, payload):
        if self._process.state() == QProcess.ProcessState.Running:
            self._process.write((json.dumps(payload) + "\n").encode())

    def _accept(self):
        if not self._pending:
            return
        reply = QMessageBox.question(
            self, "Accept WhatsApp call?",
            "Accept this call and enable the microphone and speaker? "
            "Your live microphone audio will be sent to the caller.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes and self._pending:
            self._send({"action": "answer", "id": self._pending})
            self._set_state(True)
            self._notice.setText("Opening microphone and speaker…")

    def _decline(self):
        self._send({"action": "reject", "id": self._pending})
        self._pending = ""
        self._set_state(True)

    def _hang_up(self):
        self._send({"action": "hangup"})
        self._set_state(True)

    def _read_output(self):
        self._buffer.extend(bytes(self._process.readAllStandardOutput()))
        if len(self._buffer) > 65536:
            self._notice.setText("Sidecar sent an oversized message; disconnecting.")
            self.shutdown()
            return
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            try:
                self._event(json.loads(line))
            except (ValueError, TypeError, KeyError):
                self._notice.setText("Invalid response from call sidecar.")

    def _event(self, event):
        if not isinstance(event, dict):
            raise ValueError("invalid event")
        kind = event.get("event")
        if kind == "qr":
            import qrcode
            image = qrcode.make(event["code"])
            data = io.BytesIO()
            image.save(data, format="PNG")
            pixmap = QPixmap()
            pixmap.loadFromData(data.getvalue(), "PNG")
            self._qr.setPixmap(pixmap)
            self._qr_timer.start(max(1, min(int(event.get("seconds", 20)), 120)) * 1000)
            self._notice.setText("Scan in WhatsApp → Linked devices. Do not share this QR.")
        elif kind == "qr_clear":
            self._clear_qr()
        elif kind == "incoming":
            self._pending = str(event["id"])
            self._notice.setText(f"Incoming call from {event['peer']}; accept or reject within 25 seconds.")
            self._set_state(True, pending=True)
        elif kind == "answered":
            self._pending = ""
            self._notice.setText("Call answered; microphone and speaker are enabled.")
            self._set_state(True, active=True)
        elif kind == "ended":
            self._pending = ""
            self._notice.setText("Call ended: " + str(event.get("reason", "")))
            self._set_state(True)
        elif kind == "identity":
            self._identity.setText("Linked account ID: " + str(event.get("lid") or "unavailable"))
        elif kind == "message":
            if self._message_queue is not None:
                try:
                    self._message_queue.put_nowait((event["sender"], event["id"], event["text"]))
                except queue.Full:
                    self._notice.setText("WhatsApp command queue full; message ignored.")
        elif kind == "sent":
            self._notice.setText("WhatsApp reply sent.")
        elif kind in ("messaging_ready", "messaging_unavailable"):
            with self._send_lock:
                self._messaging_ready = kind == "messaging_ready" and self._handler is not None
            if kind == "messaging_unavailable":
                self._notice.setText("Text commands paused until WhatsApp offline sync completes.")
            else:
                self._notice.setText("WhatsApp text commands are ready.")
        elif kind in ("status", "error"):
            if kind == "error":
                self._last_error = str(event.get("message", ""))
            self._notice.setText(str(event.get("message", "")))

    def _clear_qr(self):
        self._qr_timer.stop()
        self._qr.clear()

    def _read_stderr(self):
        # Do not expose or retain potentially sensitive third-party logs.
        count = len(self._process.readAllStandardError())
        if count:
            _log.warning("Call sidecar wrote %d bytes to stderr (redacted).", count)

    def _process_error(self, _error):
        self._notice.setText("Call sidecar failed to start or stopped unexpectedly.")

    def _finished(self, _code, _status):
        self._clear_qr()
        self._pending = ""
        self._stop_messages()
        self._set_state(False)
        self._notice.setText(self._last_error or "Call sidecar exited; disconnected.")

    def shutdown(self):
        self._clear_qr()
        self._pending = ""
        self._stop_messages()
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._send({"action": "stop"})
            if not self._process.waitForFinished(3000):
                self._process.kill()
                self._process.waitForFinished(1000)
        self._set_state(False)
        self._notice.setText("WhatsApp disconnected.")
