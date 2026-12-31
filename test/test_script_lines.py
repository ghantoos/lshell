"""Tests for commands that use several lines of a .lsh script."""

from test.support import LshellTestCase


class TestScriptLines(LshellTestCase):
    """Scripts are read as the prompt reads lines."""

    def test_commands_on_several_lines(self):
        """A final backslash or an open quote continue the command."""
        for script, expected in (
            ("echo one \\\n  two", "one two\n"),
            ("echo a\\\nb\necho c", "ab\nc\n"),
            ("echo 'a\n b'\necho c", "a\n b\nc\n"),
            ('echo "it\'s \\\nfine"', "it's fine\n"),
            ("true && \\\n\\\necho x", "x\n"),
            ("echo last \\", "last\n"),
        ):
            with self.subTest(script=script):
                result = self.run_lshell_script(script)
                self.assertEqual(result.stdout, expected)
                self.assertEqual(result.returncode, 0)

    def test_complete_lines(self):
        """Comments, indentation, empty lines and Windows line ends."""
        for script, expected in (
            ("# it's a comment\necho a # isn't it", "a\n"),
            ("\n\t echo a\t\n\n  \necho b  ", "a\nb\n"),
            ("echo a\r\necho b\r", "a\nb\n"),
            ("echo a\\\\\necho b", "a\\\nb\n"),
        ):
            with self.subTest(script=script):
                self.assertEqual(self.run_lshell_script(script).stdout, expected)

    def test_open_quote_at_the_end(self):
        """What comes before still runs, and the status tells the mistake."""
        result = self.run_lshell_script("echo a\necho 'b\necho c")
        self.assertEqual(
            result.stdout, "a\nlshell: unexpected end of input: missing quote\n"
        )
        self.assertEqual(result.returncode, 2)

    def test_policy_applies_to_the_whole_command(self):
        """A command cannot be hidden by cutting it."""
        result = self.run_lshell_script("echo a; \\\ni\\\nd")
        self.assertIn("lshell: unknown syntax: ", result.stdout)
        self.assertNotIn("uid=", result.stdout)

    def test_exit_status(self):
        """exit still ends the script with its status."""
        result = self.run_lshell_script("echo a\nexit \\\n3\necho b")
        self.assertEqual((result.stdout, result.returncode), ("a\n", 3))
