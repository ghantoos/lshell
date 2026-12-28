"""Checks on the configuration file shipped with lshell."""

import ast
import configparser
import os
import unittest

TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Commands that can start another program, by a key, an option or a script.
RUNS_PROGRAMS = {
    "awk", "bash", "ed", "emacs", "env", "find", "less", "man", "more", "nano",
    "perl", "python", "python3", "sh", "tar", "vi", "vim", "xargs",
}  # fmt: skip


class TestSampleConfig(unittest.TestCase):
    """Administrators start from this file, so its values must be safe."""

    def setUp(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(os.path.join(TOPDIR, "etc", "lshell.conf"), encoding="utf-8")
        self.default = parser["default"]

    def test_sudo_commands_cannot_run_programs(self):
        """sudo drops the noexec library, so these would give a root shell."""
        commands = ast.literal_eval(self.default["sudo_commands"])
        self.assertEqual(RUNS_PROGRAMS.intersection(commands), set())

    def test_no_shell_escape_by_default(self):
        """No command may run other programs unless the administrator says so."""
        self.assertNotIn("allowed_shell_escape", self.default)


if __name__ == "__main__":
    unittest.main()
