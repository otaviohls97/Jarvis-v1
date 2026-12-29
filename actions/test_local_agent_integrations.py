import json
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from actions import gpt_researcher, moneyprinter, trading_agents
from core import local_agent_api


class LocalAgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        recorded = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                recorded.append(("GET", self.path, self.headers.get("X-API-Key"), None))
                if self.path == "/api/reports":
                    data = {"reports": [{"id": "sample"}]}
                elif self.path == "/api/reports/sample":
                    data = {"report": {"id": "sample", "report": "Verified report"}}
                elif self.path == "/api/v1/video_materials":
                    data = {"data": {"files": [{"name": "clip.mp4",
                                                 "file": "clip.mp4"}]}}
                elif self.path.startswith("/api/v1/tasks"):
                    data = {"data": {"tasks": [{"task_id": "job1", "state": 1,
                                                 "progress": 10}]}}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                body = json.loads(self.rfile.read(length))
                recorded.append(("POST", self.path, self.headers.get("X-API-Key"), body))
                response = ({"research_id": "sample"} if self.path == "/report/"
                            else {"data": {"task_id": "job1"}})
                encoded = json.dumps(response).encode()
                self.send_response(202)
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, _format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.config = {
            "gpt_researcher": {"base_url": self.base, "api_key": "test-key"},
            "moneyprinter": {"base_url": self.base, "api_key": "video-key"},
        }

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def test_api_settings_reject_remote_hosts_and_redirects(self):
        with patch("memory.config_manager.load_api_keys",
                   return_value={"gpt_researcher": {"base_url": "https://example.com"}}):
            with self.assertRaisesRegex(local_agent_api.LocalAgentError, "loopback"):
                local_agent_api.service_config("gpt_researcher", self.base)
        with patch("memory.config_manager.load_api_keys",
                   return_value={"gpt_researcher": {"base_url": "http://u:p@localhost"}}):
            with self.assertRaises(local_agent_api.LocalAgentError):
                local_agent_api.service_config("gpt_researcher", self.base)
        with patch("memory.config_manager.load_api_keys",
                   return_value={"gpt_researcher": {"api_key": False}}):
            with self.assertRaisesRegex(local_agent_api.LocalAgentError, "API key"):
                local_agent_api.service_config("gpt_researcher", self.base)

    def test_gpt_researcher_status_and_report_are_local_and_untrusted(self):
        with patch("memory.config_manager.load_api_keys", return_value=self.config):
            status = gpt_researcher.gpt_researcher({"action": "status"})
            report = gpt_researcher.gpt_researcher(
                {"action": "report", "report_id": "sample"})
        self.assertIn("reports=1", status)
        self.assertIn("<<<UNTRUSTED source=gpt-researcher-report>>>", report)
        self.assertIn("Verified report", report)
        self.assertEqual(self.requests, [
            ("GET", "/api/reports", "test-key", None),
            ("GET", "/api/reports/sample", "test-key", None),
        ])

    def test_gpt_researcher_start_requires_confirmation(self):
        captured = {}
        with patch("memory.config_manager.load_api_keys", return_value=self.config), \
             patch.object(gpt_researcher.confirm, "pending_title", return_value=""), \
             patch.object(gpt_researcher.confirm, "request",
                          side_effect=lambda **kwargs: captured.update(kwargs) or "pending"):
            result = gpt_researcher.gpt_researcher({
                "action": "start", "task": "Compare local products", "source": "local"})
            self.assertEqual(result, "pending")
            self.assertEqual(self.requests, [])
            accepted = captured["run"]()
        self.assertIn("status=unverified", accepted)
        self.assertIn("report_id=sample", accepted)
        self.assertEqual(self.requests[0][1], "/report/")
        self.assertEqual(self.requests[0][3]["report_source"], "local")
        self.assertTrue(self.requests[0][3]["generate_in_background"])
        self.assertIn("external providers", captured["detail"])

    def test_moneyprinter_lists_local_materials_and_tasks(self):
        with patch("memory.config_manager.load_api_keys", return_value=self.config):
            materials = moneyprinter.moneyprinter({"action": "materials"})
            tasks = moneyprinter.moneyprinter({"action": "tasks"})
        self.assertIn("clip.mp4", materials)
        self.assertIn("job1", tasks)
        self.assertTrue(all(path.startswith("/api/v1/") for _, path, *_ in self.requests))

    def test_moneyprinter_render_requires_confirmation_and_forces_local_options(self):
        captured = {}
        params = {"action": "create", "subject": "Local demo", "script": "A short script.",
                  "terms": "local, demo", "material": "clip.mp4"}
        with patch("memory.config_manager.load_api_keys", return_value=self.config), \
             patch.object(moneyprinter.confirm, "pending_title", return_value=""), \
             patch.object(moneyprinter.confirm, "request",
                          side_effect=lambda **kwargs: captured.update(kwargs) or "pending"):
            result = moneyprinter.moneyprinter(params)
            self.assertEqual(result, "pending")
            self.assertEqual(self.requests, [])
            queued = captured["run"]()
        self.assertIn("status=unverified", queued)
        request = self.requests[0]
        self.assertEqual(request[1], "/api/v1/videos")
        body = request[3]
        self.assertEqual(body["video_source"], "local")
        self.assertEqual(body["video_materials"], [{"provider": "local", "url": "clip.mp4"}])
        self.assertEqual(body["voice_name"], "no-voice")
        self.assertEqual(body["bgm_volume"], 0)
        self.assertFalse(body["subtitle_enabled"])
        self.assertIn("job1", queued)

    def test_moneyprinter_rejects_paths_and_empty_search_terms(self):
        with patch("memory.config_manager.load_api_keys", return_value=self.config), \
             patch.object(moneyprinter.confirm, "request") as gate:
            for material, terms in (("../clip.mp4", "demo"), ("clip.mp4", " , ")):
                result = moneyprinter.moneyprinter({
                    "action": "create", "subject": "demo", "script": "script",
                    "terms": terms, "material": material})
                self.assertIn("status=failed", result)
            gate.assert_not_called()
        self.assertEqual(self.requests, [])

    def test_tradingagents_runs_only_approved_fixed_cli_arguments(self):
        captured = {}
        with patch.object(trading_agents, "load_api_keys", return_value={
            "trading_agents": {"base_url": "http://127.0.0.1:11434/v1",
                               "model": "qwen-local"}}), \
             patch.object(trading_agents.shutil, "which", return_value="/usr/bin/tradingagents"), \
             patch.object(trading_agents.confirm, "pending_title", return_value=""), \
             patch.object(trading_agents.confirm, "request",
                          side_effect=lambda **kwargs: captured.update(kwargs) or "pending"), \
             patch.object(trading_agents.subprocess, "run",
                          return_value=SimpleNamespace(returncode=0, stdout='{"answer":"analysis"}',
                                                       stderr="")) as run:
            result = trading_agents.trading_agents(
                {"action": "research", "question": "Analyze AAPL fundamentals"})
            self.assertEqual(result, "pending")
            run.assert_not_called()
            accepted = captured["run"]()
        self.assertIn("<<<UNTRUSTED source=trading-agents>>>", accepted)
        command = run.call_args.args[0]
        self.assertEqual(command, ["/usr/bin/tradingagents", "-p",
                                   "Analyze AAPL fundamentals", "--json"])
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["env"]["TRADINGAGENTS_MODEL"], "qwen-local")

    def test_tradingagents_never_accepts_nonlocal_model_url(self):
        with patch.object(trading_agents, "load_api_keys", return_value={
            "trading_agents": {"base_url": "https://provider.example", "model": "model"}}), \
             patch.object(trading_agents.shutil, "which", return_value="/usr/bin/tradingagents"):
            result = trading_agents.trading_agents({"action": "status"})
        self.assertIn("status=failed", result)

    def test_tradingagents_partial_cli_result_is_not_claimed_complete(self):
        captured = {}
        with patch.object(trading_agents, "load_api_keys", return_value={
            "trading_agents": {}}), \
             patch.object(trading_agents.shutil, "which", return_value="/usr/bin/tradingagents"), \
             patch.object(trading_agents.confirm, "pending_title", return_value=""), \
             patch.object(trading_agents.confirm, "request",
                          side_effect=lambda **kwargs: captured.update(kwargs) or "pending"), \
             patch.object(trading_agents.subprocess, "run",
                          return_value=SimpleNamespace(returncode=3, stdout='{"answer":"partial"}',
                                                       stderr="limit")):
            trading_agents.trading_agents({"action": "research", "question": "Compare markets"})
            result = captured["run"]()
        self.assertIn("status=unverified", result)
        self.assertIn("partial", result)


if __name__ == "__main__":
    unittest.main()
