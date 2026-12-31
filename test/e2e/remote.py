"""ssh SERVER COMMAND, scripts that use it, and connections that end early."""

import os
import subprocess
import time
import unittest

from test.e2e.support import CTRL_C, PRIVATE, SSH_OPTIONS, Terminal, UserTest, on_server

MISSING = b"ls: cannot access 'missing': No such file or directory\n"


class TestRemoteCommands(UserTest):
    """What scripts and other programs run, without a session."""

    user = "remy"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'date', 'echo', 'false', 'grep', 'head', 'ls', 'md5sum',
                                'mkdir', 'sleep', 'tee', 'touch', 'true', 'tty', 'wc', 'yes']
        overssh              : ['cat', 'cd', 'date', 'echo', 'false', 'grep', 'head', 'ls', 'll',
                                'md5sum', 'mkdir', 'sleep', 'tee', 'touch', 'true', 'tty', 'wc',
                                'yes']
        aliases              : {'ll': 'ls -l'}
        forbidden            : []
        warning_counter      : 2
    """
    files = """
        mkdir -p docs 'my dir'
        seq 1 10 > numbers
        echo inside > 'my dir/a file.txt'
        head -c 300000 /dev/urandom > random.bin
    """

    def run_apart(self, command, data=b"", options=()):
        """Return the status, the output and the errors of a command."""
        result = subprocess.run(
            ["ssh", *SSH_OPTIONS, *options, self.account, command],
            input=data, capture_output=True, timeout=30, check=False,
        )  # fmt: skip
        return result.returncode, result.stdout, result.stderr

    def test_output_and_status(self):
        """Exactly what the command gives, and nothing more."""
        for command, expected in (
            ("echo hello", (0, b"hello\n", b"")),
            ("true", (0, b"", b"")),
            ("false", (1, b"", b"")),
            ("ls missing", (2, b"", MISSING)),
            ("cat numbers | grep 1", (0, b"1\n10\n", b"")),
            ("cat numbers | grep x", (1, b"", b"")),
            ("cd docs && ls", (0, b"", b"")),
            ("cd 'my dir' && cat 'a file.txt'", (0, b"inside\n", b"")),
            ("cat 'my dir/a file.txt'", (0, b"inside\n", b"")),
            ('cat "my dir"/a\\ file.txt', (0, b"inside\n", b"")),
            ("cat ~/numbers | wc -l", (0, b"10\n", b"")),
            ("head -n 1 $HOME/numbers", (0, b"1\n", b"")),
            ("ls missing || echo no; echo end", (0, b"no\nend\n", MISSING)),
            ("echo été ☕", (0, "été ☕\n".encode(), b"")),
            ("ls num*", (0, b"numbers\n", b"")),
            ("echo {a,b}", (0, b"a b\n", b"")),
            ("NAME=value; echo $NAME", (0, b"value\n", b"")),
            ("LANG=C ls num*", (0, b"numbers\n", b"")),
            ("  echo   spaces  ", (0, b"spaces\n", b"")),
            ("echo hello\n", (0, b"hello\n", b"")),
            ("tty", (1, b"not a tty\n", b"")),
            # Text on several lines, and with a tab
            ("echo 'a\n\n  b'", (0, b"a\n\n  b\n", b"")),
            ('echo "a\tb"; echo "it\'s\nc"', (0, b"a\tb\nit's\nc\n", b"")),
            ("grep -c '1\n2' numbers", (0, b"3\n", b"")),
            ("TEXT='a\nb'; echo \"$TEXT\"", (0, b"a\nb\n", b"")),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.run_apart(command), expected)

    def test_alias(self):
        """Aliases work without a session too."""
        status, output, _errors = self.run_apart("ll numbers")
        self.assertEqual(status, 0)
        self.assertTrue(output.startswith(b"-rw"), output)

    def test_words_of_the_client(self):
        """ssh joins its last arguments with spaces."""
        result = self.run_client("ssh", *SSH_OPTIONS, self.account, "ls", "-1", "docs", "numbers")
        self.assertEqual(result, (0, "numbers\n\ndocs:\n"))

    def test_input(self):
        """Data goes through a command unchanged, also binary and large."""
        data = os.urandom(3_000_000)
        self.assertEqual(self.run_apart("cat", data), (0, data, b""))
        self.assertEqual(self.run_apart("wc -c", data), (0, b"3000000\n", b""))
        status, output, _errors = self.run_apart("tee copy.bin | md5sum", data)
        self.assertEqual(status, 0)
        self.assertEqual(output, self.run_apart("cat copy.bin | md5sum")[1])

    def test_binary_output(self):
        """The bytes are the same as on the server."""
        _status, output, _errors = self.run_apart("cat random.bin")
        self.assertEqual(len(output), 300_000)
        _status, checksum, _errors = self.run_apart("md5sum", output)
        self.assertIn(
            checksum.split()[0].decode(), on_server(f"md5sum /home/{self.user}/random.bin")
        )

    def test_output_that_is_not_read(self):
        """A command ends when the client has enough."""
        for command in ("yes | head -n 2", "yes"):
            with self.subTest(command=command):
                line = f"{' '.join(['ssh', *SSH_OPTIONS, self.account])} '{command}' | head -n 2"
                self.assertEqual(self.run_client("bash", "-c", line), (0, "y\ny\n"))
        self.wait_for_process("yes", running=False)

    def test_with_a_terminal(self):
        """ssh -t: the same command, colors and Ctrl+C."""
        status, output = self.ssh("echo hello", "-tt")
        self.assertEqual((status, output), (0, "hello\n"))
        self.assertIn("/dev/pts/", self.ssh("tty", "-tt")[1])
        window = Terminal(["ssh", *SSH_OPTIONS, "-tt", self.account, "sleep 100"])
        self.addCleanup(window.close)
        self.wait_for_process("sleep 100")
        window.keys(CTRL_C)
        self.assertEqual(window.end(), 130)
        self.wait_for_process("sleep 100", running=False)

    def test_several_at_once(self):
        """One connection for many commands, as ansible and git do."""
        options = (
            "-oControlMaster=auto",
            f"-oControlPath={os.getcwd()}/master",
            "-oControlPersist=5",
        )
        clients = []
        for number in range(8):
            clients.append(
                subprocess.Popen(
                    ["ssh", *SSH_OPTIONS, *options, self.account, f"sleep 0.2; echo {number}"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                )  # fmt: skip
            )
        for number, client in enumerate(clients):
            self.assertEqual(client.communicate(timeout=30)[0], f"{number}\n".encode())
            self.assertEqual(client.returncode, 0)

    def test_refused(self):
        """There is one clear message, a failure, and nothing runs."""
        for command in (
            "echo a\nid", "echo 'a'\nid",
            "id", "/usr/bin/id", "sh -c id", "bash", "cat /srv/private/file.txt", "echo a; id",
            "echo $(id)", "echo a > file", "scp -t .", "rsync --server . .", "nosuchcommand",
            "mkdir -p .ssh && cat >> .ssh/authorized_keys",
            "exec sh -c 'cd; umask 077; mkdir -p .ssh && cat >> .ssh/authorized_keys'",
        ):  # fmt: skip
            with self.subTest(command=command):
                status, output, errors = self.run_apart(command)
                self.assertNotEqual(status, 0)
                self.assertNotIn(b"uid=", output)
                self.assertNotIn(PRIVATE.encode(), output)
                self.assertIn(b"lshell: ", errors)
                self.assertNotIn(b"Traceback", errors)

    def test_help(self):
        """The list of commands can be read without a session."""
        self.assertNotIn("Traceback", self.ssh("help")[1])


class TestSessionsWithoutATerminal(UserTest):
    """ssh SERVER < FILE, as scripts and tools do."""

    user = "felix"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'echo', 'ls', 'sleep', 'touch']
        forbidden            : []
        warning_counter      : -1
    """
    files = "seq 1 5 > numbers"

    def run_lines(self, text):
        """Send a text to a session, and return the status and the output."""
        return self.run_client("ssh", *SSH_OPTIONS, "-T", self.account, text=text)

    def test_lines(self):
        """Every line runs, and the status is the one of the last command."""
        status, output = self.run_lines(
            "cd /tmp\ncd\necho one\n\n# comment\necho two\nls missing\n"
        )
        self.assertIn("one\n", output)
        self.assertIn("two\n", output)
        self.assertEqual(status, 2)
        self.assertEqual(self.run_lines("exit 5\necho never\n")[0], 5)

    def test_text_on_several_lines(self):
        """A line break in quotes belongs to the text."""
        status, output = self.run_lines("echo 'one\n\n\ttwo'\necho \"it's\r\nthree\"\n")
        self.assertIn("one\n\n\ttwo\n", output)
        # The line ends of Windows are not kept.
        self.assertIn("it's\nthree\n", output)
        self.assertEqual(status, 0)

    def test_without_the_last_end_of_line(self):
        """The last line runs too."""
        self.assertIn("last", self.run_lines("echo first\necho last")[1])

    def test_lines_of_windows(self):
        """Files saved on Windows, and clients that send such lines."""
        status, output = self.run_lines("echo one\r\nls numbers\r\nexit 3\r\n")
        self.assertIn("one", output)
        self.assertIn("numbers", output)
        self.assertEqual(status, 3, output)

    def test_empty(self):
        """Nothing to do: ssh SERVER < /dev/null"""
        self.assertEqual(self.run_lines("")[0], 0)

    def test_many_lines(self):
        """A long script."""
        output = self.run_lines("".join(f"echo number {i}\n" for i in range(300)))[1]
        for number in (0, 150, 299):
            self.assertIn(f"number {number}\n", output)


class TestInterruptedConnections(UserTest):
    """Laptops close, networks fail, and people press Ctrl+C on their side."""

    user = "tina"
    config = """
        prompt                : 'P'
        allowed               : ['cat', 'echo', 'ls', 'sleep', 'vim']
        overssh               : ['cat', 'sleep']
        forbidden             : []
        max_sessions_per_user : 2
    """

    def sessions(self):
        """Return how many sessions run."""
        return len(on_server(f"pgrep -u {self.user} -f bin/lshell", check=False).split())

    def wait_for_sessions(self, count):
        """Wait until this number of sessions runs."""
        for _attempt in range(100):
            if self.sessions() == count:
                return
            time.sleep(0.05)
        self.fail(f"{self.sessions()} sessions instead of {count}")

    def test_dropped(self):
        """No process stays, and new sessions are possible, many times."""
        for command in ("", "sleep 300\r", "vim file.txt\r", "cat\r", "sleep 300 | cat\r"):
            with self.subTest(command=command):
                windows = [self.login(), self.login()]
                for window in windows:
                    window.keys(command)
                    window.settle()
                refusal = self.third_session()
                for window in windows:
                    window.close()
                self.wait_for_sessions(0)
                self.assertIn("max_sessions_per_user=2 reached", refusal)
        self.assertEqual(on_server(f"pgrep -lu {self.user}", check=False).strip(), "")

    def third_session(self):
        """Return what one more session shows."""
        return self.run_client("ssh", *SSH_OPTIONS, "-tt", self.account, text="exit\n")[1]

    def test_dropped_command(self):
        """The same for a command without a session."""
        client = subprocess.Popen(
            ["ssh", *SSH_OPTIONS, "-tt", self.account, "sleep 301"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.wait_for_process("sleep 301")
        client.kill()
        client.wait()
        self.wait_for_process("sleep 301", running=False)


if __name__ == "__main__":
    unittest.main()
