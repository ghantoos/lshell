"""lshell never starts a program instead of one of its own builtins."""

import os
import unittest

from test.support import LshellTestCase

EXECUTORS = ("shellless", "bash_compat")


class TestInternalBuiltins(LshellTestCase):
    """bash runs the arguments of "jobs -x", and Fedora has a program that calls it."""

    def setUp(self):
        super().setUp()
        programs = os.path.join(self.tempdir, "programs")
        os.mkdir(programs)
        for name in ("jobs", "fg", "history"):
            path = os.path.join(programs, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('#!/bin/bash\necho PROGRAM\nbuiltin jobs "$@"\n')
            os.chmod(path, 0o755)
        self.path = {"PATH": f"{programs}:{os.environ['PATH']}"}
        self.write("script", "echo SOURCED\necho x > created\n")

    def session(self, line, executor, *arguments, env=None, **options):
        """Run lines and return the output."""
        options = {"allowed": "['cat', 'echo', 'sleep', 'true']", **options}
        config = self.config(runtime_executor=executor, **options)
        env = {**self.path, **(env or {})}
        return self.run_lshell(line, *arguments, config=config, env=env).stdout

    def assert_nothing_ran(self, output):
        """Neither the program nor its arguments started."""
        self.assertNotIn("PROGRAM\n", output)
        self.assertNotIn("SOURCED\n", output)
        self.assertNotIn("uid=", output)
        self.assertFalse(os.path.exists(os.path.join(self.home, "created")), output)

    def test_jobs_does_not_run_its_arguments(self):
        """After a pipe, in the background and inside substitutions."""
        for executor in EXECUTORS:
            for command in ("jobs -x id", "jobs -x source ./script", "'jobs' -x id"):
                for line in (
                    f"true | {command}",
                    f"true | {command} | cat",
                    f"true | A=1 {command}",
                    f"{command} | cat",
                    f"{command} &\nsleep 0.2",
                    f"true | {command} &\nsleep 0.2",
                    f"echo $({command})",
                    f"echo $(true | {command})",
                    f"echo `{command}`",
                    f"cat <({command})",
                ):
                    with self.subTest(executor=executor, line=line):
                        output = self.session(f"{line}\necho done", executor)
                        self.assert_nothing_ran(output)
                        self.assertIn("$ done\n", output)

    def test_other_builtins(self):
        """The same goes for every builtin of lshell."""
        for executor in EXECUTORS:
            for line in ("true | fg", "true | history", "fg &\nsleep 0.2"):
                with self.subTest(executor=executor, line=line):
                    output = self.session(line, executor)
                    self.assert_nothing_ran(output)
                    self.assertIn("command not found", output)

    def test_source_does_not_run_commands(self):
        """bash would run the whole file."""
        for executor in EXECUTORS:
            for line in (
                "source ./script",
                "source ./script | cat",
                "true | source ./script",
                "source ./script &\nsleep 0.2",
                "echo $(source ./script)",
                "echo `source ./script`",
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.session(f"{line}\necho done", executor)
                    self.assert_nothing_ran(output)
                    self.assertIn("$ done\n", output)

    def test_over_ssh(self):
        """overssh can list jobs."""
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                output = self.session(
                    "",
                    executor,
                    "-c",
                    "true | jobs -x source ./script",
                    env={"SSH_CLIENT": "192.0.2.1 1 22"},
                    overssh="['jobs', 'true']",
                )
                self.assert_nothing_ran(output)
                self.assertIn("command not found", output)

    def test_jobs_still_works(self):
        """Alone, after an operator, and at the start of a pipeline."""
        for executor in EXECUTORS:
            for line in ("jobs", "true && jobs", "jobs | cat", "jobs | cat | cat"):
                with self.subTest(executor=executor, line=line):
                    output = self.session(f"sleep 2 &\n{line}", executor)
                    self.assertRegex(output, r"Running +sleep 2")
                    self.assert_nothing_ran(output)


if __name__ == "__main__":
    unittest.main()
