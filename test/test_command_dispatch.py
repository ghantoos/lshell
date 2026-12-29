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


class TestHelpWithOtherCommands(LshellTestCase):
    """help is a command like the others in a longer line."""

    def test_following_commands_run(self):
        """Nothing is dropped after an operator."""
        for line in (
            "help && echo reached",
            "help; echo reached",
            "help;echo reached",
            "help || true; echo reached",
            "help | cat && echo reached",
            "? && echo reached",
        ):
            with self.subTest(line=line):
                output = self.run_lshell(line).stdout
                self.assertIn("lshow  source  true\nreached\n", output)

    def test_following_commands_are_checked(self):
        """The policy applies to the whole line."""
        result = self.run_lshell("help && id", "--strict", "1")
        self.assertIn('forbidden command: "id"', result.stdout)
        config = self.config(forbidden="[';']")
        output = self.run_lshell("help; echo reached", config=config).stdout
        self.assertIn('forbidden character: ";"', output)
        self.assertNotIn("reached\n", output.splitlines(True))

    def test_help_alone(self):
        """The list of commands is printed once."""
        for line in ("help", "?", "help echo", "help # comment"):
            with self.subTest(line=line):
                result = self.run_lshell(line)
                self.assertEqual(result.stdout.count("lshow"), 1, result.stdout)
                self.assertEqual(result.returncode, 0)

    def test_lshow_keeps_its_command_line(self):
        """lshow explains a whole command line."""
        output = self.run_lshell("lshow echo a && echo reached").stdout
        self.assertNotIn("reached\n", output.splitlines(True))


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
