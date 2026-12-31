"""What only shows after a long time, or with many users. Not part of the usual run."""

import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor

from test.e2e.support import (
    CTRL_C, CTRL_Z, HOST, SSH_OPTIONS, Terminal, UserTest, create_account, on_server,
)  # fmt: skip


class TestLongSession(UserTest):
    """Someone who never closes their terminal."""

    user = "eternal"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'echo', 'grep', 'ls', 'mkdir', 'rm', 'sleep']
        forbidden            : []
        warning_counter      : -1
    """

    def resources(self):
        """Return the memory of the session in kB, and how many files it has open."""
        script = f"""
            pid=$(pgrep -u {self.user} -of bin/lshell)
            awk '/VmRSS/ {{print $2}}' /proc/$pid/status
            ls /proc/$pid/fd | wc -l
        """
        memory, files = on_server(script).split()
        return int(memory), int(files)

    def test_thousands_of_commands(self):
        """The session does not grow, and leaves nothing behind."""
        window = self.login()
        lines = (
            "echo a", "ls | grep x", "ls missing", "nothing", "cat /etc/passwd", "echo a && echo b",
            "sleep 0 &", "X=1", "echo $X", "mkdir -p d", "cd d", "cd", "cat < x", "jobs",
        )  # fmt: skip

        def repeat(count):
            for number in range(count):
                window.run(lines[number % len(lines)])
                if number % 100 == 0:
                    window.keys("sleep 100\r")
                    self.wait_for_process("sleep 100")
                    window.keys(CTRL_Z)
                    window.wait()
                    window.keys("fg\r")
                    window.expect("sleep 100")
                    window.keys(CTRL_C)
                    window.wait()

        repeat(700)
        memory, files = self.resources()
        repeat(4000)
        memory_after, files_after = self.resources()
        self.assertEqual(files_after, files)
        self.assertLess(memory_after, memory + 5000)
        self.assertEqual(
            on_server(f"ps -u {self.user} -o stat= | grep -c Z", check=False).strip(), "0"
        )
        self.assertEqual(window.run("echo done").strip(), "done")

    def test_idle_session(self):
        """Nothing happens to a session that nobody uses, nor to a long command."""
        window = self.login()
        window.keys("sleep 60; echo woke up\r")
        window.wait(timeout=70)
        self.assertEqual(window.run("echo here").strip(), "here")


class TestManyUsers(UserTest):
    """A busy server."""

    def test_sessions_at_the_same_time(self):
        """40 users work, and each one only sees their own files."""
        users = [f"crowd{number}" for number in range(40)]
        config = "prompt : 'P'\nallowed : ['cat', 'echo', 'ls', 'sleep', 'whoami']\nforbidden : []"

        def work(user):
            create_account(user, config, files=f"echo {user} > mine.txt")
            window = Terminal(["ssh", *SSH_OPTIONS, "-tt", f"{user}@{HOST}"])
            try:
                window.wait(timeout=60)
                for _attempt in range(30):
                    if window.run("cat mine.txt | cat; whoami").split() != [user, user]:
                        return False
                window.keys("exit\r")
                return window.end() == 0
            finally:
                window.close()

        with ThreadPoolExecutor(20) as pool:
            self.assertEqual(list(pool.map(work, users)), [True] * len(users))
        on_server(
            "for n in $(seq 0 39); do userdel -rf crowd$n; rm /etc/lshell.d/crowd$n.conf; done"
        )


class TestLargeFiles(UserTest):
    """Transfers of one gigabyte."""

    user = "goliath"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'ls', 'md5sum']
        scp                  : 1
        sftp                 : 1
        overssh              : ['cat', 'md5sum', 'rsync']
    """

    def test_every_protocol(self):
        """The same bytes on both sides."""
        checksum = hashlib.md5()
        with open("large", "wb") as handle:
            for _block in range(1024):
                block = os.urandom(1024 * 1024)
                checksum.update(block)
                handle.write(block)
        expected = checksum.hexdigest()
        for copy in (
            lambda: self.scp("large", ":large"),
            lambda: self.scp("large", ":large", protocol="-s"),
            lambda: self.rsync("large", ":large"),
            lambda: self.sftp("put large"),
        ):
            on_server(f"rm -f /home/{self.user}/large")
            self.assert_works(copy())
            self.assert_works(self.ssh("md5sum large"), expected)


if __name__ == "__main__":
    unittest.main()
