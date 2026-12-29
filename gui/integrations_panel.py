"""Embedded local web interfaces, with a separate browser profile per service."""
from __future__ import annotations

from PyQt6.QtCore import QUrl
from PyQt6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget,
    QVBoxLayout, QWidget,
)

from core.integration_ui import WEB_SERVICES, allowed_request, local_origin
from gui.style import btn_css, px_font
from gui.theme import C
from memory.config_manager import load_api_keys, update_config


class _LocalOnly(QWebEngineUrlRequestInterceptor):
    def __init__(self, origin, parent):
        super().__init__(parent)
        self.origin = origin

    def interceptRequest(self, info):
        if not allowed_request(self.origin, info.requestUrl().toString()):
            info.block(True)


class IntegrationsOverlay(QWidget):
    def __init__(self, parent=None, on_status=None):
        super().__init__(parent)
        self.setStyleSheet(f"background: {C.BG}; color: {C.TEXT};")
        self._profiles = {}
        self._interceptors = {}
        self._views = {}
        self._url_map = load_api_keys().get("integration_ui_urls") or {}
        if not isinstance(self._url_map, dict):
            self._url_map = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        header = QHBoxLayout()
        title = QLabel("AGENTS & INTEGRATIONS")
        title.setFont(px_font(14))
        header.addWidget(title)
        header.addStretch()
        if on_status:
            status = QPushButton("STATUS")
            status.setStyleSheet(btn_css("dim"))
            status.clicked.connect(on_status)
            header.addWidget(status)
        close = QPushButton("CLOSE")
        close.setStyleSheet(btn_css("dim"))
        close.clicked.connect(self._do_close)
        header.addWidget(close)
        layout.addLayout(header)

        self._tabs = QTabWidget()
        layout.addWidget(self._tabs, 1)
        web_tab = QWidget()
        web_layout = QVBoxLayout(web_tab)
        web_layout.setContentsMargins(0, 8, 0, 0)
        self._tabs.addTab(web_tab, "WEB DASHBOARDS")
        from gui.local_agents_panel import LocalAgentsPanel
        self._local_agents = LocalAgentsPanel(self)
        self._tabs.addTab(self._local_agents, "LOCAL AGENTS")
        from gui.agent_control_panel import AgentControlPanel
        self._agent_controls = AgentControlPanel(self)
        self._tabs.addTab(self._agent_controls, "AGENT CONTROLS")
        from gui.python_coder_panel import PythonCoderPanel
        self._python_coder = PythonCoderPanel(self)
        self._tabs.addTab(self._python_coder, "PYTHON CODER")
        from gui.telegram_calls_panel import TelegramCallsPanel
        self._telegram_calls = TelegramCallsPanel(self)
        self._tabs.addTab(self._telegram_calls, "TELEGRAM CALLS")
        QApplication.instance().aboutToQuit.connect(self._telegram_calls.shutdown)
        from gui.meowcaller_panel import MeowCallerCallsPanel
        self._whatsapp = MeowCallerCallsPanel(self)
        self._tabs.addTab(self._whatsapp, "WHATSAPP")

        row = QHBoxLayout()
        self._service = QComboBox()
        for key, (title, _) in WEB_SERVICES.items():
            self._service.addItem(title, key)
        self._service.currentIndexChanged.connect(self._select)
        row.addWidget(self._service)
        self._address = QLineEdit()
        self._address.setPlaceholderText("Local service URL")
        row.addWidget(self._address, 1)
        open_button = QPushButton("OPEN")
        open_button.setStyleSheet(btn_css("primary"))
        open_button.clicked.connect(self._open)
        row.addWidget(open_button)
        web_layout.addLayout(row)
        warning = QLabel(
            "Services must be installed separately. External sign-in is blocked. "
            "JARVIS cannot enforce financial approval on actions in these panels.")
        warning.setWordWrap(True)
        web_layout.addWidget(warning)
        self._notice = QLabel("Enter a local service URL and select OPEN.")
        self._notice.setWordWrap(True)
        web_layout.addWidget(self._notice)
        self._view_layout = QVBoxLayout()
        web_layout.addLayout(self._view_layout, 1)
        self._tabs.currentChanged.connect(self._tab_changed)
        self._current_view = None
        self._select()

    def _tab_changed(self, index):
        if index != 0:
            for view in self._views.values():
                view.stop()
                view.setUrl(QUrl("about:blank"))
            self._notice.setText("Select OPEN to load or reload this local panel.")

    def _select(self, *_args):
        key = self._service.currentData()
        self._address.setText(str(self._url_map.get(key) or WEB_SERVICES[key][1]))
        if self._current_view:
            self._current_view.hide()
        self._current_view = self._views.get(key)
        if self._current_view:
            self._current_view.show()
        self._notice.setText("Select OPEN to load or reload this local panel.")

    def _open(self):
        key = self._service.currentData()
        address = self._address.text().strip()
        try:
            origin = local_origin(address)
        except ValueError as exc:
            self._notice.setText(str(exc))
            return
        urls = dict(self._url_map)
        urls[key] = address
        try:
            update_config(integration_ui_urls=urls)
        except (OSError, ValueError, TypeError) as exc:
            self._notice.setText(f"Could not save the local URL: {exc}")
            return
        self._url_map = urls
        if key not in self._views:
            view = QWebEngineView(self)
            profile = QWebEngineProfile(f"jarvis_{key}", self)
            interceptor = _LocalOnly(origin, profile)
            profile.setUrlRequestInterceptor(interceptor)
            page = QWebEnginePage(profile, view)
            page.settings().setAttribute(
                QWebEngineSettings.WebAttribute.WebRTCPublicInterfacesOnly, True)
            page.featurePermissionRequested.connect(
                lambda security_origin, feature, p=page:
                p.setFeaturePermission(security_origin, feature,
                                       QWebEnginePage.PermissionPolicy.PermissionDeniedByUser))
            view.setPage(page)
            view.loadFinished.connect(self._loaded)
            self._view_layout.addWidget(view)
            self._profiles[key] = profile
            self._interceptors[key] = interceptor
            self._views[key] = view
        else:
            self._views[key].stop()
            self._views[key].setUrl(QUrl("about:blank"))
            self._interceptors[key].origin = origin
        if self._current_view and self._current_view is not self._views[key]:
            self._current_view.hide()
        self._current_view = self._views[key]
        self._current_view.show()
        self._notice.setText("Opening local panel. External pages and resources are blocked.")
        self._current_view.setUrl(QUrl(address))

    def _loaded(self, ok):
        if (self.sender() is self._current_view
                and self._current_view.url().toString() != "about:blank"):
            self._notice.setText(
                "Local panel open. External pages and resources are blocked."
                if ok else "Panel unavailable. Check that the local service is running and the URL is correct.")

    def _do_close(self):
        for view in self._views.values():
            view.stop()
            view.setUrl(QUrl("about:blank"))
        self._notice.setText("Select OPEN to load or reload this local panel.")
        self.hide()
