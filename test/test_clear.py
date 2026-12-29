"""Tests for the clear command."""

import unittest

from test.support import PROMPT, LshellTestCase


class TestClear(LshellTestCase):
    """clear is always available, also when no such program is installed."""

    def test_terminal_is_cleared(self):
        """The prompt comes back at the top."""
        child = self.spawn_lshell()
        for command in ("clear", "true && clear"):
            with self.subTest(command=command):
                child.sendline(command)
                child.expect_exact("\x1b[H\x1b[2J\x1b[3J")
                child.expect_exact(PROMPT)

    def test_other_outputs_stay_clean(self):
        """No control sequence goes to a pipe or a simple terminal."""
        result = self.run_lshell("clear\necho status $?", env={"TERM": "xterm"})
        self.assertNotIn("\x1b", result.stdout)
        self.assertIn("status 0\n", result.stdout)


if __name__ == "__main__":
    unittest.main()
