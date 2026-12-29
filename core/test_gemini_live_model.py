import unittest

from core import gemini


class GeminiLiveModelTests(unittest.TestCase):
    def setUp(self):
        with gemini._cool_lock:
            gemini._cooldown.clear()
            gemini._gone.clear()

    def tearDown(self):
        with gemini._cool_lock:
            gemini._cooldown.clear()
            gemini._gone.clear()

    def test_latest_live_preview_is_selected_first(self):
        self.assertEqual(
            gemini.live_model(), "models/gemini-3.2-flash-live-preview")

    def test_quota_exhaustion_falls_back_to_previous_live_model(self):
        latest = "models/gemini-3.2-flash-live-preview"
        self.assertTrue(gemini.note_live_failure(latest, "429 RESOURCE_EXHAUSTED"))
        self.assertEqual(
            gemini.live_model(), "models/gemini-3.1-flash-live-preview")

    def test_unavailable_latest_model_falls_back_without_repeating_it(self):
        latest = "models/gemini-3.2-flash-live-preview"
        self.assertTrue(gemini.note_live_failure(latest, "404 model not found"))
        self.assertEqual(
            gemini.live_model(), "models/gemini-3.1-flash-live-preview")


if __name__ == "__main__":
    unittest.main()
