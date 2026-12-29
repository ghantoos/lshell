"""Tests for the number of violations a session allows."""

from test.support import LshellTestCase


class TestWarningCounter(LshellTestCase):
    """warning_counter ends the session, or only warns when it is negative."""

    def session(self, counter, command, strict="0"):
        """Enter a command five times, then echo a word."""
        config = self.config(
            warning_counter=counter,
            strict=strict,
            forbidden="[';']",
            path="['/usr']",
        )
        lines = [command] * 5 + ["echo still-here"]
        return self.run_lshell("\n".join(lines), config=config)

    def assert_only_warned(self, result, message):
        """The five violations were reported and the session went on."""
        self.assertEqual(result.stdout.count(message), 5, result.stdout)
        self.assertIn("$ still-here\n", result.stdout)
        self.assertNotIn("remaining", result.stdout)
        self.assertNotIn("terminated", result.stdout)

    def test_disabled_counter_never_ends_the_session(self):
        """-1 reports every violation and keeps the session open."""
        result = self.session("-1", "cat /etc/passwd")
        self.assert_only_warned(result, "lshell: forbidden path")

    def test_disabled_counter_in_strict_mode(self):
        """Unknown commands and unsupported syntax only warn as well."""
        result = self.session("-1", "nope", strict="1")
        self.assert_only_warned(result, 'lshell: forbidden command: "nope"')
        result = self.session("-1", "echo <(echo x)", strict="1")
        self.assert_only_warned(result, "lshell: ")

    def test_counter_ends_the_session_after_the_last_warning(self):
        """Two warnings are given, the third violation ends the session."""
        result = self.session("2", "cat /etc/passwd")
        self.assertIn("1 violation remaining", result.stdout)
        self.assertIn("0 violations remaining", result.stdout)
        self.assertIn("session terminated", result.stdout)
        self.assertNotIn("still-here", result.stdout)
        self.assertEqual(result.returncode, 1)

    def test_zero_ends_the_session_at_the_first_violation(self):
        """0 leaves no warning."""
        result = self.session("0", "cat /etc/passwd")
        self.assertEqual(result.stdout.count("forbidden path"), 1, result.stdout)
        self.assertNotIn("still-here", result.stdout)
        self.assertEqual(result.returncode, 1)
