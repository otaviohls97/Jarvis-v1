"""Controls for task profiles and allowlisted Telegram commands."""
from __future__ import annotations

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from core import agent_controls, telegram_commands
from gui.style import btn_css
from memory.config_manager import load_api_keys, update_config

AGENTS = ("general", "researcher", "secretary", "sales", "market",
          "marketing", "media", "supervisor")


class AgentControlPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("AGENT CONTROLS"))
        row = QHBoxLayout()
        self._agent = QComboBox()
        self._agent.addItems(AGENTS)
        row.addWidget(self._agent)
        self._enabled = QCheckBox("Agent enabled")
        self._voice = QCheckBox("Voice")
        self._hearing = QCheckBox("Telegram commands")
        for check in (self._enabled, self._voice, self._hearing):
            row.addWidget(check)
        layout.addLayout(row)
        self._voice_choice = QComboBox()
        self._voice_choice.addItem("JARVIS voice (default) / no Piper selected", "")
        try:
            from providers.tts_piper import installed
            for name in installed():
                self._voice_choice.addItem(name, name)
        except ImportError:
            pass
        layout.addWidget(self._voice_choice)
        self._gemini_choice = QComboBox()
        self._gemini_choice.addItem("Local Piper only (or JARVIS default)", "")
        from providers.tts_gemini_piper import _VOICES
        for voice in _VOICES:
            self._gemini_choice.addItem(f"Gemini: {voice}", voice)
        layout.addWidget(self._gemini_choice)
        apply_agent = QPushButton("SAVE AGENT")
        apply_agent.setStyleSheet(btn_css("primary"))
        apply_agent.clicked.connect(self._save_agent)
        layout.addWidget(apply_agent)
        label = QLabel("Disabling an agent pauses queued work and rejects new tasks; "
                       "running work continues. Hearing controls Telegram commands only. "
                       "Choose an installed Piper voice, and optionally a Gemini voice with Piper "
                       "fallback. Gemini sends the spoken text externally. Voices are not downloaded here.")
        label.setWordWrap(True)
        layout.addWidget(label)
        self._agent.currentTextChanged.connect(self._load_agent)
        self._load_agent(self._agent.currentText())

        layout.addWidget(QLabel("TELEGRAM COMMANDS"))
        config = load_api_keys().get("telegram_commands") or {}
        if not isinstance(config, dict):
            config = {}
        self._voice_commands = QCheckBox("Allow Telegram voice messages (local Whisper, confirmation required)")
        self._voice_commands.setChecked(config.get("voice_enabled") is True)
        layout.addWidget(self._voice_commands)
        form = QFormLayout()
        self._token = QLineEdit(str(config.get("bot_token") or ""))
        self._token.setEchoMode(QLineEdit.EchoMode.Password)
        self._token.setPlaceholderText("Telegram bot token")
        form.addRow("Bot token", self._token)
        layout.addLayout(form)
        self._pairs = QPlainTextEdit()
        self._pairs.setMaximumHeight(80)
        self._pairs.setPlaceholderText("One user_id:chat_id pair per line")
        pairs = config.get("authorized_pairs") or []
        if isinstance(pairs, list):
            self._pairs.setPlainText("\n".join(
                f"{p.get('user_id', '')}:{p.get('chat_id', '')}"
                for p in pairs if isinstance(p, dict)))
        layout.addWidget(self._pairs)
        try:
            from core import secretstore
            _token_note = (
                "The bot token is protected with OS encryption in config/api_keys.json."
                if secretstore.available()
                else "No OS keystore available — the bot token is stored unencrypted in config/api_keys.json."
            )
        except Exception:
            _token_note = "The bot token is stored in config/api_keys.json."
        info = QLabel("Exact numeric user ID and chat ID are both required. "
                      "Commands: /task agent text, /status task_id, /result task_id. "
                      "Voice: attach caption /task agent, then confirm the transcript. "
                      "Replies are private to the sender; start the bot privately first. "
                      "Telegram receives these messages; the task model may use external providers. "
                      + _token_note)
        info.setWordWrap(True)
        layout.addWidget(info)
        row = QHBoxLayout()
        start = QPushButton("SAVE & START")
        start.setStyleSheet(btn_css("primary"))
        start.clicked.connect(self._start)
        stop = QPushButton("STOP")
        stop.setStyleSheet(btn_css("dim"))
        stop.clicked.connect(self._stop)
        row.addWidget(start)
        row.addWidget(stop)
        layout.addLayout(row)
        self._notice = QLabel("")
        self._notice.setWordWrap(True)
        layout.addWidget(self._notice)
        self._state = QLabel()
        layout.addWidget(self._state)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_status)
        self._timer.start(1000)
        self._refresh_status()

    def _load_agent(self, name):
        values = agent_controls.settings(name)
        self._enabled.setChecked(values["enabled"])
        self._voice.setChecked(values["voice"])
        self._hearing.setChecked(values["hearing"])
        index = self._voice_choice.findData(values["piper_voice"])
        if index < 0:
            self._voice_choice.addItem(f"Missing: {values['piper_voice']}", values["piper_voice"])
            index = self._voice_choice.count() - 1
        self._voice_choice.setCurrentIndex(index)
        index = self._gemini_choice.findData(values["gemini_voice"])
        self._gemini_choice.setCurrentIndex(max(0, index))

    def _save_agent(self):
        try:
            agent_controls.save(self._agent.currentText(), self._enabled.isChecked(),
                                self._voice.isChecked(), self._hearing.isChecked(),
                                self._voice_choice.currentData(), self._gemini_choice.currentData())
            self._notice.setText("Agent settings saved.")
        except (OSError, ValueError, TypeError) as exc:
            self._notice.setText(f"Could not save agent settings: {exc}")

    def _start(self):
        if telegram_commands.status() not in ("stopped",) and not telegram_commands.status().startswith("error:"):
            self._notice.setText("Stop the active listener before changing its configuration.")
            return
        pairs = []
        for line in self._pairs.toPlainText().splitlines():
            if not line.strip():
                continue
            parts = line.strip().split(":")
            if len(parts) != 2:
                self._notice.setText("Each authorization must be user_id:chat_id.")
                return
            pairs.append({"user_id": parts[0].strip(), "chat_id": parts[1].strip()})
        config = {"bot_token": self._token.text().strip(),
                  "authorized_pairs": pairs, "enabled": True,
                  "voice_enabled": self._voice_commands.isChecked()}
        try:
            telegram_commands.parse_config(config)
            update_config(telegram_commands=config)
            from core.tasks import desktop
            telegram_commands.start(desktop.ensure())
            self._notice.setText("Connecting. Only newly received commands will be processed.")
        except (OSError, ValueError, TypeError) as exc:
            self._notice.setText(f"Could not start listener: {exc}")

    def _stop(self):
        telegram_commands.stop()
        config = load_api_keys().get("telegram_commands") or {}
        if not isinstance(config, dict):
            self._notice.setText("Stop requested, but invalid configuration could allow a restart.")
            return
        try:
            update_config(telegram_commands={**config, "enabled": False})
        except (OSError, ValueError, TypeError) as exc:
            self._notice.setText(f"Stop requested, but could not prevent restart: {exc}")
            return
        self._notice.setText("Stop requested; an active long poll may take a few seconds.")

    def _refresh_status(self):
        self._state.setText(f"Telegram listener: {telegram_commands.status()}")
