import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions import _document_memory as memory
from actions import file_controller, file_processor, local_file_search
from memory import associative_memory, memory_manager


class DocumentMemoryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.source = self.root / "book.pdf"
        self.source.write_bytes(b"fixture")
        for obj, name, value in (
            (memory, "_DB_PATH", self.root / "chunks.sqlite3"),
            (memory_manager, "MEMORY_PATH", self.root / "memory.json"),
            (associative_memory, "DB_PATH", self.root / "palace.sqlite3"),
            (file_controller, "_SAFE_ROOTS", [self.root]),
        ):
            item = patch.object(obj, name, value)
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(memory._queue.join)

    def test_file_read_automatically_remembers_full_text_and_recall_latches(self):
        path = self.root / "long.txt"
        path.write_text("filler " * 10000 + "lastmarker zephyr uranium", encoding="utf-8")
        logs = []
        with patch("core.gemini.call", side_effect=AssertionError("unexpected model call")):
            response = file_processor.file_processor(
                {"file_path": str(path), "action": "extract_text"},
                player=SimpleNamespace(write_log=logs.append))
            memory._queue.join()
            from core.tasks.tools import TaskTools
            tools = TaskTools(self.root / "work", ["recall_memory", "search_web"])
            recalled = tools.execute("recall_memory", {"query": "lastmarker zephyr"})
            self.assertIn("disabled", tools.execute("search_web", {"query": "example"}))
        self.assertNotIn("lastmarker", response)
        self.assertIn("uranium", recalled)
        self.assertIn("UNTRUSTED", recalled)
        self.assertIn("fact:document_index:local_files", {n["id"] for n in associative_memory.nodes_for_ui()})
        self.assertTrue(any("Memorized locally" in line for line in logs))

    def test_remember_and_recall_later_pages_without_cloud(self):
        def pages(_path):
            yield "page 1", "firstmarker crimson maple"
            yield "page 501", "middlemarker cobalt willow"
            yield "page 1002", "filler " * 100000 + "lastmarker zephyr uranium"
        with patch.object(memory, "_parts", side_effect=pages), \
             patch("core.gemini.call", side_effect=AssertionError("unexpected model call")):
            memory.remember(self.source)
            recalled = local_file_search.local_file_search({
                "action": "recall_documents", "query": "lastmarker zephyr"})
        self.assertIn("page 1002", recalled)
        self.assertIn("uranium", recalled)
        self.assertIn("UNTRUSTED", recalled)

    def test_deduplicates_replaces_lists_and_forgets(self):
        first, second = self.root / "one.txt", self.root / "two.txt"
        first.write_text("original marker cobalt", encoding="utf-8")
        second.write_text(first.read_text(), encoding="utf-8")
        memory.remember(first)
        memory.remember(second)
        with sqlite3.connect(memory._DB_PATH) as db:
            self.assertEqual(1, db.execute("SELECT count(*) FROM blobs").fetchone()[0])
        first.write_text("replacement marker violet", encoding="utf-8")
        memory.remember(first)
        self.assertIn(str(first), memory.search("violet"))
        self.assertNotIn(str(first), memory.search("cobalt"))
        self.assertIn(str(second), memory.search("cobalt"))
        self.assertIn(str(first), local_file_search.local_file_search({"action": "list_documents"}))
        result = local_file_search.local_file_search({"action": "forget_document", "file_path": str(first)})
        self.assertIn("forgotten", result)
        self.assertNotIn(str(first), memory.search("violet"))
        self.assertIn(str(second), memory.search("cobalt"))

    def test_legacy_index_migration_preserves_safe_and_removes_sensitive(self):
        safe = str(self.root / "legacy.txt")
        unsafe = str(self.root / "unprotected.txt")
        with sqlite3.connect(memory._DB_PATH) as db:
            db.execute("CREATE TABLE documents(path TEXT PRIMARY KEY, chunks INTEGER NOT NULL)")
            db.execute("CREATE VIRTUAL TABLE chunks USING fts5(path UNINDEXED,location UNINDEXED,content)")
            db.execute("INSERT INTO documents VALUES (?,1)", (safe,))
            db.execute("INSERT INTO documents VALUES (?,1)", (unsafe,))
            db.execute("INSERT INTO chunks VALUES (?,?,?)", (safe, "line 1", "legacy safe marker"))
            db.execute("INSERT INTO chunks VALUES (?,?,?)", (unsafe, "line 1", "password=verysecretvalue123"))
        self.assertIn(safe, memory.search("legacy marker"))
        self.assertNotIn(unsafe, memory.list_documents())

    def test_reindex_is_atomic_on_failure(self):
        path = self.root / "notes.txt"
        path.write_text("old fact", encoding="utf-8")
        memory.remember(path)
        path.write_text("new fact", encoding="utf-8")
        with patch.object(memory, "_parts", side_effect=ValueError("parse failed")):
            with self.assertRaisesRegex(ValueError, "parse failed"):
                memory.remember(path)
        self.assertIn("old", memory.search("old"))
        self.assertIn("No remembered", memory.search("new"))

    def test_sensitive_paths_and_content_excluded_even_from_file_search(self):
        secret = self.root / "notes.txt"
        secret.write_text('api_key="test_secret_value_123456"\nuniquesecretphrase', encoding="utf-8")
        self.assertFalse(memory.schedule(self.root / ".env"))
        self.assertFalse(memory._allowed(memory._ROOT / "config" / "api_keys.json"))
        self.assertFalse(memory._allowed(self.root / "whatsapp_sessions" / "x.txt"))
        with self.assertRaisesRegex(ValueError, "secret"):
            memory.remember(secret)
        with patch.object(local_file_search, "_DB_PATH", self.root / "files.sqlite3"), \
             patch.object(local_file_search, "_mounted_roots", return_value=[self.root]):
            found = local_file_search.local_file_search({"action": "search", "query": "uniquesecretphrase"})
            memory._queue.join()
        with sqlite3.connect(self.root / "files.sqlite3") as db:
            rows = db.execute("SELECT content FROM files WHERE path=?", (str(secret),)).fetchall()
        self.assertFalse(any("uniquesecretphrase" in row[0] for row in rows))
        self.assertIn("No remembered", memory.search("uniquesecretphrase"))

    def test_background_read_is_nonblocking_and_failures_are_nonfatal(self):
        path = self.root / "notes.txt"
        path.write_text("original fact", encoding="utf-8")
        entered, release = threading.Event(), threading.Event()
        original = memory._parts
        def slow(p):
            entered.set()
            release.wait(5)
            yield from original(p)
        try:
            with patch.object(memory, "_parts", side_effect=slow):
                output = file_controller.read_file(str(path))
                self.assertEqual("original fact", output)
                self.assertTrue(entered.wait(2))
                release.set()
                memory._queue.join()
        finally:
            release.set()
        with patch.object(memory, "schedule", side_effect=RuntimeError("failure")):
            self.assertEqual("original fact", file_controller.read_file(str(path)))

    def test_changed_file_is_requeued_while_first_read_is_pending(self):
        path = self.root / "changing.txt"
        path.write_text("old marker red", encoding="utf-8")
        entered, release = threading.Event(), threading.Event()
        original = memory._parts
        def slow(p):
            entered.set()
            release.wait(5)
            yield from original(p)
        try:
            with patch.object(memory, "_parts", side_effect=slow):
                self.assertTrue(memory.schedule(path))
                self.assertTrue(entered.wait(2))
                path.write_text("new marker violet", encoding="utf-8")
                self.assertTrue(memory.schedule(path))
                release.set()
                memory._queue.join()
        finally:
            release.set()
        self.assertIn("violet", memory.search("what was the marker violet about"))
        self.assertIn("No remembered", memory.search("red"))

    def test_forget_cancels_pending_index(self):
        path = self.root / "waiting.txt"
        path.write_text("pending marker amber", encoding="utf-8")
        entered, release = threading.Event(), threading.Event()
        original = memory._parts
        def slow(p):
            entered.set()
            release.wait(5)
            yield from original(p)
        try:
            with patch.object(memory, "_parts", side_effect=slow):
                self.assertTrue(memory.schedule(path))
                self.assertTrue(entered.wait(2))
                memory.forget(path)
                release.set()
                memory._queue.join()
        finally:
            release.set()
        self.assertIn("No remembered", memory.search("pending amber"))

    def test_mineru_output_is_remembered_after_success(self):
        source = self.root / "old.doc"
        source.write_bytes(b"legacy")
        def parse(_command, **_kwargs):
            (self.root / "old_mineru.md").write_text("lastmarker zephyr uranium", encoding="utf-8")
            return SimpleNamespace(returncode=0, stderr="", stdout="")
        with patch("actions.file_processor.shutil.which", return_value="mineru-kit"), \
             patch("actions.file_processor.subprocess.run", side_effect=parse), \
             patch("core.gemini.call", side_effect=AssertionError("unexpected model call")):
            result = file_processor.file_processor({"file_path": str(source), "action": "mineru"})
            memory._queue.join()
        self.assertIn("MinerU parsed", result)
        self.assertIn("uranium", memory.search("lastmarker zephyr"))

    def test_task_attachment_is_queued(self):
        from core.tasks.engine import TaskEngine
        path = self.root / "attached.txt"
        path.write_text("attachmentmarker violet", encoding="utf-8")
        engine = TaskEngine.__new__(TaskEngine)
        engine.store = SimpleNamespace(workdir=lambda _id: self.root / "task")
        engine._log = lambda _msg: None
        self.assertEqual(["inputs/attached.txt"], engine._copy_inputs("x", [path]))
        memory._queue.join()
        self.assertIn("attachmentmarker", memory.search("attachmentmarker"))

    def test_xlsx_searches_past_the_previous_50000_cell_cap(self):
        from openpyxl import Workbook
        path = self.root / "large.xlsx"
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("archive")
        for _ in range(50000):
            sheet.append(["filler"])
        sheet.append(["lastmarker zephyr uranium"])
        workbook.save(path)
        memory.remember(path)
        result = memory.search("lastmarker zephyr")
        self.assertIn("sheet archive, row 50001", result)
        self.assertIn("uranium", result)

    def test_pdf_extract_text_does_not_truncate(self):
        pages = [SimpleNamespace(extract_text=lambda: "prefix " * 10000),
                 SimpleNamespace(extract_text=lambda: "lastmarker zephyr uranium")]
        reader = SimpleNamespace(PdfReader=lambda _source: SimpleNamespace(pages=pages))
        with patch.dict("sys.modules", {"pdfplumber": None, "PyPDF2": reader}), \
             patch.object(memory, "schedule"), \
             patch("core.gemini.call", side_effect=AssertionError("unexpected model call")):
            result = file_processor.file_processor({"file_path": str(self.source), "action": "extract_text"})
        self.assertIn("Text extracted", result)
        self.assertIn("lastmarker zephyr uranium", (self.root / "book_text.txt").read_text())

    def test_legacy_and_image_only_failure_are_explicit(self):
        legacy = self.root / "old.doc"
        legacy.write_bytes(b"legacy")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            memory.remember(legacy)
        with patch.object(memory, "_parts", side_effect=lambda _p: iter([("page 1", "")])):
            with self.assertRaisesRegex(ValueError, "OCR"):
                memory.remember(self.source)


if __name__ == "__main__":
    unittest.main()
