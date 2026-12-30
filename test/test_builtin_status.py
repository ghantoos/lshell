"""Builtins must set the exit status, and leave the session running."""

import unittest

from test.support import LshellTestCase


class TestLshowStatus(LshellTestCase):
    """lshow COMMAND tells whether the policy allows a command."""

    def test_denied_command_keeps_the_session(self):
        """A denied command must not end the session."""
        output = self.run_lshell("lshow whoami\necho status $?\necho reached").stdout
        self.assertIn("DENIED: 'whoami' is not an allowed command", output)
        self.assertIn("$ status 2\n", output)
        self.assertIn("$ reached\n", output)

    def test_status_of_other_forms(self):
        """Allowed commands, no command and lists give the matching status."""
        for line, status in (
            ("lshow echo", 0),
            ("lshow", 0),
            ("help", 0),
            ("true && lshow whoami", 2),
            ("lshow whoami && echo skipped", 2),
        ):
            with self.subTest(line=line):
                output = self.run_lshell(f"{line}\necho status $?").stdout
                self.assertIn(f"$ status {status}\n", output)
                self.assertNotIn("skipped\n", output.replace("echo skipped\n", ""))


if __name__ == "__main__":
    unittest.main()
