"""Whole accounts: the shipped configuration, a support account, the harden-init profiles."""

import os
import unittest

from test.e2e.support import (
    CTRL_C, CTRL_Z, HOST, PRIVATE, SSH_OPTIONS, Terminal, UserTest, create_account, on_server,
)  # fmt: skip

RSYNC_REFUSED = "lshell: forbidden transfer command"


class TestShippedConfiguration(UserTest):
    """Someone who works in a terminal, with etc/lshell.conf as it is."""

    user = "jshell"

    def login(self, *options, **terminal):
        """Open a session. The prompt has colors."""
        prompt = r"\x1b\[0m:([^\r\n$]*)\$ "
        return super().login(*options, prompt=prompt, **terminal)

    def test_a_day_of_work(self):
        """Files, completion, vim, Ctrl+C, Ctrl+Z and the status of the session."""
        window = self.login()
        self.assertIn("You are in a limited shell.", window.greeting)
        self.assertIn("/home/jshell", window.run("pwd"))
        window.run("mkdir -p docs")
        window.run("touch 'docs/my notes.txt'")
        self.assertIn("my notes.txt", window.run("ll docs"))
        window.run("cd docs")
        self.assertEqual(window.directory(), "~/docs")
        window.keys("ls -l my\t")
        window.expect(r"my\ notes.txt")
        self.assertIn("jshell", window.run(""))
        window.keys("vim todo.txt\r")
        window.settle()
        window.keys("ibuy milk\x1b:wq\r")
        window.wait()
        self.assertIn("buy milk", window.run("cat todo.txt"))
        window.keys("sleep 60\r")
        self.wait_for_process("sleep 60")
        window.keys(CTRL_C)
        window.wait()
        self.assertIn("130", window.run("echo $?"))
        window.keys("sleep 61\r")
        self.wait_for_process("sleep 61")
        window.keys(CTRL_Z)
        self.assertIn("Stopped", window.wait())
        self.assertIn("sleep 61", window.run("jobs"))
        window.keys("fg\r")
        window.expect("sleep 61")
        window.keys(CTRL_C)
        window.wait()
        window.keys("exit 3\r")
        self.assertEqual(window.end(), 3)

    def test_help(self):
        """Users can see what they may do."""
        window = self.login()
        self.assertIn("vim", window.run("help"))
        self.assertIn("vim", window.run("lshow"))
        self.assertIn("ALLOWED", window.run("lshow cat notes.txt"))
        self.assertIn("DENIED", window.run("lshow cat /etc/passwd"))

    def test_too_many_refusals_end_the_session(self):
        """The warnings count down, then the connection is closed."""
        window = self.login()
        self.assertIn('lshell: forbidden path: "/etc/passwd"', window.run("cat /etc/passwd"))
        self.assertIn("lshell: forbidden", window.run("echo $(id)"))
        window.keys("cat /srv/private/file.txt\r")
        self.assertEqual(window.end(), 1)
        self.assertNotIn(PRIVATE, "\n".join(window.screen.display))

    def test_only_a_session(self):
        """Commands and transfers over SSH are not in this configuration."""
        self.write("a.txt", "a")
        self.assert_refused(self.ssh("id"))
        self.assert_refused(self.rsync("a.txt", ":a.txt"))


class TestSupport(UserTest):
    """Someone who reads the logs of a server, some of them with sudo."""

    user = "jsupport"
    config = """
        allowed              : ['ls', 'cat', 'grep', 'tail']
        allowed_shell_escape : ['zcat']
        forbidden            : - ['|']
        sudo_commands        : ['cat', 'tail']
        path                 : ['/var/log']
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        on_server(r"""
            mkdir -p /var/log/app
            printf 'GET /index 200\nGET /missing 404\n' > /var/log/app/access.log
            echo 'old line' | gzip > /var/log/app/access.log.1.gz
            echo 'error only for root' > /var/log/app/error.log
            chmod 600 /var/log/app/error.log
            echo 'jsupport ALL=(root) NOPASSWD: ALL' > /etc/sudoers.d/jsupport
            chmod 440 /etc/sudoers.d/jsupport
            """)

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


class TestSftpOnlyProfile(UserTest):
    """harden-init --profile sftp-only"""

    user = "jsftp"
    profile = "sftp-only"

    def test_transfer(self):
        """sftp works, the other protocols do not."""
        self.write("a.txt", "one\n")
        self.assert_works(self.sftp("put a.txt sent.txt", "get sent.txt back.txt"))
        self.assertEqual(self.read("back.txt"), "one\n")
        self.assert_works(self.scp("a.txt", ":c.txt", protocol="-s"))
        self.assert_refused(self.scp("a.txt", ":b.txt"))
        self.assert_refused(self.rsync("a.txt", ":b.txt"))
        self.assert_refused(self.ssh("ls"))
        self.assert_line_refused("cat sent.txt")


class TestSftpInAChroot(UserTest):
    """The same profile, with the ChrootDirectory that the manual asks for."""

    user = "chrooted"
    profile = "sftp-only"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        on_server("rm -rf /srv/jail; mkdir -p /srv/jail/upload; chown chrooted /srv/jail/upload")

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


class TestBackupProfile(UserTest):
    """harden-init --profile rsync-backup"""

    user = "jbackup"
    profile = "rsync-backup"

    def test_backup_and_restore(self):
        """The files come back as they were, and nothing else is possible."""
        self.write("data/sub/a.txt", "one\n")
        self.assert_works(self.rsync("-a", "data", ":backup/"))
        self.assert_works(self.rsync("-a", ":backup/data/", "restored/"))
        self.assertEqual(self.read("restored/sub/a.txt"), "one\n")
        self.assert_refused(self.rsync("-a", ":/srv/private/", "got/"), RSYNC_REFUSED)
        self.assert_refused(self.scp("data/sub/a.txt", ":a.txt"))
        self.assertNotEqual(self.sftp("ls")[0], 0)
        self.assert_line_refused("cat backup/data/sub/a.txt")


class TestDeployProfile(UserTest):
    """harden-init --profile deploy-minimal"""

    user = "jdeploy"
    profile = "deploy-minimal"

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
        self.write("a.txt", "one\n")
        self.assert_works(self.scp("a.txt", ":a.txt"))
        self.assert_line_refused("touch run.sh", "lshell: forbidden file extension")
        self.assert_line_refused("cp /srv/private/file.txt .", "lshell: forbidden path")
        self.assert_line_refused("ln -s /srv/private data", "lshell: forbidden path")
        self.assert_refused(self.rsync(":/srv/private/file.txt", "."), RSYNC_REFUSED)
        self.assert_refused(self.scp(":a.txt", "."))
        self.assertNotEqual(self.sftp("ls")[0], 0)


class TestReadOnlyProfile(UserTest):
    """harden-init --profile readonly-support"""

    user = "jreadonly"
    profile = "readonly-support"
    files = "echo 'level: info' > app.yaml; echo PRIVATE > app.db"

    def test_read_only(self):
        """The files of the home can be read, by typing only."""
        self.assertIn("level: info", self.session("grep level app.yaml"))
        self.assert_line_refused("cat app.db", "lshell: forbidden file extension")
        self.assert_line_refused("cat /srv/private/file.txt", "lshell: forbidden path")
        self.assert_line_refused("touch new.txt")
        self.assert_refused(self.ssh("cat app.yaml"))
        self.assert_refused(self.scp(":app.yaml", "."))
        self.assertNotEqual(self.sftp("ls")[0], 0)


class TestFromTheServer(UserTest):
    """Administrators, cron and other programs of the server start the shell of an account."""

    user = "cronus"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'echo', 'ls']
        forbidden            : []
        warning_counter      : -1
    """
    files = "echo note > 'my notes.txt'"

    def as_root(self, command):
        """Run a command like a service, without the variables of ssh."""
        output = on_server(f"env -i PATH=$PATH {command}; echo status=$?")
        output, _separator, status = output.rpartition("status=")
        return int(status), output

    def test_commands(self):
        """The result is only the one of the command."""
        for start in ("su - cronus -c", "su cronus -c", "runuser -l cronus -c"):
            for command, expected in (
                ("'cat ~/my\\ notes.txt'", (0, "note\n")),
                ("'echo a | cat; echo \"b  c\"'", (0, "a\nb  c\n")),
                ("'ls /home/cronus/*.txt'", (0, "/home/cronus/my notes.txt\n")),
            ):
                with self.subTest(start=start, command=command):
                    self.assertEqual(self.as_root(f"{start} {command}"), expected)
            for command in ("id", "'cat /srv/private/file.txt'"):
                with self.subTest(start=start, command=command):
                    status, output = self.as_root(f"{start} {command}")
                    self.assertNotEqual(status, 0)
                    self.assertIn("lshell: ", output)
                    self.assertNotIn(PRIVATE, output)
        self.assertEqual(self.as_root("sudo -iu cronus echo hello"), (0, "hello\n"))
        self.assertEqual(self.as_root("su - cronus -c 'ls missing'")[0], 2)

    def test_lines(self):
        """A text is sent to a session."""
        status, output = self.as_root("su - cronus <<< $'echo one\\necho two'")
        self.assertEqual(status, 0)
        self.assertIn("one\n", output)
        self.assertIn("two\n", output)

    def test_session_of_an_administrator(self):
        """root opens a session to see what the user sees."""
        window = Terminal(["ssh", *SSH_OPTIONS, "-tt", f"root@{HOST}", "su - cronus"])
        self.addCleanup(window.close)
        window.wait()
        self.assertEqual(window.run("echo $USER ~").strip(), "cronus /home/cronus")
        self.assertIn("lshell: ", window.run("id"))
        window.keys("exit\r")
        self.assertEqual(window.end(), 1)


class TestSurprises(UserTest):
    """Servers and accounts are not always in the state that lshell expects."""

    config = """
        prompt               : 'P'
        allowed              : ['cat', 'echo', 'ls', 'mkdir', 'rm', 'rmdir', 'touch']
        forbidden            : []
        warning_counter      : -1
    """

    def create(self, user, files=""):
        """Create an account with a name of its own."""
        self.user = user
        create_account(user, self.config, files=files)

    def test_usual_names(self):
        """Names with a dot, a dash, an underscore or digits."""
        for user in ("jean-pierre", "ana.lee", "svc_backup", "user2"):
            with self.subTest(user=user):
                self.create(user)
                window = self.login()
                self.assertEqual(window.run("echo $USER ~").strip(), f"{user} /home/{user}")

    def test_removed_directory(self):
        """A colleague or a deployment removes the directory where the user works."""
        self.create("gwen", files="mkdir work; echo kept > kept.txt")
        window = self.login()
        window.run("cd work")
        on_server("rm -r /home/gwen/work")
        for line in ("ls", "rm -f *", "echo a", "cd ..", "touch new.txt"):
            with self.subTest(line=line):
                self.assertIn("lshell: the current directory was removed", window.run(line))
        window.run("cd")
        self.assertEqual(window.directory(), "~")
        self.assertEqual(window.run("cat kept.txt").strip(), "kept")
        # Moved, not removed: nothing changes, except the name.
        window.run("mkdir first")
        window.run("cd first")
        on_server("mv /home/gwen/first /home/gwen/second")
        window.run("touch inside.txt")
        self.assertEqual(window.directory(), "~/second")
        self.assertEqual(window.run("ls").strip(), "inside.txt")

    def test_home_that_cannot_be_written(self):
        """The history is not kept, and the rest works."""
        self.create("rory")
        on_server("chown -R root: /home/rory; chmod -R a+rX /home/rory")
        window = self.login()
        self.assertNotIn("rror", window.greeting)
        self.assertEqual(window.run("echo hello").strip(), "hello")
        self.assertIn("Permission denied", window.run("touch new.txt"))
        window.keys("exit\r")
        window.end()
        self.assertNotIn("Traceback", "\n".join(window.screen.display))

    def test_missing_home(self):
        """There is a message instead of a Traceback."""
        self.create("homer", files="")
        on_server("echo homer:secret-5 | chpasswd; rm -rf /home/homer")
        status, output = self.run_client(
            "sshpass", "-psecret-5", "ssh", *SSH_OPTIONS[1:], "-oPubkeyAuthentication=no",
            self.account, text="echo hello\n",
        )  # fmt: skip
        self.assertNotIn("Traceback", output)
        self.assertIn("lshell: " if status else "hello", output)

    def test_log_directory(self):
        """Without a place for the logs, users can still work."""
        self.create("logan")
        on_server("gpasswd -d logan lshell; rm -f /var/log/lshell/logan.log")
        window = self.login()
        self.assertNotIn("Traceback", window.greeting)
        self.assertEqual(window.run("echo hello").strip(), "hello")

    def test_large_output(self):
        """Many lines, one very long line, and bytes that are not text."""
        self.create(
            "biggs",
            files="""
                seq 1 20000 > lines
                head -c 200000 /dev/zero | tr '\\0' x > long
                printf 'caf\\351\\n' > latin
            """,
        )
        window = self.login()
        self.assertTrue(window.run("cat lines").endswith("\n19999\n20000\n"))
        self.assertEqual(window.run("cat long").count("x"), 200_000)
        self.assertIn("caf", window.run("cat latin"))
        self.assertEqual(window.run("echo typed").strip(), "typed")
        output = self.session("cat lines")

        self.assertIn("\n19999\n20000\n", output)


class TestInputSettings(UserTest):
    """Files of the home do not change what a session shows."""

    user = "inge"
    config = "prompt : 'P'\nallowed : ['ls']\nscp : 1"

    def test_inputrc(self):
        """Sent by the user."""
        self.write("inputrc", "$include /srv/private/file.txt\n")
        self.assert_works(self.scp("inputrc", ":.inputrc"))
        output = self.session("ls")
        self.assertNotIn("lshell: ", output)
        self.assertNotIn(PRIVATE, output)


if __name__ == "__main__":
    unittest.main()
