"""Terminal job control, as in other interactive shells.

Every job gets its own process group in the session of lshell, and the foreground job
gets the terminal. The terminal then sends Ctrl+C, Ctrl+Z and window size changes to
that job only, and programs can open /dev/tty to ask for a password.

Without a terminal, or when another process group owns it, lshell starts its commands
in sessions of their own instead (see containment.build_preexec_fn).
"""

import contextlib
import os
import signal
import subprocess
import sys
import termios
from time import monotonic, sleep

_TERMINAL_FD = 0


def controls_terminal():
    """Return True when standard input is our terminal and we are in the foreground."""
    try:
        return os.tcgetpgrp(_TERMINAL_FD) == os.getpgrp()
    except OSError:
        return False


def _give_terminal(process_group):
    """Choose the foreground process group."""
    # The kernel stops a background process that does this, unless SIGTTOU is blocked.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTTOU])
    try:
        # The terminal may be gone, or the group may have ended already.
        with contextlib.suppress(OSError):
            os.tcsetpgrp(_TERMINAL_FD, process_group)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def enter_process_group(leader, foreground):
    """Join the process group of a job; runs in the new process.

    leader is None for the first process of the job, which leads the group.
    """
    os.setpgid(0, leader or 0)
    if foreground:
        # Before the program starts, so that it can use the terminal at once.
        _give_terminal(os.getpgrp())


class ForegroundTerminal:
    """Lend the terminal to a job, and take it back afterwards."""

    def __init__(self):
        self.shell_group = os.getpgrp()
        self.modes = None
        with contextlib.suppress(termios.error):
            self.modes = termios.tcgetattr(_TERMINAL_FD)

    @staticmethod
    def lend(job):
        """Put a job in the foreground again."""
        _give_terminal(job.lshell_process_group)

    def take_back(self, job, stopped):
        """Put lshell in the foreground, with a usable terminal.

        A program that ended by itself keeps its changes, as stty needs. One that was
        stopped or killed had no chance to undo them. sudo and su hide what is typed for a
        password, and a pager that starts meanwhile keeps it hidden when it ends.
        """
        _give_terminal(self.shell_group)
        returncode = getattr(job, "returncode", None)
        unfinished = stopped or returncode is None or returncode < 0
        if self.modes and (unfinished or getattr(job, "lshell_asks_password", False)):
            with contextlib.suppress(termios.error):
                termios.tcsetattr(_TERMINAL_FD, termios.TCSADRAIN, self.modes)
        if not stopped and returncode in (-signal.SIGINT, -signal.SIGQUIT):
            # The terminal printed ^C or ^\, and the cursor is still on that line.
            sys.stdout.write("\n")
            sys.stdout.flush()


def is_stopped(job):
    """Return True when a running job is suspended.

    Another process may stop or continue a job, and the terminal stops background
    jobs that read from it, so ask the system what changed since the last time.
    """
    # Not available on every system, where only Ctrl+Z is noticed.
    if hasattr(os, "waitid"):
        options = os.WSTOPPED | os.WCONTINUED | os.WNOHANG
        for member in getattr(job, "lshell_pipeline", None) or [job]:
            with contextlib.suppress(OSError):
                change = os.waitid(os.P_PID, member.pid, options)
                while change:
                    job.lshell_stopped = change.si_code != os.CLD_CONTINUED
                    change = os.waitid(os.P_PID, member.pid, options)
    return getattr(job, "lshell_stopped", False)


def wait(job, timeout=None):
    """Wait until a job ends or stops, and return True when it stopped.

    Raise subprocess.TimeoutExpired when it does neither in time.
    """
    members = {member.pid: member for member in job.lshell_pipeline}
    deadline = None if timeout is None else monotonic() + timeout
    delay = 0.001

    while any(member.poll() is None for member in members.values()):
        options = os.WUNTRACED | (os.WNOHANG if deadline is not None else 0)
        try:
            pid, status = os.waitpid(-job.lshell_process_group, options)
        except ChildProcessError:
            # A program can move to another group: wait for the process itself.
            for member in members.values():
                remaining = None if deadline is None else max(deadline - monotonic(), 0)
                member.wait(timeout=remaining)
            return False
        if pid == 0:
            if monotonic() >= deadline:
                raise subprocess.TimeoutExpired(job.args, timeout)
            sleep(delay)
            delay = min(delay * 2, 0.05)
        elif os.WIFSTOPPED(status):
            return True
        elif pid in members:
            if os.WIFSIGNALED(status):
                members[pid].returncode = -os.WTERMSIG(status)
            else:
                members[pid].returncode = os.WEXITSTATUS(status)
    return False


def wait_through_interrupts(job, timeout=None):
    """Do the same, and pass on an interrupt that only lshell received.

    The program decides what Ctrl+C does: keep waiting for it.
    """
    while True:
        try:
            return wait(job, timeout)
        except KeyboardInterrupt:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(job.lshell_process_group, signal.SIGINT)
