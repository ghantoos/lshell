"""The files that lshell opens itself do not follow links out of the allowed paths."""

import os
import signal
import types
import unittest
from unittest.mock import patch

from test.support import PROMPT, LshellTestCase

import pexpect

from lshell import configured_files

UP = "\x1b[A"


@unittest.skipIf(os.geteuid() == 0, "links that belong to root are trusted")
class TestConfiguredFiles(LshellTestCase):
    """Users can replace the history file and the files of env_vars_files."""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tempdir, "outside")
        os.mkdir(self.outside)
        self.secret = os.path.join(self.outside, "secret")
        with open(self.secret, "w", encoding="utf-8") as handle:
            handle.write("export X=SECRET\n")

    def link(self, target, name):
        """Create a link in the home directory."""
        os.symlink(target, os.path.join(self.home, name))

    def history_session(self, *lines, **options):
        """Log in, press Up, run lines and history, then exit. Return the output."""
        child = self.spawn_lshell(config=self.config(**options))
        child.send(UP)
        output = ""
        for line in ("\x03", *(f"{line}\r" for line in lines), "history\r"):
            child.send(line)
            child.expect(r"P:~[^$]*\$ ")
            output += child.before
        child.sendline("exit")
        child.expect(pexpect.EOF)
        return output

    def assert_outside_unchanged(self):
        """Nothing was written outside."""
        self.assertEqual(os.listdir(self.outside), ["secret"])
        with open(self.secret, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "export X=SECRET\n")

    def test_history_link_that_leaves_the_path(self):
        """It is neither shown nor replaced."""
        self.link("../outside/secret", "relative")
        self.link(self.outside, "directory")
        for name, target in (
            (".absolute", self.secret),
            (".relative", "../outside/secret"),
            (".chain", "relative"),
            (".through", "directory/secret"),
            (".new", "../outside/new"),
        ):
            with self.subTest(name=name):
                self.link(target, name)
                output = self.history_session("echo a", history_file=f"'{name}'")
                self.assertNotIn("SECRET", output)
                self.assertIn("is a link to a forbidden path", output)
                self.assert_outside_unchanged()

    def test_history_in_a_linked_directory(self):
        """A directory above the file can be the link."""
        self.link("../outside", ".cache")
        for name in ("secret", "new"):
            with self.subTest(name=name):
                output = self.history_session(
                    "echo a", history_file=f"'.cache/{name}'"
                )
                self.assertNotIn("SECRET", output)
                self.assert_outside_unchanged()

    def test_piped_history(self):
        """history | cat follows the same rule."""
        self.link(self.secret, ".lhistory")
        child = self.spawn_lshell()
        child.sendline("history | cat")
        child.expect_exact(PROMPT)
        self.assertNotIn("SECRET", child.before)

    def test_history_is_kept(self):
        """In a file, and in a file that a link in the home directory leads to."""
        os.mkdir(os.path.join(self.home, "docs"))
        self.write("docs/real", "")
        self.link("docs/real", ".linked")
        for name, target in ((".plain", ".plain"), (".linked", "docs/real")):
            with self.subTest(name=name):
                options = {"history_file": f"'{name}'"}
                output = self.history_session("echo first", "cd docs", **options)
                self.assertRegex(output, r"1: +echo first")
                with open(os.path.join(self.home, target), encoding="utf-8") as handle:
                    self.assertIn("echo first\n", handle.read())
                self.assertRegex(self.history_session(**options), r"1: +echo first")
        self.assertTrue(os.path.islink(os.path.join(self.home, ".linked")))

    def test_history_is_kept_when_the_terminal_is_closed(self):
        """At the prompt, and while a command runs."""
        for number, line in enumerate(("echo first", "cat")):
            with self.subTest(line=line):
                name = f".history{number}"
                child = self.spawn_lshell(config=self.config(history_file=f"'{name}'"))
                child.sendline("echo before")
                child.expect_exact(PROMPT)
                child.sendline(line)
                child.expect_exact(f"{line}\r\n")
                child.kill(signal.SIGHUP)
                child.expect(pexpect.EOF)
                child.close()
                self.assertEqual(child.signalstatus, signal.SIGHUP)
                with open(os.path.join(self.home, name), encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), f"echo before\n{line}\n")

    def test_allowed_target(self):
        """path can list the directory that the link leads to."""
        self.link("../outside/new", ".lhistory")
        self.history_session("echo first", path=f"['{self.outside}']")
        with open(os.path.join(self.outside, "new"), encoding="utf-8") as handle:
            self.assertIn("echo first\n", handle.read())

    def test_env_vars_files(self):
        """A file with variables is read, a link that leaves the path is not."""
        self.write("good", "export Y=GOOD\n")
        self.link("good", "good-link")
        self.link(self.secret, "bad-link")
        for name, expected in (("good", "[]GOOD"), ("good-link", "[]GOOD"), ("bad-link", "[]")):
            with self.subTest(name=name):
                config = self.config(env_vars_files=f"['$HOME/{name}']")
                output = self.run_lshell('echo "[$X]$Y"', config=config).stdout
                self.assertIn(f"$ {expected}\n", output)
                self.assertEqual("forbidden path" in output, name == "bad-link")

    def test_links_of_the_administrator(self):
        """Links that belong to root can lead anywhere, until a user link follows."""
        self.link(self.secret, "link")
        self.link("link", "chain")
        self.link("loop", "loop")
        conf = {"path": [[f"{self.home}/"], []]}
        lstat = os.lstat

        def resolve(name, root_links):
            def fake_lstat(path):
                status = lstat(path)
                uid = 0 if os.path.basename(path) in root_links else status.st_uid
                return types.SimpleNamespace(st_mode=status.st_mode, st_uid=uid)

            with patch("lshell.configured_files.os.lstat", fake_lstat):
                return configured_files.resolve(os.path.join(self.home, name), conf)

        self.assertEqual(resolve("link", ["link"]), self.secret)
        self.assertEqual(resolve("chain", ["link", "chain"]), self.secret)
        self.assertIsNone(resolve("chain", ["chain"]))
        self.assertIsNone(resolve("chain", ["link"]))
        self.assertIsNone(resolve("loop", ["loop"]))


if __name__ == "__main__":
    unittest.main()
