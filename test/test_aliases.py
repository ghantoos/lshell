"""Tests for the replacement of aliases."""

import unittest

from test.support import LshellTestCase

from lshell.utils import get_aliases

ALIASES = {"hi": "echo", "ll": "ls -l", "ls": "ls --color", "re": r"grep '\1\n'"}


class TestGetAliases(unittest.TestCase):
    """Only the name of a command is an alias."""

    def test_command_names(self):
        """Every command of a line can be an alias."""
        for line, expected in (
            ("hi", " echo"),
            ("hi a", " echo a"),
            ("ll; hi a||hi b&&hi c | hi", " ls --color -l; echo a|| echo b&& echo c | echo"),
            ("ls", " ls --color"),
            ("re x", r" grep '\1\n' x"),
        ):
            with self.subTest(line=line):
                self.assertEqual(get_aliases(line, ALIASES), expected)

    def test_after_a_single_ampersand(self):
        """A command starts after it, but not after the & of a redirection."""
        for line, expected in (
            ("sleep 1 & hi a", "sleep 1 & echo a"),
            ("hi a&hi b &", " echo a& echo b &"),
            ("cat x 2>&hi", "cat x 2>&hi"),
            ("cat x &>hi", "cat x &>hi"),
            ("cat x >& hi", "cat x >& hi"),
        ):
            with self.subTest(line=line):
                self.assertEqual(get_aliases(line, ALIASES), expected)

    def test_other_text_is_kept(self):
        """Arguments, longer words, and anything in quotes do not change."""
        for line in (
            "echo hi",
            "hint a",
            "hi-there",
            "echo 'a|hi b'",
            'echo "a; hi b"',
            "echo a\\;hi b",
            "echo 'a;;b' \"c;;d\" e\\;;f",
            "echo \"it's; hi\"",
            "echo 'a\\'; echo ';hi'",
            "'hi' a",
            "echo 'open; hi",
        ):
            with self.subTest(line=line):
                self.assertEqual(get_aliases(line, ALIASES), line)

    def test_double_separator(self):
        """Outside quotes, two separators count as one."""
        self.assertEqual(get_aliases("echo a;; echo ';;'", {}), "echo a; echo ';;'")


class TestSession(LshellTestCase):
    """The commands get the text that was typed."""

    def test_quoted_text(self):
        """Print quoted text that looks like an alias or a separator."""
        config = self.config(aliases="{'hi': 'echo'}")
        for line, expected in (
            ("echo 'a|hi b'", "a|hi b"),
            ('echo "x;hi y"', "x;hi y"),
            ("echo 'a;;b'", "a;;b"),
            ("hi 'a;hi'", "a;hi"),
        ):
            for arguments, prompt in (((), "$ "), (("-c", line), "")):
                with self.subTest(line=line, arguments=arguments):
                    output = self.run_lshell(line, *arguments, config=config).stdout
                    self.assertIn(f"{prompt}{expected}\n", output)


if __name__ == "__main__":
    unittest.main()
