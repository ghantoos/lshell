"""Tests for the noexec library, which stops commands from running other programs."""

import os
import unittest

from test.support import LshellTestCase

from lshell import variables

ESCAPE = "awk 'BEGIN{system(\"echo ESC\" \"APED\")}'"


@unittest.skipUnless(
    any(os.path.exists(path) for path in variables.NOEXEC_LIBRARIES),
    "sudo_noexec.so is not installed",
)
class TestNoexecPerCommand(LshellTestCase):
    """allowed_shell_escape must only affect the commands it lists."""

    def session(self, line, executor, escapes="['env']"):
        """Run one line and return the output."""
        config = self.config(
            allowed="['awk', 'cat', 'echo', 'true']",
            allowed_shell_escape=escapes,
            runtime_executor=executor,
        )
        return self.run_lshell(line, config=config).stdout

    def test_other_commands_of_a_pipeline_stay_restricted(self):
        """One listed command must not lift noexec for its neighbours."""
        for executor in ("shellless", "bash_compat"):
            for line in (
                ESCAPE,
                f"env true | {ESCAPE}",
                f"{ESCAPE} | env cat",
                f"env true | {ESCAPE} | env cat",
                f"env echo $({ESCAPE})",
                f"env cat <({ESCAPE})",
                f"env true; {ESCAPE}",
                f"echo $(LD_PRELOAD= {ESCAPE})",
                f"true | LD_PRELOAD= {ESCAPE}",
            ):
                with self.subTest(executor=executor, line=line):
                    self.assertNotIn("ESCAPED", self.session(line, executor))

    def test_listed_commands_can_run_programs(self):
        """A listed command works alone and anywhere in a pipeline."""
        for executor in ("shellless", "bash_compat"):
            for line in (
                "env echo ESC''APED",
                "env echo ESC''APED | cat",
                "true | env echo ESC''APED",
                "true | env echo ESC''APED | cat",
            ):
                with self.subTest(executor=executor, line=line):
                    self.assertIn("ESCAPED\n", self.session(line, executor))
        self.assertIn(
            "ESCAPED\n", self.session("echo $(env echo ESC''APED)", "bash_compat")
        )


if __name__ == "__main__":
    unittest.main()
