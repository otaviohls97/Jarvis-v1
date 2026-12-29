import unittest

from core.integration_ui import allowed_request, local_origin


class IntegrationUiPolicyTests(unittest.TestCase):
    def test_only_the_selected_loopback_origin_is_allowed(self):
        origin = local_origin("http://127.0.0.1:5678/editor")
        for address in ("http://127.0.0.1:5678/api", "ws://127.0.0.1:5678/socket",
                        "data:image/png;base64,AAAA", "about:blank"):
            self.assertTrue(allowed_request(origin, address))
        for address in ("https://example.com/", "http://localhost:5678/",
                        "http://127.0.0.1:8080/", "http://127.0.0.1.evil:5678/",
                        "http://u:p@127.0.0.1:5678/", "http://@127.0.0.1:5678/",
                        "file:///etc/passwd"):
            self.assertFalse(allowed_request(origin, address))

    def test_rejects_remote_or_credentialed_panel_addresses(self):
        for address in ("https://example.com/", "http://127.0.0.1:abc/",
                        "http://u:p@localhost/", "http://localhost/?token=secret",
                        "file:///tmp/test", "http://127.0.0.1:80/#token",
                        "http://localhost:0/", "http://@localhost/"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                local_origin(address)

    def test_https_allows_only_matching_secure_websockets(self):
        origin = local_origin("https://localhost:4443")
        self.assertTrue(allowed_request(origin, "wss://localhost:4443/ws"))
        self.assertFalse(allowed_request(origin, "ws://localhost:4443/ws"))


if __name__ == "__main__":
    unittest.main()
