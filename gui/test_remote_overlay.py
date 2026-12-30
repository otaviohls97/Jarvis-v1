"""Headless Qt test verifying RemoteKeyOverlay displays CONEXÃO REMOTA and the pairing key."""
from __future__ import annotations

import unittest

from PyQt6.QtWidgets import QApplication, QLabel

from gui.overlays import RemoteKeyOverlay


class RemoteKeyOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_displays_conexao_remota_and_pairing_key(self):
        ov = RemoteKeyOverlay(
            url="https://meu-pc.tailnet.ts.net",
            key="ABCD2345",
            manual_url="https://meu-pc.tailnet.ts.net",
            pairing_key="pair-key-xyz-9876",
        )
        try:
            texts = [lbl.text() for lbl in ov.findChildren(QLabel)]
            self.assertTrue(any("CONEXÃO REMOTA" in t for t in texts), texts)
            self.assertIn("pair-key-xyz-9876", texts)
            self.assertIn("ABCD2345", texts)
            self.assertEqual(ov._copy_btn.text(), "COPIAR CHAVE")
            ov._copy_pairing_key()
            self.assertEqual(self._app.clipboard().text(), "pair-key-xyz-9876")
        finally:
            ov._ctimer.stop()
            ov.deleteLater()


if __name__ == "__main__":
    unittest.main()
