import json
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from actions import n8n_workflow


class N8nWorkflowTests(unittest.TestCase):
    def test_action_is_discoverable(self):
        from core.action_loader import discover_actions
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "n8n_workflow.py").touch()
            registry = discover_actions(Path(tmp), logger=lambda _message: None)
            self.assertTrue(registry.has("n8n_workflow"))

    def test_requires_human_confirmation_before_posting(self):
        config = {"n8n": {"workflows": {"draft": "/webhook/draft"}}}
        with patch.object(n8n_workflow, "load_api_keys", return_value=config), \
             patch.object(n8n_workflow.confirm, "pending_title", return_value=None), \
             patch.object(n8n_workflow.confirm, "request", return_value="pending") as gate, \
             patch.object(n8n_workflow, "_submit") as submit:
            result = n8n_workflow.n8n_workflow(
                {"action": "run", "workflow": "draft", "payload": '{"text":"hello"}'})
            self.assertEqual(result, "pending")
            submit.assert_not_called()
            self.assertIn('"text":"hello"', gate.call_args.kwargs["detail"])
            gate.call_args.kwargs["run"]()
            submit.assert_called_once()

    def test_real_confirmation_gate_runs_only_after_acceptance(self):
        config = {"n8n": {"workflows": {"draft": "/webhook/draft"}}}
        finished = threading.Event()
        with patch.object(n8n_workflow, "load_api_keys", return_value=config), \
             patch.object(n8n_workflow.confirm, "_show_cb", lambda *_args: None), \
             patch.object(n8n_workflow.confirm, "_hide_cb", None), \
             patch.object(n8n_workflow.confirm, "_log_cb", None), \
             patch.object(n8n_workflow, "_submit", side_effect=lambda *_args: finished.set()):
            try:
                result = n8n_workflow.n8n_workflow({"action": "run", "workflow": "draft"})
                self.assertIn("CONFIRMATION_PENDING", result)
                self.assertFalse(finished.is_set())
                n8n_workflow.confirm.resolve(True)
                self.assertTrue(finished.wait(2))
            finally:
                n8n_workflow.confirm.withdraw("n8n_workflow")

    def test_rejects_remote_addresses_unknown_paths_and_invalid_json(self):
        cases = [
            ({"base_url": "http://example.com", "workflows": {"x": "/webhook/x"}}, "{}"),
            ({"workflows": {"x": "/webhook/../admin"}}, "{}"),
            ({"workflows": {"x": "/webhook/x"}}, '{"value":NaN}'),
            ({"workflows": {"x": "/webhook/x"}}, "[]"),
            ({"workflows": {"x": "/webhook/x"}}, '{"value":"' + "x" * 400 + '"}'),
        ]
        for config, payload in cases:
            with self.subTest(config=config, payload=payload), \
                 patch.object(n8n_workflow, "load_api_keys", return_value={"n8n": config}), \
                 patch.object(n8n_workflow.confirm, "request") as gate:
                result = n8n_workflow.n8n_workflow(
                    {"action": "run", "workflow": "x", "payload": payload})
                self.assertIn("status=failed", result)
                gate.assert_not_called()

    def test_actual_local_webhook_and_redirect_are_not_claimed_complete(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                seen.append((self.path, json.loads(self.rfile.read(length)),
                             self.headers.get("Authorization")))
                self.send_response(302 if self.path.endswith("/redirect") else 200)
                self.send_header("Location", "http://example.com/")
                self.end_headers()

            def log_message(self, _format, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                result = n8n_workflow._submit(base, "/webhook/test", "test-token", {"x": 1}, "test")
                redirect = n8n_workflow._submit(base, "/webhook/redirect", "", {}, "redirect")
            finally:
                server.shutdown()
                worker.join()
        self.assertIn("status=unverified", result)
        self.assertIn("status=unverified", redirect)
        self.assertEqual(seen, [("/webhook/test", {"x": 1}, "Bearer test-token"),
                                ("/webhook/redirect", {}, None)])

    def test_timeout_does_not_claim_workflow_did_not_run(self):
        with patch.object(n8n_workflow.requests.Session, "post",
                          side_effect=n8n_workflow.requests.Timeout):
            result = n8n_workflow._submit("http://127.0.0.1:5678", "/webhook/test",
                                          "", {}, "test")
        self.assertIn("status=unverified", result)
        self.assertIn("do not retry automatically", result)


if __name__ == "__main__":
    unittest.main()
