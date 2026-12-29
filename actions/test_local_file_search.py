import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions import _document_memory as memory
from actions import local_file_search as search
from core import gemini
from memory import associative_memory


class LocalFileSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "memory" / "index.sqlite3"
        self.roots = self.root / "data"
        self.roots.mkdir()
        self.patches = [
            patch.object(search, "_DB_PATH", self.db_path),
            patch.object(search, "_mounted_roots", return_value=[self.roots]),
            patch.object(memory, "_DB_PATH", self.root / "documents.sqlite3"),
            patch.object(associative_memory, "DB_PATH", self.root / "palace.sqlite3"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(memory._queue.join)

    def test_search_indexes_local_document_text_and_date_filter(self):
        document = self.roots / "meeting-notes.txt"
        document.write_text("Invoice total was $42.50 and paid on 2024-06-02.",
                            encoding="utf-8")

        result = search.local_file_search({
            "action": "search",
            "query": "invoice total paid",
            "max_results": 5,
        })

        self.assertIn(str(document), result)
        self.assertIn("$42.50", result)

        today = document.stat().st_mtime
        from datetime import datetime
        date_text = datetime.fromtimestamp(today).date().isoformat()
        filtered = search.local_file_search({
            "action": "search",
            "query": "invoice",
            "before": date_text,
        })
        self.assertIn(str(document), filtered)

    def test_media_can_be_enriched_later_without_cloud_fallback(self):
        image = self.roots / "photo.jpg"
        image.write_bytes(b"placeholder")
        search._index()

        with patch.object(search, "_media_text",
                          return_value=("", "no local vision model")):
            search._index(analyze_media=True)
        with sqlite3.connect(self.db_path) as db:
            pending = db.execute(
                "SELECT content_mtime_ns FROM files WHERE path=?", (str(image),)
            ).fetchone()[0]
        self.assertIsNone(pending)

        with patch.object(search, "_media_text",
                          return_value=("red bicycle beside a tree", "")):
            result = search.local_file_search({
                "action": "search",
                "query": "red bicycle",
                "kind": "image",
                "analyze_media": True,
            })
        self.assertIn(str(image), result)

    def test_visual_analysis_refuses_remote_calls_without_local_model(self):
        with patch("core.gemini._local_pipeline_settings",
                   return_value=(False, "")), \
                patch("core.gemini.call") as cloud_call, \
                patch("core.gemini._provider_call") as provider_call:
            text, warning = search._local_vision_text(b"image-bytes", "image/jpeg")
        self.assertEqual(text, "")
        self.assertIn("no verified local vision model", warning)
        cloud_call.assert_not_called()
        provider_call.assert_not_called()

    def test_visual_analysis_pins_the_configured_local_provider(self):
        provider_id = "openai_compat@ollama"
        with patch("core.gemini._local_pipeline_settings",
                   return_value=(True, provider_id)), \
                patch("core.gemini._provider_call",
                      return_value=SimpleNamespace(text="uma bicicleta vermelha")) as local_call, \
                patch("core.gemini.call") as fallback_call:
            text, warning = search._local_vision_text(b"image-bytes", "image/jpeg")
        self.assertEqual(text, "uma bicicleta vermelha")
        self.assertEqual(warning, "")
        self.assertEqual(local_call.call_args.args[0],
                         gemini.PROVIDER_PREFIX + provider_id)
        fallback_call.assert_not_called()

    def test_unindexed_hidden_cache_is_not_walked(self):
        cache = self.roots / ".cache"
        cache.mkdir()
        (cache / "private.txt").write_text("needle", encoding="utf-8")
        visible = self.roots / "visible.txt"
        visible.write_text("needle", encoding="utf-8")

        result = search.local_file_search({
            "action": "search",
            "query": "needle",
        })

        self.assertIn(str(visible), result)
        self.assertNotIn(str(cache / "private.txt"), result)


if __name__ == "__main__":
    unittest.main()
