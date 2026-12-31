"""Tests for the arguments of the commands that lshell runs itself."""

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout

from test.support import LshellTestCase

from lshell import builtincmd


class TestExport(LshellTestCase):
    """export takes any number of variables."""

    def session(self, commands):
        """Run commands that may set and print variables."""
        config = self.config(allowed="['echo', 'export', 'printenv']", path="['/']")
        return self.run_lshell(commands, config=config)

    def test_several_variables(self):
        """Each of them reaches the commands."""
        for line in ("export A=1 B='2 3' C=", "X=0 export A=1 B='2 3' C=", "export D A=1 B='2 3'"):
            with self.subTest(line=line):
                output = self.session(f"{line}\nprintenv A B").stdout
                self.assertIn("$ 1\n2 3\n", output)

    def test_forbidden_variable_after_an_allowed_one(self):
        """The whole line is refused, wherever the name is."""
        for line in ("export A=1 LD_PRELOAD=/x", "export LD_PRELOAD=/x A=1"):
            with self.subTest(line=line):
                output = self.session(f"{line}\necho status=$?\necho [$A]").stdout
                self.assertIn("lshell: forbidden environment variable: LD_PRELOAD", output)
                self.assertIn("$ status=1\n", output)
                self.assertIn("$ []\n", output)

    def test_missing_name(self):
        """It is an error, and the session goes on."""
        output = self.session("export =x\necho status=$?").stdout
        self.assertIn("lshell: export: a variable has no name\n", output)
        self.assertIn("$ status=1\n", output)

    def test_file_with_several_variables(self):
        """source reads the same syntax."""
        self.write("vars", "export A=1 B=2\nexport C=3 LD_PRELOAD=/x\n")
        output = self.session("source vars\necho [$A$B$C]").stdout
        self.assertIn("lshell: forbidden environment variable: LD_PRELOAD\n", output)
        self.assertIn("$ [12]\n", output)


class TestCd(LshellTestCase):
    """cd accepts "--" before the directory."""

    def test_end_of_options(self):
        """The directory may start with a dash."""
        for name, line in (
            ("sub", "cd -- sub"),
            ("-dash", "cd -- -dash"),
            ("-- both", "cd '-- both'"),
        ):
            with self.subTest(line=line):
                os.makedirs(os.path.join(self.home, name))
                output = self.run_lshell(f"{line}\necho $?").stdout
                self.assertIn(f"P:~/{name}$ 0\n", output)

    def test_errors(self):
        """They go to the standard error, and give the status 1."""
        self.write("file")
        for name, reason in (
            ("none", "No such file or directory"),
            ("file", "Not a directory"),
        ):
            with self.subTest(name=name):
                output = self.run_lshell(f"cd {name}\necho status $?").stdout
                self.assertIn(f"lshell: {name}: {reason}\n", output)
                self.assertIn("status 1\n", output)
                with redirect_stdout(io.StringIO()) as stdout:
                    with redirect_stderr(io.StringIO()) as stderr:
                        builtincmd.cmd_cd(f"{self.home}/{name}", {"path": [[], []]})
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn(reason, stderr.getvalue())

    def test_special_directories(self):
        """Home and the previous directory work with and without "--"."""
        os.mkdir(os.path.join(self.home, "sub"))
        for commands in ("cd sub\ncd --\ncd -- -", "cd sub\ncd\ncd -"):
            with self.subTest(commands=commands):
                output = self.run_lshell(f"{commands}\necho $?").stdout
                self.assertIn(f"P:~/sub$ P:~$ {self.home}/sub\nP:~/sub$ 0\n", output)

    def test_previous_directory_after_a_mistake(self):
        """A directory that cannot be opened does not become the previous one."""
        os.mkdir(os.path.join(self.home, "sub"))
        output = self.run_lshell("cd sub\ncd missing\ncd -").stdout
        self.assertTrue(output.rstrip().endswith("P:~$"), output)

    def test_path_policy(self):
        """The directory is checked."""
        output = self.run_lshell("cd -- /etc\ncd --  /\necho reached").stdout
        self.assertEqual(output.count("lshell: forbidden path"), 2, output)
        self.assertIn("P:~$ reached\n", output)


class TestAssignmentInPipeline(LshellTestCase):
    """An assignment has nothing to say to the next command."""

    def test_pipeline_is_refused(self):
        """There is an error instead of a silent success."""
        for line in ("X=1 | cat file", "cat file | X=1", "echo a | X=1 | cat"):
            with self.subTest(line=line):
                self.write("file", "content\n")
                output = self.run_lshell(f"{line}\necho [$X]").stdout
                self.assertIn(f"lshell: unknown syntax: {line}\n", output)
                self.assertIn("$ []\n", output)

    def test_assignment_alone(self):
        """It still sets the variable of the session."""
        output = self.run_lshell("X=1\nX=2 Y=3; echo [$X$Y]").stdout
        self.assertIn("$ [23]\n", output)


if __name__ == "__main__":
    unittest.main()
