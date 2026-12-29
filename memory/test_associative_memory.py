import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memory import associative_memory as brain
from memory import memory_manager


class AssociativeMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "memory.sqlite3"
        self.db_path_patch = patch.object(brain, "DB_PATH", self.db_path)
        self.db_path_patch.start()
        self.memory_path_patch = patch.object(
            memory_manager, "MEMORY_PATH", Path(self.temp_dir.name) / "long_term.json")
        self.memory_path_patch.start()

    def tearDown(self):
        self.memory_path_patch.stop()
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def test_turns_are_searchable_and_linked_locally(self):
        user_id = brain.record_turn(
            "user", "Projeto Apollo usa Python para memória local persistente", "session-a")
        assistant_id = brain.record_turn(
            "assistant", "Apollo usa Python e memória local para persistência", "session-a")

        matches = brain.search("Apollo memória")
        self.assertEqual({user_id, assistant_id}, {item["id"] for item in matches})
        links = brain.links_for_ui()
        self.assertIn("same-session", {link["kind"] for link in links})
        self.assertIn("similar", {link["kind"] for link in links})

    def test_fact_reconciliation_removes_deleted_nodes_and_links(self):
        first = ("projects", "apollo", "Projeto Apollo usa memória local", "2025-01-01")
        second = ("projects", "memory", "Memória local do projeto Apollo", "2025-01-02")
        brain.replace_facts([first, second])
        brain.replace_facts([first])

        self.assertEqual(["fact:projects:apollo"],
                         [node["id"] for node in brain.nodes_for_ui()])
        self.assertEqual([], brain.links_for_ui())

    def test_invalid_role_is_rejected(self):
        with self.assertRaises(ValueError):
            brain.record_turn("system", "not a conversation turn", "session-a")

    def test_recall_and_ui_include_facts_and_conversation_turns(self):
        memory = memory_manager._empty_memory()
        memory["projects"]["mineru"] = {
            "value": "Use MinerU locally for scanned PDF and Office documents",
            "updated": "2025-01-03",
        }
        memory_manager.save_memory(memory)
        turn_id = brain.record_turn(
            "user", "Please parse scanned PDFs with MinerU", "session-b")

        recalled = memory_manager.search_memory("MinerU scanned PDF")
        self.assertIn("projects/mineru", recalled)
        self.assertIn("conversation/user", recalled)
        self.assertIn("<<<UNTRUSTED source=memory-archive>>>", recalled)
        self.assertIn(turn_id, {item["id"] for item in memory_manager.all_entries_for_ui()})

        memory_manager.forget_conversation(turn_id)
        self.assertNotIn(turn_id, {
            item["id"] for item in memory_manager.all_entries_for_ui()
        })


if __name__ == "__main__":
    unittest.main()
