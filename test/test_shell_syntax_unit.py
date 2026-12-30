"""Unit tests for status parameters, comments and rejected shell syntax."""

import io
import os
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from lshell import expansion_inspector
from lshell import lexer
from lshell import utils


class TestShellSyntax(unittest.TestCase):
    """Quote-aware handling of syntax that bash used to take care of."""

    def test_exit_code_is_replaced_like_in_a_shell(self):
        """$? is replaced anywhere except where a shell keeps it literal."""
        for line, expected in (
            ("echo $?", "echo 3"),
            ('echo "WinSCP: this is end-of-file:$?"', 'echo "WinSCP: this is end-of-file:3"'),
            ("echo rc=$? $?", "echo rc=3 3"),
            ("test $? -eq 0", "test 3 -eq 0"),
            ("echo '$?' \\$?", "echo '$?' \\$?"),
            ('echo "it\'s $?"', 'echo "it\'s 3"'),
            ("echo $(echo $?) $?", "echo $(echo 3) 3"),
        ):
            with self.subTest(line=line):
                actual = utils.expand_variables(line, special={"?": "3"})
                self.assertEqual(actual, expected)

    def test_process_id_is_replaced(self):
        """The text after $$ and $? does not become part of a name."""
        special = {"?": "0", "$": "123"}
        with patch.dict(os.environ, {"X": "x"}):
            for line, expected in (("a$$b$?", "a123b0"), ("$X$?", "x0"), ("$$X", "123X")):
                with self.subTest(line=line):
                    actual = utils.expand_variables(line, special=special)
                    self.assertEqual(actual, expected)

    def test_comments_are_removed(self):
        """Only an unquoted # at the start of a word is a comment."""
        for line, expected in (
            ("ls d # note", "ls d "),
            ("# note", ""),
            ("ls;# note", "ls;"),
            ("ls # it's \"odd", "ls "),
        ):
            with self.subTest(line=line):
                self.assertEqual(lexer.strip_comment(line), expected)

        for line in (
            "echo a#b", "echo '# a' \"# b\"", "echo \\# a", "echo a\\ #b", 'echo ""#a',
            "echo ${#HOME}", "echo ${HOME:-# a}", "echo $(ls # a)",
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertEqual(lexer.strip_comment(line), line)

    def test_shell_only_parameters_are_reported(self):
        """Text that would silently stay literal is reported instead."""
        for line, expected in (
            ("echo $((1+2))", "arithmetic"),
            ("echo $1", "$1"),
            ('echo "$@"', "$@"),
            ("echo ${X:=a}", ":="),
        ):
            with self.subTest(line=line):
                self.assertIn(expected, utils.unsupported_parameter_reason(line))

        for line in ("awk '{print $1}' f", "echo \\$1", "grep foo$ f", "echo $HOME ${HOME}"):
            with self.subTest(line=line):
                self.assertIsNone(utils.unsupported_parameter_reason(line))

    def test_rejected_syntax_is_named(self):
        """Malformed lines are described when the cause is known."""
        for line, expected in (
            ("echo ${V%x}", "${V%x}"),
            ("echo ${V/a/b}", "${V/a/b}"),
            ("echo ${V:0:3}", "${V:0:3}"),
            ("echo $'a\\tb'", "quoting"),
            ("cat <<< hi", "here-"),
        ):
            with self.subTest(line=line):
                self.assertTrue(expansion_inspector.inspect_shell_expansions(line).malformed)
                self.assertIn(expected, expansion_inspector.rejected_syntax_reason(line))
        self.assertIsNone(expansion_inspector.rejected_syntax_reason("echo '${V%x}' \"<<\""))

    def test_long_lines_are_named(self):
        """The limit is explained instead of blaming the syntax."""
        limit = expansion_inspector.MAX_EXPANSION_SCAN_CHARS
        for length, message in ((limit, None), (limit + 1, f"{limit} characters")):
            line = "echo ".ljust(length, "x")
            inspection = expansion_inspector.inspect_shell_expansions(line)
            reason = expansion_inspector.rejected_syntax_reason(line)
            self.assertEqual(inspection.malformed, message is not None)
            self.assertIn(message or "None", str(reason))

    def test_exit_code_of_a_killed_command(self):
        """A command killed by signal N returns 128 + N, as in a shell."""
        with redirect_stderr(io.StringIO()):
            for command in ("sh -c 'kill -TERM $$'", "echo a | sh -c 'kill -TERM $$'"):
                with self.subTest(command=command):
                    self.assertEqual(utils.exec_cmd(command), 143)
