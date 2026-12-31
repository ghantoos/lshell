"""What people do with their keyboard: edit lines, complete, search, stop and resume."""

import time
import unittest

from test.e2e.support import (
    BACKSPACE, CTRL_C, CTRL_D, CTRL_Z, DELETE, DOWN, END_KEY, ESCAPE, HOME_KEY, LEFT, RIGHT, UP,
    UserTest, on_server,
)  # fmt: skip

CONFIG = """
    prompt               : 'P'
    allowed              : ['cat', 'echo', 'grep', 'less', 'ls', 'nohup', 'pwd', 'seq', 'sleep',
                            'stty', 'tail', 'touch', 'true', 'vim']
    forbidden            : []
    warning_counter      : -1
"""


class TestLineEditing(UserTest):
    """The keys that readline gives to every shell."""

    user = "typist"
    config = CONFIG

    def test_edit_a_line(self):
        """Each list of keys gives this output."""
        window = self.login()
        for keys, expected in (
            (["echo helo", LEFT, "l"], "hello"),
            (["echo hello", LEFT * 3, RIGHT, "X"], "helXlo"),
            (["echo hellp", BACKSPACE, "o"], "hello"),
            (["echo hello", LEFT * 2, DELETE], "helo"),
            (["hello", HOME_KEY, "echo "], "hello"),
            (["ello", "\x01", "echo h", "\x05", "!"], "hello!"),
            (["echo a", HOME_KEY, END_KEY, "b"], "ab"),
            (["garbage", "\x15", "echo clean"], "clean"),
            (["echo keep drop", LEFT * 5, "\x0b"], "keep"),
            (["echo one two", "\x17", "three"], "one three"),
            (["echo one two", "\x17", "\x19", "\x19"], "one twotwo"),
            (["echo one two", ESCAPE + "b", "X"], "one Xtwo"),
            (["echo one two", ESCAPE + "b", ESCAPE + "d"], "one"),
            (["echo ab", "\x14"], "ba"),
            # Ctrl+Left, Ctrl+Right, and Ctrl+V for a Tab in a text
            (["echo one two", "\x1b[1;5D", "X"], "one Xtwo"),
            (["echo one two", HOME_KEY, "\x1b[1;5C", " zero"], "zero one two"),
            (["echo 'a", "\x16\t", "b'"], "a\tb"),
            (["echo été", BACKSPACE, LEFT, BACKSPACE, "E"], "Et"),
            (["echo ☕", BACKSPACE, "thé"], "thé"),
            (["echo x", "\x1f", "echo undone"], "undone"),
        ):
            with self.subTest(keys=keys):
                window.keys(*keys)
                self.assertEqual(window.run("").strip(), expected)

    def test_history(self):
        """Up, Down, Ctrl+R, Ctrl+P, and Ctrl+C in a search."""
        window = self.login()
        for line in ("echo first", "echo second", "echo third"):
            window.run(line)
        for keys, expected in (
            ([UP], "third"),
            ([UP, UP, UP], "first"),
            ([UP, UP, DOWN], "first"),
            (["\x10", "\x10"], "third"),
            (["\x12", "fir"], "first"),
            (["unfinished", UP, DOWN, "\x15", "echo ok"], "ok"),
            ([UP, " more"], "ok more"),
        ):
            with self.subTest(keys=keys):
                window.keys(*keys)
                self.assertEqual(window.run("").strip().split("\n")[-1], expected)
        # A search that is left with Ctrl+C runs nothing (issue 105)
        window.keys("\x12", "first")
        window.expect("first")
        window.keys(CTRL_C)
        self.assertNotIn("\nfirst", window.wait())
        self.assertEqual(window.run("").strip(), "")

    def test_search_in_history(self):
        """Ctrl+R: the last match, older ones, a better text, and what to do with the line."""
        window = self.login()
        for line in ("echo apple pie", "echo banana split", "echo apple juice", "echo cherry"):
            window.run(line)
        for keys, expected in (
            (["\x12", "apple"], "apple juice"),
            (["\x12", "apple", "\x12"], "apple pie"),
            (["\x12", "app", "le p"], "apple pie"),
            (["\x12", "bananx", BACKSPACE], "banana split"),
            (["\x12", "cherry", END_KEY, " tart"], "cherry tart"),
            (["\x12", "banana", ESCAPE, "\x05", " now"], "banana split now"),
            (["\x12", "juice", RIGHT, END_KEY, "s"], "apple juices"),
            (["echo typed", "\x12", "banana", "\x07", " before"], "typed before"),
        ):
            with self.subTest(keys=keys):
                for key in keys:
                    # Escape and the next key are one key when they arrive together.
                    window.keys(key)
                    window.settle(0.6 if key == ESCAPE else 0.05)
                self.assertEqual(window.run("").strip().split("\n")[-1], expected)
        window.keys("\x12", "nowhere")
        self.assertIn("failed", window.line())
        window.keys(CTRL_C)
        window.wait()
        self.assertEqual(window.run("echo free").strip(), "free")

    def test_history_with_the_first_letters(self):
        """Up and Down keep what was changed in a line until Enter."""
        window = self.login()
        for line in ("echo one", "echo two"):
            window.run(line)
        window.keys(UP, " changed", UP, DOWN)
        self.assertEqual(window.line(), "P:~$ echo two changed")
        window.keys(CTRL_C)
        window.wait()
        window.keys(ESCAPE + "<")
        self.assertIn("echo", window.line())
        window.keys(ESCAPE + ">", "\x15", "echo last ", ESCAPE + ".")
        self.assertIn("echo last ", window.line())
        window.keys(CTRL_C)
        window.wait()

    def test_history_comes_back(self):
        """The next session has the lines of this one."""
        window = self.login()
        window.run("echo before the logout")
        self.assertIn("echo before the logout", window.run("history"))
        window.keys("exit\r")
        self.assertEqual(window.end(), 0)
        window = self.login()
        window.keys("\x12", "before the")
        self.assertEqual(window.run("").strip(), "before the logout")

    def test_history_after_a_lost_connection(self):
        """Closing the window does not lose the lines."""
        window = self.login()
        window.run("echo before the cut")
        window.close()
        self.wait_for_no_session()
        self.assertIn("echo before the cut", self.login().run("history"))

    def wait_for_no_session(self):
        """Wait until the server has noticed the end of the sessions."""
        for _attempt in range(100):
            if not on_server(f"pgrep -u {self.user} -f bin/lshell", check=False).strip():
                return
            time.sleep(0.05)
        self.fail("the session goes on")

    def test_paste(self):
        """Several lines run one after the other, also with the ends of lines of Windows."""
        window = self.login()
        window.keys("echo one\recho two\recho three\r")
        output = "".join(window.wait() for _line in range(3))
        self.assertIn("\none\n", output)
        self.assertIn("\ntwo\n", output)
        self.assertIn("\nthree\n", output)
        window.keys("echo four\necho five\n")
        output = window.wait() + window.wait()
        self.assertIn("\nfour\n", output)
        self.assertIn("\nfive\n", output)
        # A copied line often starts or ends with spaces.
        self.assertEqual(window.run("   echo  six   ").strip(), "six")
        lines = "".join(f"echo line {number}\r" for number in range(60))
        window.keys(lines)
        output = "".join(window.wait() for _line in range(60))
        for number in range(60):
            self.assertIn(f"\nline {number}\n", output)

    def test_long_line(self):
        """A line longer than the window, edited at both ends."""
        window = self.login(dimensions=(24, 80))
        words = " ".join(f"word{number}" for number in range(60))
        window.keys(f"cho {words}", HOME_KEY, "e", END_KEY, " end")
        # What is typed takes several rows, so the output is the last one.
        self.assertEqual(window.run("").strip().split("\n")[-1], f"{words} end")
        window.keys(UP, " again")
        self.assertTrue(window.run("").strip().endswith("end again"))

    def test_continued_lines(self):
        """A backslash or an open quote asks for the rest."""
        window = self.login()
        window.keys("echo one \\\r")
        window.wait("> $")
        self.assertEqual(window.run("two").strip(), "one two")
        window.keys('echo "three\r')
        window.wait("> $")
        self.assertIn("four", window.run('four"'))
        window.keys("echo 'never\r")
        window.wait("> $")
        window.keys(CTRL_C)
        window.wait()
        self.assertEqual(window.run("echo free").strip(), "free")

    def test_empty_lines_and_ctrl_c(self):
        """They change nothing."""
        window = self.login()
        self.assertEqual(window.run(""), "")
        self.assertEqual(window.run("   "), "")
        window.keys("echo not run", CTRL_C)
        self.assertNotIn("\nnot run", window.wait())
        for _press in range(5):
            window.keys(CTRL_C)
            window.wait()
        self.assertEqual(window.run("echo here").strip(), "here")

    def test_clear(self):
        """Ctrl+L keeps what is typed, and clear works too."""
        window = self.login()
        window.keys("echo kept", "\x0c")
        window.expect("\x1b[2J")
        self.assertEqual(window.line(), "P:~$ echo kept")
        self.assertEqual(window.visible().strip(), "P:~$ echo kept")
        self.assertIn("kept", window.run(""))
        window.keys("clear\r")
        window.expect("\x1b[2J")
        window.wait()
        self.assertEqual(window.status(), "0")

    def test_leave(self):
        """Every usual way to leave."""
        for keys, status in (
            ("exit\r", 0),
            ("quit\r", 0),
            ("logout\r", 0),
            (CTRL_D, 0),
            ("exit 7\r", 7),
            ("ls missing\rexit\r", 2),
        ):
            with self.subTest(keys=keys):
                window = self.login()
                window.keys(keys)
                self.assertEqual(window.end(), status)


class TestCompletion(UserTest):
    """Tab, as people use it many times a day."""

    user = "tabber"
    config = CONFIG.replace("'cat',", "'cat', './tool.sh',")
    files = r"""
        mkdir -p project/src project/docs 'my folder' été releases/2026-01 releases/2026-02
        touch project/src/main.c project/README.md 'my folder/a file.txt' été/note.txt
        mkdir many; for i in $(seq -w 1 300); do : > many/file_$i; done
        : > tool.sh; chmod 755 tool.sh
        touch report-january.txt report-february.txt unique.log 'price $5.txt' .profile
        echo spaces > 'my folder/a file.txt'; echo accents > été/note.txt
        echo dollar > 'price $5.txt'; echo quotes > "we're \\"here\\".txt"; echo dash > ./-dash
        ln -s /srv/private outside
    """

    def test_complete(self):
        """Each list of keys gives this line."""
        window = self.login()
        for keys, expected in (
            ("cat uni\t", "cat unique.log "),
            ("cat pro\t", "cat project/"),
            ("cat project/R\t", "cat project/README.md "),
            ("cd pro\ts\t", "cd project/src/"),
            ("cat rep\tj\t", "cat report-january.txt "),
            ("cat ~/uni\t", "cat ~/unique.log "),
            ("cat ./uni\t", "cat ./unique.log "),
            ("cat my\t", "cat my\\ folder/"),
            ("cat my\\ folder/a\t", "cat my\\ folder/a\\ file.txt "),
            ("cat 'my f\t", "cat 'my folder/"),
            ('cat "my folder/a\t', 'cat "my folder/a file.txt" '),
            ("cat ét\tn\t", "cat été/note.txt "),
            ("cat pri\t", "cat price\\ \\$5.txt "),
            ("cat .pro\t", "cat .profile "),
            ("cd releases/\t1\t", "cd releases/2026-01/"),
            ("gre\t", "grep "),
            ("cat unique.log | gre\t", "cat unique.log | grep "),
            ("true && ec\t", "true && echo "),
            ("cat unique.log rep\tf\t", "cat unique.log report-february.txt "),
            ("lsh\t", "lshow "),
            ("cat nothing\t", "cat nothing"),
            # Only a part is common to all the names.
            ("cat rep\t", "cat report-"),
            ("cat many/f\t", "cat many/file_"),
            # Several words, options, and the other places of a line
            ("grep -n x uni\t", "grep -n x unique.log "),
            ("grep note été/n\t", "grep note été/note.txt "),
            ("tail -n 3 uni\t", "tail -n 3 unique.log "),
            ("echo a; cat uni\t", "echo a; cat unique.log "),
            ("cat uni\t| gre\t-c a", "cat unique.log | grep -c a"),
            ("cat project/../uni\t", "cat project/../unique.log "),
            ("cat ~/project/s\tm\t", "cat ~/project/src/main.c "),
            ("cat /home/tabber/uni\t", "cat /home/tabber/unique.log "),
            ("cd ~/rel\t", "cd ~/releases/"),
            ("cd uni\t", "cd uni"),
            ("cat .p\t", "cat .profile "),
            ("cat UNI\t", "cat UNI"),
            ("nosuch\t", "nosuch"),
            ("./to\t", "./tool.sh "),
            ("vim unique.log\t", "vim unique.log "),
            # In the middle of a line
            (f"cat uni end{LEFT * 4}\t", "cat unique.log "),
        ):
            with self.subTest(keys=keys):
                window.keys(keys)
                line = window.line()
                window.keys(CTRL_C)
                window.wait()
                self.assertEqual(line, f"P:~$ {expected}")

    def test_complete_and_run(self):
        """What Tab writes is what the command receives."""
        window = self.login()
        for keys, expected in (
            ("cat my\ta\t", "spaces"),
            ("cat pri\t", "dollar"),
            ("cat ét\tn\t", "accents"),
            ("cat 'my f\ta\t", "spaces"),
            ('cat "my f\ta\t', "spaces"),
            ("cat we\t", "quotes"),
            ("cat -- -\t", "dash"),
        ):
            with self.subTest(keys=keys):
                window.keys(keys)
                window.settle()
                self.assertEqual(window.run("").strip().split("\n")[-1], expected)

    def test_new_files(self):
        """Files that were created or removed in the session."""
        window = self.login()
        window.run("touch zebra.txt")
        window.keys("cat zeb\t")
        self.assertEqual(window.line(), "P:~$ cat zebra.txt ")
        window.keys(CTRL_C)
        window.wait()
        on_server("mv /home/tabber/zebra.txt /home/tabber/zulu.txt")
        window.keys("cat zu\t")
        self.assertEqual(window.line(), "P:~$ cat zulu.txt ")
        window.keys(CTRL_C)
        window.wait()
        window.run("cd project")
        window.keys("cat RE\t")
        self.assertEqual(window.line(), "P:~/project$ cat README.md ")
        window.keys(CTRL_C)

    def test_long_list(self):
        """Hundreds of names are shown at once, and the line can go on."""
        window = self.login(dimensions=(24, 80))
        window.keys("cat many/\t")
        self.assertEqual(window.line(), "P:~$ cat many/file_")
        window.keys("\t\t")
        window.expect("file_300")
        self.assertEqual(window.line(), "P:~$ cat many/file_")
        window.keys("001\t")
        self.assertEqual(window.line(), "P:~$ cat many/file_001 ")
        window.keys(CTRL_C)
        window.wait()

    def test_list(self):
        """Tab twice shows the choices, but nothing outside the allowed paths."""
        window = self.login()
        for typed, expected, absent in (
            ("cat report-\t\t", ["report-january.txt", "report-february.txt"], []),
            ("cd \t\t", ["project/", "releases/"], []),
            ("cat /etc/pas\t\t", [], ["passwd"]),
            ("cat ../\t\t", [], ["root"]),
            ("cat outside/\t\t", [], ["file.txt"]),
            ("ec\t", ["echo"], []),
        ):
            with self.subTest(typed=typed):
                window.keys("clear\r")
                window.wait()
                window.keys(typed)
                shown = window.visible()
                window.keys(CTRL_C)
                window.wait()
                for text in expected:
                    self.assertIn(text, shown)
                for text in absent:
                    self.assertNotIn(text, shown)


class TestJobs(UserTest):
    """Ctrl+C, Ctrl+Z, & and the commands for jobs."""

    user = "juggler"
    config = f"{CONFIG}\n    allowed_shell_escape : ['nohup']"
    files = "seq 1 5 > app.log"

    def test_ctrl_c(self):
        """It ends the command and never the session, however often."""
        window = self.login()
        for command in (
            "sleep 100",
            "tail -f app.log",
            "cat",
            "seq 1 1000000000",
            "tail -f app.log | grep 5",
        ):
            with self.subTest(command=command):
                window.keys(command, "\r")
                self.wait_for_process(command.split(" | ", maxsplit=1)[0])
                window.keys(CTRL_C)
                window.wait()
                self.assertEqual(window.status(), "130")
                self.wait_for_process(command.split(" | ", maxsplit=1)[0], running=False)
        self.assertEqual(window.run("echo still here").strip(), "still here")

    def test_impatient_ctrl_c(self):
        """Many presses during and after a command."""
        window = self.login()
        for _attempt in range(5):
            window.keys("sleep 100\r")
            self.wait_for_process("sleep 100")
            window.keys(CTRL_C * 5)
            window.wait()
        window.keys("\recho settled\r")
        window.expect("\r\nsettled")

    def test_ctrl_c_stops_the_line(self):
        """The rest of the line does not run."""
        window = self.login()
        window.keys("sleep 100 && echo no\r")
        self.wait_for_process("sleep 100")
        window.keys(CTRL_C)
        self.assertNotIn("\nno", window.wait())

    def test_stop_and_resume(self):
        """Ctrl+Z, jobs and fg."""
        window = self.login()
        window.keys("sleep 100\r")
        self.wait_for_process("sleep 100")
        window.keys(CTRL_Z)
        self.assertIn("Stopped", window.wait())
        self.assertIn("Stopped", window.run("jobs"))
        self.assertEqual(window.run("echo meanwhile").strip(), "meanwhile")
        window.keys("fg\r")
        window.expect("sleep 100")
        window.keys(CTRL_Z)
        self.assertIn("Stopped", window.wait())
        window.keys("fg %1\r")
        window.expect("sleep 100")
        window.keys(CTRL_C)
        window.wait()
        self.assertNotIn("sleep", window.run("jobs"))
        self.assertIn("lshell: ", window.run("fg"))

    def test_background(self):
        """& gives the prompt back at once."""
        window = self.login()
        self.assertIn("[1]", window.run("sleep 2 &"))
        self.assertIn("[2]", window.run("sleep 101 &"))
        self.assertIn("sleep 101", window.run("jobs"))
        self.wait_for_process("sleep 2", running=False)
        self.assertNotIn("sleep 2 ", window.run("true") and window.run("jobs"))
        window.keys("fg\r")
        window.expect("sleep 101")
        window.keys(CTRL_C)
        window.wait()
        self.assertEqual(window.run("jobs").strip(), "")

    def test_leave_with_a_job(self):
        """The first exit warns, the second one leaves."""
        window = self.login()
        window.keys("sleep 102\r")
        self.wait_for_process("sleep 102")
        window.keys(CTRL_Z)
        window.wait()
        window.keys("exit\r")
        self.assertIn("job", window.wait().lower())
        window.keys("exit\r")
        window.end()
        self.wait_for_process("sleep 102", running=False)

    def test_nohup(self):
        """A long job goes on after the logout, as nohup is for."""
        window = self.login()
        window.keys("nohup sleep 104 &\r")
        window.wait()
        self.wait_for_process("sleep 104")
        # Without a warning: exit does not stop it.
        window.keys("exit\r")
        self.assertEqual(window.end(), 0)
        time.sleep(0.5)
        self.wait_for_process("sleep 104")
        on_server(f"pkill -u {self.user} sleep")

    def test_killed_program(self):
        """The terminal is usable after a program that could not clean it."""
        window = self.login()
        window.keys("vim app.log\r")
        self.wait_for_process("vim app.log")
        window.settle()
        on_server(f"pkill -KILL -u {self.user} vim")
        window.wait()
        self.assertEqual(window.status(), "137")
        window.keys("cat\r")
        self.wait_for_process("cat")
        window.settle()
        window.keys("seen")
        self.assertIn("seen", window.line())
        window.keys("\r")
        window.expect("\r\nseen\r\n")
        window.keys(CTRL_C)
        window.wait()

    def test_type_ahead(self):
        """What is typed while a command runs is used after it."""
        window = self.login()
        window.keys("sleep 1\r")
        window.expect("sleep 1\r\n")
        window.keys("echo typed early\r")
        self.assertIn("typed early", window.wait() + window.wait())

    def test_closed_window(self):
        """Nothing keeps running after a closed window."""
        window = self.login()
        window.keys("tail -f app.log\r")
        self.wait_for_process("tail -f app.log")
        window.close()
        self.wait_for_process("tail -f app.log", running=False)


class TestTerminals(UserTest):
    """The terminal programs and the languages of the users."""

    user = "traveler"
    config = CONFIG
    files = "echo note > été.txt"

    def test_types(self):
        """The session is usable in every terminal, also in one that the server does not know."""
        for term in (
            "xterm", "xterm-256color", "screen-256color", "tmux-256color", "linux", "vt100",
            "putty", "xterm-kitty", "xterm-ghostty", "alacritty", "dumb", "unknown-terminal",
        ):  # fmt: skip
            with self.subTest(term=term):
                window = self.login(term=term)
                window.keys("echo helo", BACKSPACE, "lo\r")
                self.assertIn("hello", window.wait())
                window.keys("clear\r")
                window.wait()
                window.keys(UP, UP, "\r")
                self.assertIn("hello", window.wait())

    def test_languages(self):
        """ssh sends the language of the client, which the server may not have."""
        for language in ("fr_CA.UTF-8", "en_US.UTF-8", "C", "C.UTF-8", "POSIX", "xx_YY.ISO-8859-1"):
            with self.subTest(language=language):
                window = self.login(
                    "-oSendEnv=LANG LC_ALL", env={"LANG": language, "LC_ALL": language}
                )
                self.assertNotIn("Traceback", window.greeting)
                self.assertIn("note", window.run("cat été.txt"))
                self.assertIn("déjà", window.run("echo déjà"))

    def test_window_size(self):
        """Programs see the size of the window, also after a change."""
        window = self.login(dimensions=(30, 100))
        self.assertEqual(window.run("stty size").strip(), "30 100")
        window.child.setwinsize(40, 133)
        window.settle()
        self.assertEqual(window.run("stty size").strip(), "40 133")

    def test_no_terminal_garbage(self):
        """The first prompt comes after a clean greeting."""
        window = self.login()
        self.assertIn("You are in a limited shell.", window.greeting)
        self.assertNotIn("Traceback", window.greeting)
        self.assertNotIn("rror", window.greeting)


if __name__ == "__main__":
    unittest.main()
