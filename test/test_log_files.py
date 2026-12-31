"""Tests for the log files, whose directory all users can write to."""

import io
import os
import unittest
from contextlib import redirect_stderr
from getpass import getuser
from unittest.mock import patch

from test.support import LshellTestCase

from lshell import configured_files


class TestLogFiles(LshellTestCase):
    """The log of a user is not for the other users."""

    def mode(self, name):
        """Return the permissions of a file in the log directory."""
        return os.stat(os.path.join(self.tempdir, name)).st_mode & 0o777

    def test_permissions(self):
        """Only a file that several users share is open to the group."""
        user = getuser()
        for logfilename, name, expected in (
            (None, f"{user}.log", 0o600),
            ("%u-log", f"{user}-log.log", 0o600),
            ("everybody", "everybody.log", 0o660),
        ):
            with self.subTest(logfilename=logfilename):
                options = {"logfilename": logfilename} if logfilename else {}
                extra = "".join(f"{key} : {value}\n" for key, value in options.items())
                config = self.config(global_options=extra)
                path = os.path.join(self.tempdir, name)
                with open(path, "w", encoding="utf-8"):
                    os.chmod(path, 0o664)
                self.run_lshell("echo hi", config=config)
                self.assertEqual(self.mode(name), expected)
                with open(path, encoding="utf-8") as handle:
                    self.assertIn("echo hi", handle.read())

    def test_files_of_other_users_are_not_used(self):
        """Neither a link nor a file that another user put there receives the log."""
        target = self.write("target")
        link = os.path.join(self.tempdir, "link.log")
        os.symlink(target, link)
        with self.assertRaises(OSError):
            configured_files.prepare_log(link, personal=True)

        path = os.path.join(self.tempdir, "file.log")
        with open(path, "w", encoding="utf-8"):
            pass
        stderr = io.StringIO()
        with patch("lshell.configured_files.os.geteuid", return_value=54321):
            with redirect_stderr(stderr), self.assertRaises(OSError):
                configured_files.prepare_log(path, personal=True)
            configured_files.prepare_log(path, personal=False)
        self.assertIn("nothing is logged", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
