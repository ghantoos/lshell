"""Tests for choosing what runs a typed line."""

import glob
import unittest

from test.support import PROMPT, LshellTestCase


class TestExclamationMark(LshellTestCase):
    """lshell has no history expansion and no negation."""

    def test_leading_exclamation_mark(self):
        """The line is refused, and the session goes on."""
        for line in ("!ls", "! true", "!", "!!", " !ls"):
            with self.subTest(line=line):
                result = self.run_lshell(f"{line}\necho reached")
                self.assertNotIn("Traceback", result.stdout)
                self.assertIn(f"lshell: unknown syntax: {line.strip()}", result.stdout)
                self.assertIn("$ reached\n", result.stdout)
                self.assertEqual(result.returncode, 0)

    def test_after_another_command(self):
        """The previous line must not run again."""
        output = self.run_lshell("echo once\n!ls").stdout
        self.assertEqual(output.count("once\n"), 1)

    def test_completion(self):
        """The Tab key must not fail on such a line."""
        child = self.spawn_lshell()
        child.send("!ec\t\t")
        child.send("\x03")
        child.expect_exact(PROMPT)
        child.sendline("echo reached")
        child.expect_exact("\r\nreached\r\n")


class TestCompletionRunsNothing(LshellTestCase):
    """Completing a word must not run or log a command."""

    def test_no_logged_command(self):
        """Only the typed line is in the log."""
        child = self.spawn_lshell()
        child.send("unknown -x\t\t")
        child.send("\x03")
        child.expect_exact(PROMPT)
        child.sendline("echo reached")
        child.expect_exact("\r\nreached\r\n")
        child.expect_exact(PROMPT)
        (log,) = glob.glob(f"{self.tempdir}/*.log")
        with open(log, encoding="utf-8") as handle:
            commands = [line for line in handle if "CMD: " in line]
        self.assertEqual(len(commands), 1, commands)


if __name__ == "__main__":
    unittest.main()
