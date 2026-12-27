"""Functional tests for lshell terminal signals"""

import os
import subprocess
import unittest
import time
import signal
from getpass import getuser
import pexpect


TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CONFIG = f"{TOPDIR}/test/testfiles/test.conf"
LSHELL = f"{TOPDIR}/bin/lshell"
USER = getuser()
PROMPT = f"{USER}:~\\$"


class TestFunctions(unittest.TestCase):
    """Functional tests for lshell"""

    def setUp(self):
        """spawn lshell with pexpect and return the child"""
        self.child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --strict 1")
        self.child.expect(PROMPT)

    def tearDown(self):
        self.child.close()

    def _create_home_file(self, name):
        """Create a file where lshell sessions start."""
        path = os.path.join(os.path.expanduser("~"), name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"{name} content")
        self.addCleanup(os.remove, path)

    def do_exit(self, child):
        """Exit the shell"""
        child.sendline("exit")
        child.expect(pexpect.EOF)

    def _suspend_and_assert_stopped(self, child, stopped_pattern):
        """Suspend foreground job; handle prompt-first redraw races in CI PTYs."""
        self._suspend_with_signal(child)
        try:
            match = child.expect([stopped_pattern, PROMPT], timeout=5)
            if match == 0:
                self._expect_prompt(child, timeout=5)
                return

            # Some runner/readline combinations redraw the prompt before printing
            # the stop notification. Validate stopped state through `jobs`.
            child.sendline("jobs")
            self._expect_prompt(child, timeout=5)
            self.assertRegex(child.before.decode("utf-8"), stopped_pattern)
        except pexpect.TIMEOUT:
            # Another runner variant requires an extra newline to trigger
            # prompt redraw after terminal signals.
            self._expect_prompt(child, timeout=5)
            child.sendline("jobs")
            self._expect_prompt(child, timeout=5)
            self.assertRegex(child.before.decode("utf-8"), stopped_pattern)

    def _expect_prompt(self, child, timeout=5):
        """Expect prompt; send newline once if readline did not redraw yet."""
        try:
            child.expect(PROMPT, timeout=timeout)
        except pexpect.TIMEOUT:
            child.sendline("")
            child.expect(PROMPT, timeout=timeout)

    def _suspend_with_signal(self, child):
        """Trigger SIGTSTP directly to avoid PTY Ctrl+Z portability issues."""
        os.kill(child.pid, signal.SIGTSTP)

    def _interrupt_with_signal(self, child):
        """Trigger SIGINT directly to avoid PTY Ctrl+C portability issues."""
        os.kill(child.pid, signal.SIGINT)

    def test_keyboard_interrupt(self):
        """F25 | test cat(1) with KeyboardInterrupt, should not exit"""
        child = pexpect.spawn(
            f"{LSHELL} " f"--config {CONFIG} " "--allowed \"+ ['cat']\""
        )
        child.expect(PROMPT)

        child.sendline("cat")
        child.sendline(" foo ")
        child.sendcontrol("c")
        child.expect(PROMPT)
        try:
            result = child.before.decode("utf8").split("\n")[1].strip()
            # both behaviors are correct
            if result.startswith("foo"):
                expected = "foo"
            elif result.startswith("^C"):
                expected = "^C"
            else:
                expected = "unknown"
        except IndexError:
            # outputs u' ^C' on Debian
            expected = "^C"
            result = child.before.decode("utf8").strip()
        self.assertIn(expected, result)
        self.do_exit(child)

    def test_catch_terminal_ctrl_j(self):
        """F28 | test ctrl-v ctrl-j then command, forbidden/security"""
        child = pexpect.spawn(f"{LSHELL} " f"--config {CONFIG} ")
        child.expect(PROMPT)

        child.send("echo")
        child.sendcontrol("v")
        child.sendcontrol("j")
        child.sendline("bash")
        child.expect(PROMPT)

        result = child.before.decode("utf8").split("\n")[1]

        # PTY/Readline behavior differs by platform:
        # - either Ctrl+V Ctrl+J inserts a literal newline and `bash` is echoed,
        # - or control-char filtering rejects it.
        self.assertTrue(
            "bash\r" in result or "lshell: forbidden control char:" in result,
            msg=f"unexpected output for Ctrl+V Ctrl+J flow: {result!r}",
        )
        self.do_exit(child)

    def test_catch_terminal_ctrl_k(self):
        """F29 | test ctrl-v ctrl-k then command, forbidden/security"""
        child = pexpect.spawn(
            f"{LSHELL} " f"--config {CONFIG} --forbidden \"-['&',';']\""
        )
        child.expect(PROMPT)

        expected = 'lshell: forbidden control char: "echo\x0b() bash"\r'
        child.send("echo")
        child.sendcontrol("v")
        child.sendcontrol("k")
        child.sendline("() bash && echo")
        child.expect(PROMPT)

        result = child.before.decode("utf8").split("\n")[1]

        self.assertIn(expected, result)
        self.do_exit(child)

    def test_backgrounding_with_ctrl_z(self):
        """F71 | est backgrounding a command with Ctrl+Z."""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --allowed \"+['tail']\"")
        child.expect(PROMPT)

        # Start a long-running command
        for file in ["file1", "file2", "file3"]:
            self._create_home_file(file)
            child.sendline(f"tail -f {file}")
            time.sleep(1)
            child.sendcontrol("z")
            # Verify stopped job message
            child.expect(r"\[\d+\]\+  Stopped        tail -f", timeout=1)

        # Check jobs output
        child.expect(PROMPT)
        child.sendline("jobs")
        child.expect(PROMPT)
        output = child.before.decode("utf-8").split("\n", 1)[1].strip()
        expected_output = (
            "[1]   Stopped        tail -f file1\r\n"
            "[2]-  Stopped        tail -f file2\r\n"
            "[3]+  Stopped        tail -f file3"
        )

        assert (
            output == expected_output
        ), f"Expected '{expected_output}', got '{output}'"

        # Resume the stopped job
        child.sendline("fg")
        child.expect("tail -f file3", timeout=5)
        child.sendcontrol("c")
        child.expect(PROMPT, timeout=5)
        child.sendline("fg")
        child.expect("tail -f file2", timeout=5)
        child.sendcontrol("c")
        child.expect(PROMPT, timeout=5)
        child.sendline("fg")
        child.expect("tail -f file1", timeout=5)
        child.sendcontrol("c")
        child.expect(PROMPT, timeout=5)

    def test_background_command_with_ampersand(self):
        """F72 | Test backgrounding a command with `&`."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --allowed \"+['sleep']\" --forbidden \"-['&',';']\""
        )
        child.expect(PROMPT)

        # Run a background command with &
        child.sendline("sleep 60 &")
        child.expect(r"\[\d+\] sleep 60 \(pid: \d+\)", timeout=5)
        child.sendline("sleep 60 &")
        child.expect(r"\[\d+\] sleep 60 \(pid: \d+\)", timeout=5)
        child.sendline("sleep 60 &")
        child.expect(r"\[\d+\] sleep 60 \(pid: \d+\)", timeout=5)

        # Verify it's listed in jobs
        child.expect(PROMPT)
        child.sendline("jobs")
        child.expect(PROMPT)
        output = child.before.decode("utf-8").split("\n", 1)[1].strip()
        expected_output = (
            "[1]   Stopped        sleep 60\r\n"
            "[2]-  Stopped        sleep 60\r\n"
            "[3]+  Stopped        sleep 60"
        )

        assert (
            output == expected_output
        ), f"Expected '{expected_output}', got '{output}'"

    def test_exit_with_stopped_jobs(self):
        """F73 | Test exiting with stopped jobs."""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --allowed \"+['tail']\"")
        child.expect(PROMPT)

        # Start a long-running command and background it
        child.sendline("tail -f")
        time.sleep(1)
        child.sendcontrol("z")
        # CI/container scheduling can delay job-control status emission slightly.
        child.expect(r"\[\d+\]\+  Stopped        tail -f", timeout=3)

        # Attempt to exit
        child.sendline("exit")
        child.expect("There are stopped jobs.", timeout=5)

        # Verify stopped jobs are listed
        child.sendline("jobs")
        child.expect(r"\[\d+\]\+  Stopped        tail -f", timeout=5)

        # Exit again
        child.sendline("exit")
        child.expect(pexpect.EOF, timeout=5)

    def test_resume_stopped_jobs(self):
        """F74 | Test resuming stopped jobs."""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --allowed \"+['tail']\"")
        child.expect(PROMPT)

        # Start and stop multiple jobs
        child.sendline("tail -f")
        time.sleep(1)
        child.sendcontrol("z")
        child.expect(r"\[\d+\]\+  Stopped        tail -f", timeout=1)
        child.sendline("tail -ff")
        time.sleep(1)
        child.sendcontrol("z")
        child.expect(r"\[\d+\]\+  Stopped        tail -ff", timeout=1)
        child.sendline("tail -fff")
        time.sleep(1)
        child.sendcontrol("z")
        child.expect(r"\[\d+\]\+  Stopped        tail -fff", timeout=1)
        child.sendline("tail -ffff")
        time.sleep(1)
        child.sendcontrol("z")
        child.expect(r"\[\d+\]\+  Stopped        tail -ffff", timeout=1)

        # Resume the second job
        child.sendline("fg 2")
        child.expect("tail -ff", timeout=5)
        child.sendcontrol("c")  # Send Ctrl+C to stop the job
        child.expect(PROMPT)

        # Resume the first job
        child.sendline("fg 1")
        child.expect("tail -f", timeout=5)
        child.sendcontrol("c")  # Send Ctrl+C to stop the job
        child.expect(PROMPT)

        # Resume the last two jobs
        child.sendline("fg")
        child.expect("tail -ffff", timeout=5)
        child.sendcontrol("c")  # Send Ctrl+C to stop the job
        child.expect(PROMPT)
        child.sendline("fg")
        child.expect("tail -fff", timeout=5)
        child.sendcontrol("c")  # Send Ctrl+C to stop the job
        child.expect(PROMPT)

    def test_interrupt_background_commands(self):
        """F75 | Test that `Ctrl+C` does not interrupt background commands."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --allowed \"+['sleep']\" --forbidden \"-['&',';']\""
        )
        child.expect(PROMPT)

        # Run a background command
        child.sendline("sleep 60 &")
        child.expect(r"\[\d+\] sleep 60 \(pid: \d+\)", timeout=5)

        # Interrupt the foreground process (should not affect background)
        child.sendcontrol("c")
        try:
            child.expect(PROMPT, timeout=5)
        except pexpect.TIMEOUT:
            # Some PTY/readline combinations only redraw on next Enter.
            child.sendline("")
            child.expect(PROMPT, timeout=5)

        # Verify the background command is still running
        child.sendline("jobs")
        child.expect(r"\[\d+\]\+  Stopped        sleep 60", timeout=5)

    def test_jobs_after_completion(self):
        """F76 | Test that completed jobs are removed from the `jobs` list."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --allowed \"+['sleep']\" --forbidden \"-['&',';']\""
        )
        child.expect(PROMPT)

        # Run a short-lived background command
        child.sendline("sleep 2 &")
        child.expect(r"\[\d+\] sleep 2 \(pid: \d+\)", timeout=5)

        # Wait for the process to complete
        time.sleep(3)

        # Verify jobs output is empty
        child.sendline("jobs")
        child.expect(PROMPT)
        output = child.before.decode("utf-8").split("\n", 1)[1].strip()
        assert output == "", f"Expected no jobs, got: '{output}'"

    def test_mix_background_and_foreground(self):
        """F77 | Test mixing background and foreground commands."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} "
            "--allowed \"+['sleep', 'tail']\" --forbidden \"-['&',';']\""
        )
        child.expect(PROMPT)

        # Start a background command
        child.sendline("sleep 60 &")
        child.expect(r"\[\d+\] sleep 60 \(pid: \d+\)", timeout=5)

        # Start and stop a foreground command
        self._create_home_file("file1")
        child.sendline("tail -f file1")
        time.sleep(1)
        child.sendcontrol("z")
        child.expect(r"\[\d+\]\+  Stopped        tail -f", timeout=1)

        # Verify jobs output
        child.expect(PROMPT)
        child.sendline("jobs")
        child.expect(PROMPT)
        output = child.before.decode("utf-8").split("\n", 1)[1].strip()
        expected_output = (
            "[1]-  Stopped        sleep 60\r\n[2]+  Stopped        tail -f file1"
        )

        assert (
            output == expected_output
        ), f"Expected '{expected_output}', got '{output}'"

    def test_ctrl_d_with_stopped_jobs_no_unknown_syntax(self):
        """F78 | Ctrl+D with stopped jobs should warn without unknown EOF syntax."""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --allowed \"+['tail']\"")
        child.expect(PROMPT)

        child.sendline("tail -f")
        time.sleep(1)
        child.sendcontrol("z")
        child.expect(r"\[\d+\]\+  Stopped        tail -f", timeout=1)
        child.expect(PROMPT)

        # First Ctrl+D should warn and keep shell alive.
        child.sendeof()
        child.expect("There are stopped jobs.", timeout=5)
        child.expect(PROMPT, timeout=5)
        output = child.before.decode("utf-8")
        assert "unknown syntax: EOF" not in output, output

        # Second Ctrl+D should exit (kill remaining stopped jobs).
        child.sendeof()
        child.expect(pexpect.EOF, timeout=5)

    def test_fg_negative_paths_show_explicit_errors_and_keep_session_usable(self):
        """`fg` should fail closed for missing, non-numeric, and unknown job IDs."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --forbidden \"[]\" --allowed \"+['sleep','echo']\""
        )
        child.expect(PROMPT)

        child.sendline("fg")
        child.expect(PROMPT)
        no_job_output = child.before.decode("utf-8")
        self.assertIn("lshell: fg: current: no such job", no_job_output)

        child.sendline("fg abc")
        child.expect(PROMPT)
        non_numeric_output = child.before.decode("utf-8")
        self.assertIn("lshell: invalid job ID", non_numeric_output)

        child.sendline("fg 99")
        child.expect(PROMPT)
        missing_id_output = child.before.decode("utf-8")
        self.assertIn("lshell: fg: 99: no such job", missing_id_output)

        child.sendline("echo FG_NEGATIVE_OK")
        child.expect(PROMPT)
        self.assertIn("FG_NEGATIVE_OK", child.before.decode("utf-8"))
        self.do_exit(child)

    def test_background_timeout_removes_job_from_jobs_listing(self):
        """Background `command_timeout` expiry should clean stale entries from `jobs`."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 1 --forbidden \"[]\" "
            "--allowed \"+['sleep','echo']\" --command_timeout 1"
        )
        child.expect(PROMPT)

        child.sendline("sleep 60 &")
        child.expect(r"\[\d+\] sleep 60 \(pid: \d+\)", timeout=5)
        child.expect(PROMPT)

        # Allow the background timeout handler to kill the process.
        time.sleep(2)
        child.sendline("jobs")
        child.expect(PROMPT)
        jobs_output = child.before.decode("utf-8")
        self.assertNotIn("Stopped        sleep 60", jobs_output)

        child.sendline("echo TIMEOUT_CLEANUP_OK")
        child.expect(PROMPT)
        self.assertIn("TIMEOUT_CLEANUP_OK", child.before.decode("utf-8"))
        self.do_exit(child)

    def test_fg_non_detached_sudo_ctrl_z_keeps_shell_responsive(self):
        """`fg` on sudo jobs must not stop the shell process group itself."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --forbidden \"[]\" "
            "--allowed \"+['sudo','echo']\" --sudo_commands \"['sleep']\""
        )
        child.expect(PROMPT)

        child.sendline("sudo sleep 60")
        time.sleep(1)
        stopped_pattern = r"\[\d+\]\+  Stopped        sudo sleep 60"
        self._suspend_and_assert_stopped(child, stopped_pattern)

        child.sendline("fg")
        child.expect("sudo sleep 60", timeout=5)
        time.sleep(1)
        self._suspend_and_assert_stopped(child, stopped_pattern)

        child.sendline("echo FG_SUDO_SIGNAL_BOUNDARY_OK")
        child.expect(PROMPT, timeout=5)
        self.assertIn(
            "FG_SUDO_SIGNAL_BOUNDARY_OK",
            child.before.decode("utf-8"),
        )

        child.sendline("fg")
        child.expect("sudo sleep 60", timeout=5)
        self._interrupt_with_signal(child)
        self._expect_prompt(child, timeout=5)
        self.do_exit(child)

    def _spawn_with_pipes(self):
        """Spawn a session where pipes and background jobs are allowed."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --forbidden \"[]\" "
            "--allowed \"+['cat','grep','head','sleep','true']\"",
            timeout=10,
        )
        child.expect(PROMPT)
        return child

    @staticmethod
    def _children_of(child):
        """Return the running child processes of a session, without zombies."""
        rows = []
        if os.path.isdir("/proc/self"):
            # Minimal images, such as Fedora's, do not ship ps.
            for pid in filter(str.isdigit, os.listdir("/proc")):
                try:
                    with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
                        stat, ppid = handle.read().rpartition(")")[2].split()[:2]
                except (FileNotFoundError, ProcessLookupError):
                    continue
                rows.append((ppid, stat, pid))
        else:
            listing = subprocess.run(
                ["ps", "-A", "-o", "ppid=,stat=,pid="],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            rows = [line.split() for line in listing.splitlines()]
        return [
            pid for ppid, stat, pid in rows if int(ppid) == child.pid and "Z" not in stat
        ]

    def test_pipeline_reads_from_terminal(self):
        """A pipeline reading the terminal must not be stopped by the kernel."""
        child = self._spawn_with_pipes()
        child.sendline("cat | grep foo")
        time.sleep(0.5)
        child.sendline("foo bar")
        child.expect("foo bar\r\n.*foo bar\r\n")
        child.sendeof()
        child.expect(PROMPT)

        child.sendline("head -1 | cat")
        time.sleep(0.5)
        child.sendline("typed line")
        child.expect("typed line\r\n.*typed line\r\n")
        child.expect(PROMPT)
        self.do_exit(child)

    def test_interrupted_pipeline_leaves_no_process(self):
        """Ctrl+C must end every stage, not only the first one."""
        child = self._spawn_with_pipes()
        child.sendline("sleep 47 | cat")
        time.sleep(0.5)
        self.assertEqual(len(self._children_of(child)), 2)
        self._interrupt_with_signal(child)
        self._expect_prompt(child)
        time.sleep(0.5)
        self.assertEqual(self._children_of(child), [])
        self.do_exit(child)

    def test_exit_kills_pipeline_whose_last_stage_already_ended(self):
        """A second exit must leave even if only an earlier stage still runs."""
        child = self._spawn_with_pipes()
        child.sendline("sleep 48 | true &")
        child.expect(PROMPT)
        time.sleep(0.5)
        child.sendline("exit")
        child.expect("There are stopped jobs")
        child.expect(PROMPT)
        self.do_exit(child)
