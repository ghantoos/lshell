"""Tests for the files selected by include_dir."""

import os
import subprocess
import unittest
from getpass import getuser
from unittest.mock import patch

from test.support import LSHELL, LshellTestCase

from lshell.config import resolve


class TestIncludeDirectory(LshellTestCase):
    """Restrictions in an included file must never be lost silently."""

    def setUp(self):
        super().setUp()
        self.include_dir = os.path.join(self.tempdir, "lshell.d")
        os.mkdir(self.include_dir)
        self.path = self.include("50-users.conf", "[default]\nallowed : ['true']\n")
        self.settings = self.config(
            global_options=f"include_dir : {self.include_dir}/*.conf"
        )

    def include(self, name, content):
        """Create a file in the include directory."""
        path = os.path.join(self.include_dir, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def session(self):
        """Try a command that only the main file allows."""
        return self.run_lshell("echo reached", config=self.settings)

    def policy_show(self):
        """Run the diagnostics on the same configuration."""
        return subprocess.run(
            [LSHELL, "policy-show", "--config", self.settings, "--user", "nobody"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=20,
            check=False,
        )

    def test_readable_files_are_applied(self):
        """The included restriction replaces the main one."""
        self.assertNotIn("$ reached\n", self.session().stdout)

    def test_files_are_loaded_in_the_order_of_their_names(self):
        """The last name wins, whatever the order in the directory is."""
        names = ["90-z", "10-a", "70-q", "20-b", "60-m"]
        for name in names:
            self.include(f"{name}.conf", f"[default]\nprompt : '{name}'\n")
        self.assertIn("90-z:~$ ", self.session().stdout)
        paths = [f"{self.include_dir}/{name}.conf" for name in names]
        with patch("lshell.config.resolve.glob.glob", return_value=paths):
            found = resolve.include_files(f"{self.include_dir}/*.conf")
        self.assertEqual(found, sorted(paths))

    def test_backup_files_are_ignored(self):
        """An editor or a package manager keeps old permissions in them."""
        for suffix in (".bak", "~", ".dpkg-old", ".rpmsave"):
            self.include(f"50-users.conf{suffix}", "[default]\nallowed : ['echo']\n")
        self.assertNotIn("$ reached\n", self.session().stdout)
        self.assertNotIn(".bak", self.policy_show().stdout)

    def test_directory_without_a_wildcard(self):
        """A plain directory selects its files, and a prefix the names it starts."""
        for value in (f"{self.include_dir}/", f"{self.include_dir}/50-"):
            with self.subTest(value=value):
                self.settings = self.config(global_options=f"include_dir : {value}")
                self.assertNotIn("$ reached\n", self.session().stdout)

    def test_directories_and_dangling_links_are_ignored(self):
        """They contain no configuration."""
        os.mkdir(os.path.join(self.include_dir, "old.conf"))
        os.symlink("missing", os.path.join(self.include_dir, "gone.conf"))
        result = self.session()
        self.assertIn("P:~$ ", result.stdout)
        self.assertNotIn("$ reached\n", result.stdout)
        self.assertEqual(result.returncode, 1, "echo is refused")

    def test_missing_directory_is_ignored(self):
        """The sample configuration names a directory that may not exist."""
        self.settings = self.config(
            global_options=f"include_dir : {self.tempdir}/none/*.conf"
        )
        self.assertIn("$ reached\n", self.session().stdout)

    def test_pattern_that_selects_nothing_is_reported(self):
        """It may contain a mistake, and the restrictions would be missing."""
        warning = "include_dir: no file matches"
        self.session()
        self.assertNotIn(warning, self.log() + self.policy_show().stdout)
        for value in (self.include_dir, f"{self.include_dir}/*.cnf"):
            with self.subTest(value=value):
                self.settings = self.config(global_options=f"include_dir : {value}")
                self.assertIn("$ reached\n", self.session().stdout)
                self.assertIn(f"{warning} {value}", self.log())
                self.assertIn(f"{warning} {value}", self.policy_show().stdout)

    def log(self):
        """Return the log of the sessions."""
        with open(f"{self.tempdir}/{getuser()}.log", encoding="utf-8") as handle:
            return handle.read()

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_unreadable_files_stop_the_session(self):
        """Neither an unreadable file nor an unreadable directory is skipped."""
        for path in (self.path, self.include_dir):
            with self.subTest(path=path):
                mode = os.stat(path).st_mode
                os.chmod(path, 0)
                try:
                    session = self.session()
                    policy = self.policy_show()
                finally:
                    os.chmod(path, mode)
                self.assertEqual(session.returncode, 1, session.stdout)
                self.assertIn(f"cannot read {path}", session.stdout)
                self.assertNotIn("P:~$ ", session.stdout)
                self.assertNotEqual(policy.returncode, 0, policy.stdout)
                self.assertIn(path, policy.stdout)
                self.assertNotIn("Traceback", session.stdout + policy.stdout)

    def test_harden_init_writes_readable_files(self):
        """Its output must work even when root uses a strict umask."""
        output = os.path.join(self.tempdir, "new.d", "profile.conf")
        previous_umask = os.umask(0o077)
        try:
            subprocess.run(
                [LSHELL, "harden-init", "--profile", "sftp-only", "--output", output],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=20,
                check=True,
            )
        finally:
            os.umask(previous_umask)
        self.assertEqual(os.stat(output).st_mode & 0o777, 0o644)
        self.assertEqual(os.stat(os.path.dirname(output)).st_mode & 0o777, 0o755)


if __name__ == "__main__":
    unittest.main()
