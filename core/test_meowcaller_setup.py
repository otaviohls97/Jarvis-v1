import unittest
from unittest.mock import patch

import setup


class MeowCallerSetupTest(unittest.TestCase):
    def test_missing_go_is_nonfatal(self):
        with patch.object(setup.shutil, "which", return_value=None):
            self.assertFalse(setup._install_meowcaller())

    def test_build_uses_pinned_module_without_modifying_it(self):
        with patch.object(setup.shutil, "which", return_value="/usr/bin/go"), \
             patch.object(setup.Path, "mkdir"), patch.object(setup.Path, "is_file", return_value=True), \
             patch.object(setup.subprocess, "run") as run:
            self.assertTrue(setup._install_meowcaller())
            command = run.call_args.args[0]
            self.assertEqual(command[:3], ["/usr/bin/go", "build", "-mod=readonly"])
            self.assertEqual(run.call_args.kwargs["cwd"], setup.HERE / "integrations" / "meowcaller")


if __name__ == "__main__":
    unittest.main()
