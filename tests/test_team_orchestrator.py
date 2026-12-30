"""Unit tests for the pure-Python multi-agent orchestrator (core.team_workflow).

All tests run offline with mocked LLM providers — no real API keys or network
access required. Run with:

    QT_QPA_PLATFORM=offscreen pytest -q
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core import security_gate
from core.team_workflow import (
    TeamOrchestrator,
    WorkflowConfig,
    load_agent_profile,
)


class TeamOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.log_file = self.tmp / "logs" / "team_workflow.jsonl"
        self._patches = [
            mock.patch.object(security_gate, "AUDIT_LOG_FILE", self.tmp / "logs" / "security_audit.jsonl"),
            mock.patch.object(security_gate, "USER_KEYS_FILE", self.tmp / "config" / "user_api_keys.json"),
        ]
        for p in self._patches:
            p.start()
        security_gate.clear_all_sessions()

    def tearDown(self):
        security_gate.clear_all_sessions()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_loads_existing_agent_profiles(self):
        for role in ("general", "researcher", "secretary", "sales", "market", "marketing", "media", "supervisor"):
            prof = load_agent_profile(role)
            self.assertEqual(prof["name"], role)
            self.assertTrue(len(prof["instructions"]) > 0, f"Empty instructions for {role}")

    def test_sequential_flow_passes_previous_report(self):
        seen: list[tuple[str, str]] = []

        def fake_llm(prompt, *, agent, system, api_key=None, execution_mode="auto"):
            seen.append((agent, prompt))
            return f"report-from-{agent}"

        orch = TeamOrchestrator(llm_fn=fake_llm)
        res = orch.run(
            "Launch campaign",
            ["researcher", "marketing"],
            config=WorkflowConfig(mode="sequential", log_file=self.log_file),
        )
        self.assertEqual(res.status, "done", res.error)
        self.assertEqual(res.result, "report-from-marketing")
        self.assertEqual([a for a, _ in seen], ["researcher", "marketing"])
        self.assertIn("report-from-researcher", seen[1][1])
        self.assertTrue(self.log_file.exists())

    def test_parallel_flow_and_supervisor_synthesis(self):
        def fake_llm(prompt, *, agent, system, api_key=None, execution_mode="auto"):
            if agent == "supervisor":
                self.assertIn("sales-ok", prompt)
                self.assertIn("market-ok", prompt)
                return "final-synthesis"
            return f"{agent}-ok"

        orch = TeamOrchestrator(llm_fn=fake_llm)
        res = orch.run(
            "Quarterly review",
            ["sales", "market"],
            config=WorkflowConfig(mode="parallel", log_file=self.log_file),
        )
        self.assertEqual(res.status, "done", res.error)
        self.assertEqual(res.result, "final-synthesis")
        self.assertEqual(len(res.steps), 3)

    def test_supervisor_controlled_handoff_and_loop_guard(self):
        calls: list[str] = []

        def fake_llm(prompt, *, agent, system, api_key=None, execution_mode="auto"):
            calls.append(agent)
            if agent == "supervisor":
                if len(calls) == 1:
                    return json.dumps({"handoff": "researcher", "task": "Find 3 competitors"})
                return json.dumps({"final": "Done after competitor research"})
            return "Competitors: A, B, C"

        orch = TeamOrchestrator(llm_fn=fake_llm)
        res = orch.run(
            "Analyze market",
            ["researcher", "sales"],
            config=WorkflowConfig(mode="supervisor", max_iterations=5, log_file=self.log_file),
        )
        self.assertEqual(res.status, "done", res.error)
        self.assertEqual(res.result, "Done after competitor research")
        self.assertEqual(calls, ["supervisor", "researcher", "supervisor"])

        # Loop guard stops infinite handoffs at max_iterations
        def looping_llm(prompt, *, agent, system, api_key=None, execution_mode="auto"):
            if agent == "supervisor":
                return json.dumps({"handoff": "researcher", "task": "keep digging"})
            return "more data"

        res_loop = TeamOrchestrator(llm_fn=looping_llm).run(
            "Infinite loop",
            ["researcher"],
            config=WorkflowConfig(mode="supervisor", max_iterations=3, log_file=self.log_file),
        )
        self.assertEqual(res_loop.status, "failed")
        self.assertIn("max_iterations", res_loop.error)
        self.assertEqual(res_loop.iterations, 3)

    def test_security_gate_blocks_low_rbac_and_missing_byok(self):
        called = False

        def fake_llm(prompt, *, agent, system, api_key=None, execution_mode="auto"):
            nonlocal called
            called = True
            return f"ok:{execution_mode}:{api_key}"

        orch = TeamOrchestrator(llm_fn=fake_llm)

        # Level 1 without BYOK cannot run specialist agents / remote API
        s1 = security_gate.open_session({"user_id": "guest1", "name": "Guest", "level": 1}, auth_method="voice_id")
        res_denied = orch.run(
            "Run research",
            ["researcher"],
            config=WorkflowConfig(mode="sequential", require_security_gate=True, requires_remote_api=True, log_file=self.log_file),
            session=s1,
        )
        self.assertEqual(res_denied.status, "denied")
        self.assertIn("security_gate_denied", res_denied.error)
        self.assertFalse(called)

        # Level 4 with personal BYOK key is allowed and receives its own BYOK key
        security_gate.set_user_gemini_key("dev4", "AIzaDevFourByokKey12345")
        s4 = security_gate.open_session({"user_id": "dev4", "name": "Dev", "level": 4}, auth_method="voice_id")
        res_ok = orch.run(
            "Run research",
            ["researcher"],
            config=WorkflowConfig(mode="sequential", require_security_gate=True, requires_remote_api=True, log_file=self.log_file),
            session=s4,
        )
        self.assertEqual(res_ok.status, "done", res_ok.error)
        self.assertEqual(res_ok.result, "ok:gemini:AIzaDevFourByokKey12345")

    def test_step_timeout_returns_timeout_status(self):
        async def slow_llm(prompt, *, agent, system, api_key=None, execution_mode="auto"):
            await asyncio.sleep(0.5)
            return "too late"

        orch = TeamOrchestrator(llm_fn=slow_llm)
        res = orch.run(
            "Slow task",
            ["researcher"],
            config=WorkflowConfig(mode="sequential", step_timeout=0.05, log_file=self.log_file),
        )
        self.assertEqual(res.status, "timeout")
        self.assertIn("step_timeout", res.error)

    def test_clean_cancellation(self):
        evt = threading.Event()
        calls: list[str] = []

        def fake_llm(prompt, *, agent, system, api_key=None, execution_mode="auto"):
            calls.append(agent)
            evt.set()
            return "first done"

        orch = TeamOrchestrator(llm_fn=fake_llm)
        res = orch.run(
            "Cancel mid-flight",
            ["researcher", "sales"],
            config=WorkflowConfig(mode="sequential", log_file=self.log_file),
            cancel_event=evt,
        )
        self.assertEqual(res.status, "cancelled")
        self.assertTrue(res.cancelled)
        self.assertEqual(calls, ["researcher"])

    def test_compatibility_wrappers_import_without_external_frameworks(self):
        from actions import crewai_team, langgraph_team, team_runner

        self.assertEqual(team_runner.TOOL["name"], "team_runner")
        self.assertEqual(langgraph_team.TOOL["name"], "langgraph_team")
        self.assertEqual(crewai_team.TOOL["name"], "crewai_team")


if __name__ == "__main__":
    unittest.main()
