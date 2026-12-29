import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, MagicMock, patch

from core import ollama_actions


DECLARATIONS = [{
    "name": "open_app",
    "description": "Open an application",
    "parameters": {
        "type": "OBJECT",
        "properties": {"app": {"type": "STRING"}},
        "required": ["app"],
    },
}]


class OllamaActionTests(unittest.TestCase):
    def test_planner_sends_request_only_to_local_ollama(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"message": {"tool_calls": [
            {"function": {"name": "open_app", "arguments": {"app": "calculator"}}}
        ]}}
        session = MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = response
        with patch.object(ollama_actions, "_settings",
                          return_value=("http://127.0.0.1:11434", "test")), \
                patch("requests.Session", return_value=session):
            name, args = ollama_actions.plan("open calculator", DECLARATIONS)
        self.assertEqual((name, args), ("open_app", {"app": "calculator"}))
        self.assertFalse(session.trust_env)
        self.assertFalse(session.post.call_args.kwargs["allow_redirects"])

    def test_rejects_unknown_tool_and_invalid_arguments(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"message": {"tool_calls": [
            {"function": {"name": "open_app", "arguments": {"app": 42}}}
        ]}}
        session = MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = response
        with patch.object(ollama_actions, "_settings",
                          return_value=("http://localhost:11434", "test")), \
                patch("requests.Session", return_value=session), \
                self.assertRaises(ValueError):
            ollama_actions.plan("open calculator", DECLARATIONS)

    def test_rejects_remote_address(self):
        with patch("memory.config_manager.get_provider_config",
                   return_value={"base_url": "https://example.com", "model": "test"}), \
                patch("core.llm_client.get_llm_settings",
                      return_value=("http://localhost:11434", "test")), \
                self.assertRaises(ValueError):
            ollama_actions._settings()

    def test_native_ollama_request_against_local_server(self):
        requests_seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                requests_seen.append((self.path, json.loads(self.rfile.read(length))))
                body = json.dumps({"message": {"tool_calls": [
                    {"function": {"name": "open_app",
                                  "arguments": {"app": "calculator"}}}
                ]}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                address = f"http://127.0.0.1:{server.server_port}"
                with patch.object(ollama_actions, "_settings",
                                  return_value=(address, "test-model")):
                    result = ollama_actions.plan("open calculator", DECLARATIONS)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(result, ("open_app", {"app": "calculator"}))
        path, payload = requests_seen[0]
        self.assertEqual(path, "/api/chat")
        self.assertEqual(payload["tools"][0]["function"]["parameters"]["type"], "object")


class OllamaDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_planner_falls_back_without_execution(self):
        dispatch = AsyncMock()
        with patch.object(ollama_actions, "plan", side_effect=OSError("offline")):
            result = await ollama_actions.execute("open calculator", DECLARATIONS, dispatch)
        self.assertIn("status=unavailable", result)
        dispatch.assert_not_awaited()

    async def test_success_and_attempted_failure_do_not_fall_back(self):
        dispatch = AsyncMock(return_value="opened")
        with patch.object(ollama_actions, "plan",
                          return_value=("open_app", {"app": "calculator"})):
            result = await ollama_actions.execute("open calculator", DECLARATIONS, dispatch)
        self.assertIn("status=attempted", result)
        self.assertIn("opened", result)
        dispatch.assert_awaited_once_with("open_app", {"app": "calculator"})

        dispatch = AsyncMock(side_effect=RuntimeError("failed after start"))
        with patch.object(ollama_actions, "plan",
                          return_value=("open_app", {"app": "calculator"})):
            result = await ollama_actions.execute("open calculator", DECLARATIONS, dispatch)
        self.assertIn("status=attempted", result)
        self.assertIn("do not automatically repeat", result)


if __name__ == "__main__":
    unittest.main()
