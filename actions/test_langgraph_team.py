import unittest
from unittest.mock import Mock, patch

from actions import langgraph_team


class TeamActionTests(unittest.TestCase):
    def test_action_launches_worker_without_replacing_desktop_player(self):
        engine = Mock()
        player = Mock()
        workers = []
        def thread(*, target, **kwargs):
            worker = Mock()
            worker.start.side_effect = target
            workers.append(worker)
            return worker
        with patch.object(langgraph_team.desktop, "ensure", return_value=engine) as ensure, \
             patch.object(langgraph_team, "validate") as validate, \
             patch.object(langgraph_team, "execute", return_value={"result": "A report"}), \
             patch.object(langgraph_team.threading, "Thread", side_effect=thread):
            result = langgraph_team.langgraph_team({"task": "Plan", "agents": ["sales"]}, player)
            self.assertIn("status=started", result)
            ensure.assert_called_once_with()
            validate.assert_called_once_with(engine, "Plan", ["sales"])
            player.show_content.assert_called_once_with("MULTI-AGENT TEAM", "Supervisor report:\n\nA report")
            self.assertEqual(len(workers), 1)

    def test_invalid_input_never_starts_worker(self):
        with patch.object(langgraph_team.desktop, "ensure"), \
             patch.object(langgraph_team, "validate", side_effect=ValueError("disabled")), \
             patch.object(langgraph_team.threading, "Thread") as thread:
            result = langgraph_team.langgraph_team({"task": "Plan", "agents": ["sales"]})
            self.assertIn("status=failed", result)
            thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()
