"""Tests for the status that a session or a script returns."""

import subprocess

from test.support import LSHELL, PROMPT, LshellTestCase


class TestExitStatus(LshellTestCase):
    """exit takes a status, and defaults to the one of the last command."""

    def config(self, extra="", global_options="", **options):
        """Allow a command that fails."""
        options.setdefault("allowed", "['echo', 'false', 'true', 'sleep']")
        return super().config(extra, global_options, **options)

    def assert_status(self, commands, status):
        """Check the status of a session that runs these commands."""
        result = self.run_lshell(commands)
        self.assertEqual(result.returncode, status, result.stdout)
        return result.stdout

    def test_status_argument(self):
        """The status is reduced to eight bits, as in other shells."""
        for command, status in (
            ("exit 0", 0),
            ("exit 3", 3),
            ("exit '4'", 4),
            ("quit 5", 5),
            ("exit 256", 0),
            ("exit -1", 255),
            ("true && exit 6", 6),
            ("true; exit 7", 7),
            ("false || exit 8", 8),
            ("false\nexit 0", 0),
        ):
            with self.subTest(command=command):
                self.assert_status(f"{command}\necho not-reached", status)

    def test_status_of_the_last_command(self):
        """Without a status, the last command decides."""
        for commands, status in (
            ("true\nexit", 0),
            ("false\nexit", 1),
            ("false\nquit", 1),
            ("false; exit", 1),
            ("false\nexit $?", 1),
            ("false", 1),
            ("false\ntrue", 0),
            ("false\n\n# comment", 1),
        ):
            with self.subTest(commands=commands):
                self.assert_status(commands, status)

    def test_invalid_status(self):
        """Errors are the ones of other shells."""
        output = self.assert_status("exit abc\necho reached", 2)
        self.assertIn("lshell: exit: abc: numeric argument required\n", output)
        self.assertNotIn("$ reached\n", output)
        output = self.assert_status("exit 1 2\necho status=$?", 0)
        self.assertIn("lshell: exit: too many arguments\n", output)
        self.assertIn("$ status=1\n", output)

    def test_command_option(self):
        """lshell -c returns the status as well."""
        for command, status in (("exit 3", 3), ("false; exit", 1), ("false", 1)):
            with self.subTest(command=command):
                self.assertEqual(self.run_lshell("", "-c", command).returncode, status)

    def test_background_job_does_not_change_the_status(self):
        """The first exit only warns, the second one returns the status."""
        child = self.spawn_lshell(config=self.config())
        child.sendline("sleep 60 &")
        child.expect_exact(PROMPT)
        child.sendline("false")
        child.expect_exact(PROMPT)
        child.sendline("exit")
        child.expect_exact("There are stopped jobs")
        child.expect_exact(PROMPT)
        child.sendline("exit")
        child.expect_exact("exit\r\n")
        child.wait()
        self.assertEqual(child.exitstatus, 1)

    def test_disabled_exit(self):
        """A status does not get around disable_exit."""
        child = self.spawn_lshell("--disable_exit", "1", config=self.config())
        for command in ("exit 3", "quit 3", "true && exit 3"):
            child.sendline(command)
            child.expect_exact(PROMPT)
        child.sendline("echo reached")
        child.expect_exact("\r\nreached\r\n")


class TestScriptStatus(LshellTestCase):
    """A script returns a status like the scripts of other shells."""

    def run_script(self, content):
        """Run a script and return the result."""
        script = self.write("script.lsh", f"#!{LSHELL}\n{content}\n")
        config = self.config(allowed="['echo', 'false', 'true']")
        return subprocess.run(
            [LSHELL, "--config", config, script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=20,
            cwd=self.home,
            env=self.environment(),
            check=False,
        )

    def test_status(self):
        """The last command or exit decides."""
        for content, status, output in (
            ("echo one", 0, "one\n"),
            ("echo one\nfalse", 1, "one\n"),
            ("false\necho one", 0, "one\n"),
            ("echo one\nexit 3\necho two", 3, "one\n"),
            ("false\nexit", 1, ""),
        ):
            with self.subTest(content=content):
                result = self.run_script(content)
                self.assertEqual(result.stdout, output)
                self.assertEqual(result.returncode, status)
