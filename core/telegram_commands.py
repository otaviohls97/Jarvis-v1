"""Explicit, allowlisted Telegram text commands for the background task engine."""
from __future__ import annotations

import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import requests

from memory.config_manager import load_api_keys

_TOKEN = re.compile(r"^[0-9]{5,15}:[A-Za-z0-9_-]{20,128}$")
_ID = re.compile(r"^[1-9][0-9]{0,19}$")
_CHAT = re.compile(r"^-?[1-9][0-9]{0,19}$")
_TASK_ID = re.compile(r"^t[0-9a-f]{10}$")
_lock = threading.Lock()
_listener = None


def parse_config(raw: dict) -> tuple[str, set[tuple[int, int]]]:
    if not isinstance(raw, dict):
        raise ValueError("Telegram configuration must be an object")
    token = raw.get("bot_token")
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValueError("Telegram bot token is missing or invalid")
    pairs = raw.get("authorized_pairs")
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("at least one Telegram user ID and chat ID pair is required")
    allowed = set()
    for pair in pairs:
        if not isinstance(pair, dict) or set(pair) != {"user_id", "chat_id"}:
            raise ValueError("each authorization must contain user_id and chat_id")
        user, chat = str(pair["user_id"]), str(pair["chat_id"])
        if not _ID.fullmatch(user) or not _CHAT.fullmatch(chat):
            raise ValueError("Telegram user IDs and chat IDs must be numeric")
        allowed.add((int(user), int(chat)))
    return token, allowed


class TelegramListener:
    def __init__(self, token: str, allowed: set[tuple[int, int]], engine, player,
                 cursor_path: Path):
        self.token, self.allowed = token, allowed
        self.engine, self.player = engine, player
        self.cursor_path = Path(cursor_path)
        self.stop_event = threading.Event()
        self.thread = None
        self.status = "stopped"
        self.since = 0
        self.username = ""
        self._pending_voice = {}
        self._voice_transcriber = None

    def log(self, message):
        if self.player:
            self.player.write_log(message)
        else:
            print(message)

    def _api(self, method: str, payload: dict):
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.post(
                    f"https://api.telegram.org/bot{self.token}/{method}", json=payload,
                    timeout=(5, 20), allow_redirects=False)
                try:
                    if response.status_code != 200:
                        raise RuntimeError(f"Telegram returned HTTP {response.status_code}")
                    data = response.json()
                finally:
                    response.close()
            if not isinstance(data, dict) or data.get("ok") is not True:
                raise RuntimeError("Telegram returned an unsuccessful response")
            return data.get("result")
        except requests.RequestException as exc:
            raise RuntimeError(f"Telegram connection failed ({type(exc).__name__})") from None
        except ValueError:
            raise RuntimeError("Telegram returned invalid JSON") from None

    def _init_cursor(self):
        identity = self._api("getMe", {})
        if not isinstance(identity, dict) or not isinstance(identity.get("id"), int):
            raise RuntimeError("Telegram getMe returned an invalid bot identity")
        username = identity.get("username")
        if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
            raise RuntimeError("Telegram getMe returned an invalid bot username")
        self.username = username.lower()
        self.cursor_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.cursor_path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS cursors (bot_id INTEGER PRIMARY KEY, next_id INTEGER NOT NULL)")
            row = db.execute("SELECT next_id FROM cursors WHERE bot_id = ?",
                             (identity["id"],)).fetchone()
        return identity["id"], row[0] if row else 0

    def _claim(self, bot_id: int, update_id: int) -> bool:
        with sqlite3.connect(self.cursor_path) as db:
            row = db.execute("SELECT next_id FROM cursors WHERE bot_id = ?", (bot_id,)).fetchone()
            if row and update_id < row[0]:
                return False
            db.execute("INSERT OR REPLACE INTO cursors(bot_id, next_id) VALUES (?, ?)",
                       (bot_id, update_id + 1))
        return True

    def _send_private(self, user_id: int, text: str):
        try:
            self._api("sendMessage", {"chat_id": user_id, "text": text[:3900]})
            return True
        except RuntimeError as exc:
            self.log(f"ERR: Telegram reply failed — {exc}. Open a private chat with the bot.")
            return False

    def _remote_authorized(self, principal):
        if self.stop_event.is_set() or len(principal) != 3 or principal[0] != "telegram":
            return False
        user, chat = principal[1:]
        current = load_api_keys().get("telegram_commands") or {}
        try:
            token, allowed = parse_config(current)
        except ValueError:
            return False
        return (current.get("enabled") is True and token == self.token
                and user == chat and (user, chat) in self.allowed and (user, chat) in allowed)

    def _remote_send(self, principal, text):
        return self._remote_authorized(principal) and self._send_private(principal[1], text)

    def _process(self, update: dict):
        if self.stop_event.is_set():
            return
        current = load_api_keys().get("telegram_commands") or {}
        if not isinstance(current, dict) or current.get("enabled") is not True:
            return
        try:
            token, currently_allowed = parse_config(current)
        except ValueError:
            return
        if token != self.token:
            return
        msg = update.get("message")
        if not isinstance(msg, dict) or any(
                field in msg for field in ("forward_origin", "forward_date", "sender_chat")):
            return
        sender, chat = msg.get("from"), msg.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return
        user_id, chat_id = sender.get("id"), chat.get("id")
        if (type(user_id) is not int or type(chat_id) is not int
                or sender.get("is_bot") is not False or (user_id, chat_id) not in self.allowed
                or (user_id, chat_id) not in currently_allowed
                or type(msg.get("date")) is not int or msg["date"] < self.since):
            return
        voice = msg.get("voice")
        if isinstance(voice, dict):
            if current.get("voice_enabled") is True:
                self._process_voice(msg, voice, user_id, chat_id)
            return
        text = msg.get("text")
        if not isinstance(text, str) or len(text) > 4000:
            return
        pieces = text.strip().split(maxsplit=2)
        if not pieces:
            return
        command = pieces[0].lower()
        if "@" in command:
            command, mentioned = command.split("@", 1)
            if not self.username or mentioned != self.username:
                return
        if command == "/approve" and len(pieces) == 2:
            from core import remote_policy
            principal = ("telegram", user_id, chat_id)
            accepted = (self._remote_authorized(principal)
                        and remote_policy.approve(principal, pieces[1]))
            self._send_private(user_id, "Ação aprovada." if accepted else
                               "Aprovação inválida ou expirada.")
            return
        if command == "/confirm" and len(pieces) == 2:
            pending = self._pending_voice.pop((user_id, chat_id), None)
            if (not pending or time.monotonic() > pending[0]
                    or not re.fullmatch(r"[0-9a-f]{16}", pieces[1])
                    or not secrets.compare_digest(pieces[1], pending[1])):
                self._send_private(user_id, "Confirmação inválida ou expirada.")
                return
            if current.get("voice_enabled") is not True:
                self._send_private(user_id, "Comandos por áudio estão desativados.")
                return
            self._process({"message": {**msg, "text": pending[2]}})
            return
        if command == "/task" and len(pieces) == 3:
            name, task = pieces[1].lower(), pieces[2].strip()
            if not task:
                return
            if chat_id != user_id:
                self._send_private(user_id, "Comandos remotos exigem conversa privada autorizada com o bot.")
                return
            from core.agent_controls import settings
            controls = settings(name)
            if not controls["enabled"] or not controls["hearing"]:
                self._send_private(user_id, "A escuta de comandos Telegram desse agente está desativada.")
                return
            if self.stop_event.is_set():
                return
            try:
                result = self.engine.start(
                    task, agent=name, deliver="panel", origin="telegram",
                    extra={"telegram_user_id": user_id, "telegram_chat_id": chat_id})
            except ValueError as exc:
                self._send_private(user_id, f"Tarefa recusada: {str(exc)[:200]}")
                return
            self._send_private(user_id, f"Tarefa recebida: {result['id']} ({name}).")
            self.log(f"SYS: Telegram task queued — {result['id']} ({name})")
            return
        if command in ("/status", "/result") and len(pieces) == 2:
            tid = pieces[1]
            task = self.engine.get(tid) if _TASK_ID.fullmatch(tid) else None
            if (not task or task.get("origin") != "telegram"
                    or task.get("telegram_user_id") != user_id
                    or task.get("telegram_chat_id") != chat_id):
                self._send_private(user_id, "Tarefa não encontrada para esta conta e conversa.")
                return
            if command == "/result" and task.get("status") == "done":
                self._send_private(user_id, f"{tid}\n{str(task.get('result') or '')[:3700]}")
            else:
                self._send_private(user_id, f"{tid}: {task.get('status', 'unknown')}")

    def _process_voice(self, msg, voice, user_id, chat_id):
        from core.telegram_voice import MAX_BYTES, MAX_SECONDS, LocalVoiceTranscriber, download
        caption = msg.get("caption")
        parts = caption.strip().split() if isinstance(caption, str) else []
        if len(parts) != 2 or parts[0].lower() not in ("/task", f"/task@{self.username}"):
            self._send_private(user_id, "Envie o áudio com a legenda /task agente.")
            return
        agent = parts[1].lower()
        from core.agent_controls import settings
        if agent not in self.engine.agents():
            self._send_private(user_id, "Agente desconhecido.")
            return
        controls = settings(agent)
        if not controls["enabled"] or not controls["hearing"]:
            self._send_private(user_id, "A escuta de comandos Telegram desse agente está desativada.")
            return
        file_id, size, duration = voice.get("file_id"), voice.get("file_size"), voice.get("duration")
        if (not isinstance(file_id, str) or not file_id or len(file_id) > 512
                or type(size) is not int or not 0 < size <= MAX_BYTES
                or type(duration) is not int or not 0 < duration <= MAX_SECONDS):
            self._send_private(user_id, "Áudio inválido ou acima do limite de 60 segundos e 5 MiB.")
            return
        try:
            info = self._api("getFile", {"file_id": file_id})
            if not isinstance(info, dict):
                raise ValueError("invalid file information")
            data = download(self.token, info.get("file_path"))
            if self._voice_transcriber is None:
                self._voice_transcriber = LocalVoiceTranscriber()
            text = self._voice_transcriber.transcribe(data)
            if not text or len(text) > 3000:
                raise ValueError("empty or excessively long transcription")
        except Exception as exc:
            self.log(f"ERR: Telegram voice transcription failed — {type(exc).__name__}")
            self._send_private(user_id, "Não foi possível transcrever o áudio localmente. "
                               "Verifique o Whisper base e as dependências instaladas.")
            return
        if self.stop_event.is_set():
            return
        current = load_api_keys().get("telegram_commands") or {}
        try:
            token, allowed = parse_config(current)
        except ValueError:
            return
        if (current.get("enabled") is not True or current.get("voice_enabled") is not True
                or token != self.token or (user_id, chat_id) not in allowed):
            return
        code = secrets.token_hex(8)
        self._pending_voice[(user_id, chat_id)] = (
            time.monotonic() + 300, code, f"/task {agent} {text}")
        self._send_private(user_id, f"Transcrição para {agent}:\n{text}\n\n"
                           f"Confirme na conversa de origem em até 5 minutos: /confirm {code}")

    def run(self):
        self.since = int(time.time())
        try:
            while not self.stop_event.is_set():
                try:
                    bot_id, offset = self._init_cursor()
                    break
                except RuntimeError as exc:
                    if "HTTP 401" in str(exc) or "HTTP 409" in str(exc):
                        raise
                    self.status = "reconnecting"
                    self.log(f"ERR: Telegram connection will retry — {exc}")
                    if self.stop_event.wait(5):
                        self.status = "stopped"
                        return
            else:
                self.status = "stopped"
                return
            self.status = "listening"
            self.log("SYS: Telegram command listener connected.")
            while not self.stop_event.is_set():
                try:
                    updates = self._api("getUpdates", {
                        "offset": offset, "timeout": 10, "allowed_updates": ["message"]})
                except RuntimeError as exc:
                    if "HTTP 401" in str(exc) or "HTTP 409" in str(exc):
                        raise
                    self.status = "reconnecting"
                    self.log(f"ERR: Telegram listener will retry — {exc}")
                    if self.stop_event.wait(5):
                        break
                    continue
                self.status = "listening"
                if not isinstance(updates, list):
                    raise RuntimeError("Telegram returned invalid updates")
                for update in updates:
                    if self.stop_event.is_set():
                        break
                    if not isinstance(update, dict) or type(update.get("update_id")) is not int:
                        raise RuntimeError("Telegram returned an invalid update ID")
                    update_id = update["update_id"]
                    if self._claim(bot_id, update_id):
                        self._process(update)
                    offset = max(offset, update_id + 1)
            self.status = "stopped"
        except RuntimeError as exc:
            self.status = f"error: {exc}"
            self.log(f"ERR: Telegram listener stopped — {exc}")
        except Exception as exc:
            self.status = f"error: {type(exc).__name__}"
            self.log(f"ERR: Telegram listener stopped — {type(exc).__name__}")
        finally:
            from core import remote_policy
            remote_policy.unregister_sender("telegram", getattr(self, "_remote_sender", None))

    def start(self):
        from core import remote_policy
        self._remote_sender = self._remote_send
        remote_policy.register_sender("telegram", self._remote_sender, self._remote_authorized)
        self.status = "connecting"
        self.thread = threading.Thread(target=self.run, name="telegram-commands", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        from core import remote_policy
        remote_policy.unregister_sender("telegram", getattr(self, "_remote_sender", None))
        self.status = "stopping"


def start(engine, player=None):
    global _listener
    with _lock:
        if _listener and _listener.thread and _listener.thread.is_alive():
            raise ValueError("Telegram listener is already running")
        raw = load_api_keys().get("telegram_commands") or {}
        token, allowed = parse_config(raw)
        from memory.config_manager import get_base_dir
        _listener = TelegramListener(token, allowed, engine, player,
                                     get_base_dir() / "memory" / "telegram_cursor.sqlite3")
        _listener.start()


def stop():
    with _lock:
        if _listener and _listener.thread and _listener.thread.is_alive():
            _listener.stop()


def status():
    with _lock:
        return _listener.status if _listener else "stopped"
