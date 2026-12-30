"""Tests for core.access_levels RBAC hierarchy and tool mappings."""
from __future__ import annotations

import unittest

from core import access_levels as al


class AccessLevelsTests(unittest.TestCase):
    def test_hierarchy_levels_1_to_5(self):
        self.assertEqual([int(lv) for lv in al.AccessLevel], [1, 2, 3, 4, 5])
        levels = al.list_levels()
        self.assertEqual(len(levels), 5)
        self.assertEqual(levels[0]["level"], 1)
        self.assertEqual(levels[4]["level"], 5)

    def test_tool_mapping_and_fail_closed_default(self):
        self.assertEqual(al.required_level("web_search"), al.AccessLevel.LEVEL_1)
        self.assertEqual(al.required_level("weather_report"), al.AccessLevel.LEVEL_1)
        self.assertEqual(al.required_level("flight_finder"), al.AccessLevel.LEVEL_1)
        self.assertEqual(al.required_level("youtube_video"), al.AccessLevel.LEVEL_1)

        self.assertEqual(al.required_level("file_processor"), al.AccessLevel.LEVEL_2)
        self.assertEqual(al.required_level("local_file_search"), al.AccessLevel.LEVEL_2)

        self.assertEqual(al.required_level("send_message"), al.AccessLevel.LEVEL_3)
        self.assertEqual(al.required_level("postiz"), al.AccessLevel.LEVEL_3)

        self.assertEqual(al.required_level("code_helper"), al.AccessLevel.LEVEL_4)
        self.assertEqual(al.required_level("n8n_workflow"), al.AccessLevel.LEVEL_4)

        self.assertEqual(al.required_level("secretstore"), al.AccessLevel.LEVEL_5)
        self.assertEqual(al.required_level("file_controller"), al.AccessLevel.LEVEL_5)

        # Unknown tools fail-closed to Level 5
        self.assertEqual(al.required_level("nonexistent_dangerous_tool"), al.AccessLevel.LEVEL_5)

    def test_can_access_and_contact_allowlist(self):
        self.assertTrue(al.can_access(3, "web_search"))
        self.assertTrue(al.can_access(3, "file_processor"))
        self.assertTrue(al.can_access(3, "send_message"))
        self.assertFalse(al.can_access(3, "code_helper"))
        self.assertFalse(al.can_access(3, "secretstore"))

        u3 = {"level": 3, "allowed_contacts": ["Maria", "Grupo Família"]}
        self.assertTrue(al.check_contact_allowed(u3, "maria"))
        self.assertFalse(al.check_contact_allowed(u3, "Desconhecido"))
        # Empty allowlist means unrestricted within Level 3
        self.assertTrue(al.check_contact_allowed({"level": 3, "allowed_contacts": []}, "Qualquer Pessoa"))
        # Level 5 bypasses contact allowlist
        self.assertTrue(al.check_contact_allowed({"level": 5, "allowed_contacts": ["Maria"]}, "Outro"))

    def test_audited_levels(self):
        self.assertFalse(al.is_audited_level(1))
        self.assertFalse(al.is_audited_level(2))
        self.assertTrue(al.is_audited_level(3))
        self.assertTrue(al.is_audited_level(4))
        self.assertTrue(al.is_audited_level(5))


if __name__ == "__main__":
    unittest.main()
