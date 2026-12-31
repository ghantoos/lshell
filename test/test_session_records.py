"""Tests for the session records used by max_sessions_per_user."""

import glob
import os
import tempfile
import unittest
from getpass import getuser
from types import SimpleNamespace
from unittest.mock import patch

from test.support import LshellTestCase

from lshell import containment


class TestSessionRecords(LshellTestCase):
    """The records of one user must not depend on other users."""

    def setUp(self):
        super().setUp()
        self.shared = os.path.join(self.tempdir, "tmp")
        os.mkdir(self.shared, 0o1777)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("LSHELL_SESSION_DIR", None)
        directory = patch.object(tempfile, "tempdir", self.shared)
        directory.start()
        self.addCleanup(directory.stop)

    def session(self, uid=None, session_id="one"):
        """Return the records of a session, for the current or another user."""
        with patch("lshell.containment.os.geteuid", return_value=uid or os.geteuid()):
            return containment.SessionAccountant(
                {
                    "username": f"user{uid}",
                    "session_id": session_id,
                    "max_sessions_per_user": 1,
                }
            )

    def private_name(self, suffix=""):
        """Return the first directory a session of the current user tries."""
        return os.path.join(self.shared, f"lshell-{os.geteuid()}{suffix}")

    def test_directory_is_private(self):
        """Other users can neither read nor change the records."""
        session = self.session()
        self.assertEqual(os.path.dirname(session.user_dir), self.private_name())
        self.assertEqual(os.stat(self.private_name()).st_mode & 0o777, 0o700)

    def test_sessions_share_their_records(self):
        """The limit applies to later sessions of the same user."""
        first = self.session()
        first.acquire()
        self.addCleanup(first.release)
        with self.assertRaises(containment.ContainmentViolation):
            self.session(session_id="two").acquire()

    @unittest.skipUnless(os.path.exists("/proc/self/environ"), "needs /proc")
    def test_sessions_are_counted_without_their_records(self):
        """Users can delete their records, for example with SFTP."""
        config = self.config(max_sessions_per_user="1")
        environment = {"TMPDIR": self.shared}
        child = self.spawn_lshell(config=config, env=environment)
        self.addCleanup(child.close)
        records = glob.glob(f"{self.shared}/lshell-*/*/session-*.json")
        self.assertEqual(len(records), 1)
        os.remove(records[0])
        denied = "session denied: max_sessions_per_user=1 reached"
        for name in (getuser(), "root", "no-such-user"):
            with self.subTest(name=name):
                environment["LOGNAME"] = name
                output = self.run_lshell("echo hi", config=config, env=environment).stdout
                self.assertIn(denied, output)

    def test_accounts_that_share_a_user_id(self):
        """Each one has its own sessions."""
        names = ("one", "two")

        def find(_uid, claimed):
            return SimpleNamespace(pw_name=claimed if claimed in names else "one")

        processes = {10: (1, "one"), 11: (1, "two"), 12: (1, "bad"), 13: (1, None), 14: (10, "one")}
        processes[os.getpid()] = (1, "one")
        with (
            patch("lshell.containment.account.find", find),
            patch("lshell.containment.os.listdir", return_value=[*map(str, processes), "x"]),
            patch("lshell.containment._session_of_process", processes.get),
        ):
            self.assertEqual(containment.running_sessions("one"), 3)
            self.assertEqual(containment.running_sessions("two"), 2)

    def test_names_taken_by_others_are_skipped(self):
        """A file, a link, or an open directory in place of ours is not used."""
        victim = os.path.join(self.tempdir, "victim")
        os.mkdir(victim, 0o700)
        os.symlink(victim, self.private_name())
        with open(self.private_name("-1"), "w", encoding="utf-8"):
            pass
        os.mkdir(self.private_name("-2"))
        os.chmod(self.private_name("-2"), 0o777)
        for session_id in ("one", "two"):
            session = self.session(session_id=session_id)
            self.assertEqual(os.path.dirname(session.user_dir), self.private_name("-3"))
        self.assertEqual(os.listdir(victim), [])

    def test_directory_of_another_user_is_not_used(self):
        """Ownership decides, not the name."""
        os.mkdir(os.path.join(self.shared, "lshell-54321"), 0o700)
        with self.assertRaises(containment.ContainmentViolation) as violation:
            self.session(uid=54321)
        self.assertIn("cannot count", violation.exception.user_message)

    def test_no_directory_without_the_limit(self):
        """Nothing is created when the limit is disabled."""
        session = containment.SessionAccountant({"username": "user"})
        session.acquire()
        session.release()
        self.assertEqual(os.listdir(self.shared), [])

    @unittest.skipIf(os.geteuid() == 0, "root can write everywhere")
    def test_unusable_directory(self):
        """The processes are counted instead, and without them the session is refused."""
        os.chmod(self.shared, 0o500)
        self.addCleanup(os.chmod, self.shared, 0o700)
        config = self.config(max_sessions_per_user="1")
        environment = {"LSHELL_SESSION_DIR": f"{self.shared}/records"}
        denied = "session denied: cannot count active sessions"
        if os.path.exists("/proc/self/environ"):
            child = self.spawn_lshell(config=config, env=environment)
            self.addCleanup(child.close)
            denied = "session denied: max_sessions_per_user=1 reached"
        result = self.run_lshell("echo x", config=config, env=environment)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(denied, result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    @unittest.skipUnless(os.path.exists("/proc/self/environ"), "needs /proc")
    def test_names_all_taken_by_others(self):
        """Other users cannot prevent a session."""
        for number in range(containment._MAX_STATE_DIRECTORIES):
            with open(
                self.private_name(f"-{number}" if number else ""), "w", encoding="utf-8"
            ):
                pass
        config = self.config(max_sessions_per_user="1")
        output = self.run_lshell("echo hi", config=config, env={"TMPDIR": self.shared}).stdout
        self.assertIn("$ hi\n", output)


if __name__ == "__main__":
    unittest.main()
