"""Tests for reading command lines that contain quotes and backslashes."""

import unittest

from test.support import PROMPT, LshellTestCase

from lshell import lexer


class TestContinuation(unittest.TestCase):
    """Decide whether a command goes on with the next line."""

    def test_complete_lines(self):
        """The other kind of quote, escapes and comments open nothing."""
        for line in (
            "",
            'echo "it\'s"',
            "echo it\\'s",
            "echo 'say \"'",
            'echo "a \\" b"',
            "echo 'a\\'",
            "echo a\\\\",
            "echo hi # it's",
            'echo "$(echo "a b")"',
        ):
            with self.subTest(line=line):
                self.assertIsNone(lexer.continuation(line))

    def test_incomplete_lines(self):
        """Open quotes and a final backslash need another line."""
        for line, reason in (
            ("echo 'a", "quote"),
            ('echo "it\'s', "quote"),
            ("echo '#", "quote"),
            ("echo 'a\\", "quote"),
            ("echo a\\", "backslash"),
            ("echo a\\\\\\", "backslash"),
            ('echo "a\\', "backslash"),
        ):
            with self.subTest(line=line):
                self.assertEqual(lexer.continuation(line), reason)


class TestInputLines(LshellTestCase):
    """Type such lines in a session."""

    def test_quotes_inside_quotes(self):
        """These lines are complete and must run at once."""
        for line, expected in (
            ('echo "it\'s"', "it's"),
            ("echo it\\'s", "it's"),
            ("echo 'say \"'", 'say "'),
            ("echo hi # it's", "hi"),
            ("echo a\\\\", "a\\"),
            ("\\echo plain", "plain"),
        ):
            with self.subTest(line=line):
                output = self.run_lshell(f"{line}\necho next").stdout
                self.assertIn(f"P:~$ {expected}\nP:~$ next\n", output)

    def test_several_lines(self):
        """A command can still be typed on several lines."""
        for lines, expected in (
            ("echo a\\\nb", "ab"),
            ("echo a \\\nb \\\nc", "a b c"),
            ("echo 'a\nb'", "ab"),
            ("echo \"it's\n fine\"", "it's fine"),
        ):
            with self.subTest(lines=lines):
                output = self.run_lshell(f"{lines}\necho next").stdout
                self.assertIn(f"> {expected}\nP:~$ next\n", output)

    def test_input_ends_inside_quotes(self):
        """Piped input must end the session instead of looping."""
        result = self.run_lshell("echo first\necho 'open")
        self.assertIn("$ first\n", result.stdout)
        self.assertIn("unexpected end of input", result.stdout)
        self.assertNotIn("openEOF", result.stdout)

    def test_input_ends_after_a_backslash(self):
        """The unfinished line runs as it is."""
        for line in ("echo last \\", "echo la\\\nst \\"):
            with self.subTest(line=line):
                result = self.run_lshell(line)
                self.assertIn("> last\n", result.stdout)
                self.assertNotIn("EOF", result.stdout)
                self.assertEqual(result.returncode, 0)

    def test_ctrl_d_and_ctrl_c_leave_the_second_prompt(self):
        """In a terminal, both give the normal prompt back."""
        child = self.spawn_lshell()
        for key in ("\x04", "\x03"):
            with self.subTest(key=key):
                child.sendline("echo 'open")
                child.expect_exact("\r\n> ")
                child.send(key)
                child.expect_exact(PROMPT)
        child.sendline("echo still here")
        child.expect_exact("\r\nstill here\r\n")

    def test_typing_eof(self):
        """The word is not the end of the input."""
        for line in ("EOF", "EOF now"):
            with self.subTest(line=line):
                result = self.run_lshell(f"{line}\necho still here")
                self.assertIn(f"lshell: unknown syntax: {line}\n", result.stdout)
                self.assertIn("$ still here\n", result.stdout)
        result = self.run_lshell_script("EOF\necho still here")
        self.assertIn("still here\n", result.stdout)

    def test_too_long_line(self):
        """The message gives the limit, and the session goes on."""
        for executor in ("shellless", "bash_compat"):
            with self.subTest(executor=executor):
                output = self.run_lshell(
                    f"echo {'x' * 32800}\necho after",
                    config=self.config(runtime_executor=executor),
                ).stdout
                self.assertIn("more than 32768 characters\n", output)
                self.assertNotIn("xxx", output)
                self.assertIn("$ after\n", output)


if __name__ == "__main__":
    unittest.main()
