"""Native JARVIS controls for locally configured research and media services."""
from __future__ import annotations

import threading

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QPlainTextEdit, QStackedWidget, QVBoxLayout, QWidget,
)

from gui.style import btn_css
from gui.theme import C
from memory.config_manager import load_api_keys, update_config
from core.integration_ui import local_origin


class _PanelSignals(QObject):
    result = pyqtSignal(str)
    content = pyqtSignal(str, str)
    worker_done = pyqtSignal(object)


class _PanelPlayer:
    def __init__(self, signals):
        self._signals = signals

    def write_log(self, text):
        self._signals.result.emit(str(text))

    def show_content(self, title, text):
        self._signals.content.emit(str(title), str(text))


class LocalAgentsPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(f"background: {C.BG}; color: {C.TEXT};")
        self._signals = _PanelSignals(self)
        self._signals.result.connect(self._show_result)
        self._signals.content.connect(self._show_content)
        self._signals.worker_done.connect(self._remove_worker)
        self._player = _PanelPlayer(self._signals)
        self._workers = set()
        self._busy = False
        self._buttons = []
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.addWidget(QLabel("LOCAL RESEARCH & MEDIA"))
        warning = QLabel(
            "Provider calls may transmit prompts or incur charges. Start actions require "
            "the JARVIS confirmation banner. Video requests use local files only.")
        warning.setWordWrap(True)
        root.addWidget(warning)
        self._selector = QComboBox()
        for key, label in (
            ("gpt_researcher", "GPT Researcher"),
            ("trading_agents", "TradingAgents"),
            ("moneyprinter", "MoneyPrinterTurbo"),
            ("hotclip", "HotClip"),
            ("langgraph_team", "Agent Team"),
        ):
            self._selector.addItem(label, key)
        self._selector.currentIndexChanged.connect(self._change_page)
        root.addWidget(self._selector)
        self._pages = QStackedWidget()
        root.addWidget(self._pages, 1)
        self._build_researcher()
        self._build_trading()
        self._build_moneyprinter()
        self._build_hotclip()
        self._build_team()
        self._output = QPlainTextEdit()
        self._output.setReadOnly(True)
        self._output.setMaximumBlockCount(500)
        root.addWidget(self._output, 1)
        self._notice = QLabel("Choose a local integration.")
        self._notice.setWordWrap(True)
        root.addWidget(self._notice)
        self._change_page()

    def _line(self, config: dict, key: str, placeholder: str, secret=False):
        field = QLineEdit(str(config.get(key) or ""))
        field.setPlaceholderText(placeholder)
        if secret:
            field.setEchoMode(QLineEdit.EchoMode.Password)
        return field

    def _button(self, label, callback, kind="dim"):
        button = QPushButton(label)
        button.setStyleSheet(btn_css(kind))
        button.clicked.connect(callback)
        self._buttons.append(button)
        return button

    def _build_researcher(self):
        cfg = (load_api_keys().get("gpt_researcher") or {})
        if not isinstance(cfg, dict):
            cfg = {}
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self._gpt_base = self._line(cfg, "base_url", "http://127.0.0.1:8000")
        self._gpt_key = self._line(cfg, "api_key", "optional API key", secret=True)
        form.addRow("Local API URL", self._gpt_base)
        form.addRow("API key", self._gpt_key)
        layout.addLayout(form)
        self._gpt_task = QPlainTextEdit()
        self._gpt_task.setPlaceholderText("Research question (max 1000 characters)")
        self._gpt_task.setMaximumHeight(100)
        layout.addWidget(self._gpt_task)
        row = QHBoxLayout()
        self._gpt_source = QComboBox()
        self._gpt_source.addItem("Web research (may send data externally)", "web")
        self._gpt_source.addItem("Local documents", "local")
        self._gpt_type = QComboBox()
        for value in ("research_report", "detailed_report", "resource_report",
                      "outline_report", "custom_report", "subtopic_report", "deep"):
            self._gpt_type.addItem(value, value)
        row.addWidget(self._gpt_source)
        row.addWidget(self._gpt_type)
        layout.addLayout(row)
        self._gpt_id = self._line({}, "report_id", "Report ID")
        layout.addWidget(self._gpt_id)
        row = QHBoxLayout()
        row.addWidget(self._button(
            "START REPORT", lambda: self._invoke_gpt("start"), "primary"))
        row.addWidget(self._button(
            "CHECK REPORT", lambda: self._invoke_gpt("report")))
        row.addWidget(self._button("SERVICE STATUS", lambda: self._invoke_gpt("status")))
        layout.addLayout(row)
        self._pages.addWidget(page)

    def _build_trading(self):
        cfg = (load_api_keys().get("trading_agents") or {})
        if not isinstance(cfg, dict):
            cfg = {}
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self._trading_base = self._line(cfg, "base_url", "http://127.0.0.1:11434/v1")
        self._trading_model = self._line(cfg, "model", "Ollama model identifier")
        form.addRow("Local model URL", self._trading_base)
        form.addRow("Model", self._trading_model)
        layout.addLayout(form)
        self._trading_question = QPlainTextEdit()
        self._trading_question.setPlaceholderText("Market research question (max 1000 characters)")
        self._trading_question.setMaximumHeight(110)
        layout.addWidget(self._trading_question)
        row = QHBoxLayout()
        row.addWidget(self._button("RUN ANALYSIS", self._run_trading, "primary"))
        row.addWidget(self._button("CHECK CLI", self._check_trading))
        layout.addLayout(row)
        notice = QLabel(
            "Install TradingAgents separately and add its CLI to PATH. Analysis only; "
            "this connector cannot place financial orders. External market-data sources "
            "depend on that project's configuration.")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self._pages.addWidget(page)

    def _build_moneyprinter(self):
        cfg = (load_api_keys().get("moneyprinter") or {})
        if not isinstance(cfg, dict):
            cfg = {}
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self._mp_base = self._line(cfg, "base_url", "http://127.0.0.1:8080")
        self._mp_key = self._line(cfg, "api_key", "optional API key", secret=True)
        self._mp_material = self._line({}, "material", "Filename from local material list")
        self._mp_subject = self._line({}, "subject", "Video subject")
        self._mp_terms = self._line({}, "terms", "Search terms, comma separated")
        self._mp_task_id = self._line({}, "task_id", "Task ID")
        form.addRow("Local API URL", self._mp_base)
        form.addRow("API key", self._mp_key)
        form.addRow("Local material", self._mp_material)
        form.addRow("Subject", self._mp_subject)
        form.addRow("Terms", self._mp_terms)
        form.addRow("Task ID", self._mp_task_id)
        layout.addLayout(form)
        self._mp_script = QPlainTextEdit()
        self._mp_script.setPlaceholderText("Video script (required, max 4000 characters)")
        self._mp_script.setMaximumHeight(100)
        layout.addWidget(self._mp_script)
        row = QHBoxLayout()
        row.addWidget(self._button(
            "LIST LOCAL MATERIALS", lambda: self._invoke_mp("materials")))
        row.addWidget(self._button("RENDER VIDEO", self._render_video, "primary"))
        row.addWidget(self._button("CHECK TASKS", lambda: self._invoke_mp("tasks")))
        row.addWidget(self._button("CHECK TASK ID", lambda: self._invoke_mp("task")))
        layout.addLayout(row)
        notice = QLabel(
            "The connector requests a single portrait render from a local video material, "
            "with voice, subtitles and music disabled. Check MoneyPrinterTurbo's own provider "
            "configuration before approval; JARVIS cannot audit its internals.")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self._pages.addWidget(page)

    def _change_page(self, *_args):
        self._pages.setCurrentIndex(self._selector.currentIndex())

    def _build_hotclip(self):
        cfg = load_api_keys().get("hotclip") or {}
        if not isinstance(cfg, dict):
            cfg = {}
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self._hc_cli = self._line(cfg, "cli_path", "Absolute path to hotclip-mcp/dist/cli.cjs")
        self._hc_video = self._line({}, "video", "Absolute path to local video")
        self._hc_clips = self._line({}, "clips", "Absolute path to cuts JSON")
        self._hc_subtitles = self._line({}, "subtitles", "Absolute path to SRT or VTT")
        self._hc_output = self._line({}, "output", "New output directory (must not exist)")
        for label, field in (("CLI file", self._hc_cli), ("Video", self._hc_video),
                             ("Cuts JSON", self._hc_clips), ("Subtitles", self._hc_subtitles),
                             ("Output", self._hc_output)):
            form.addRow(label, field)
        layout.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(self._button("CHECK FILES", lambda: self._invoke_hotclip("status")))
        row.addWidget(self._button("RENDER VIDEO", lambda: self._invoke_hotclip("render"), "primary"))
        layout.addLayout(row)
        notice = QLabel("Install HotClip and Node.js separately. This exports existing cuts with "
                        "subtitles; it does not generate cuts. Review HotClip's own network settings.")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self._pages.addWidget(page)

    def _save(self, name, values):
        cfg = load_api_keys().get(name) or {}
        if not isinstance(cfg, dict):
            cfg = {}
        cfg.update(values)
        update_config(**{name: cfg})

    def _build_team(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self._team_backend = QComboBox()
        self._team_backend.addItem("LangGraph: JARVIS task agents", "langgraph_team")
        self._team_backend.addItem("CrewAI: restricted agents", "crewai_team")
        layout.addWidget(self._team_backend)
        self._team_task = QPlainTextEdit()
        self._team_task.setPlaceholderText("Project or question (up to 4000 characters)")
        self._team_task.setMaximumHeight(110)
        layout.addWidget(self._team_task)
        self._team_agents = QLineEdit("secretary, researcher")
        layout.addWidget(self._team_agents)
        notice = QLabel("Choose 1–4 enabled profiles: secretary, sales, market, marketing, "
                        "media, researcher. The enabled supervisor combines their completed reports. "
                        "LangGraph agents can use their permitted tools. CrewAI can request approved "
                        "Postiz posts, OpenClaw texts and HotClip exports and can read shared and "
                        "their own agent memory. Reports can carry information to later roles. "
                        "CrewAI metrics are local; its external telemetry is off. "
                        "Configured models and web tools may send data externally.")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        layout.addWidget(self._button("START TEAM", self._run_team, "primary"))
        self._pages.addWidget(page)

    def _invoke(self, module_name, function_name, parameters, config_name, config_values):
        if self._busy:
            return
        base_url = str(config_values.get("base_url") or "").strip()
        if base_url:
            try:
                local_origin(base_url)
            except ValueError as exc:
                self._notice.setText(f"Only a local service URL is allowed: {exc}")
                return
        try:
            if config_name:
                self._save(config_name, config_values)
        except (OSError, ValueError, TypeError) as exc:
            self._notice.setText(f"Could not save settings: {exc}")
            return
        self._busy = True
        for button in self._buttons:
            button.setEnabled(False)
        self._notice.setText("Request running. Wait for the result or confirmation banner.")
        self._output.clear()

        def work():
            try:
                from actions import crewai_team, gpt_researcher, hotclip, langgraph_team, moneyprinter, trading_agents
                modules = {
                    "gpt_researcher": gpt_researcher,
                    "hotclip": hotclip,
                    "langgraph_team": langgraph_team,
                    "crewai_team": crewai_team,
                    "moneyprinter": moneyprinter,
                    "trading_agents": trading_agents,
                }
                result = getattr(modules[module_name], function_name)(
                    parameters, player=self._player)
            except Exception as exc:
                result = f"Integration failed: {type(exc).__name__}: {exc}"
            self._signals.result.emit(result)
            self._signals.worker_done.emit(threading.current_thread())

        worker = threading.Thread(target=work, daemon=True, name=f"jarvis-{module_name}")
        self._workers.add(worker)
        worker.start()

    def _remove_worker(self, worker):
        self._workers.discard(worker)

    def _show_result(self, text):
        self._busy = False
        for button in self._buttons:
            button.setEnabled(True)
        try:
            from core.outcome import unwrap
            text = unwrap(text)
        except ImportError:
            pass
        self._output.appendPlainText(str(text)[:16_000])
        self._notice.setText("Request returned. Confirmed work or reports appear above.")

    def _show_content(self, title, text):
        self._output.appendPlainText(f"{title}\n{str(text)[:12_000]}")

    def _invoke_gpt(self, action):
        params = {"action": action}
        if action == "start":
            params.update(task=self._gpt_task.toPlainText(),
                          source=self._gpt_source.currentData(),
                          report_type=self._gpt_type.currentData())
        elif action == "report":
            params["report_id"] = self._gpt_id.text().strip()
        self._invoke("gpt_researcher", "gpt_researcher", params, "gpt_researcher",
                     {"base_url": self._gpt_base.text().strip(),
                      "api_key": self._gpt_key.text().strip()})

    def _run_trading(self):
        self._invoke("trading_agents", "trading_agents",
                     {"action": "research",
                      "question": self._trading_question.toPlainText()},
                     "trading_agents",
                     {"base_url": self._trading_base.text().strip(),
                      "model": self._trading_model.text().strip()})

    def _check_trading(self):
        self._invoke("trading_agents", "trading_agents", {"action": "status"},
                     "trading_agents",
                     {"base_url": self._trading_base.text().strip(),
                      "model": self._trading_model.text().strip()})

    def _render_video(self):
        self._invoke_mp("create")

    def _invoke_mp(self, action):
        params = {"action": action}
        if action == "create":
            params.update(subject=self._mp_subject.text(),
                          script=self._mp_script.toPlainText(),
                          terms=self._mp_terms.text(),
                          material=self._mp_material.text().strip())
        elif action == "task":
            params["task_id"] = self._mp_task_id.text().strip()
        self._invoke("moneyprinter", "moneyprinter", params, "moneyprinter",
                     {"base_url": self._mp_base.text().strip(),
                      "api_key": self._mp_key.text().strip()})

    def _invoke_hotclip(self, action):
        params = {"action": action, "video": self._hc_video.text().strip(),
                  "clips": self._hc_clips.text().strip(),
                  "subtitles": self._hc_subtitles.text().strip(),
                  "output": self._hc_output.text().strip()}
        self._invoke("hotclip", "hotclip", params, "hotclip",
                     {"cli_path": self._hc_cli.text().strip()})

    def _run_team(self):
        agents = [part.strip().lower() for part in self._team_agents.text().split(",")]
        backend = self._team_backend.currentData()
        self._invoke(backend, backend,
                     {"task": self._team_task.toPlainText(), "agents": agents},
                     None, {})
