"""Tests for quoted names that look like expansions, such as a folder named '$X'."""

import os

from test.support import LshellTestCase

from lshell import sec
from lshell import word_expansion

EXECUTORS = ("shellless", "bash_compat")


class TestLiteralArguments(LshellTestCase):
    """The policy applies to the words a command receives, not to other readings."""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tempdir, "outside")
        os.mkdir(self.outside)
        self.secret = os.path.join(self.outside, "secret.txt")
        with open(self.secret, "w", encoding="utf-8") as handle:
            handle.write("export LEAK=SECRET\n")

    def assert_refused(self, *lines, **options):
        """Run lines in both executors and check that the last one is refused."""
        for executor in EXECUTORS:
            config = self.config(runtime_executor=executor, **options)
            with self.subTest(executor=executor, line=lines[-1]):
                output = self.run_lshell("\n".join(lines), config=config).stdout
                self.assertIn("lshell: forbidden", output)
                self.assertNotIn("SECRET", output)
                self.assertNotIn("secret.txt\n", output)

    def test_folder_named_like_a_variable(self):
        """The variable gives an allowed path, the folder leads outside."""
        os.mkdir(os.path.join(self.home, "$X"))
        target = "$X/../../outside"
        for line in (
            f"cat '{target}/secret.txt'",
            f"cat \\{target}/secret.txt",
            f"ls '{target}'",
            f"touch '{target}/new'",
            f"cat --file='{target}/secret.txt'",
            f"cat a | cat '{target}/secret.txt'",
            f"source '{target}/secret.txt'",
            f"cd '{target}'",
        ):
            self.assert_refused(
                "X=a/b/c/d", line, allowed="['cat', 'ls', 'touch', 'cd', 'source']"
            )
        self.assertEqual(os.listdir(self.outside), ["secret.txt"])

    def test_folder_named_like_the_home_variable(self):
        """No assignment is needed with a variable that is always set."""
        os.makedirs(os.path.join(self.home, "$HOME/$HOME"))
        self.assert_refused("cat './$HOME/$HOME/../../../outside/secret.txt'")

    def test_links_named_like_expansions(self):
        """A link is followed under its own name."""
        for name in ("$X", "[a]b", "{a,b}", "~x"):
            os.symlink(self.secret, os.path.join(self.home, name))
            self.write("ab")
            self.assert_refused("X=ab", f"cat '{name}'")
            self.assert_refused(
                "X=ab", f"source '{name}'", allowed="['echo', 'source']"
            )

    def test_sudo_arguments(self):
        """sudo gets the same literal words. It is refused before it starts."""
        os.mkdir(os.path.join(self.home, "$X"))
        self.assert_refused(
            "X=a/b/c/d",
            "sudo ls '$X/../../outside'",
            allowed="['sudo']",
            sudo_commands="['ls']",
        )

    def test_file_extensions(self):
        """A file named like a variable does not get the extension of its value."""
        self.write("$Y", "SECRET\n")
        os.mkdir(os.path.join(self.home, "docs"))
        self.assert_refused(
            "Y=docs", "cat '$Y'", allowed="['cat']", allowed_file_extensions="['.txt']"
        )
        self.assertFalse(
            sec.check_allowed_file_extensions("cat '~'", [".txt"], literal=True)[0]
        )

    def test_literal_names_inside_allowed_folders(self):
        """Such names stay usable."""
        self.write("$X/a.txt", "INSIDE\n")
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                result = self.run_lshell(
                    "cat '$X/a.txt'\ncat \"$HOME/\\$X/a.txt\"",
                    config=self.config(runtime_executor=executor),
                )
                self.assertEqual(result.stdout.count("INSIDE"), 2, result.stdout)

    def test_quoted_patterns_are_names(self):
        """Quotes turn wildcards, lists and "~" into ordinary characters."""
        names = ("with space", "{a,b}", "a*b", "[x]", "~")
        for name in names:
            self.write(name, f"content of {name}\n")
        for executor in EXECUTORS:
            output = self.run_lshell(
                "\n".join(f"cat '{name}'" for name in names),
                config=self.config(runtime_executor=executor),
            ).stdout
            for name in names:
                with self.subTest(executor=executor, name=name):
                    self.assertIn(f"content of {name}\n", output)

    def test_source_expands_unquoted_variables(self):
        """The session expands them before the command runs."""
        self.write("docs/env", "export NAME=loaded\n")
        for line in ("source $D/env", 'source "$D/env"', "source ~/docs/env"):
            with self.subTest(line=line):
                output = self.run_lshell(
                    f"D=docs\n{line}\necho $NAME",
                    config=self.config(allowed="['echo', 'source']"),
                ).stdout
                self.assertIn("loaded", output)

    def test_grep_pattern_is_not_a_path(self):
        """The final check skips what grep takes as its pattern."""
        conf = {"path": [[self.home], []]}
        for line, refused in (
            (f"grep {self.outside} a.txt", False),
            (f"grep -e x {self.outside}", True),
        ):
            stage = word_expansion.expand_stage(line)
            violation = word_expansion.policy_violation(stage, conf)
            self.assertEqual(bool(violation), refused, line)
