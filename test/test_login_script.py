"""Tests for what login_script needs, as the manual describes it."""

import unittest

from test.support import LshellTestCase

from lshell.config.runtime import CheckConfig


class TestLoginScript(LshellTestCase):
    """The script follows the rules of a typed command."""

    def setUp(self):
        super().setUp()
        self.script = self.write(
            "login.sh", "#!/bin/sh\necho welcome\nuname -s\n", mode=0o755
        )

    def login(self, executor, **options):
        """Start a session that runs the script, and nothing else."""
        config = self.config(
            login_script=f"'{self.script}'", runtime_executor=executor, **options
        )
        return self.run_lshell("echo typed", config=config).stdout

    def test_script_must_be_allowed(self):
        """The session starts without it."""
        for executor in ("shellless", "bash_compat"):
            with self.subTest(executor=executor):
                output = self.login(executor)
                self.assertIn(f"lshell: unknown syntax: {self.script}\n", output)
                self.assertNotIn("welcome", output)
                self.assertIn("$ typed\n", output)

    def test_script_that_starts_programs(self):
        """allowed_shell_escape is enough, and is the only way."""
        library = CheckConfig([f"--config={self.config()}"]).returnconf().get(
            "path_noexec"
        )
        if not library:
            self.skipTest("sudo_noexec.so is not installed")
        for executor in ("shellless", "bash_compat"):
            with self.subTest(executor=executor):
                output = self.login(executor, allowed=f"['echo', '{self.script}']")
                self.assertIn("welcome\n", output)
                self.assertIn("Permission denied", output)
                output = self.login(executor, allowed_shell_escape=f"['{self.script}']")
                self.assertIn("welcome\nLinux\n", output)


if __name__ == "__main__":
    unittest.main()
