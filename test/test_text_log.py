"""Tests for the plain text log."""

import glob
import logging
import os
import unittest

from test.support import LshellTestCase

from lshell import audit


class TestTextLog(LshellTestCase):
    """Users must not be able to forge log lines."""

    def log_lines(self):
        """Return the lines of the log file of the session."""
        (path,) = glob.glob(os.path.join(self.tempdir, "*.log"))
        with open(path, encoding="utf-8", newline="") as handle:
            return handle.read().split("\n")

    def test_one_command_gives_one_line(self):
        """Line breaks and escape sequences in a command stay visible."""
        forged = "2026-01-01 00:00:00,000 (root): CMD: forged"
        for separator in ("\n", "\r", "\r\n", "\x1b[2K", "\x0b", "\x85", "\u2028"):
            with self.subTest(separator=separator):
                self.run_lshell("exit", "-c", f"echo a{separator}{forged}")
        lines = self.log_lines()
        self.assertTrue(any(forged in line for line in lines))
        for line in lines:
            self.assertFalse(line.startswith("2026-01-01 00:00:00,000"), line)
            self.assertTrue(line.isprintable(), line)

    def test_formatter_keeps_ordinary_text(self):
        """Accents, tabs in quotes and backslashes must stay readable."""
        formatter = audit.TextFormatter("%(levelname)s: %(message)s")
        for message, expected in (
            ("echo 'été' \\n 100%", "echo 'été' \\n 100%"),
            ("a\tb", "a\\tb"),
            ("a\nb", "a\\nb"),
            ("a\udcffb", "a\\udcffb"),
        ):
            with self.subTest(message=message):
                record = logging.makeLogRecord({"msg": message, "levelname": "INFO"})
                self.assertEqual(formatter.format(record), f"INFO: {expected}")


class TestUnavailableLog(LshellTestCase):
    """A session works without its log, and does not show logging errors."""

    def assert_clean(self, config):
        """Accepted and refused commands print their own output only."""
        result = self.run_lshell("echo reached\nnope\necho 'open", config=config)
        self.assertIn("$ reached\n", result.stdout)
        self.assertIn("lshell: unknown syntax: nope\n", result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        self.assertNotIn("Logging error", result.stdout)

    @unittest.skipIf(os.path.exists("/dev/log"), "syslog runs here")
    def test_syslog(self):
        """Containers often have no syslog."""
        self.assert_clean(self.config(global_options="logfilename : syslog"))

    @unittest.skipUnless(
        os.path.exists("/dev/full") and os.geteuid(), "needs /dev/full, and no rights on it"
    )
    def test_full_disk(self):
        """Writing fails after the file has been opened."""
        os.symlink("/dev/full", os.path.join(self.tempdir, "full.log"))
        self.assert_clean(self.config(global_options="logfilename : full"))


if __name__ == "__main__":
    unittest.main()
