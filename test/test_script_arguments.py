"""Tests for the command line that starts a .lsh script."""

import os

from test.support import LshellTestCase


class TestScriptArguments(LshellTestCase):
    """The first argument is the script, whatever follows it."""

    def test_script_with_arguments(self):
        """Arguments do not turn the script into an interactive session."""
        for arguments in ((), ("one",), ("one", "two"), ("--strict", "other.lsh")):
            with self.subTest(arguments=arguments):
                result = self.run_lshell_script("echo ran", *arguments)
                self.assertEqual(result.stdout, "ran\n")
                self.assertEqual(result.returncode, 0)

    def test_arguments_cannot_be_used(self):
        """Using one gives an error instead of an empty value."""
        result = self.run_lshell_script("echo [$1]", "one")
        self.assertIn("unsupported shell syntax", result.stdout)
        self.assertNotEqual(result.returncode, 0)

    def test_missing_script(self):
        """There is no interactive session either."""
        result = self.run_lshell("echo reached", "missing.lsh", "one")
        self.assertNotIn("reached", result.stdout)
        self.assertEqual(result.returncode, 1)

    def test_option_value_is_not_a_script(self):
        """A command that ends with .lsh is not the script to run."""
        self.write("notes.lsh", "echo from-notes\n")
        result = self.run_lshell("", "-c", "echo notes.lsh")
        self.assertEqual(result.stdout, "notes.lsh\n")

    def test_configuration_reload_in_another_directory(self):
        """The relative path of the script is only used at the start."""
        os.mkdir(os.path.join(self.home, "sub"))
        config = self.config(
            allowed="['echo', 'touch']", path=f"['{self.tempdir}']"
        )
        result = self.run_lshell_script(
            f"cd sub\ntouch -d 2030-01-01 {config}\necho reached", config=config
        )
        self.assertEqual(result.stdout, "reached\n")
