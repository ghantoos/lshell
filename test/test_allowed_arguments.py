"""Tests for allowed entries that contain arguments."""

import unittest

from test.support import LshellTestCase

ENTRIES = "['cat a.txt', 'echo  two', 'echo x y']"


class TestAllowedArguments(LshellTestCase):
    """Only the given arguments are allowed, whatever the spaces between them."""

    def setUp(self):
        super().setUp()
        for name in ("a.txt", "b.txt"):
            self.write(name, f"content of {name}\n")

    def output(self, line, executor, *arguments):
        """Run one line, typed or with -c."""
        config = self.config(allowed=ENTRIES, runtime_executor=executor)
        return self.run_lshell(line, *arguments, config=config).stdout

    def test_spaces_do_not_matter(self):
        """More or fewer spaces than in the entry are accepted."""
        for line, expected in (
            ("cat a.txt", "content of a.txt\n"),
            ("cat  a.txt", "content of a.txt\n"),
            ("  cat    a.txt  ", "content of a.txt\n"),
            ("echo two", "two\n"),
            ("echo   x  y", "x y\n"),
        ):
            for executor in ("shellless", "bash_compat"):
                with self.subTest(line=line, executor=executor):
                    self.assertIn(f"$ {expected}", self.output(line, executor))
                    self.assertEqual(self.output("", executor, "-c", line), expected)

    def test_other_arguments_are_refused(self):
        """Nothing else becomes allowed."""
        for line in (
            "cat",
            "cat  b.txt",
            "cat  a.txt b.txt",
            "cat  a.txt  b.txt",
            "cat 'a.txt '",
            "cat a.txt\\ ",
            "cat  -n a.txt",
            "cat  *.txt",
            "cata.txt",
            'echo "x  y"',
            'echo  "x y"',
            "echo x  y  z",
        ):
            for executor in ("shellless", "bash_compat"):
                with self.subTest(line=line, executor=executor):
                    output = self.output(line, executor)
                    self.assertIn("lshell: unknown syntax", output)
                    self.assertNotIn("content", output)

    def test_quoted_space_is_not_a_separator(self):
        """Also inside a substitution."""
        self.write("a", "one\n")
        self.write("b", "two\n")
        self.write("a b", "content of another file\n")
        config = self.config(
            allowed="['cat a b', 'echo']", runtime_executor="bash_compat"
        )
        for line in ("cat 'a b'", "echo $(cat 'a b')", "echo $(cat a\\ b)"):
            with self.subTest(line=line):
                output = self.run_lshell(line, config=config).stdout
                self.assertIn("lshell: unknown syntax", output)
                self.assertNotIn("content", output)
        output = self.run_lshell("echo $(cat a  b)", config=config).stdout
        self.assertIn("$ one two\n", output)

    def test_entry_is_not_the_name_of_a_program(self):
        """A user can create a program that has the text of the entry as its name."""
        self.write("cat docs/a.txt", "#!/bin/sh\necho REPLACED\n", 0o755)
        self.write("docs/a.txt", "content of docs/a.txt\n")
        options = {
            "allowed": "['cat docs/a.txt', 'echo']",
            "overssh": "['cat docs/a.txt', 'echo']",
            "sudo_commands": "['cat docs/a.txt']",
        }
        for executor in ("shellless", "bash_compat"):
            config = self.config(runtime_executor=executor, **options)
            for name in ("cat\\ docs/a.txt", "'cat docs/a.txt'", 'cat" "docs/a.txt'):
                for line in (
                    name,
                    f"{name} argument",
                    f"A=1 {name}",
                    f"echo x | {name}",
                    f"{name} &",
                    f"echo $({name})",
                    f"sudo {name}",
                    f"sudo -u root {name}",
                ):
                    with self.subTest(executor=executor, line=line):
                        typed = self.run_lshell(line, config=config).stdout
                        remote = self.run_lshell(
                            "", "-c", line, config=config, env={"SSH_CLIENT": "::1 1 22"}
                        ).stdout
                        for output in (typed, remote):
                            self.assertNotIn("REPLACED", output)
                            self.assertRegex(
                                output, "unknown syntax|unsupported|forbidden"
                            )
            for line in ("cat docs/a.txt", "cat   docs/a.txt"):
                with self.subTest(executor=executor, line=line):
                    output = self.run_lshell(line, config=config).stdout
                    self.assertIn("$ content of docs/a.txt\n", output)

    def test_program_with_a_space_in_its_name(self):
        """The entry has the quotes that a command line needs."""
        self.write("my tool", "#!/bin/sh\necho RUNS $1\n", 0o755)
        for executor in ("shellless", "bash_compat"):
            for entry in ("./my\\\\ tool", '"./my tool"'):
                config = self.config(allowed=f"['{entry}']", runtime_executor=executor)
                with self.subTest(executor=executor, entry=entry):
                    output = self.run_lshell("./my\\ tool now", config=config).stdout
                    self.assertIn("$ RUNS now\n", output)


if __name__ == "__main__":
    unittest.main()
