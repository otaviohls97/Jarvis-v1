"""Local, opt-in PyTgCalls access to Telegram group voice chats."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import stat
import threading
from pathlib import Path

from memory.config_manager import get_base_dir

SUPPORTED_MEDIA = frozenset({".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac"})
MAX_MEDIA_BYTES = 50 * 1024 * 1024
_PHONE = re.compile(r"^\+?[0-9]{7,16}$")
_API_HASH = re.compile(r"^[A-Fa-f0-9]{32}$")
_CODE = re.compile(r"^[0-9]{4,8}$")
_lock = threading.RLock()
_service = None


class TelegramCallsError(ValueError):
    """Safe-to-display error without credentials or Telegram response bodies."""


def _validate_chat_id(chat_id) -> int:
    if type(chat_id) is not int or chat_id >= 0:
        raise TelegramCallsError(
            "Only Telegram group or channel voice chats are supported; "
            "ordinary one-to-one calls are not supported here.")
    return chat_id


def _media_path(name: str, media_dir: Path) -> Path:
    if (not isinstance(name, str) or not name or Path(name).name != name
            or "/" in name or "\\" in name):
        raise TelegramCallsError("Choose an audio file by name from Jarvis's call-media folder.")
    if Path(name).suffix.lower() not in SUPPORTED_MEDIA:
        raise TelegramCallsError("Only local audio files (MP3, M4A, OGG, OPUS, WAV, FLAC) are supported.")
    root = Path(media_dir).resolve()
    path = root / name
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise TelegramCallsError("That audio file is not available in Jarvis's call-media folder.") from None
    if resolved.parent != root or not resolved.is_file():
        raise TelegramCallsError("Choose a regular audio file inside Jarvis's call-media folder.")
    try:
        if resolved.stat().st_size <= 0 or resolved.stat().st_size > MAX_MEDIA_BYTES:
            raise TelegramCallsError("Audio files must be between 1 byte and 50 MiB.")
    except OSError:
        raise TelegramCallsError("That audio file could not be checked.") from None
    return resolved


def check_media_dependencies() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        raise TelegramCallsError(
            "Local audio playback requires ffmpeg and ffprobe on PATH; missing: "
            + ", ".join(missing) + ".")


class TelegramCallsService:
    """Owns one Telethon session and PyTgCalls instance on a dedicated loop.

    Login is initiated only by the local GUI. The Telegram user session is a
    Telethon SQLite file under memory/telegram_calls and is never serialized
    into Jarvis settings or sent to a remote service.
    """

    def __init__(self, base_dir: Path | None = None):
        self.base_dir = Path(base_dir or get_base_dir())
        self.session_dir = self.base_dir / "memory" / "telegram_calls"
        self.media_dir = self.base_dir / "memory" / "telegram_call_media"
        self.status = "disconnected"
        self._lock = threading.RLock()
        self._loop = None
        self._thread = None
        self._ready = threading.Event()
        self._closing = False
        self._operation_lock = None
        self._client = None
        self._calls = None
        self._phone = ""
        self._phone_code_hash = ""

    def _ensure_loop(self):
        with self._lock:
            if self._closing:
                raise TelegramCallsError("Telegram call service is shutting down.")
            if self._thread is None or not self._thread.is_alive():
                self._ready.clear()
                self._thread = threading.Thread(
                    target=self._run_loop, name="telegram-calls", daemon=True)
                self._thread.start()
        if not self._ready.wait(5):
            raise TelegramCallsError("Telegram call service could not start.")

    def _run_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            if self._closing:
                loop.close()
                self._ready.set()
                return
            self._loop = loop
            self._operation_lock = asyncio.Lock()
        loop.call_soon(self._ready.set)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()
            with self._lock:
                self._loop = None
                self._operation_lock = None
                self._ready.clear()

    async def _run_operation(self, coroutine):
        started = False
        try:
            async with self._operation_lock:
                started = True
                return await coroutine
        finally:
            if not started:
                coroutine.close()

    def _submit(self, coroutine, timeout=45):
        try:
            self._ensure_loop()
            with self._lock:
                loop = self._loop
                if self._closing or loop is None or not loop.is_running():
                    raise TelegramCallsError("Telegram call service is not running.")
                wrapped = self._run_operation(coroutine)
                try:
                    future = asyncio.run_coroutine_threadsafe(wrapped, loop)
                except Exception:
                    wrapped.close()
                    raise
        except BaseException:
            coroutine.close()
            raise
        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            future.cancel()
            raise TelegramCallsError(
                "Telegram did not respond in time; check the session status before retrying.") from None

    def _session_file(self):
        return self.session_dir / "jarvis.session"

    def _secure_session(self):
        if (not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY")
                or not hasattr(os, "fchmod") or os.open not in os.supports_dir_fd):
            return
        descriptors = []
        try:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            base = os.open(self.base_dir.resolve(), flags)
            descriptors.append(base)
            memory = os.open("memory", flags, dir_fd=base)
            descriptors.append(memory)
            directory = os.open("telegram_calls", flags, dir_fd=memory)
            descriptors.append(directory)
            os.fchmod(directory, 0o700)
            session = os.open("jarvis.session", os.O_RDONLY | os.O_NOFOLLOW
                              | getattr(os, "O_NONBLOCK", 0), dir_fd=directory)
            descriptors.append(session)
            if stat.S_ISREG(os.fstat(session).st_mode):
                os.fchmod(session, 0o600)
        except OSError:
            pass
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    def begin_login(self, api_id, api_hash: str, phone: str) -> str:
        if type(api_id) is not int or api_id <= 0:
            raise TelegramCallsError("Enter the numeric API ID from my.telegram.org.")
        if not isinstance(api_hash, str) or not _API_HASH.fullmatch(api_hash):
            raise TelegramCallsError("Enter the 32-character API hash from my.telegram.org.")
        if not isinstance(phone, str) or not _PHONE.fullmatch(phone):
            raise TelegramCallsError("Enter a valid phone number in international format.")
        return self._submit(self._begin_login(api_id, api_hash, phone))

    async def _begin_login(self, api_id, api_hash, phone):
        if self.status not in ("disconnected", "error") or self._client is not None:
            raise TelegramCallsError("A Telegram call session is already active.")
        self.status = "connecting"
        try:
            from telethon import TelegramClient
            self.session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            expected_dir = self.base_dir.resolve() / "memory" / "telegram_calls"
            if self.session_dir.is_symlink() or self.session_dir.resolve() != expected_dir:
                raise TelegramCallsError("The Telegram session directory must be a local Jarvis folder.")
            if self._session_file().is_symlink():
                raise TelegramCallsError("The Telegram session file cannot be a symbolic link.")
            self._secure_session()
            client = TelegramClient(str(self.session_dir / "jarvis"), api_id, api_hash)
            self._client = client
            await client.connect()
            self._secure_session()
            if await client.is_user_authorized():
                return await self._start_calls()
            sent = await client.send_code_request(phone)
            self._phone = phone
            self._phone_code_hash = sent.phone_code_hash
            self.status = "awaiting_code"
            return "A Telegram sign-in code was requested. Enter it in Jarvis; it will not be logged."
        except BaseException as exc:
            self.status = f"error: {type(exc).__name__}"
            if self._client is not None:
                try:
                    await self._disconnect()
                except Exception:
                    pass
            self._secure_session()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise TelegramCallsError(
                f"Telegram sign-in could not start ({type(exc).__name__}).") from None

    def submit_code(self, code: str, password: str = "") -> str:
        if (self.status != "awaiting_password"
                and (not isinstance(code, str) or not _CODE.fullmatch(code))):
            raise TelegramCallsError("Enter the numeric code Telegram sent.")
        if not isinstance(password, str) or len(password) > 256:
            raise TelegramCallsError("The password is invalid.")
        return self._submit(self._submit_code(code, password))

    async def _submit_code(self, code, password):
        if self._client is None or self.status not in ("awaiting_code", "awaiting_password"):
            raise TelegramCallsError("Start a Telegram sign-in from Jarvis first.")
        try:
            from telethon.errors import SessionPasswordNeededError
            if self.status == "awaiting_password":
                if not password:
                    return "Telegram requires the account's two-step verification password."
                await self._client.sign_in(password=password)
            else:
                try:
                    await self._client.sign_in(
                        self._phone, code, phone_code_hash=self._phone_code_hash)
                except SessionPasswordNeededError:
                    self.status = "awaiting_password"
                    if not password:
                        return "Telegram requires the account's two-step verification password."
                    await self._client.sign_in(password=password)
            self._secure_session()
            self._phone = ""
            self._phone_code_hash = ""
            return await self._start_calls()
        except TelegramCallsError:
            raise
        except Exception as exc:
            self._secure_session()
            raise TelegramCallsError(
                f"Telegram sign-in was not completed ({type(exc).__name__}).") from None

    async def _start_calls(self):
        try:
            from pytgcalls import PyTgCalls
            from pytgcalls.pytgcalls_session import PyTgCallsSession
            # 3.0.1 otherwise fetches version information from GitHub on start.
            PyTgCallsSession.notice_displayed = True
            calls = PyTgCalls(self._client)
            self._calls = calls
            await calls.start()
            self.status = "connected"
            self._secure_session()
            return "Telegram group-call controls are connected."
        except BaseException as exc:
            if self._client is not None:
                try:
                    await self._disconnect()
                except Exception:
                    pass
            self.status = f"error: {type(exc).__name__}"
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise TelegramCallsError(
                f"PyTgCalls could not start ({type(exc).__name__}).") from None

    def group_calls(self) -> list[int]:
        return self._submit(self._group_calls())

    async def _group_calls(self):
        if self.status != "connected" or self._calls is None:
            raise TelegramCallsError("Connect a Telegram account in Jarvis first.")
        active = await self._calls.group_calls
        return sorted(_validate_chat_id(chat_id) for chat_id in active)

    def play_audio(self, chat_id: int, filename: str) -> str:
        chat_id = _validate_chat_id(chat_id)
        path = _media_path(filename, self.media_dir)
        check_media_dependencies()
        return self._submit(self._play_audio(chat_id, path))

    async def _play_audio(self, chat_id: int, path: Path):
        if self.status != "connected" or self._calls is None:
            raise TelegramCallsError("Connect a Telegram account in Jarvis first.")
        try:
            from pytgcalls.types import GroupCallConfig
            await self._calls.play(
                chat_id, str(path), config=GroupCallConfig(auto_start=False))
            return f"Audio playback started for group voice chat {chat_id}."
        except Exception as exc:
            raise TelegramCallsError(
                f"Audio playback could not be confirmed ({type(exc).__name__}); "
                "check the call before retrying.") from None

    def leave(self, chat_id: int) -> str:
        chat_id = _validate_chat_id(chat_id)
        return self._submit(self._leave(chat_id))

    async def _leave(self, chat_id):
        if self.status != "connected" or self._calls is None:
            raise TelegramCallsError("Connect a Telegram account in Jarvis first.")
        try:
            await self._calls.leave_call(chat_id)
            return f"Left group voice chat {chat_id}."
        except Exception as exc:
            raise TelegramCallsError(
                f"Could not leave the group voice chat ({type(exc).__name__}).") from None

    def disconnect(self) -> str:
        return self._submit(self._disconnect())

    async def _disconnect(self):
        client, calls = self._client, self._calls
        if client is None:
            self.status = "disconnected"
            return "Telegram call session is already disconnected."
        failures = []
        if calls is not None:
            try:
                for chat_id in await calls.group_calls:
                    try:
                        await calls.leave_call(chat_id)
                    except Exception as exc:
                        failures.append(type(exc).__name__)
            except Exception as exc:
                failures.append(type(exc).__name__)
        try:
            await client.disconnect()
        except Exception as exc:
            failures.append(type(exc).__name__)
            self.status = f"error: {type(exc).__name__}"
            raise TelegramCallsError(
                f"Telegram could not disconnect ({type(exc).__name__}); retry disconnect.") from None
        self._client = None
        self._calls = None
        self._phone = ""
        self._phone_code_hash = ""
        if calls is not None and hasattr(calls, "executor"):
            calls.executor.shutdown(wait=False, cancel_futures=True)
        self._secure_session()
        if failures:
            self.status = "disconnected"
            raise TelegramCallsError(
                "Disconnected from Telegram, but leaving one or more calls could not be confirmed.") from None
        self.status = "disconnected"
        return "Disconnected from Telegram and left active group voice chats."

    def shutdown(self):
        """Stop the private asyncio loop; intended for application shutdown."""
        with self._lock:
            thread = self._thread
            if self._closing:
                return
            self._closing = True
        if thread and thread.is_alive():
            self._ready.wait(5)
        with self._lock:
            loop = self._loop
        try:
            if loop and loop.is_running():
                future = asyncio.run_coroutine_threadsafe(
                    self._run_operation(self._disconnect()), loop)
                try:
                    future.result(timeout=8)
                except TimeoutError:
                    future.cancel()
                    raise
        except Exception:
            self.status = "error: shutdown incomplete"
        if loop and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)


def service() -> TelegramCallsService:
    global _service
    with _lock:
        if _service is None:
            _service = TelegramCallsService()
        return _service
