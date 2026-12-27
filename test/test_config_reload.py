"""Tests for reloading the configuration during a session."""

import os
import unittest

from test.support import PROMPT, LshellTestCase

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
