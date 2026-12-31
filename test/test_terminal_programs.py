"""Tests for programs that use the terminal of a session."""

import os
import signal
import subprocess
import sys
import time
import unittest

from test.support import PROMPT, LshellTestCase

CTRL_C = "\x03"
CTRL_Z = "\x1a"
CTRL_BACKSLASH = "\x1c"

PROGRAMS = {
    # Like an interactive interpreter: Ctrl+C gives a new prompt.
    "repl": """
        print("READY")
        while True:
            try:
                line = input()
            except KeyboardInterrupt:
                print("INTERRUPTED")
                continue
            if line == "quit":
                break
            print("GOT", line)
        """,
    # Like ssh: the password is read from the terminal, not from standard input.
    "askpass": """
        with open("/dev/tty", "r+b", buffering=0) as tty:
            tty.write(b"Password: ")
            print("SECRET IS", tty.readline().decode().strip())
        """,
    # Like vim: raw mode, resize events, and Ctrl+Z handled by the program itself.
    "editor": """
        import os, signal, sys, termios, tty
        size = lambda *_: print("SIZE", os.get_terminal_size().columns, end="\\r\\n", flush=True)
        signal.signal(signal.SIGWINCH, size)
        tty.setraw(0)
        size()
        while True:
            key = os.read(0, 1)
            if key == b"\\x1a":
                os.killpg(0, signal.SIGTSTP)
                tty.setraw(0)
                size()
            elif key == b"q":
                break
        """,
}


class TestTerminalPrograms(LshellTestCase):
    """Commands must use the terminal like under other shells."""

    def setUp(self):
        super().setUp()
        for name, source in PROGRAMS.items():
            path = self.write(name, source)
            with open(path, encoding="utf-8") as handle:
                body = handle.read()
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(f"#!{sys.executable}\n{body}")
            os.chmod(path, 0o755)

    def session(self, **options):
        """Start a session that can run the programs above."""
        allowed = "['cat', 'echo', 'false', 'sleep', 'stty', 'true', './repl',"
        allowed += " './askpass', './editor', './daemon']"
        values = {
            "allowed": allowed,
            "path_noexec": "''",
            **options,
        }
        return self.spawn_lshell(config=self.config(**values))

    def assert_usable(self, child):
        """The prompt must read whole lines and show what is typed."""
        child.sendline("echo usable")
        child.expect_exact("echo usable\r\nusable\r\n")
        child.expect_exact(PROMPT)

    def test_program_decides_what_ctrl_c_does(self):
        """A program that handles Ctrl+C must keep the keyboard."""
        for line in ("./repl", "./repl | cat", "true && ./repl"):
            with self.subTest(line=line):
                child = self.session()
                child.sendline(line)
                if "cat" not in line:
                    child.expect_exact("READY\r\n")
                    for number in range(5):
                        child.send(CTRL_C)
                        child.expect_exact("INTERRUPTED\r\n")
                        child.sendline(f"line {number}")
                        child.expect_exact(f"GOT line {number}\r\n")
                child.sendline("quit")
                child.expect_exact(PROMPT)
                self.assert_usable(child)

    def test_ctrl_c_ends_other_programs(self):
        """The status tells which signal ended the command."""
        child = self.session()
        for line in ("sleep 30", "sleep 30 | cat", "cat | cat"):
            with self.subTest(line=line):
                child.sendline(line)
                child.expect_exact(f"{line}\r\n")
                time.sleep(0.3)
                child.send(CTRL_C)
                child.expect_exact(PROMPT)
                child.sendline("echo status $?")
                child.expect_exact("\r\nstatus 130\r\n")
                child.expect_exact(PROMPT)

    def test_ctrl_backslash_at_the_prompt(self):
        """It does nothing, also when sessions are counted."""
        for limit in ("0", "5"):
            with self.subTest(limit=limit):
                child = self.session(max_sessions_per_user=limit)
                child.send(CTRL_BACKSLASH)
                self.assert_usable(child)
                child.send("echo ty")
                child.expect_exact("echo ty")
                child.send(CTRL_BACKSLASH)
                time.sleep(0.2)
                child.send("ped\r")
                child.expect_exact("\r\ntyped\r\n")

    def test_ctrl_backslash_ends_the_command(self):
        """The command gets the signal with its default action."""
        child = self.session()
        child.sendline("sleep 42.5")
        child.expect_exact("sleep 42.5\r\n")
        time.sleep(0.5)
        child.send(CTRL_BACKSLASH)
        child.expect_exact(f"\r\n{PROMPT}")
        child.sendline("echo status=$?")
        child.expect_exact("\r\nstatus=131\r\n")
        result = subprocess.run(["pgrep", "-f", "sleep 42.5"], check=False)
        self.assertEqual(result.returncode, 1, "the command still runs")

    def test_job_numbers(self):
        """fg accepts the number of a job with and without a percent sign."""
        child = self.session()
        for arguments in ("", " 1", " %1", " %%", " %+"):
            with self.subTest(arguments=arguments):
                child.sendline("sleep 43.5")
                child.expect_exact("sleep 43.5\r\n")
                time.sleep(0.3)
                child.send(CTRL_Z)
                child.expect_exact(PROMPT)
                child.sendline(f"fg{arguments}")
                child.expect_exact(f"fg{arguments}\r\nsleep 43.5\r\n")
                time.sleep(0.2)
                child.send(CTRL_C)
                child.expect_exact(PROMPT)
        for argument, message in (("%7", "7: no such job"), ("%a", "invalid job ID")):
            child.sendline(f"fg {argument}")
            child.expect_exact(message)
            child.expect_exact(PROMPT)

    def test_signal_sent_to_lshell_only(self):
        """lshell passes SIGINT on, and waits for the program."""
        child = self.session()
        child.sendline("./repl")
        child.expect_exact("READY\r\n")
        os.kill(child.pid, signal.SIGINT)
        child.expect_exact("INTERRUPTED\r\n")
        child.sendline("quit")
        child.expect_exact(PROMPT)
        self.assert_usable(child)

    def test_programs_can_open_the_terminal(self):
        """ssh and others ask for a password through /dev/tty."""
        for line in ("./askpass", "echo x | ./askpass", "./askpass | cat"):
            with self.subTest(line=line):
                child = self.session()
                child.sendline(line)
                child.expect_exact("Password: ")
                child.sendline("hunter2")
                child.expect_exact("SECRET IS hunter2\r\n")
                child.expect_exact(PROMPT)
                self.assert_usable(child)

    def test_window_size_changes_reach_programs(self):
        """A full-screen program must redraw after a resize."""
        child = self.session()
        child.setwinsize(24, 80)
        child.sendline("./editor")
        child.expect_exact("SIZE 80")
        child.setwinsize(24, 132)
        child.expect_exact("SIZE 132")
        child.send("q")
        child.expect_exact(PROMPT)

    def test_raw_mode_program_stops_and_resumes(self):
        """Ctrl+Z in an editor gives a prompt that shows what is typed."""
        child = self.session()
        child.sendline("./editor")
        child.expect_exact("SIZE")
        for _attempt in range(2):
            child.send(CTRL_Z)
            child.expect_exact("Stopped        ./editor")
            child.expect_exact(PROMPT)
            self.assert_usable(child)
            child.sendline("fg")
            child.expect_exact("SIZE")
        child.send("q")
        child.sendline("")
        child.expect_exact(PROMPT)
        child.sendline("jobs")
        child.expect_exact(PROMPT)
        self.assertNotIn("editor", child.before)

    def test_killed_raw_mode_program(self):
        """The terminal must be usable after a program was killed."""
        child = self.session(command_timeout="1")
        child.sendline("./editor")
        child.expect_exact("timed out")
        child.expect_exact(PROMPT)
        self.assert_usable(child)

    def test_stty_changes_are_kept(self):
        """A command that ends normally may change the terminal on purpose."""
        child = self.session()
        child.sendline("stty intr ^G")
        child.expect_exact(PROMPT)
        child.sendline("stty -a")
        child.expect_exact("intr = ^G")
        child.expect_exact(PROMPT)

    def test_background_jobs_do_not_get_ctrl_c(self):
        """Ctrl+C is for the foreground only."""
        child = self.session()
        child.sendline("sleep 30 &")
        child.expect_exact(PROMPT)
        child.sendline("sleep 31")
        child.expect_exact("sleep 31\r\n")
        time.sleep(0.3)
        child.send(CTRL_C)
        child.expect_exact(PROMPT)
        child.sendline("jobs")
        child.expect_exact(PROMPT)
        self.assertIn("sleep 30", child.before)
        self.assertNotIn("sleep 31", child.before)

    def test_background_job_can_come_to_the_foreground(self):
        """fg gives it the keyboard signals."""
        child = self.session()
        child.sendline("sleep 30 &")
        child.expect_exact(PROMPT)
        child.sendline("fg")
        child.expect_exact("fg\r\nsleep 30\r\n")
        time.sleep(0.3)
        child.send(CTRL_C)
        child.expect_exact(PROMPT)
        child.sendline("echo status $?")
        child.expect_exact("\r\nstatus 130\r\n")
        child.expect_exact(PROMPT)
        child.sendline("jobs")
        child.expect_exact(PROMPT)
        self.assertNotIn("sleep", child.before)

    def test_job_status(self):
        """jobs tells which jobs run, whoever stopped or continued them."""
        child = self.session()

        def assert_status(status):
            child.sendline("jobs")
            child.expect_exact(f"[1]+  {status}        sleep 46.5")
            child.expect_exact(PROMPT)

        child.sendline("sleep 46.5 &")
        child.expect_exact(PROMPT)
        assert_status("Running")
        for signame, status in (("STOP", "Stopped"), ("CONT", "Running")):
            subprocess.run(["pkill", f"-{signame}", "-f", "^sleep 46.5"], check=True)
            time.sleep(0.2)
            assert_status(status)
        child.sendline("fg")
        child.expect_exact("fg\r\nsleep 46.5\r\n")
        time.sleep(0.2)
        child.send(CTRL_Z)
        child.expect_exact(PROMPT)
        assert_status("Stopped")
        child.sendline("exit")
        child.expect_exact("There are stopped jobs.")

    def test_exit_with_a_running_job(self):
        """The warning does not say that it is stopped."""
        child = self.session()
        child.sendline("sleep 47.5 &")
        child.expect_exact(PROMPT)
        child.sendline("exit")
        child.expect_exact("There are running jobs.")

    def test_background_job_that_reads_the_terminal(self):
        """The system stops it, and fg lets it read."""
        child = self.session()
        child.sendline("./askpass &")
        child.expect_exact("Password: ")
        time.sleep(0.3)
        child.sendline("jobs")
        child.expect_exact("[1]+  Stopped        ./askpass")
        child.expect_exact(PROMPT)
        child.sendline("fg")
        child.expect_exact("fg\r\n./askpass\r\n")
        time.sleep(0.2)
        child.sendline("hunter2")
        child.expect_exact("SECRET IS hunter2\r\n")
        self.assert_usable(child)

    def test_missing_program_gives_the_terminal_back(self):
        """A failed start must leave a usable prompt."""
        self.write("broken", "#!/nonexistent/interpreter\n", 0o755)
        child = self.session(allowed="['echo', './broken']")
        child.sendline("./broken")
        child.expect_exact(PROMPT)
        self.assert_usable(child)

    def test_without_a_terminal(self):
        """Piped sessions keep working, with pipelines and background jobs."""
        output = self.run_lshell(
            "echo a | cat\nsleep 0.1 &\necho b",
            config=self.config(allowed="['cat', 'echo', 'sleep']"),
        ).stdout
        self.assertIn("$ a\n", output)
        self.assertIn("$ b\n", output)

    def assert_ends(self, pattern):
        """Wait until no process has this command line."""
        for _ in range(50):
            if subprocess.run(["pgrep", "-f", pattern], check=False).returncode == 1:
                return
            time.sleep(0.1)
        subprocess.run(["pkill", "-f", pattern], check=False)
        self.fail(f"{pattern} is still running")

    def test_running_command_ends_with_the_terminal(self):
        """Nothing is left behind when a connection drops."""
        for line in ("sleep 44.5", "sleep 44.5 | cat", "true && sleep 44.5"):
            with self.subTest(line=line):
                child = self.session()
                child.sendline(line)
                child.expect_exact(f"{line}\r\n")
                time.sleep(0.5)
                # Only close the terminal: close() would also signal lshell.
                child.ptyproc.fileobj.close()
                self.assert_ends("sleep 44.5")

    def test_background_job_survives_the_terminal(self):
        """A job started with & goes on, like the daemons."""
        child = self.session()
        child.sendline("sleep 45.5 &")
        child.expect_exact(PROMPT)
        child.close()
        time.sleep(0.5)
        result = subprocess.run(["pkill", "-f", "sleep 45.5"], check=False)
        self.assertEqual(result.returncode, 0, "the job ended with the terminal")

    def test_daemons_survive_the_session(self):
        """A server started from a session must go on after logout (#14)."""
        self.write("daemon", "#!/bin/sh\nsleep 41.5 >/dev/null 2>&1 &\n", 0o755)
        child = self.session()
        child.sendline("./daemon")
        child.expect_exact(PROMPT)
        child.close()
        time.sleep(0.5)
        result = subprocess.run(["pkill", "-f", "sleep 41.5"], check=False)
        self.assertEqual(result.returncode, 0, "the daemon ended with the session")


class TestSudo(LshellTestCase):
    """sudo is started by lshell, and bash runs what follows it in a pipeline."""

    def session(self):
        """Start a session with a sudo that hides what is typed, and runs the command."""
        self.write("bin/sudo", '#!/bin/sh\nstty -echo 2>/dev/null\n"$@"\n', mode=0o755)
        config = self.config(
            allowed="['cat', 'echo', 'head', 'sudo']",
            sudo_commands="['cat']",
            allowed_shell_escape="['sudo']",
            env_path=f"'{self.home}/bin'",
        )
        self.write("lines", "one\ntwo\nthree\n")
        return self.spawn_lshell(config=config)

    def test_pipelines(self):
        """The other commands read what sudo prints, and give the status."""
        child = self.session()
        for line, expected in (
            ("sudo cat lines", "one\r\ntwo\r\nthree\r\n"),
            ("sudo cat lines | head -n 1", "one\r\n"),
            ("sudo cat lines | cat | head -n 2", "one\r\ntwo\r\n"),
            ("sudo cat missing 'a | b' | head -c 0", ""),
        ):
            with self.subTest(line=line):
                child.sendline(line)
                child.expect_exact(f"{line}\r\n")
                child.expect_exact(PROMPT)
                self.assertTrue(child.before.endswith(expected), child.before)
                self.assertEqual("missing" in line, "No such file" in child.before)
                child.sendline("echo sta''tus $?")
                child.expect_exact("status 0\r\n")
                child.expect_exact(PROMPT)

    def test_typing_is_visible_afterwards(self):
        """sudo hides the password, and a pager can restore this state after sudo."""
        child = self.session()
        child.sendline("sudo cat lines | cat")
        child.expect_exact(PROMPT)
        child.sendline("echo sho''wn")
        child.expect_exact("echo sho''wn")
        child.expect_exact("shown")


class TestNohup(LshellTestCase):
    """What nohup starts is not stopped by exit."""

    def test_logout(self):
        """The job ends its work, and exit asks nothing. The other jobs are stopped."""
        self.write("late.sh", "#!/bin/sh\nsleep 1\ntouch \"$1\"\n", mode=0o755)
        config = self.config(
            allowed="['nohup', './late.sh']", allowed_shell_escape="['nohup', './late.sh']"
        )
        # The result comes when the job has closed the output.
        output = self.run_lshell("nohup ./late.sh kept &\nexit", config=config).stdout
        self.assertNotIn("There are", output)
        self.assertTrue(os.path.exists(f"{self.home}/kept"), output)
        output = self.run_lshell("./late.sh other &\nexit\nexit", config=config).stdout
        self.assertIn("There are running jobs", output)
        self.assertFalse(os.path.exists(f"{self.home}/other"))


if __name__ == "__main__":
    unittest.main()
