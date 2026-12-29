import asyncio
import os
import shutil
import stat
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from core.telegram_calls import (
    TelegramCallsError, TelegramCallsService, _media_path, _validate_chat_id,
    check_media_dependencies,
)


class TelegramCallsValidationTests(unittest.TestCase):
    def test_only_negative_group_chat_ids_are_accepted(self):
        self.assertEqual(_validate_chat_id(-100123), -100123)
        for chat_id in (0, 123, True, "-100123", None):
            with self.subTest(chat_id=chat_id), self.assertRaises(TelegramCallsError):
                _validate_chat_id(chat_id)

    def test_media_rejects_urls_paths_and_unsupported_types(self):
        root = Path("memory/telegram_call_media")
        for name in ("https://example.test/a.mp3", "../a.mp3", "nested/a.mp3",
                     "a.mp3?token=x", "a.txt", ""):
            with self.subTest(name=name), self.assertRaises(TelegramCallsError):
                _media_path(name, root)

    def test_login_material_validation_is_local_and_strict(self):
        calls = TelegramCallsService(Path("."))
        with self.assertRaisesRegex(TelegramCallsError, "API ID"):
            calls.begin_login(0, "a" * 32, "+14155550123")
        with self.assertRaisesRegex(TelegramCallsError, "API hash"):
            calls.begin_login(12345, "not-a-hash", "+14155550123")
        with self.assertRaisesRegex(TelegramCallsError, "phone number"):
            calls.begin_login(12345, "a" * 32, "not-a-number")
        self.assertEqual(calls.status, "disconnected")

    def test_audio_requires_both_external_binaries(self):
        with patch("core.telegram_calls.shutil.which",
                   side_effect=lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None):
            with self.assertRaisesRegex(TelegramCallsError, "missing: ffprobe"):
                check_media_dependencies()


class TelegramCallsPlaybackTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(
        hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "fchmod") and os.open in os.supports_dir_fd,
        "requires descriptor-relative no-follow file operations",
    )
    async def test_rejected_session_symlinks_never_chmod_external_targets(self):
        root = Path.cwd() / f".telegram-calls-test-{uuid.uuid4().hex}"
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        fake_telethon = ModuleType("telethon")
        real_fchmod = os.fchmod
        touched = []

        def capture_fchmod(fd, mode):
            info = os.fstat(fd)
            touched.append((info.st_dev, info.st_ino))
            return real_fchmod(fd, mode)

        for kind in ("directory", "file"):
            with self.subTest(kind=kind):
                base = root / kind / "base"
                memory = base / "memory"
                memory.mkdir(parents=True)
                external = root / kind / "external"
                if kind == "directory":
                    external.mkdir(mode=0o755)
                    (memory / "telegram_calls").symlink_to(external, target_is_directory=True)
                else:
                    external.write_text("external")
                    external.chmod(0o644)
                    session = memory / "telegram_calls"
                    session.mkdir()
                    (session / "jarvis.session").symlink_to(external)
                before = external.stat()
                calls = TelegramCallsService(base)
                touched.clear()
                with patch.dict("sys.modules", {"telethon": fake_telethon}), \
                        patch.object(fake_telethon, "TelegramClient", create=True), \
                        patch("core.telegram_calls.os.fchmod", side_effect=capture_fchmod), \
                        self.assertRaises(TelegramCallsError):
                    await calls._begin_login(12345, "a" * 32, "+14155550123")
                after = external.stat()
                self.assertEqual(stat.S_IMODE(after.st_mode), stat.S_IMODE(before.st_mode))
                self.assertNotIn((before.st_dev, before.st_ino), touched)

    async def test_start_disables_upstream_github_version_check(self):
        class FakeSession:
            notice_displayed = False

        class FakeCalls:
            def __init__(self, client):
                self.client = client

            async def start(self):
                if not FakeSession.notice_displayed:
                    raise AssertionError("upstream version check was not disabled")

        fake_package = ModuleType("pytgcalls")
        fake_package.__path__ = []
        fake_package.PyTgCalls = FakeCalls
        fake_session = ModuleType("pytgcalls.pytgcalls_session")
        fake_session.PyTgCallsSession = FakeSession
        calls = TelegramCallsService(Path("."))
        calls._client = object()
        with patch.dict("sys.modules", {
            "pytgcalls": fake_package,
            "pytgcalls.pytgcalls_session": fake_session,
        }):
            await calls._start_calls()
        self.assertEqual(calls.status, "connected")
        self.assertTrue(FakeSession.notice_displayed)

    async def test_group_calls_property_is_awaited(self):
        class FakeCalls:
            @property
            async def group_calls(self):
                return {-2: object(), -5: object()}

        calls = TelegramCallsService(Path("."))
        calls.status = "connected"
        calls._calls = FakeCalls()
        self.assertEqual(await calls._group_calls(), [-5, -2])

    async def test_playback_never_auto_starts_a_group_call(self):
        class FakeGroupCallConfig:
            def __init__(self, auto_start=True):
                self.auto_start = auto_start

        class FakeCalls:
            async def play(self, chat_id, path, config):
                self.arguments = chat_id, path, config

        fake_package = ModuleType("pytgcalls")
        fake_package.__path__ = []
        fake_types = ModuleType("pytgcalls.types")
        fake_types.GroupCallConfig = FakeGroupCallConfig
        fake_calls = FakeCalls()
        calls = TelegramCallsService(Path("."))
        calls.status = "connected"
        calls._calls = fake_calls
        with patch.dict("sys.modules", {
            "pytgcalls": fake_package,
            "pytgcalls.types": fake_types,
        }):
            result = await calls._play_audio(-100123, Path("local-audio.ogg"))
        self.assertIn("playback started", result)
        self.assertEqual(fake_calls.arguments[0], -100123)
        self.assertFalse(fake_calls.arguments[2].auto_start)

    async def test_disconnect_attempts_every_leave_and_closes_client_after_failure(self):
        class FakeCalls:
            def __init__(self):
                self.left = []

            @property
            async def group_calls(self):
                return {-1: object(), -2: object()}

            async def leave_call(self, chat_id):
                self.left.append(chat_id)
                if chat_id == -1:
                    raise RuntimeError("leave failed")

        class FakeClient:
            async def disconnect(self):
                self.disconnected = True

        calls = TelegramCallsService(Path("."))
        backend, client = FakeCalls(), FakeClient()
        calls._client, calls._calls = client, backend
        calls.status = "connected"
        with self.assertRaisesRegex(TelegramCallsError, "leaving.*could not be confirmed"):
            await calls._disconnect()
        self.assertEqual(backend.left, [-1, -2])
        self.assertTrue(client.disconnected)
        self.assertIsNone(calls._client)
        self.assertEqual(calls.status, "disconnected")

    async def test_failed_disconnect_retains_client_for_retry(self):
        class FakeClient:
            async def disconnect(self):
                raise RuntimeError("connection error")

        calls = TelegramCallsService(Path("."))
        client = FakeClient()
        calls._client = client
        calls.status = "connected"
        with self.assertRaisesRegex(TelegramCallsError, "retry disconnect"):
            await calls._disconnect()
        self.assertIs(calls._client, client)
        self.assertEqual(calls.status, "error: RuntimeError")


class TelegramCallsThreadTests(unittest.TestCase):
    def test_simultaneous_first_operations_use_one_started_loop(self):
        calls = TelegramCallsService(Path("."))
        entered = threading.Event()
        release = threading.Event()
        original = calls._run_loop
        starts = []

        class CountingEvent(threading.Event):
            def __init__(self):
                super().__init__()
                self.waiters = 0
                self.waiters_lock = threading.Lock()
                self.two_waiters = threading.Event()

            def wait(self, timeout=None):
                with self.waiters_lock:
                    self.waiters += 1
                    if self.waiters == 2:
                        self.two_waiters.set()
                return super().wait(timeout)

        calls._ready = CountingEvent()

        def delayed_loop():
            starts.append(threading.get_ident())
            entered.set()
            release.wait(5)
            original()

        async def identify_loop():
            await asyncio.sleep(0)
            return id(asyncio.get_running_loop())

        calls._run_loop = delayed_loop
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(calls._submit, identify_loop())
                self.assertTrue(entered.wait(2))
                second = pool.submit(calls._submit, identify_loop())
                self.assertTrue(calls._ready.two_waiters.wait(2))
                release.set()
                self.assertEqual(first.result(5), second.result(5))
            self.assertEqual(len(starts), 1)
        finally:
            release.set()
            calls.shutdown()
        self.assertFalse(calls._thread.is_alive())

    def test_submitted_operations_are_serialized(self):
        calls = TelegramCallsService(Path("."))
        entered = threading.Event()
        release = threading.Event()
        order = []

        async def first():
            order.append("first-start")
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            order.append("first-end")

        async def second():
            order.append("second")

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                a = pool.submit(calls._submit, first())
                self.assertTrue(entered.wait(2))
                b = pool.submit(calls._submit, second())
                release.set()
                a.result(5)
                b.result(5)
            self.assertEqual(order, ["first-start", "first-end", "second"])
        finally:
            release.set()
            calls.shutdown()


if __name__ == "__main__":
    unittest.main()
