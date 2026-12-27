"""Tests for finding the files named by command arguments."""

import os
import unittest

from test.support import LshellTestCase

from lshell import sec


class ArgumentTestCase(LshellTestCase):
    """Run in a home directory that contains a link to a file outside of it."""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tempdir, "outside")
        os.mkdir(self.outside)
        self.secret = os.path.join(self.outside, "secret")
        with open(self.secret, "w", encoding="utf-8") as handle:
            handle.write("SECRET\n")
        os.symlink(self.secret, os.path.join(self.home, "slink"))
        self.write("a.txt", "TEXT\n")
        self.write("noext", "NOEXT\n")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.home)


class TestGroupedOptions(ArgumentTestCase):
    """The value of a short option may follow other options in one word."""

    def test_paths_after_grouped_options(self):
        """Existing files, and new files in existing directories, are found."""
        for argument, path in (
            (f"-uf{self.secret}", self.secret),
            (f"-abcuf{self.secret}", self.secret),
            ("-ufslink", "slink"),
            ("-uf../outside/secret", "../outside/secret"),
            (f"-uo{self.outside}/new", f"{self.outside}/new"),
            (f"-uC{self.outside}/", f"{self.outside}/"),
            (f"-f{self.secret}", self.secret),
        ):
            with self.subTest(argument=argument):
                self.assertIn(path, sec._argument_path_tokens(argument))

    def test_text_that_is_not_a_path(self):
        """Scripts, delimiters and plain options must stay usable."""
        for argument in (
            "-sd/",
            "-d/",
            "-la",
            "-xzf",
            "-n10",
            "-F:",
            "--color",
            "-es/a/b/g",
            f"-es{self.outside}/x/",
        ):
            with self.subTest(argument=argument):
                tokens = sec._argument_path_tokens(argument)
                outside = [
                    token
                    for token in tokens
                    if not os.path.realpath(token).startswith(self.home)
                ]
                self.assertEqual(outside, [])

    def test_sessions_refuse_grouped_paths(self):
        """The runtime check uses the same rule in both executors."""
        for executor in ("shellless", "bash_compat"):
            config = self.config(allowed="['date', 'grep']", runtime_executor=executor)
            for line in (
                f"date -uf{self.secret}",
                "date -ufslink",
                "date -uf{slink,slink}",
                "grep -hf{slink,slink} a.txt",
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.run_lshell(line, config=config).stdout
                    self.assertIn("lshell: forbidden path", output)
                    self.assertNotIn("SECRET", output)
            output = self.run_lshell("date -ufa.txt", config=config).stdout
            self.assertNotIn("forbidden", output)


class TestExtensionlessFiles(ArgumentTestCase):
    """A file without an extension must not pass next to an allowed one."""

    def check(self, line, extensions=(".txt",)):
        """Return whether the extension policy accepts a command line."""
        return sec.check_allowed_file_extensions(line, list(extensions))[0]

    def test_existing_files_are_refused(self):
        """An existing name is a file, whatever the other arguments are."""
        for line in (
            "cat noext",
            "cat a.txt noext",
            "cat noext a.txt",
            "sort -mnoext a.txt",
            "sort -umnoext a.txt",
            "grep -e TEXT a.txt noext",
            "grep TEXT a.txt noext",
        ):
            with self.subTest(line=line):
                self.assertFalse(self.check(line))

    def test_other_words_are_accepted(self):
        """Patterns and numbers are not files."""
        for line in (
            "cat a.txt",
            "grep TEXT a.txt",
            "grep noext a.txt",
            "head -n 10 a.txt",
            "head -n10 a.txt",
            "sort -u a.txt",
        ):
            with self.subTest(line=line):
                self.assertTrue(self.check(line))

    def test_extensionless_files_can_be_allowed(self):
        """'<none>' stands for files without an extension."""
        self.assertTrue(self.check("cat a.txt noext", (".txt", "<none>")))
        config = self.config(allowed_file_extensions="['.txt', '<none>']")
        self.assertIn("NOEXT\n", self.run_lshell("cat a.txt noext", config=config).stdout)
        config = self.config(allowed_file_extensions="['.txt']")
        self.assertNotIn("NOEXT", self.run_lshell("cat a.txt noext", config=config).stdout)


if __name__ == "__main__":
    unittest.main()
