import tempfile
import unittest
from pathlib import Path

from core.tasks.engine import TaskEngine
from core.tasks.tools import TaskTools


ROOT = Path(__file__).resolve().parent.parent


class SpecialistTasksTests(unittest.TestCase):
    def test_profiles_route_to_the_requested_agent_and_bind_memory(self):
        names = {"secretary", "sales", "market", "marketing", "media", "supervisor"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                autostart=False)
            for name in names:
                task = engine.start("Prepare a plan", agent=name, deliver="silent")
                profile = engine.agents()[name]
                self.assertEqual(task["agent"], name)
                tools = TaskTools(root / name, profile.tools, agent_id=profile.name)
                self.assertIn("recall_memory", tools.names)
                self.assertIn("recall_agent_memory", tools.names)
                self.assertNotIn("search_agent_memories", tools.names)

    def test_unknown_agent_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                autostart=False)
            with self.assertRaisesRegex(ValueError, "unknown agent"):
                engine.start("Prepare a plan", agent="misspelled-agent")
            self.assertEqual(engine.list(), [])

    def test_secretary_role_reaches_worker_and_result_is_persisted(self):
        requests = []

        def ask(system, turns, declarations):
            requests.append((system, turns, declarations))
            return {"text": "A proposed schedule.", "calls": []}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = TaskEngine(root / "tasks", root / "reports", [ROOT / "agents"],
                                ask_fn=ask, autostart=False)
            task = engine.start("Plan my week", agent="secretary", deliver="silent")
            engine._flags[task["id"]] = {"cancel": False, "finish": False, "halt": False}
            engine._work(task["id"])
            result = engine.get(task["id"])
            self.assertEqual(result["status"], "done")
            self.assertEqual(result["result"], "A proposed schedule.")
            self.assertIn("[YOUR ROLE: Personal secretary]", requests[0][0])
            self.assertIn("recall_memory", {d["name"] for d in requests[0][2]})
            self.assertTrue(Path(result["report"]).is_file())


if __name__ == "__main__":
    unittest.main()
