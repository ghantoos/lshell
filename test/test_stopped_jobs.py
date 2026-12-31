"""Runtime limits of commands stopped with Ctrl+Z."""

import time
import unittest

from test.support import PROMPT, LshellTestCase

CTRL_Z = "\x1a"
CTRL_C = "\x03"


class TestStoppedJobLimits(LshellTestCase):
    """Ctrl+Z must not lift the limits set by the administrator."""

    def session(self, **options):
        """Start a session that can run cat and sleep."""
        return self.spawn_lshell(
            config=self.config(allowed="['cat', 'echo', 'sleep']", **options)
        )

    def start(self, child, line):
        """Run a command that prints STARTED, so that it can receive keys."""
        child.sendline(line)
        child.expect("STARTED\r\n")

    def stop(self, child, line):
        """Run a command and stop it."""
        self.write("started", "STARTED\n")
        self.start(child, line)
        child.send(CTRL_Z)
        child.expect("Stopped")
        child.expect_exact(PROMPT)

    def test_stopped_command_times_out(self):
        """The time of a stopped command goes on."""
        child = self.session(command_timeout="2")
        self.stop(child, "cat started -")
        child.expect("timed out after 2s")
        child.sendline("jobs")
        child.expect_exact(PROMPT)
        self.assertNotIn("Stopped", child.before)

    def test_resumed_command_times_out(self):
        """fg gives the command the remaining time only."""
        child = self.session(command_timeout="2")
        started = time.monotonic()
        self.stop(child, "cat started -")
        child.sendline("fg")
        child.expect("timed out after 2s")
        child.expect_exact(PROMPT)
        self.assertLess(time.monotonic() - started, 5)
        child.sendline("echo status $?")
        child.expect("status 124\r\n")

    def test_finished_command_does_not_time_out(self):
        """A resumed command that ends in time leaves no timer behind."""
        child = self.session(command_timeout="2")
        self.stop(child, "cat started -")
        child.sendline("fg")
        child.expect_exact("cat started -\r\n")
        child.sendeof()
        child.expect_exact(PROMPT)
        time.sleep(2.2)
        child.sendline("echo alive")
        child.expect("alive\r\n")
        self.assertNotIn("timed out", child.before)

    def test_ctrl_z_respects_the_job_limit(self):
        """A command that cannot become a job keeps running."""
        child = self.session(max_background_jobs="1")
        self.stop(child, "cat started -")
        self.start(child, "cat started -")
        child.send(CTRL_Z)
        child.expect_exact("max_background_jobs=1 reached")
        child.sendline("still here")
        child.expect_exact("still here\r\nstill here\r\n")
        child.send(CTRL_C)
        child.expect_exact(PROMPT)
        child.sendline("jobs")
        child.expect_exact(PROMPT)
        self.assertEqual(child.before.count("cat started -"), 1)

    def test_job_can_be_stopped_again(self):
        """A resumed job already counts, so it can go back to the list."""
        child = self.session(max_background_jobs="1")
        self.stop(child, "cat started -")
        for _attempt in range(2):
            child.sendline("fg")
            child.expect_exact("cat started -\r\n")
            child.send(CTRL_Z)
            child.expect("Stopped")
            child.expect_exact(PROMPT)


class TestHiddenInput(LshellTestCase):
    """A program can end while the terminal hides what is typed."""

    def test_after_sudo(self):
        """sudo hides the password, and a pager can restore this state after sudo."""
        self.write("bin/sudo", "#!/bin/sh\nstty -echo\n", mode=0o755)
        config = self.config(
            allowed="['echo', 'sudo']",
            sudo_commands="['ls']",
            allowed_shell_escape="['sudo']",
            env_path=f"'{self.home}/bin'",
        )
        child = self.spawn_lshell(config=config)
        child.sendline("sudo ls | sudo ls")
        child.expect_exact(PROMPT)
        child.sendline("echo sho''wn")
        child.expect_exact("echo sho''wn")
        child.expect_exact("shown")


if __name__ == "__main__":
    unittest.main()
