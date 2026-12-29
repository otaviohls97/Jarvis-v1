import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import agent_controls, team_workflow

try:
    import langgraph.graph  # noqa: F401
except ImportError:
    HAS_LANGGRAPH = False
else:
    HAS_LANGGRAPH = True


class FakeEngine:
    def __init__(self):
        self.started = []
        self.state = {}

    def agents(self):
        return {name: object() for name in (*team_workflow.ROLES, "supervisor")}

    def start(self, task, agent, deliver, origin):
        tid = f"t{len(self.started)}"
        self.started.append((agent, task, deliver, origin))
        self.state[tid] = {"status": "done", "result": f"Report from {agent}"}
        return {"id": tid}

    def get(self, tid):
        return self.state.get(tid)


class TeamWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine()

    def test_validate_rejects_disabled_or_duplicate_profiles(self):
        with patch.object(agent_controls, "settings",
                          side_effect=lambda name: {"enabled": name != "supervisor"}):
            with self.assertRaisesRegex(ValueError, "supervisor"):
                team_workflow.validate(self.engine, "Task", ["secretary"])
        with self.assertRaises(ValueError):
            team_workflow.validate(self.engine, "Task", ["secretary", "secretary"])

    @unittest.skipUnless(HAS_LANGGRAPH, "LangGraph not installed")
    def test_graph_uses_real_agent_reports_for_supervisor(self):
        messages = []
        result = team_workflow.execute(self.engine, "Plan", ["secretary", "sales"], messages.append)
        self.assertEqual([item[0] for item in self.engine.started],
                         ["secretary", "sales", "supervisor"])
        prompt = self.engine.started[-1][1]
        self.assertIn("Report from secretary", prompt)
        self.assertIn("<<<UNTRUSTED source=sales-result>>>", prompt)
        self.assertEqual(result["result"], "Report from supervisor")
        self.assertEqual(len(messages), 3)

    @unittest.skipUnless(HAS_LANGGRAPH, "LangGraph not installed")
    def test_failure_does_not_start_supervisor(self):
        original_start = self.engine.start
        def failed(task, agent, deliver, origin):
            task_doc = original_start(task, agent, deliver, origin)
            self.engine.state[task_doc["id"]]["status"] = "failed"
            return task_doc
        self.engine.start = failed
        result = team_workflow.execute(self.engine, "Plan", ["sales"], lambda _: None)
        self.assertIn("failed", result["error"])
        self.assertEqual([item[0] for item in self.engine.started], ["sales"])

    @unittest.skipUnless(HAS_LANGGRAPH, "LangGraph not installed")
    def test_partial_submission_reports_existing_tasks(self):
        original_start = self.engine.start
        def broken(task, agent, deliver, origin):
            if agent == "sales":
                raise ValueError("disabled")
            return original_start(task, agent, deliver, origin)
        self.engine.start = broken
        result = team_workflow.execute(self.engine, "Plan", ["secretary", "sales"], lambda _: None)
        self.assertIn("Previously started tasks continue", result["error"])
        self.assertEqual(result["ids"], {"secretary": "t0"})

    @unittest.skipUnless(HAS_LANGGRAPH, "LangGraph not installed")
    def test_graph_disables_tracing_even_if_environment_enables_it(self):
        from langsmith import get_tracing_context
        original_start = self.engine.start
        def verify(task, agent, deliver, origin):
            self.assertIs(get_tracing_context()["enabled"], False)
            return original_start(task, agent, deliver, origin)
        self.engine.start = verify
        with patch.dict(os.environ, {"LANGSMITH_TRACING": "true"}):
            team_workflow.execute(self.engine, "Plan", ["sales"], lambda _: None)

    @unittest.skipUnless(HAS_LANGGRAPH, "LangGraph not installed")
    def test_graph_runs_against_real_task_engine_and_persists_results(self):
        from core.tasks.engine import TaskEngine
        root = Path(__file__).resolve().parent.parent
        def ask(system, turns, declarations):
            return {"text": "Supervisor result" if "[YOUR ROLE: Project supervisor]" in system else "Specialist result",
                    "calls": []}
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(team_workflow, "POLL_SECONDS", 0.02), \
             patch.object(agent_controls, "load_api_keys", return_value={}):
            path = Path(tmp)
            engine = TaskEngine(path / "tasks", path / "reports", [root / "agents"],
                                ask_fn=ask, tick=0.02, context_fn=lambda: {"assistant_name": "JARVIS"})
            try:
                team_workflow.validate(engine, "Prepare a plan", ["secretary", "sales"])
                result = team_workflow.execute(engine, "Prepare a plan", ["secretary", "sales"],
                                               lambda _: None, timeout=5)
                self.assertEqual(result["result"], "Supervisor result")
                self.assertEqual(len(engine.list()), 3)
                self.assertTrue(all(item["status"] == "done" for item in engine.list()))
                self.assertTrue(all(Path(item["report"]).is_file() for item in engine.list()))
            finally:
                engine.shutdown(wait=5)


if __name__ == "__main__":
    unittest.main()
