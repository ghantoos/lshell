"""Tests for commands that are allowed by their full path."""

import os

from test.support import LshellTestCase

EXECUTORS = ("shellless", "bash_compat")


class TestAbsoluteCommands(LshellTestCase):
    """The allow-list accepts the command. Its own path is not an argument."""

    def setUp(self):
        super().setUp()
        self.tool = os.path.join(self.tempdir, "tool")
        with open(self.tool, "w", encoding="utf-8") as handle:
            handle.write('#!/bin/sh\necho "tool:$#"\n')
        os.chmod(self.tool, 0o755)

    def settings(self, executor):
        """Allow the tool, which is outside of the allowed paths."""
        commands = f"['{self.tool}', 'echo']"
        return self.config(
            allowed=commands, overssh=commands, runtime_executor=executor
        )

    def test_with_and_without_arguments(self):
        """Both used to need a different policy."""
        for executor in EXECUTORS:
            for arguments, count in (("", 0), (" -u", 1)):
                line = f"{self.tool}{arguments}"
                with self.subTest(executor=executor, line=line):
                    config = self.settings(executor)
                    self.assertIn(
                        f"$ tool:{count}\n", self.run_lshell(line, config=config).stdout
                    )
                    result = self.run_lshell(
                        "", "-c", line, config=config, env={"SSH_CLIENT": "::1 1 22"}
                    )
                    self.assertEqual(result.stdout, f"tool:{count}\n")

    def test_in_a_substitution(self):
        """bash_compat checks nested commands in the same way."""
        result = self.run_lshell(
            f"echo [$({self.tool})]", config=self.settings("bash_compat")
        )
        self.assertIn("[tool:0]", result.stdout)

    def test_in_the_home(self):
        """allowed can have ~/run.sh, which is typed in the same way."""
        self.write("run.sh", '#!/bin/sh\necho "ran:$1"\n', 0o755)
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                config = self.config(
                    allowed="['echo', '~/run.sh', '~/missing.sh']",
                    path_noexec="''",
                    runtime_executor=executor,
                )
                output = self.run_lshell(
                    "~/run.sh a\necho b | ~/run.sh c\n~/missing.sh", config=config
                ).stdout
                self.assertIn("$ ran:a\n", output)
                self.assertIn("$ ran:c\n", output)
                self.assertIn('command not found: "~/missing.sh"', output)

    def test_other_paths_are_still_refused(self):
        """Neither other commands nor other arguments become allowed."""
        other = os.path.join(self.tempdir, "other")
        os.symlink(self.tool, other)
        for executor in EXECUTORS:
            for line, message in (
                (other, "unknown syntax"),
                (f"{self.tool} {other}", "forbidden path"),
                (f"echo '{other}'", "forbidden path"),
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.run_lshell(line, config=self.settings(executor)).stdout
                    self.assertIn(f"lshell: {message}", output)
                    self.assertNotIn("tool:", output)
