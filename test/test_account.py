"""Tests for the name and the home of the user, which decide whose policy applies."""

import os
import pwd
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test.support import LSHELL, LshellTestCase

from lshell import account


class TestAccount(unittest.TestCase):
    """Choose between the accounts of the system."""

    entries = [
        SimpleNamespace(pw_name="one", pw_uid=1000, pw_dir="/home/one"),
        SimpleNamespace(pw_name="two", pw_uid=1000, pw_dir="/home/two"),
        SimpleNamespace(pw_name="other", pw_uid=1001, pw_dir="/home/other"),
    ]

    def setUp(self):
        def get(attribute, value):
            for entry in self.entries:
                if getattr(entry, attribute) == value:
                    return entry
            raise KeyError(value)

        for patcher in (
            patch("lshell.account.pwd.getpwnam", lambda name: get("pw_name", name)),
            patch("lshell.account.pwd.getpwuid", lambda uid: get("pw_uid", uid)),
            patch.dict(os.environ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_find(self):
        """The name only chooses between accounts with the same user id."""
        for uid, claimed, expected in (
            (1000, "one", "one"),
            (1000, "two", "two"),
            (1000, "other", "one"),
            (1000, "unknown", "one"),
            (1000, None, "one"),
            (1001, "one", "other"),
        ):
            with self.subTest(uid=uid, claimed=claimed):
                self.assertEqual(account.find(uid, claimed).pw_name, expected)
        self.assertIsNone(account.find(1002, "one"))

    def test_without_an_account(self):
        """Some containers and chroots have none: the environment stays as it is."""
        values = {"LOGNAME": "me", "USER": "me", "HOME": "/data"}
        os.environ.update(values)
        with patch("lshell.account.os.getuid", return_value=1002):
            account.update_environment()
        self.assertEqual({name: os.environ[name] for name in values}, values)


class TestSession(LshellTestCase):
    """The environment of the login does not choose the policy."""

    def setUp(self):
        super().setUp()
        self.entry = pwd.getpwuid(os.getuid())
        self.false = {"HOME": self.home, "LOGNAME": "nobody", "USER": "nobody"}
        self.conf = self.config("[nobody]\nallowed : +['id']", home_path=None, env_vars=None)

    def test_session(self):
        """The name, the home and the section are those of the account."""
        result = self.run_lshell(
            "echo $LOGNAME $USER $HOME\necho ~\npwd\nid", config=self.conf, env=self.false
        )
        name, home = self.entry.pw_name, os.path.realpath(self.entry.pw_dir)
        self.assertIn(f"$ {name} {name} {self.entry.pw_dir}\n", result.stdout)
        self.assertIn(f"$ {self.entry.pw_dir}\n", result.stdout)
        self.assertIn(f"$ {home}\n", result.stdout)
        self.assertIn("unknown syntax: id", result.stdout)

    def test_policy_show(self):
        """It describes the current user by default."""
        result = subprocess.run(
            [LSHELL, "policy-show", "--config", self.conf, "--command", "id"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=20,
            env=self.environment(**self.false),
            check=False,
        )
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertRegex(result.stdout, rf"Target user +: {self.entry.pw_name}\n")


if __name__ == "__main__":
    unittest.main()
