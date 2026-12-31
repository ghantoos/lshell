"""The server, its accounts, and the clients that the end-to-end tests use."""

import os
import re
import shlex
import subprocess
import tempfile
import textwrap
import time
import unittest

import pexpect
import pyte

HOST = "lshell-ssh-target"
KEY = "/root/.ssh/e2e"
SSH_OPTIONS = [
    f"-i{KEY}",
    "-oStrictHostKeyChecking=no",
    "-oUserKnownHostsFile=/dev/null",
    "-oLogLevel=ERROR",
]
SSH = " ".join(["ssh", *SSH_OPTIONS])
# The accounts have "prompt : 'P'", and bash gets the same prompt.
PROMPT = r"P:([^\r\n$]*)\$ "
# The content of the files that users can read, but that lshell must not show them.
PRIVATE = "PRIVATE"
# The time that a prompt may take, in seconds. Almost all take much less than one.
TIMEOUT = float(os.environ.get("E2E_TIMEOUT", "10"))

CTRL_C = "\x03"
CTRL_D = "\x04"
CTRL_Z = "\x1a"
ESCAPE = "\x1b"
LEFT, RIGHT, UP, DOWN = "\x1b[D", "\x1b[C", "\x1b[A", "\x1b[B"
HOME_KEY, END_KEY = "\x1b[H", "\x1b[F"
DELETE, BACKSPACE = "\x1b[3~", "\x7f"


def without_controls(text):
    """Remove colors and the other sequences that only a terminal understands."""
    text = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", text)
    text = re.sub(r"\x1b[\[(][0-9;?]*[A-Za-z]", "", text)
    return re.sub(r"\x1b[=>]|\x07|\r(?=\r?\n)", "", text).replace("\r\n", "\n")


def on_server(script, check=True):
    """Run a script as root on the server, and return its output."""
    options = ["-oControlMaster=auto", "-oControlPath=/tmp/e2e-%r", "-oControlPersist=60"]
    result = subprocess.run(
        ["ssh", *SSH_OPTIONS, *options, f"root@{HOST}", "bash -s"],
        input=textwrap.dedent(script),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
        check=False,
    )
    if check and result.returncode:
        raise AssertionError(f"on the server: {result.stdout}\n{script}")
    return result.stdout


def create_account(user, config="", profile="", password="*", files=""):
    """Create an account as an administrator does, with its own configuration file.

    profile is one of "lshell harden-init". files is a script that root runs in the home;
    what it creates there belongs to the user.
    """
    path = f"/etc/lshell.d/{user}.conf"
    if profile:
        setup = f"lshell harden-init --profile {profile} --user {user} --output {path} >/dev/null"
    elif config:
        config = textwrap.dedent(config).strip()
        # One section for the user, unless the text has its own ones.
        if not config.startswith("["):
            config = f"[{user}]\n{config}"
        setup = f"printf '%s\\n' {shlex.quote(config)} > {path}"
    else:
        setup = ":"
    # A script cannot be indented by the text that is put in it.
    lines = [
        "set -e",
        "(",
        "flock 9",
        f"pkill -KILL -u {user} || true",
        f"userdel -rf {user} >/dev/null 2>&1 || true",
        f"rm -f {path} /var/log/lshell/{user}.log",
        f"useradd -m -s /usr/local/bin/lshell -G lshell {user}",
        ") 9>/tmp/accounts.lock",
        f"chmod 755 /home/{user}",
        f"echo {shlex.quote(f'{user}:{password}')} | chpasswd {'-e' if password == '*' else ''}",
        f"install -d -o {user} /home/{user}/.ssh",
        f"install -o {user} -m 600 /root/.ssh/authorized_keys /home/{user}/.ssh/authorized_keys",
        setup,
        f"[ ! -e {path} ] || chmod 644 {path}",
        f"cd /home/{user}",
        textwrap.dedent(files),
        f"chown -Rh {user}: /home/{user}",
    ]
    on_server("\n".join(lines))


class _Screen(pyte.Screen):
    """The screen of a terminal."""

    def select_graphic_rendition(self, *attributes, private=False):
        """Colors. A program can also ask about the keyboard with the same letter."""
        if not private:
            super().select_graphic_rendition(*attributes)


class _Output:
    """Give what the terminal receives to its screen."""

    def __init__(self, stream):
        self.write = stream.feed

    def flush(self):
        """Nothing is kept."""


class Terminal:
    """Someone in front of a terminal, with a shell on the server."""

    def __init__(self, command, prompt=PROMPT, term="xterm-256color", **options):
        self.prompt = prompt
        environment = {**os.environ, "TERM": term, **options.pop("env", {})}
        size = options.pop("dimensions", (50, 200))
        self.greeting = ""
        self.child = pexpect.spawn(
            command[0], command[1:], encoding="utf-8", codec_errors="replace", timeout=TIMEOUT,
            env=environment, dimensions=size, **options,
        )  # fmt: skip
        self.child.delaybeforesend = None
        # What the user sees, for programs that draw their own screen
        self.screen = _Screen(size[1], size[0])
        self.child.logfile_read = _Output(pyte.Stream(self.screen))

    def wait(self, prompt=None, timeout=-1):
        """Wait for a prompt, and return what came before it."""
        self.child.expect(prompt or self.prompt, timeout=timeout)
        return without_controls(self.child.before)

    def keys(self, *keys):
        """Press keys, without waiting for anything."""
        self.child.send("".join(keys))

    def expect(self, text):
        """Wait until a text is shown."""
        self.child.expect_exact(text)

    def settle(self, quiet=0.15):
        """Wait until nothing is shown any more."""
        while True:
            try:
                self.child.expect(".+", timeout=quiet)
            except pexpect.TIMEOUT:
                return

    def line(self):
        """Return the line of the cursor, as the user sees it."""
        self.settle()
        return self.screen.display[self.screen.cursor.y][: self.screen.cursor.x]

    def visible(self):
        """Return the whole window, as the user sees it."""
        self.settle()
        return "\n".join(row.rstrip() for row in self.screen.display)

    def run(self, line, prompt=None):
        """Type a line and Enter, and return its output, without the line itself."""
        self.keys(line, "\r")
        return self.wait(prompt).partition("\n")[2]

    def status(self):
        """Return the status of the last command, as a user can see it."""
        return self.run("echo $?").strip()

    def directory(self):
        """Return the directory that the last prompt shows."""
        return self.child.match.group(1)

    def end(self):
        """Wait for the end of the connection, and return its status."""
        self.child.expect(pexpect.EOF)
        self.child.close()
        return self.child.exitstatus

    def close(self):
        """Close the window."""
        self.child.close(force=True)


class UserTest(unittest.TestCase):
    """Tests with one account, which is created for the class."""

    user = ""
    config = ""
    profile = ""
    password = "*"
    files = ""

    @classmethod
    def setUpClass(cls):
        if cls.user:
            create_account(cls.user, cls.config, cls.profile, cls.password, cls.files)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="e2e-")
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)

    @property
    def account(self):
        """The address of the account."""
        return f"{self.user}@{HOST}"

    # Files of the client

    def write(self, name, content=""):
        """Create a local file."""
        os.makedirs(os.path.dirname(name) or ".", exist_ok=True)
        with open(name, "w", encoding="utf-8") as handle:
            handle.write(content)
        return name

    def read(self, name):
        """Return the content of a local file."""
        with open(name, encoding="utf-8") as handle:
            return handle.read()

    # Clients

    def login(self, *options, **terminal):
        """Open a session in a terminal and wait for its prompt."""
        window = Terminal(["ssh", *SSH_OPTIONS, *options, "-tt", self.account], **terminal)
        self.addCleanup(window.close)
        window.greeting = window.wait()
        return window

    def run_client(self, *arguments, text="", env=None):
        """Run a client and return its status and all its output."""
        result = subprocess.run(
            arguments,
            input=text,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            env={**os.environ, "GIT_SSH_COMMAND": SSH, "RSYNC_RSH": SSH, **(env or {})},
            check=False,
        )
        return result.returncode, result.stdout

    def ssh(self, command, *options, text=""):
        """Run one command, without a session."""
        return self.run_client("ssh", *SSH_OPTIONS, *options, self.account, command, text=text)

    def session(self, *lines):
        """Send lines to a session without a terminal, and return all the output."""
        text = "".join(f"{line}\n" for line in lines)
        return self.run_client("ssh", *SSH_OPTIONS, self.account, text=text)[1]

    def sftp(self, *lines):
        """Run sftp commands. It stops at the first one that fails."""
        text = "".join(f"{line}\n" for line in lines)
        return self.run_client("sftp", *SSH_OPTIONS, "-b-", self.account, text=text)

    def scp(self, *arguments, protocol="-O"):
        """Copy with the scp protocol. ":" starts a path of the server."""
        return self.run_client("scp", protocol, *SSH_OPTIONS, *self.remote(arguments))

    def rsync(self, *arguments):
        """Run rsync. ":" starts a path of the server."""
        return self.run_client("rsync", *self.remote(arguments))

    def remote(self, arguments):
        """Add the address of the account to the paths of the server."""
        return [f"{self.account}{word}" if word.startswith(":") else word for word in arguments]

    def wait_for_process(self, command, running=True):
        """Wait until a command of the user runs, or no longer runs."""
        for _attempt in range(100):
            found = on_server(f"pgrep -u {self.user} -xf {shlex.quote(command)}", check=False)
            if bool(found.strip()) == running:
                return
            time.sleep(0.05)
        self.fail(f"{command}: running={not running}")

    # Checks

    def assert_works(self, result, expected=""):
        """The client succeeds, and its output contains a text."""
        status, output = result
        self.assertEqual(status, 0, output)
        self.assertIn(expected, output)

    def assert_refused(self, result, message="lshell: "):
        """lshell refuses, with its message, and nothing private is shown."""
        status, output = result
        self.assertNotEqual(status, 0, output)
        self.assertIn(message, output)
        self.assertNotIn(PRIVATE, output)

    def assert_line_refused(self, line, message="lshell: "):
        """A line typed in a session is refused with a message."""
        with self.subTest(line=line):
            output = self.session(line)
            self.assertIn(message, output)
            self.assertNotIn(PRIVATE, output)
