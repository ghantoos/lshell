"""Tests for the entries of path, when users can write next to them."""

import os
import unittest
from unittest.mock import patch

from test.support import LshellTestCase

from lshell.config import resolve


class TestPathEntries(LshellTestCase):
    """What a user creates never adds a path to the policy."""

    def setUp(self):
        super().setUp()
        self.shared = os.path.join(self.tempdir, "shared")
        os.makedirs(os.path.join(self.shared, "one"))
        self.outside = os.path.join(self.tempdir, "outside")
        os.mkdir(self.outside)
        with open(os.path.join(self.outside, "file"), "w", encoding="utf-8") as handle:
            handle.write("OUTSIDE\n")

    def session(self, lines, **options):
        """Run lines with a wildcard in path."""
        config = self.config(path=f"['{self.shared}/*']", **options)
        return self.run_lshell(lines, config=config).stdout

    def test_names_with_a_separator(self):
        """Any character is part of the name."""
        for name in ("a|", "a|b", "|", "a\nb", "a'b"):
            with self.subTest(name=name):
                directory = os.path.join(self.shared, name)
                os.mkdir(directory)
                output = self.session(f"cat {self.outside}/file\necho done")
                self.assertNotIn("OUTSIDE", output)
                self.assertIn("$ done\n", output)
                os.rmdir(directory)

    def test_links_are_not_followed_by_a_wildcard(self):
        """A link of a user can lead anywhere."""
        for target in ("/", self.outside, "../outside", "../shared/../outside"):
            with self.subTest(target=target):
                link = os.path.join(self.shared, "link")
                os.symlink(target, link)
                output = self.session(f"cat {self.outside}/file\ncat {link}/file")
                self.assertNotIn("OUTSIDE", output)
                os.remove(link)

    def test_entry_replaced_during_the_session(self):
        """The policy keeps the directories it had at login."""
        child = self.spawn_lshell(config=self.config(path=f"['{self.shared}/*']"))
        os.rename(f"{self.shared}/one", f"{self.shared}/two")
        os.symlink(self.outside, f"{self.shared}/one")
        child.sendline(f"cat {self.outside}/file")
        child.expect_exact("forbidden path")

    def test_links_of_the_administrator(self):
        """Links that belong to root, and entries without a wildcard, are followed."""
        link = os.path.join(self.shared, "link")
        os.symlink(self.outside, link)
        directories = [f"{self.outside}/", f"{self.shared}/one/"]
        with patch("lshell.configured_files.os.lstat") as lstat:
            lstat.side_effect = lambda path: os.stat_result(
                (os.stat(path, follow_symlinks=False).st_mode, 0, 0, 1, 0, 0, 0, 0, 0, 0)
            )
            found = resolve._matching_directories(f"{self.shared}/*", "")
        self.assertEqual(sorted(found), directories)
        self.assertEqual(resolve._matching_directories(link, ""), directories[:1])
        self.assertEqual(
            resolve._matching_directories("shared/*", self.tempdir), directories[1:]
        )

    def test_the_whole_disk(self):
        """The root directory can be allowed or denied in every way."""
        for path, allowed in (
            ("['/']", True),
            ("['/tmp'] + ['/']", True),
            (f"['{self.shared}/*'] - ['/']", False),
        ):
            with self.subTest(path=path):
                config = self.config(path=path)
                output = self.run_lshell(f"cat {self.outside}/file", config=config).stdout
                self.assertEqual("OUTSIDE" in output, allowed)


if __name__ == "__main__":
    unittest.main()
