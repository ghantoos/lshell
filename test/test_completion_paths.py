"""Tests for Tab in directories and with file names that need quoting."""

import os
import re

from test.support import LshellTestCase

from lshell import completion
from lshell import word_expansion


class CompletionTestCase(LshellTestCase):
    """Press Tab in a session, or call the completion functions."""

    allowed = "['cat', 'cd', 'echo', 'ls']"

    def tab(self, line, keys="\t\t"):
        """Type a line, press Tab, run it and return all that was shown."""
        child = self.spawn_lshell(config=self.config(allowed=self.allowed))
        child.send(f"{line}{keys}")
        child.expect(r"[^\x00]+", timeout=5)
        shown = child.after
        child.sendline("")
        child.expect_exact("P:~")
        shown += child.before
        child.sendline("echo end-of-test")
        child.expect_exact("end-of-test\r\n")
        return shown + child.before


class TestForbiddenDirectories(CompletionTestCase):
    """Tab must not list a directory that commands cannot read."""

    def test_links_to_forbidden_directories(self):
        """The real path is checked as it is, also when it has a space."""
        conf = {"path": [[self.home], []], "home_path": self.home}
        for number, name in enumerate(("plain", "with space", "with'quote", "$HOME")):
            target = os.path.join(self.tempdir, name)
            os.makedirs(os.path.join(target, "hidden"))
            os.symlink(target, os.path.join(self.home, f"link{number}"))
            for function, command in (
                (completion.complete_list_dir, "cat"),
                (completion.complete_change_dir, "cd"),
            ):
                line = f"{command} {self.home}/link{number}/"
                with self.subTest(line=line, target=name):
                    self.assertEqual(
                        function(conf, "", line, len(line), len(line)), []
                    )

    def test_session_shows_nothing(self):
        """The same check, with the keys that a user presses."""
        target = os.path.join(self.tempdir, "with space")
        os.makedirs(os.path.join(target, "hidden"))
        os.symlink(target, os.path.join(self.home, "link"))
        for command in ("cat", "cd"):
            self.assertNotIn("hidden", self.tab(f"{command} link/"))


class TestCommandNames(CompletionTestCase):
    """Tab after the start of a command."""

    allowed = "['cat', 'echo', 'grep', 'sudo']"

    def test_space_after_the_only_match(self):
        """The user can type the arguments at once, as after a file."""
        options = {"allowed": self.allowed, "sudo_commands": "['cat', 'grep']"}
        child = self.spawn_lshell(config=self.config(**options))
        for keys, expected in (
            ("ec\tdone", "echo done"),
            ("true || ec\tdone", "true || echo done"),
            ("sudo gr\t-V", "sudo grep -V"),
            ("c\t", "c"),
        ):
            with self.subTest(keys=keys):
                child.send(keys)
                child.expect_exact(expected)
                child.send("\x03")
                child.expect_exact("P:~$ ")


class TestNamesWithSpecialCharacters(CompletionTestCase):
    """What Tab writes must be read as the name of the file."""

    names = (
        "plain.txt",
        "two words.txt",
        "it's.txt",
        'say "hi".txt',
        "a&b|c;d.txt",
        "$HOME `x`.txt",
        "back\\slash.txt",
        "star*[x]?{a,b}.txt",
        "~tilde.txt",
        "#hash (1) <2>!.txt",
        "été à.txt",
    )
    delimiters = " \t\n`~!@#$%^&*()=+[{]}\\|;:'\",<>/?"

    def setUp(self):
        super().setUp()
        self.conf = {"path": [[self.home], []], "home_path": self.home}
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.home)

    def press_tab(self, line, function=completion.complete_list_dir):
        """Return every line that Tab can give, as readline does it."""
        begin = max((line.rfind(char) for char in self.delimiters), default=-1) + 1
        return [
            line[:begin] + result
            for result in function(self.conf, line[begin:], line, begin, len(line))
        ]

    def test_every_way_to_start_a_name(self):
        """Complete each name after any part of it, in each kind of quotes."""
        quotes = {
            "": lambda text: re.sub(r"([^\w.])", r"\\\1", text),
            "'": lambda text: "'" + text.replace("'", "'\\''"),
            '"': lambda text: '"' + re.sub(r'(["$`\\])', r"\\\1", text),
        }
        for name in self.names:
            self.write(f"docs/{name}")
            for length in range(len(name)):
                for quote, write in quotes.items():
                    if quote == "'" and name[:length].endswith("'"):
                        continue
                    line = f"cat x {write('docs/' + name[:length])}"
                    with self.subTest(line=line):
                        words = [
                            word_expansion.expand_stage(item).argv
                            for item in self.press_tab(line)
                        ]
                        self.assertIn(["cat", "x", f"docs/{name}"], words)

    def test_typed_text_is_kept(self):
        """Only the missing part is added."""
        self.write("my dir/my file.txt")
        for line, expected in (
            ("cat my", "cat my\\ dir/"),
            ("cat my\\ ", "cat my\\ dir/"),
            ("cat 'my", "cat 'my dir/"),
            ('cat "my dir/', 'cat "my dir/my file.txt" '),
            ("cat 'my dir'/m", "cat 'my dir'/my\\ file.txt "),
            ("cat ~/my", "cat ~/my\\ dir/"),
            ("cat ~", "cat ~/"),
        ):
            with self.subTest(line=line):
                self.assertEqual(self.press_tab(line), [expected])
        for line in ("cat my\\", "cat '~/my", "cat none/"):
            with self.subTest(line=line):
                self.assertEqual(self.press_tab(line), [])

    def test_directories(self):
        """cd only gets directories, and the allowed ones below a forbidden one."""
        self.write("my dir/file")
        self.write("my file")
        os.mkdir(os.path.join(self.tempdir, "other"))
        cd_dir = completion.complete_change_dir
        self.assertEqual(self.press_tab("cd my", cd_dir), ["cd my\\ dir/"])
        self.conf["path"][0] = [f"{self.tempdir}/open here/sub/", self.home]
        self.assertEqual(
            self.press_tab(f"cd {self.tempdir}/o", cd_dir),
            [f"cd {self.tempdir}/open\\ here/"],
        )

    def test_names_that_cannot_be_typed(self):
        """A command line cannot contain control characters."""
        self.write("line\nbreak")
        self.assertEqual(self.press_tab("cat li"), [])

    def test_command_before_the_cursor(self):
        """Operators inside a word do not start a command."""
        for line, expected in (
            ("ls; cat a", "cat a"),
            ("ls &&cat 'a;b", "cat 'a;b"),
            ("cat a\\&b", "cat a\\&b"),
            ("  cat a", "cat a"),
            ("ls |", ""),
        ):
            with self.subTest(line=line):
                self.assertEqual(completion.last_command(line), expected)

    def test_sessions(self):
        """The command gets the file in both executors, from a real terminal."""
        for number, name in enumerate(self.names):
            self.write(f"d{number}/{name}", f"content-{number}\n")
        for executor in ("shellless", "bash_compat"):
            config = self.config(allowed="['cat', 'true']", runtime_executor=executor)
            child = self.spawn_lshell(config=config, env={"LC_ALL": "C.UTF-8"})
            for number, name in enumerate(self.names):
                for start in ("", "'", '"'):
                    with self.subTest(executor=executor, name=name, start=start):
                        child.sendline(f"true; cat {start}d{number}/\t")
                        child.expect_exact(f"\r\ncontent-{number}\r\n")
