import threading
import unittest
from unittest.mock import Mock, patch

from core import confirm


class ConfirmConcurrencyTests(unittest.TestCase):
    def test_pending_confirmation_is_not_replaced_by_competing_request(self):
        entered, release = threading.Event(), threading.Event()
        def show(title, detail):
            entered.set()
            release.wait(3)

        with patch.object(confirm, "_pending", None), patch.object(confirm, "_show_cb", show), \
             patch.object(confirm, "_hide_cb", Mock()):
            first = threading.Thread(target=lambda: confirm.request(
                key="first", title="First", detail="", run=lambda: "first"))
            first.start()
            self.assertTrue(entered.wait(3))
            second = confirm.request(key="second", title="Second", detail="", run=lambda: "second")
            self.assertIn("already pending", second)
            self.assertEqual(confirm.pending_title(), "First")
            release.set()
            first.join()
            confirm.resolve(False)


if __name__ == "__main__":
    unittest.main()
