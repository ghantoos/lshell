"""The programs that draw on the terminal, ask questions, or wait for the user."""

import unittest

from test.e2e.support import (
    CTRL_C, CTRL_D, CTRL_Z, ESCAPE, HOST, PRIVATE, SSH_OPTIONS, Terminal, UserTest, create_account,
    on_server,
)  # fmt: skip

import pexpect

CONFIG = """
    prompt               : 'P'
    allowed              : 'all'
    forbidden            : []
    warning_counter      : -1
"""


class TestEditors(UserTest):
    """vim and nano: a file is created, changed and saved."""

    user = "edith"
    config = CONFIG
    files = """
        printf 'first line\\nsecond line\\n' > notes.txt
        printf 'été à Montréal\\n' > été.txt
        printf 'syntax on\\nset number\\n' > .vimrc
    """

    def content(self, name):
        """Return a file of the user, as the server has it."""
        return on_server(f"cat '/home/{self.user}/{name}'")

    def test_vim(self):
        """Open, change, save, quit, and start again with a new file."""
        window = self.login()
        window.keys("vim notes.txt\r")
        self.assertIn("  2 second line", window.visible())
        window.keys("Gothird line", ESCAPE, ":w\r", "ggdd", ":wq\r")
        window.wait()
        self.assertEqual(window.status(), "0")
        self.assertEqual(self.content("notes.txt"), "second line\nthird line\n")
        window.keys("vim new.txt\r")
        window.settle()
        window.keys("ihello été", ESCAPE, "ZZ")
        window.wait()
        self.assertEqual(self.content("new.txt"), "hello été\n")

    def test_vim_without_saving(self):
        """:q! leaves the file as it was, and the terminal too."""
        window = self.login()
        window.keys("vim été.txt\r")
        self.assertIn("été à Montréal", window.visible())
        window.keys("dd", ":q\r")
        self.assertIn("E37", window.visible())
        window.keys(":q!\r")
        window.wait()
        self.assertEqual(window.run("cat été.txt").strip(), "été à Montréal")

    def test_vim_stopped(self):
        """Ctrl+Z, some commands, and fg."""
        window = self.login()
        window.keys("vim other.txt\r")
        window.settle()
        window.keys("ibefore", ESCAPE, CTRL_Z)
        self.assertIn("Stopped", window.wait())
        self.assertEqual(window.run("echo meanwhile").strip(), "meanwhile")
        window.keys("fg\r")
        self.assertIn("before", window.visible())
        window.keys("A and after", ESCAPE, ":wq\r")
        window.wait()
        self.assertEqual(self.content("other.txt"), "before and after\n")

    def test_vim_starts_nothing(self):
        """The programs that vim starts are refused, and vim goes on."""
        window = self.login()
        window.keys("vim escape.txt\r")
        window.settle()
        window.keys(":!cat /srv/private/file.txt\r")
        self.assertNotIn(PRIVATE, window.visible())
        window.keys("\r")
        window.settle()
        window.keys("istill works", ESCAPE, ":wq\r")
        window.wait()
        self.assertEqual(self.content("escape.txt"), "still works\n")

    def test_nano(self):
        """Ctrl+O, Ctrl+W, Ctrl+X."""
        window = self.login()
        window.keys("nano list.txt\r")
        self.assertIn("GNU nano", window.visible())
        window.keys("milk\rbread", "\x0f")
        window.settle()
        window.keys("\r")
        self.assertIn("Wrote 2 lines", window.visible())
        window.keys("\reggs", "\x18")
        self.assertIn("Save modified buffer", window.visible())
        window.keys("y")
        window.settle()
        window.keys("\r")
        window.wait()
        self.assertEqual(self.content("list.txt"), "milk\nbread\neggs\n")


class TestPagers(UserTest):
    """less and more, with a file and after a pipe."""

    user = "paige"
    config = f"""{CONFIG}
    allowed_shell_escape : ['zcat']
"""
    files = """
        for i in $(seq 1 500); do echo "line $i"; done > long.txt
        printf 'été ☕ 日本\\n' > été.txt
        gzip -k long.txt
    """

    def test_less(self):
        """Scroll, search, go to the end, and quit."""
        for command in ("less long.txt", "cat long.txt | less", "zcat long.txt.gz | less"):
            with self.subTest(command=command):
                window = self.login(dimensions=(24, 80))
                window.keys(command, "\r")
                self.assertIn("line 23", window.visible())
                window.keys(" ")
                self.assertIn("line 46", window.visible())
                window.keys("/line 300\r")
                self.assertTrue(window.visible().startswith("line 300\n"))
                window.keys("G")
                self.assertIn("line 500", window.visible())
                window.keys("g")
                self.assertTrue(window.visible().startswith("line 1\n"))
                window.keys("q")
                window.wait()
                self.assertEqual(window.run("echo typed").strip(), "typed")

    def test_less_and_ctrl_c(self):
        """Ctrl+C does not end less, as in every shell."""
        window = self.login(dimensions=(24, 80))
        window.keys("cat long.txt | less\r")
        window.settle()
        window.keys(CTRL_C)
        window.settle()
        window.keys("G")
        self.assertIn("line 500", window.visible())
        window.keys("q")
        window.wait()
        self.assertEqual(window.run("echo typed").strip(), "typed")

    def test_less_follows_and_opens(self):
        """F waits for new lines until Ctrl+C. Other files stay closed."""
        window = self.login(dimensions=(24, 80))
        window.keys("less long.txt\r")
        window.settle()
        window.keys("F")
        self.assertIn("Waiting for data", window.visible())
        on_server(f"echo 'the new line' >> /home/{self.user}/long.txt")
        window.expect("the new line")
        window.keys(CTRL_C)
        window.settle()
        window.keys("!cat /srv/private/file.txt\r")
        self.assertNotIn(PRIVATE, window.visible())
        window.keys("\r", "q", "q")
        window.keys("\recho typed\r")
        window.expect("\r\ntyped")

    def test_less_with_accents(self):
        """Words that are not in English are readable (issue 216)."""
        window = self.login()
        window.keys("less été.txt\r")
        self.assertIn("été ☕", window.visible())
        window.keys("q")
        window.wait()

    def test_more(self):
        """The simple one."""
        window = self.login(dimensions=(24, 80))
        window.keys("more long.txt\r")
        self.assertIn("line 23", window.visible())
        window.keys(" ")
        self.assertIn("line 46", window.visible())
        window.keys("q")
        window.wait()
        self.assertEqual(window.run("echo typed").strip(), "typed")


class TestMonitors(UserTest):
    """What runs until the user stops it."""

    user = "monica"
    config = CONFIG
    files = "seq 1 5 > app.log"

    def test_top(self):
        """top and htop, left with q and with Ctrl+C (issue 140)."""
        window = self.login()
        for command, text in (("top", "load average"), ("htop", "Load average")):
            for key in ("q", CTRL_C):
                with self.subTest(command=command, key=key):
                    window.keys(command, "\r")
                    window.expect(text)
                    window.keys(key)
                    window.wait()
                    self.assertEqual(window.run("echo typed").strip(), "typed")

    def test_tail(self):
        """New lines are shown at once, also after a pipe."""
        window = self.login()
        for command in ("tail -f app.log", "tail -f app.log | grep --line-buffered new"):
            with self.subTest(command=command):
                window.keys(command, "\r")
                self.wait_for_process("tail -f app.log")
                on_server(f"echo 'a new line' >> /home/{self.user}/app.log")
                window.expect("a new line")
                window.keys(CTRL_C)
                window.wait()

    def test_watch(self):
        """watch starts a shell, so it needs allowed_shell_escape."""
        window = self.login()
        window.keys("watch -n1 ls\r")
        self.assertNotIn("Traceback", window.visible())
        window.keys(CTRL_C)
        window.wait()
        self.assertEqual(window.run("echo typed").strip(), "typed")

    def test_progress(self):
        """A program that draws over its own line, and one with colors."""
        window = self.login()
        self.assertIn("\x1b[", self.raw(window, "ls --color=always -d ."))
        self.assertIn("100", window.run("seq -s '\r' 1 100"))

    @staticmethod
    def raw(window, line):
        """Return the output with its colors."""
        window.keys(line, "\r")
        window.wait()
        return window.child.before


class TestInterpreters(UserTest):
    """Programs with their own prompt and their own end of input."""

    user = "irene"
    config = CONFIG
    files = "echo 'create table t(a); insert into t values (42);' | sqlite3 data.db"

    def test_python(self):
        """Lines, the previous one again, an error, Ctrl+C, and Ctrl+D."""
        window = self.login()
        window.keys("python3\r")
        window.expect(">>> ")
        # Recent versions draw the line again while it is typed: only look for the results.
        for keys, expected in (
            ("6 * 7\r", "42"),
            ("\x10\r", "42"),
            ("1 / 0\r", "ZeroDivisionError"),
            (CTRL_C, "KeyboardInterrupt"),
        ):
            window.settle()
            window.keys(keys)
            window.expect(expected)
        window.settle()
        window.keys("import time; time.sleep(100)\r")
        window.settle()
        window.keys(CTRL_C)
        window.expect("KeyboardInterrupt")
        window.settle()
        window.keys(CTRL_D)
        window.wait()
        self.assertEqual(window.run("echo typed").strip(), "typed")

    def test_sqlite(self):
        """A database client."""
        window = self.login()
        window.keys("sqlite3 data.db\r")
        window.expect("sqlite> ")
        self.assertIn("42", window.run("select a from t;", prompt="sqlite> "))
        window.keys(".quit\r")
        window.wait()
        self.assertEqual(window.status(), "0")

    def test_bc(self):
        """A calculator, left with quit and with Ctrl+D."""
        window = self.login()
        for end in ("quit\r", CTRL_D):
            window.keys("bc -q\r")
            window.expect("bc -q\r\n")
            window.keys("2^10\r")
            window.expect("1024")
            window.keys(end)
            window.wait()
        self.assertEqual(window.status(), "0")

    def test_standard_input(self):
        """Commands that read what is typed until Ctrl+D."""
        window = self.login()
        for command, typed, expected in (
            ("cat", "hello\r", "hello\r\nhello"),
            ("sort", "b\ra\r", "a\r\nb\r\n"),
            ("wc -l", "one\rtwo\r", "2"),
            ("tee kept.txt", "kept\r", "kept\r\nkept"),
            ("cat | tr a-z A-Z", "loud\r", "LOUD"),
        ):
            with self.subTest(command=command):
                window.keys(command, "\r")
                window.expect(f"{command}\r\n")
                window.keys(typed, CTRL_D)
                window.expect(expected)
                window.wait()
                self.assertEqual(window.status(), "0")
        self.assertEqual(window.run("cat kept.txt").strip(), "kept")

    def test_questions(self):
        """Yes or no, as rm and cp ask."""
        window = self.login()
        window.run("touch a.txt b.txt")
        window.keys("rm -i a.txt b.txt\r")
        window.expect("a.txt'? ")
        window.keys("n\r")
        window.expect("b.txt'? ")
        window.keys("y\r")
        window.wait()
        self.assertEqual(window.run("ls a.txt").strip(), "a.txt")
        self.assertIn("No such file", window.run("ls b.txt"))
        window.keys("cp -i data.db a.txt\r")
        window.expect("overwrite 'a.txt'? ")
        window.keys("n\r")
        window.wait()


class TestSudo(UserTest):
    """sudo with a typed password, as another user, and in a pipe."""

    user = "sunny"
    password = "secret-1"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'echo', 'grep', 'head', 'less', 'ls', 'sudo', 'whoami']
        sudo_commands        : ['cat', 'ls', 'whoami', 'tail', '-u']
        path                 : ['/var/log/sunny']
        forbidden            : []
        warning_counter      : -1
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        on_server(f"""
            echo '{cls.user} ALL=(ALL) ALL' > /etc/sudoers.d/{cls.user}
            chmod 440 /etc/sudoers.d/{cls.user}
            install -d /var/log/{cls.user}
            seq 1 300 | sed 's/^/entry /' > /var/log/{cls.user}/system.log
            chmod 600 /var/log/{cls.user}/system.log
            """)

    def test_password(self):
        """A wrong one, the right one, and then no question for a while."""
        window = self.login()
        log = f"/var/log/{self.user}/system.log"
        self.assertIn("Permission denied", window.run(f"cat {log}"))
        window.keys("sudo whoami\r")
        window.expect(f"password for {self.user}: ")
        window.keys("wrong\r")
        window.expect("Sorry, try again.")
        window.expect(f"password for {self.user}: ")
        window.keys(f"{self.password}\r")
        output = window.wait()
        self.assertIn("root", output)
        self.assertNotIn(self.password, output)
        self.assertEqual(window.run("sudo whoami").strip(), "root")
        self.assertEqual(window.run(f"sudo cat {log} | head -n 1").strip(), "entry 1")
        self.assertEqual(window.run(f"sudo tail -n 1 {log}").strip(), "entry 300")
        window.keys(f"sudo cat {log} | less\r")
        self.assertIn("entry 49", window.visible())
        window.keys("q")
        window.wait()
        self.assertEqual(window.run("echo typed").strip(), "typed")

    def test_password_in_a_pipe(self):
        """The question comes first, then the pager (issue 287)."""
        window = self.login()
        window.keys(f"sudo cat /var/log/{self.user}/system.log | less\r")
        window.expect(f"password for {self.user}: ")
        window.keys(f"{self.password}\r")
        window.expect("entry 1")
        self.assertIn("entry 40", window.visible())
        window.keys("q")
        try:
            window.wait(timeout=2)
        except pexpect.TIMEOUT:
            # Older versions of sudo change the terminal after less, which then needs Enter.
            window.keys("\r")
            window.wait()
        window.settle()
        window.keys("echo typed")
        self.assertEqual(window.line(), "P:~$ echo typed")

    def test_cancelled(self):
        """Ctrl+C at the question gives the prompt back, with the keys visible."""
        window = self.login()
        window.keys("sudo ls\r")
        window.expect(f"password for {self.user}: ")
        window.keys(CTRL_C)
        window.wait()
        window.keys("echo shown")
        self.assertEqual(window.line(), "P:~$ echo shown")
        self.assertEqual(window.run("").strip().split("\n")[-1], "shown")

    def test_another_user(self):
        """-u is allowed only if sudo_commands has it."""
        window = self.login()
        window.keys("sudo -u nobody whoami\r")
        window.expect(f"password for {self.user}: ")
        window.keys(f"{self.password}\r")
        self.assertIn("nobody", window.wait())

    def test_refused(self):
        """Nothing else runs as root, and there is no question for it."""
        window = self.login()
        for line in (
            "sudo id",
            "sudo -i",
            "sudo -s",
            "sudo su",
            "sudo cat /srv/private/file.txt",
            "sudo cat /root/private.txt",
        ):
            with self.subTest(line=line):
                output = window.run(line)
                self.assertIn("lshell: ", output)
                self.assertNotIn(PRIVATE, output)
                self.assertNotIn("uid=", output)


class TestOtherAccounts(UserTest):
    """su, passwd, and ssh to and through this server."""

    user = "oscar"
    password = "secret-1"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'echo', 'ls', 'passwd', 'ssh', 'su', 'whoami']
        forbidden            : []
        warning_counter      : -1
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        create_account("other", "prompt : 'Q'\nallowed : ['echo', 'whoami']", password="secret-2")

    def test_password_login(self):
        """Without a key."""
        window = Terminal(
            ["ssh", *SSH_OPTIONS[1:], "-oPubkeyAuthentication=no", "-tt", self.account]
        )
        self.addCleanup(window.close)
        window.expect("password: ")
        window.keys(f"{self.password}\r")
        window.wait()
        self.assertEqual(window.run("whoami").strip(), self.user)

    def test_su(self):
        """The other user gets their own limits."""
        window = self.login()
        window.keys("su - other\r")
        window.expect("Password: ")
        window.keys("secret-2\r")
        window.wait(r"Q:~\$ ")
        self.assertEqual(window.run("whoami", prompt=r"Q:~\$ ").strip(), "other")
        self.assertIn("lshell: ", window.run("cat x", prompt=r"Q:~\$ "))
        window.keys("exit\r")
        window.wait()
        self.assertEqual(window.run("whoami").strip(), self.user)

    def test_ssh_to_another_server(self):
        """The first connection asks to trust the key, then the session works as usual."""
        window = self.login()
        window.keys("ssh other@localhost\r")
        window.expect("(yes/no")
        window.keys("yes\r")
        window.expect("password: ")
        window.keys("secret-2\r")
        window.wait(r"Q:~\$ ")
        self.assertEqual(window.run("whoami", prompt=r"Q:~\$ ").strip(), "other")
        window.keys("sleep", CTRL_C)
        window.wait(r"Q:~\$ ")
        window.keys("exit\r")
        window.expect("closed.")
        window.wait()
        self.assertEqual(window.run("whoami").strip(), self.user)

    def test_change_password(self):
        """passwd asks its questions, and the new password opens the next session."""
        config = "prompt : 'P'\nallowed : ['echo', 'passwd']"
        create_account("patty", config, password="secret-3")
        command = ["ssh", *SSH_OPTIONS[1:], "-oPubkeyAuthentication=no", "-tt", f"patty@{HOST}"]
        for password in ("secret-3", "a-New-one-4"):
            window = Terminal(command)
            self.addCleanup(window.close)
            window.expect("password: ")
            window.keys(f"{password}\r")
            window.wait()
            if password == "secret-3":
                window.keys("passwd\r")
                for question, answer in (
                    ("urrent password: ", password),
                    ("ew password: ", "a-New-one-4"),
                    ("ew password: ", "a-New-one-4"),
                ):
                    window.expect(question)
                    window.keys(f"{answer}\r")
                self.assertIn("updated successfully", window.wait())

    def test_jump(self):
        """ssh -J does not start a session here, so lshell is not in its way."""
        proxy = f"ssh {' '.join(SSH_OPTIONS)} -W %h:%p {self.account}"
        result = self.run_client(
            "ssh", *SSH_OPTIONS, f"-oProxyCommand={proxy}", f"root@{HOST}", "echo reached"
        )
        self.assert_works(result, "reached")


if __name__ == "__main__":
    unittest.main()
