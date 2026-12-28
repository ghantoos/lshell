"""Tests for Tab in directories and with file names that need quoting."""

import os

from test.support import LshellTestCase

from lshell import completion


class CompletionTestCase(LshellTestCase):
    """Press Tab in a session, or call the completion functions."""

    allowed = "['cat', 'cd', 'echo', 'ls']"

    def tab(self, line, keys="\t\t"):
        """Type a line, press Tab, run it and return all that was shown."""
        child = self.spawn_lshell(config=self.config(allowed=self.allowed))
        child.send(f"{line}{keys}")
        child.expect(r"[^\x00]+", timeout=5)
        shown = child.after
        child.sendline("")
        child.expect_exact("P:~")
        shown += child.before
        child.sendline("echo end-of-test")
        child.expect_exact("end-of-test\r\n")
        return shown + child.before


class TestForbiddenDirectories(CompletionTestCase):
    """Tab must not list a directory that commands cannot read."""

    def test_links_to_forbidden_directories(self):
        """The real path is checked as it is, also when it has a space."""
        conf = {"path": [self.home, ""], "home_path": self.home}
        for number, name in enumerate(("plain", "with space", "with'quote", "$HOME")):
            target = os.path.join(self.tempdir, name)
            os.makedirs(os.path.join(target, "hidden"))
            os.symlink(target, os.path.join(self.home, f"link{number}"))
            for function, command in (
                (completion.complete_list_dir, "cat"),
                (completion.complete_change_dir, "cd"),
            ):
                line = f"{command} {self.home}/link{number}/"
                with self.subTest(line=line, target=name):
                    self.assertEqual(
                        function(conf, "", line, len(line), len(line)), []
                    )

    def test_session_shows_nothing(self):
        """The same check, with the keys that a user presses."""
        target = os.path.join(self.tempdir, "with space")
        os.makedirs(os.path.join(target, "hidden"))
        os.symlink(target, os.path.join(self.home, "link"))
        for command in ("cat", "cd"):
            self.assertNotIn("hidden", self.tab(f"{command} link/"))
