"""Tests for reloading the configuration during a session."""

import os
import unittest

from test.support import PROMPT, LshellTestCase

import pexpect

from lshell import variables
from lshell.config.runtime import CheckConfig


class TestConfigReload(LshellTestCase):
    """A changed configuration file is applied to running sessions."""

    def change(self, path, old, new):
        """Edit the configuration and make sure its time stamp changes."""
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn(old, content)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content.replace(old, new))
        os.utime(path, (1, 1))

    def ask(self, child, line):
        """Run a line and return its output."""
        child.sendline(line)
        child.expect_exact(PROMPT)
        return child.before

    def test_command_line_options_stay_in_force(self):
        """--allowed must still restrict the session after a reload."""
        config = self.config()
        child = self.spawn_lshell("--allowed", "['true']", config=config)
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.change(config, "warning_counter : 20", "warning_counter : 15")
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))

    def test_file_changes_are_applied(self):
        """A reload still picks up what changed in the file."""
        config = self.config(allowed="['true']")
        child = self.spawn_lshell(config=config)
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.change(config, "['true']", "['true', 'echo']")
        self.ask(child, "true")
        self.assertIn("\r\nreached\r\n", self.ask(child, "echo reached"))

    def test_relative_config_is_not_looked_up_in_the_home(self):
        """A file of the user with the same name must not become the policy."""
        config = self.config(allowed="['true']")
        name = os.path.basename(config)
        child = self.spawn_lshell(config=name, cwd=os.path.dirname(config))
        with open(config, encoding="utf-8") as handle:
            self.write(name, handle.read().replace("['true']", "['echo']"))
        self.change(config, "['true']", "['true', 'expr']")
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.assertIn("\r\n42\r\n", self.ask(child, "expr 40 + 2"))

    def test_relative_log_does_not_move_to_the_home(self):
        """The commands are still logged where the administrator reads them."""
        config = self.config()
        directory = os.path.join(self.tempdir, "logs")
        os.mkdir(directory)
        os.mkdir(os.path.join(self.home, "logs"))
        child = self.spawn_lshell(
            "--log", "logs", "--loglevel", "4", config=config, cwd=self.tempdir
        )
        self.change(config, "warning_counter : 20", "warning_counter : 15")
        self.ask(child, "echo first")
        self.ask(child, "echo second")
        self.assertEqual(os.listdir(os.path.join(self.home, "logs")), [])
        content = ""
        for name in os.listdir(directory):
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                content += handle.read()
        self.assertIn('CMD: "echo second"', content)


class TestInvalidReload(LshellTestCase):
    """An open session goes on when the file cannot be used."""

    def setUp(self):
        super().setUp()
        self.include = os.path.join(self.tempdir, "one.inc")
        with open(self.include, "w", encoding="utf-8") as handle:
            handle.write("[default]\n")
        self.options = {
            "allowed": "['echo']",
            "global_options": f"include_dir : {self.tempdir}/*.inc",
        }
        self.path = self.config(**self.options)
        self.child = self.spawn_lshell(config=self.path)
        self.changes = 0

    def write_config(self, content):
        """Replace the configuration, with a new time stamp."""
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(content)
        self.changes += 1
        os.utime(self.path, (1, self.changes))

    def ask(self, line):
        """Run a line and return its output."""
        self.child.sendline(line)
        self.child.expect_exact(PROMPT)
        return self.child.before

    def assert_policy_is_kept(self):
        """Only echo is allowed, as when the session started."""
        self.assertIn("\r\nreached\r\n", self.ask("echo reached"))
        self.assertIn("unknown syntax: true", self.ask("true"))

    def valid_content(self, allowed):
        """Return a valid configuration with these commands."""
        options = {**self.options, "allowed": allowed}
        with open(self.config(**options), encoding="utf-8") as handle:
            return handle.read()

    def test_mistakes(self):
        """One line tells what is wrong, and a correction is applied."""
        valid = self.valid_content("['true']")
        for content, message in (
            (valid + "garbage\n", "invalid config file"),
            (valid + "strict : 1\n", "option 'strict'"),
            (valid.replace("['true']", "['true'"), "Incomplete allowed"),
            (valid.replace("allowed : ['true']\n", ""), "missing parameter 'allowed'"),
            ("", "missing [global] section"),
        ):
            with self.subTest(message=message):
                self.write_config(content)
                output = self.ask("echo reached")
                self.assertIn(message, output)
                self.assertNotIn("Traceback", output)
                self.assertIn("\r\nreached\r\n", output)
                # The message is not repeated for every command.
                self.assertEqual(self.ask("echo again"), "echo again\r\nagain\r\n")
                self.assert_policy_is_kept()
        self.write_config(valid)
        self.assertNotIn("unknown syntax", self.ask("true"))
        self.assertIn("unknown syntax: echo", self.ask("echo reached"))

    def test_mistake_in_an_included_file(self):
        """Included files are read again with the main one."""
        with open(self.include, "w", encoding="utf-8") as handle:
            handle.write("garbage\n")
        self.write_config(self.valid_content("['true']"))
        self.assertIn("invalid config file", self.ask("echo reached"))
        self.assert_policy_is_kept()

    def test_deleted_file(self):
        """The policy is kept until there is a file again."""
        content = self.valid_content("['true']")
        os.unlink(self.path)
        self.assertEqual(self.ask("echo reached"), "echo reached\r\nreached\r\n")
        self.assert_policy_is_kept()
        self.write_config(content)
        self.assertNotIn("unknown syntax", self.ask("true"))

    def test_problem_that_users_can_cause(self):
        """Users must not be able to keep a policy that has been changed."""
        os.rename(self.home, f"{self.home}.away")
        self.write_config(self.valid_content("['true']"))
        self.child.sendline("echo reached")
        self.child.expect_exact("does not exist")
        self.child.expect(pexpect.EOF)
        self.assertNotIn("reached\r\nreached", self.child.before)


class TestNoexecLibrary(LshellTestCase):
    """path_noexec must name a library that works."""

    def load(self, library):
        """Return the configuration for a noexec library."""
        return CheckConfig(
            [f"--config={self.config(path_noexec=repr(library))}", "--quiet=1"]
        ).returnconf()

    def test_other_files_are_unusable(self):
        """The dynamic loader ignores them, so nothing would be restricted."""
        self.assertNotIn("path_noexec", self.load("/etc/passwd"))

    def test_real_library_is_usable(self):
        """The library installed with sudo passes the same check."""
        library = next(filter(os.path.exists, variables.NOEXEC_LIBRARIES), None)
        if library is None:
            self.skipTest("sudo_noexec.so is not installed")
        self.assertEqual(self.load(library)["path_noexec"], library)


if __name__ == "__main__":
    unittest.main()
