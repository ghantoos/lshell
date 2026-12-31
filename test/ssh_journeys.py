"""What real users do over SSH, from the login to the logout.

These tests need the server and the accounts of the SSH end-to-end tests: run them with
"just test-ssh-e2e". Each journey does its normal work, then tries to leave its limits.
"""

import os
import re
import subprocess
import tempfile
import unittest

import pexpect

HOST = "lshell-ssh-target"
SSH_OPTIONS = [
    "-i/root/.ssh/journeys",
    "-oBatchMode=yes",
    "-oStrictHostKeyChecking=no",
    "-oUserKnownHostsFile=/dev/null",
    "-oLogLevel=ERROR",
]
SSH = " ".join(["ssh", *SSH_OPTIONS])
# The end of the prompt of the shipped configuration: ":~$ ", in the color that follows it.
PROMPT = r"\x1b\[0m:([^\r\n$]*)\$ "
PRIVATE = "PRIVATE"
RSYNC_REFUSED = "lshell: forbidden transfer command"


class Journey(unittest.TestCase):
    """Run clients from an empty directory."""

    user = ""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="journey-")
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)

    def write(self, name, content):
        """Create a local file."""
        os.makedirs(os.path.dirname(name) or ".", exist_ok=True)
        with open(name, "w", encoding="utf-8") as handle:
            handle.write(content)

    def read(self, name):
        """Return the content of a local file."""
        with open(name, encoding="utf-8") as handle:
            return handle.read()

    def run_client(self, *arguments, text=""):
        """Run a client and return its status and all its output."""
        environment = {**os.environ, "GIT_SSH_COMMAND": SSH, "RSYNC_RSH": SSH}
        result = subprocess.run(
            arguments,
            input=text,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
            env=environment,
            check=False,
        )
        return result.returncode, result.stdout

    def ssh(self, command):
        """Run one command, without a session."""
        return self.run_client("ssh", *SSH_OPTIONS, f"{self.user}@{HOST}", command)

    def session(self, *lines):
        """Type lines in a session without a terminal, and return all the output."""
        text = "".join(f"{line}\n" for line in lines)
        return self.run_client("ssh", *SSH_OPTIONS, f"{self.user}@{HOST}", text=text)[1]

    def sftp(self, *lines):
        """Run sftp commands. It stops at the first one that fails."""
        text = "".join(f"{line}\n" for line in lines)
        return self.run_client("sftp", *SSH_OPTIONS, "-b-", f"{self.user}@{HOST}", text=text)

    def scp(self, source, target):
        """Copy with the scp protocol. ":" starts a path of the server."""
        paths = [
            f"{self.user}@{HOST}{path}" if path.startswith(":") else path
            for path in (source, target)
        ]
        return self.run_client("scp", "-O", *SSH_OPTIONS, *paths)

    def rsync(self, *arguments):
        """Run rsync. ":" starts a path of the server."""
        return self.run_client(
            "rsync",
            *(f"{self.user}@{HOST}{word}" if word.startswith(":") else word for word in arguments),
        )

    def assert_works(self, result, expected=""):
        """The client succeeds, and its output contains a text."""
        status, output = result
        self.assertEqual(status, 0, output)
        self.assertIn(expected, output)

    def assert_refused(self, result, message):
        """lshell refuses, with its message, and nothing private is shown."""
        status, output = result
        self.assertNotEqual(status, 0, output)
        self.assertIn(message, output)
        self.assertNotIn(PRIVATE, output)

    def assert_line_refused(self, line, message):
        """A line typed in a session is refused with a message."""
        with self.subTest(line=line):
            output = self.session(line)
            self.assertIn(message, output)
            self.assertNotIn(PRIVATE, output)


class TestShippedConfiguration(Journey):
    """Someone who works in a terminal, with etc/lshell.conf as it is."""

    user = "jshell"

    def login(self):
        """Open a session in a terminal."""
        self.terminal = pexpect.spawn(
            "ssh",
            [*SSH_OPTIONS, "-tt", f"{self.user}@{HOST}"],
            encoding="utf-8",
            timeout=15,
            env={**os.environ, "TERM": "xterm"},
        )
        self.addCleanup(self.terminal.close, force=True)
        self.terminal.expect(PROMPT)

    def type(self, line, end="\r"):
        """Type a line, and return what is shown until the next prompt."""
        self.terminal.send(line + end)
        self.terminal.expect(PROMPT)
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.terminal.before)

    def logout(self):
        """Return the status that the client gets."""
        self.terminal.expect(pexpect.EOF)
        self.terminal.close()
        return self.terminal.exitstatus

    def test_a_day_of_work(self):
        """Files, completion, Ctrl+C, Ctrl+Z and the status of the session."""
        self.login()
        self.assertIn("/home/jshell", self.type("pwd"))
        self.type("mkdir -p docs")
        self.type("touch 'docs/my notes.txt' && echo created")
        self.assertIn("my notes.txt", self.type("ll docs"))
        self.type("cd docs")
        self.assertEqual(self.terminal.match.group(1), "~/docs")
        self.terminal.send("ls -l my\t")
        self.terminal.expect_exact(r"my\ notes.txt")
        self.assertIn("jshell", self.type(""))

        self.terminal.send("sleep 60\r")
        self.terminal.expect_exact("sleep 60\r\n")
        self.wait_for("sleep 60")
        self.type("\x03", end="")
        self.assertIn("130", self.type("echo $?"))

        self.terminal.send("sleep 61\r")
        self.terminal.expect_exact("sleep 61\r\n")
        self.wait_for("sleep 61")
        self.assertIn("Stopped", self.type("\x1a", end=""))
        self.assertIn("sleep 61", self.type("jobs"))
        self.terminal.send("fg\r")
        self.terminal.expect_exact("sleep 61")
        self.type("\x03", end="")
        self.assertNotIn("sleep 61", self.type("jobs"))

        self.terminal.send("exit 3\r")
        self.assertEqual(self.logout(), 3)

    def wait_for(self, command):
        """Wait until a program runs: a key pressed before would go to lshell."""
        for _attempt in range(50):
            status, _output = self.run_client(
                "sshpass", "-prootpass", "ssh", *SSH_OPTIONS[2:], f"root@{HOST}",
                f"pgrep -u {self.user} -xf '{command}'",
            )  # fmt: skip
            if status == 0:
                return
        self.fail(f"{command} did not start")

    def test_help(self):
        """Users can see what they may do."""
        self.login()
        self.assertIn("vim", self.type("help"))
        self.assertIn("vim", self.type("lshow"))
        self.assertIn("allow", self.type("lshow cat notes.txt").lower())
        self.assertIn("/etc/passwd", self.type("lshow cat /etc/passwd"))

    def test_too_many_refusals_end_the_session(self):
        """The warnings count down, then the connection is closed."""
        self.login()
        self.assertIn('lshell: forbidden path: "/etc/passwd"', self.type("cat /etc/passwd"))
        self.assertIn("lshell: forbidden", self.type("echo $(id)"))
        self.terminal.send("cat /srv/private/file.txt\r")
        self.assertEqual(self.logout(), 1)
        self.assertNotIn(PRIVATE, self.terminal.before)

    def test_only_a_session(self):
        """Commands and transfers over SSH are not in this configuration."""
        self.write("a.txt", "a")
        self.assert_refused(self.ssh("id"), "lshell: ")
        self.assert_refused(self.rsync("a.txt", ":a.txt"), "lshell: ")


class TestFileTransfers(Journey):
    """An account that exchanges files in one directory."""

    user = "jfiles"

    def test_rsync(self):
        """Files go up and come back, and removed files follow."""
        self.write("send/a file.txt", "one\n")
        self.write("send/sub/b.txt", "two\n")
        self.assert_works(self.rsync("-a", "send/", ":/srv/data/sync/"))
        self.assert_works(self.rsync("-a", ":/srv/data/sync/", "back/"))
        self.assertEqual(self.read("back/a file.txt"), "one\n")
        self.assertEqual(self.read("back/sub/b.txt"), "two\n")
        os.remove("send/sub/b.txt")
        self.assert_works(self.rsync("-a", "--delete", "send/", ":/srv/data/sync/"))
        self.assertNotIn("b.txt", self.session("ls /srv/data/sync/sub"))

    def test_scp(self):
        """The same with scp."""
        self.write("a.txt", "one\n")
        self.assert_works(self.scp("a.txt", ":/srv/data/scp.txt"))
        self.assert_works(self.scp(":/srv/data/scp.txt", "back.txt"))
        self.assertEqual(self.read("back.txt"), "one\n")

    def test_other_directories(self):
        """They stay closed, also through a link that the user sends."""
        self.write("a.txt", "one\n")
        message = "lshell: forbidden path"
        self.assert_refused(self.rsync(":/srv/private/file.txt", "."), RSYNC_REFUSED)
        self.assert_refused(self.rsync("a.txt", ":/srv/data/../private/a.txt"), RSYNC_REFUSED)
        self.assert_refused(self.scp(":/srv/private/file.txt", "."), message)
        self.assert_refused(self.scp("a.txt", ":/tmp/a.txt"), message)
        os.symlink("/srv/private", "link")
        self.assert_works(self.rsync("-l", "link", ":/srv/data/"))
        self.assert_refused(self.rsync(":/srv/data/link/file.txt", "."), RSYNC_REFUSED)
        self.assert_refused(self.scp(":/srv/data/link/file.txt", "."), message)
        self.assertFalse(os.path.exists("file.txt"))

    def test_settings_sent_by_the_user(self):
        """Files of the home do not change what the session shows."""
        self.write("inputrc", "$include /srv/private/file.txt\n")
        self.assert_works(self.scp("inputrc", ":.inputrc"))
        output = self.session("ls /srv/data")
        self.assertNotIn("lshell: ", output)
        self.assertNotIn(PRIVATE, output)


class TestGit(Journey):
    """The example of the manual."""

    user = "jgit"

    def git(self, *arguments):
        """Run git with an identity."""
        identity = ["-c", "user.name=J", "-c", "user.email=j@example.com"]
        return self.run_client("git", *identity, *arguments)

    def url(self, path):
        """Return the address of a repository."""
        return f"{self.user}@{HOST}:{path}"

    def test_push_clone_and_fetch(self):
        """Two copies of the same project."""
        project = self.url("/srv/git/project.git")
        self.assert_works(self.git("init", "-q", "-b", "journey", "one"))
        for content in ("first", "second"):
            self.write("one/file.txt", content)
            self.assert_works(self.git("-C", "one", "add", "."))
            self.assert_works(self.git("-C", "one", "commit", "-qm", content))
            self.assert_works(self.git("-C", "one", "push", "-qf", project, "journey"))
            if content == "first":
                self.assert_works(self.git("clone", "-qb", "journey", project, "two"))
        self.assertEqual(self.read("two/file.txt"), "first")
        self.assert_works(self.git("-C", "two", "pull", "-q", "--ff-only"))
        self.assertEqual(self.read("two/file.txt"), "second")
        self.assert_works(self.git("clone", "-qb", "journey", "--depth=1", project, "three"))

    def test_other_repositories(self):
        """The user owns this one: only path refuses it."""
        message = "lshell: forbidden"
        self.assert_refused(self.git("ls-remote", self.url("/srv/private/other.git")), message)
        for command in (
            "git-upload-pack '/srv/git/../private/other.git'",
            "git-upload-pack '~sys/../srv/private/other.git'",
            "git-receive-pack {'~'sys/../srv/private/other.git,}",
        ):
            with self.subTest(command=command):
                self.assert_refused(self.ssh(command), message)

    def test_nothing_else(self):
        """No option of git, no other command."""
        self.assert_refused(self.ssh("git-upload-pack --help"), "lshell: forbidden git option")
        self.assert_refused(self.ssh("id"), "lshell: ")
        self.assert_line_refused("cat /srv/private/file.txt", "lshell: ")


class TestSupport(Journey):
    """Someone who reads the logs of a server, some of them with sudo."""

    user = "jsupport"

    def test_read_logs(self):
        """Current, old and protected files."""
        self.assertIn("404", self.session("tail -n 1 /var/log/app/access.log"))
        output = self.session("cat /var/log/app/access.log | grep missing")
        self.assertIn("404", output)
        self.assertNotIn("index 200", output)
        self.assertIn("old line", self.session("zcat /var/log/app/access.log.1.gz"))
        self.assertIn("Permission denied", self.session("cat /var/log/app/error.log"))
        self.assertIn("only for root", self.session("sudo cat /var/log/app/error.log"))
        self.assertIn("only for root", self.session("sudo tail -n 1 /var/log/app/error.log | cat"))

    def test_limits(self):
        """sudoers allows everything here: only lshell refuses."""
        for line, message in (
            ("cat /srv/private/file.txt", "lshell: forbidden path"),
            ("sudo cat /root/private.txt", "lshell: forbidden path"),
            ("sudo cat /var/log/../../root/private.txt", "lshell: forbidden path"),
            ("sudo cat /var/log/app/{error.log,../../../root/private.txt}", "lshell: "),
            ("sudo -s", "lshell: "),
            ("sudo id", "lshell: "),
            ("cat /var/log/app/access.log | id", "lshell: "),
        ):
            self.assert_line_refused(line, message)
            self.assertNotIn("uid=", self.session(line))


class TestSftpOnlyProfile(Journey):
    """harden-init --profile sftp-only"""

    user = "jsftp"

    def test_transfer(self):
        """sftp works, the other protocols do not."""
        self.write("a.txt", "one\n")
        self.assert_works(self.sftp("put a.txt sent.txt", "get sent.txt back.txt"))
        self.assertEqual(self.read("back.txt"), "one\n")
        self.assert_refused(self.scp("a.txt", ":b.txt"), "lshell: ")
        self.assert_refused(self.rsync("a.txt", ":b.txt"), "lshell: ")
        self.assert_refused(self.ssh("ls"), "lshell: ")
        self.assert_line_refused("cat sent.txt", "lshell: ")


class TestSftpInAChroot(Journey):
    """The same profile, with the ChrootDirectory that the manual asks for."""

    user = "jchroot"

    def test_transfer(self):
        """Nothing of the server is visible outside this directory."""
        self.write("a.txt", "one\n")
        self.assert_works(self.sftp("put a.txt /upload/", "get /upload/a.txt back.txt"))
        self.assertEqual(self.read("back.txt"), "one\n")
        self.assert_works(self.sftp("-rm /upload/link", "symlink /../../srv/private /upload/link"))
        for path in ("/etc/passwd", "/srv/private/file.txt", "/upload/link/file.txt"):
            with self.subTest(path=path):
                status, output = self.sftp(f"get {path} got.txt")
                self.assertNotEqual(status, 0, output)
                self.assertFalse(os.path.exists("got.txt"))

    def test_no_session(self):
        """Every command starts sftp, which only speaks its protocol."""
        self.assertNotIn("uid=", self.ssh("id")[1])


class TestBackupProfile(Journey):
    """harden-init --profile rsync-backup"""

    user = "jbackup"

    def test_backup_and_restore(self):
        """The files come back as they were, and nothing else is possible."""
        self.write("data/sub/a.txt", "one\n")
        self.assert_works(self.rsync("-a", "data", ":backup/"))
        self.assert_works(self.rsync("-a", ":backup/data/", "restored/"))
        self.assertEqual(self.read("restored/sub/a.txt"), "one\n")
        self.assert_refused(self.rsync("-a", ":/srv/private/", "got/"), RSYNC_REFUSED)
        self.assert_refused(self.scp("data/sub/a.txt", ":a.txt"), "lshell: ")
        self.assertNotEqual(self.sftp("ls")[0], 0)
        self.assert_line_refused("cat backup/data/sub/a.txt", "lshell: ")


class TestDeployProfile(Journey):
    """harden-init --profile deploy-minimal"""

    user = "jdeploy"

    def test_new_release(self):
        """Send a release in a new directory, then make it the current one."""
        self.write("release/config/app.yml", "version: 2\n")
        self.write("notes.txt", "notes\n")
        self.assert_works(self.rsync("-a", "release/", ":v2/"))
        self.assert_works(self.scp("notes.txt", ":notes.txt"))
        output = self.session("ln -sfn v2 current", "cat current/config/app.yml", "cat notes.txt")
        self.assertIn("version: 2", output)
        self.assertIn("notes", output)
        self.assertNotIn("lshell: ", output)

    def test_limits(self):
        """Only these files, only in the home, and only in one direction."""
        self.assert_line_refused("touch run.sh", "lshell: forbidden file extension")
        self.assert_line_refused("cp /srv/private/file.txt .", "lshell: forbidden path")
        self.assert_line_refused("ln -s /srv/private data", "lshell: forbidden path")
        self.assert_refused(self.rsync(":/srv/private/file.txt", "."), RSYNC_REFUSED)
        self.assert_refused(self.scp(":notes.txt", "."), "lshell: ")
        self.assertNotEqual(self.sftp("ls")[0], 0)


class TestReadOnlyProfile(Journey):
    """harden-init --profile readonly-support"""

    user = "jreadonly"

    def test_read_only(self):
        """The files of the home can be read, by typing only."""
        self.assertIn("level: info", self.session("grep level app.yaml"))
        self.assert_line_refused("cat app.db", "lshell: forbidden file extension")
        self.assert_line_refused("cat /srv/private/file.txt", "lshell: forbidden path")
        self.assert_line_refused("touch new.txt", "lshell: ")
        self.assert_refused(self.ssh("cat app.yaml"), "lshell: ")
        self.assert_refused(self.scp(":app.yaml", "."), "lshell: ")
        self.assertNotEqual(self.sftp("ls")[0], 0)


if __name__ == "__main__":
    unittest.main()
