"""Tests for the path policy of grep, whose first operand may be a pattern."""

import unittest

from test.support import LshellTestCase

from lshell import sec


class TestGrepPatternOperand(unittest.TestCase):
    """Find which grep argument is a pattern instead of a file."""

    def assert_pattern(self, line, expected):
        """Check the argument skipped by path checks for one command line."""
        args = line.split()
        index = sec._grep_implicit_pattern_index(args)
        self.assertEqual(None if index is None else args[index], expected, msg=line)

    def test_first_operand_is_the_pattern(self):
        """Without -e or -f, the first operand is the pattern."""
        for line in (
            "/x/ file",
            "-r /x/ file",
            "-in /x/ file",
            "-5 /x/ file",
            "-A 3 /x/ file",
            "-A3 /x/ file",
            "-m 1 -n /x/ file",
            "--max-count 1 /x/ file",
            "--color=auto /x/ file",
            "--color /x/ file",
            "--colour=always /x/ file",
            "/x/ file -i",
            "-- /x/ file",
            "/x/",
        ):
            self.assert_pattern(line, "/x/")

    def test_option_like_pattern_after_double_dash(self):
        """Everything after -- is an operand."""
        self.assert_pattern("-- -e file", "-e")
        self.assert_pattern("-- --color file", "--color")
        self.assert_pattern("-- --color=always file", "--color=always")

    def test_no_operand_is_a_pattern_when_an_option_gives_one(self):
        """Explicit patterns make every operand a file, wherever they are."""
        for line in (
            "file -e x",
            "file -ex",
            "file -ie x",
            "-iex file",
            "file -nf patterns",
            "file -fpatterns",
            "file --regexp=x",
            "file --regexp x",
            "file --reg x",
            "file --file=patterns",
            "file --fil patterns",
            "-e x file",
        ):
            self.assert_pattern(line, None)

    def test_unknown_options_fail_closed(self):
        """Every argument is checked when the options are not understood."""
        self.assert_pattern("--unknown-option file", None)
        self.assert_pattern("file -e", None)


class TestGrepSession(LshellTestCase):
    """Check the policy decision in a real session, for each executor."""

    denied = (
        "grep {file} -e root",
        "grep -ieroot {file}",
        "grep {file} --regexp=root",
        "grep {file} --reg=root",
        "grep {file} -f patterns",
        "grep -e root {file}",
        "egrep {file} -e root",
        "echo x | grep {file} -e root",
        "grep -v -- --color {file}",
    )

    def test_files_outside_the_path_policy_are_refused(self):
        """grep cannot read a file that other commands cannot read."""
        self.write("patterns", "root\n")
        for executor in ("shellless", "bash_compat"):
            config = self.config(
                allowed="['grep', 'egrep', 'echo']",
                path="['/usr']",
                runtime_executor=executor,
            )
            for command in self.denied:
                line = command.format(file="/etc/passwd")
                with self.subTest(executor=executor, line=line):
                    result = self.run_lshell(line, config=config)
                    self.assertIn("forbidden path", result.stdout)
                    self.assertNotIn("root:", result.stdout)

    def test_patterns_that_look_like_paths_still_work(self):
        """A pattern such as /etc/ is not checked against the path policy."""
        self.write("notes", "see /etc/passwd\n")
        config = self.config(allowed="['grep']", path="['/usr']")
        for line in (
            "grep /etc/passwd notes",
            "grep -n /etc/passwd notes",
            "grep --color=never /etc/passwd notes",
        ):
            with self.subTest(line=line):
                result = self.run_lshell(line, config=config)
                self.assertIn("see /etc/passwd", result.stdout)
                self.assertNotIn("forbidden", result.stdout)


if __name__ == "__main__":
    unittest.main()
