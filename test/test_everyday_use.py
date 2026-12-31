"""Tests for small things that users do every day in a session."""

import os
import signal
import unittest
from getpass import getuser

from test.support import PROMPT, LshellTestCase

import pexpect

from lshell import bashwords
from lshell import utils


class TestLines(LshellTestCase):
    """What is typed is what runs."""

    def output(self, *lines, **options):
        """Run lines, and return what they show after the greeting."""
        return self.run_lshell("\n".join(lines), config=self.config(**options)).stdout

    def test_continuation(self):
        """Only an open quote and a final backslash need another line."""
        for line, reason in (
            ("", None),
            ('echo "it\'s"', None),
            ("echo it\\'s", None),
            ("echo 'say \"'", None),
            ('echo "a \\" b"', None),
            ("echo 'a\\'", None),
            ("echo a\\\\", None),
            ("echo hi # it's", None),
            ("echo 'a", "quote"),
            ('echo "it\'s', "quote"),
            ("echo a'#", "quote"),
            ("echo a\\", "backslash"),
            ('echo "a\\', "backslash"),
        ):
            with self.subTest(line=line):
                self.assertEqual(utils.continuation(line), reason)

    def test_quotes(self):
        """These lines are complete and run at once."""
        for line, expected in (
            ('echo "it\'s"', "it's"),
            ("echo it\\'s", "it's"),
            ("echo 'say \"'", 'say "'),
            ("echo a\\\\", "a\\"),
            ("\\echo plain", "plain"),
            ('"echo" quoted', "quoted"),
            ("[ -d . ] && echo here", "here"),
        ):
            with self.subTest(line=line):
                output = self.output(line, "echo next", allowed="['echo', '[']")
                self.assertIn(f"P:~$ {expected}\nP:~$ next\n", output)

    def test_control_characters(self):
        """Tabs and line breaks are text in quotes. Bash could run what follows the others."""
        for line in ("a 'b\nc\td'", 'a "b\n\n\tc" d', "a \"b'\n'c\"", "a # b", "a 'b\n' # c"):
            with self.subTest(line=line):
                self.assertFalse(bashwords.has_unquoted_control(line))
        for line in (
            "a\nb", "a\n", "a\tb", "a 'b'\nc", "a \\\nb", 'a "b\\\nc"', "a '\n", 'a "\n',
            "a 'b\x0b'", "a 'b\r'", 'a "${B:-\n}"', "a $(b '\n')", 'a "$(b \'\n\')"',
            "a `b '\n'`", "a # 'b\nc'", "a;# 'b\nc'", "a <<'b\nc'", "a <(b '\n')",
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertTrue(bashwords.has_unquoted_control(line))

    def test_text_on_several_lines(self):
        """What is in quotes keeps its line breaks and tabs."""
        allowed = "['cat', 'echo', 'printenv', 'printf']"
        for lines, expected in (
            ("printf '%s|' 'a\n\n\tb' c", "a\n\n\tb|c|"),
            ("A='b\nc'\necho \"$A\"", "b\nc\n"),
            ("A='b\nc'\necho $A", "b c\n"),
            ("A='b\nc'\nB=$A\necho \"$B\"", "b\nc\n"),
            ("A='b\nc' printenv A", "b\nc\n"),
            ("cat '/etc/passwd\n'", 'lshell: forbidden path: "/etc/passwd\n"\n'),
            ("cat 'a\nid", "lshell: unexpected end of input"),
        ):
            with self.subTest(lines=lines):
                self.assertIn(f" {expected}", self.output(lines, allowed=allowed))

    def test_values(self):
        """They are copied as they are, and their quotes are text."""
        for line in ("B=$A", "B=${A}", "export B=$A", "export X=1 B=$A", 'B="$A"'):
            with self.subTest(line=line):
                output = self.output(
                    "A='it\"s  a `b` $c \\d'", line, 'echo "[$B]"', allowed="['echo', 'export']"
                )
                self.assertIn('$ [it"s  a `b` $c \\d]\n', output)
        output = self.output("A=\"it's  (a) # b\"", "echo $A", "echo B=$A")
        self.assertIn("$ it's (a) # b\n", output)
        self.assertIn("$ B=it's (a) # b\n", output)

    def test_several_lines(self):
        """A command can still be typed on several lines."""
        for lines, expected in (
            ("echo a\\\nb", "ab"),
            ("echo a \\\nb \\\nc", "a b c"),
            ("echo \"it's\n fine\"", "it's\n fine"),
        ):
            with self.subTest(lines=lines):
                self.assertIn(f"> {expected}\nP:~$ next\n", self.output(lines, "echo next"))

    def test_input_ends_inside_quotes(self):
        """Piped input ends the session instead of looping."""
        output = self.output("echo first", "echo 'open")
        self.assertIn("$ first\n", output)
        self.assertIn("unexpected end of input", output)

    def test_input_ends_when_users_cannot_exit(self):
        """disable_exit is for the keyboard: there is nothing more to read."""
        self.assertIn("$ first\n", self.output("echo first", disable_exit="1"))

    def test_leading_exclamation_mark(self):
        """The line is refused, and the session goes on."""
        for line in ("!echo", "! true", "!!"):
            with self.subTest(line=line):
                output = self.output("echo once", line, "echo reached")
                self.assertIn(f"lshell: unknown syntax: {line}\n", output)
                self.assertIn("$ reached\n", output)
                self.assertEqual(output.count("once\n"), 1)

    def test_names_with_quotes(self):
        """The policy reads the names of files as the commands do."""
        self.write("it's a file.txt", "content\n")
        for name in ('"it\'s a file.txt"', "it\\'s\\ a\\ file.txt", "'it'\\''s a file.txt'"):
            with self.subTest(name=name):
                output = self.output(f"cat {name}", path=f"['{self.home}']")
                self.assertIn("$ content\n", output)

    def test_status(self):
        """$? is the status of the previous command, wherever it is written."""
        output = self.output(
            "false", 'echo "status: $?" s=$?', "false; echo $?; echo $? '$?' \\$?",
            "true", 'echo "$(false; echo $?)" $?',
            allowed="['echo', 'false', 'true']",
        )  # fmt: skip
        self.assertIn("$ status: 1 s=1\n", output)
        self.assertIn("$ 1\n0 $? $?\n", output)
        self.assertIn("$ 1 0\n", output)

    def test_aliases_leave_quoted_text_alone(self):
        """Only the names of commands are replaced."""
        output = self.output(
            'echo "a; hi b;; c"', "hi x", "true && hi y", aliases="{'hi': 'echo hello'}"
        )
        for expected in ("a; hi b;; c", "hello x", "hello y"):
            self.assertIn(f"$ {expected}\n", output)

    def test_export(self):
        """All the variables of the line are set, or none."""
        output = self.output(
            "export A=1 B='2 3'", 'echo "$A $B"', "export C=4 PATH=/tmp", 'echo "[$C]"',
            allowed="['echo', 'export']",
        )  # fmt: skip
        self.assertIn("$ 1 2 3\n", output)
        self.assertIn("forbidden environment variable: PATH", output)
        self.assertIn("$ []\n", output)

    def test_unset(self):
        """It works in the session, when it is allowed."""
        lines = ("export A=1 B=2", "unset A", "unset HOME", 'echo "[$A$B]"')
        output = self.output(*lines, allowed="['echo', 'export', 'unset']")
        self.assertIn("forbidden environment variable: HOME", output)
        self.assertIn("$ [2]\n", output)
        self.assertIn("unknown syntax: unset A", self.output(*lines))

    def test_warning_counter(self):
        """-1 only warns the user, as documented."""
        lines = ["cat /etc/passwd"] * 3 + ["echo reached"]
        options = {"path": f"['{self.home}']", "strict": "1"}
        output = self.output(*lines, warning_counter="-1", **options)
        self.assertEqual(output.count("lshell: forbidden path"), 3)
        self.assertNotIn("remaining", output)
        self.assertIn("$ reached\n", output)
        output = self.output(*lines, warning_counter="1", **options)
        self.assertIn("session terminated", output)
        self.assertNotIn("$ reached\n", output)

    def test_command_allowed_by_its_path(self):
        """It also runs without arguments, when path does not have its directory."""
        tool = os.path.join(self.tempdir, "tool")
        with open(tool, "w", encoding="utf-8") as handle:
            handle.write('#!/bin/sh\necho "ran $#"\n')
        os.chmod(tool, 0o755)
        options = {"path": f"['{self.home}']", "path_noexec": "''"}
        output = self.output(tool, f"{tool} a", allowed=f"['{tool}']", **options)
        self.assertIn("$ ran 0\n", output)
        self.assertIn("$ ran 1\n", output)
        self.assertNotIn("ran", self.output(tool, **options).replace(tool, ""))


    def test_command_allowed_in_the_home(self):
        """allowed can have ~/run.sh, which is typed in the same way."""
        self.write("run.sh", '#!/bin/sh\necho "ran $1"\n', 0o755)
        output = self.output(
            "~/run.sh a", "echo b | ~/run.sh c", "~/missing.sh",
            allowed="['echo', '~/run.sh', '~/missing.sh']", path_noexec="''",
        )  # fmt: skip
        self.assertIn("$ ran a\n", output)
        self.assertIn("$ ran c\n", output)
        self.assertIn('command not found: "~/missing.sh"', output)


class TestDirectories(LshellTestCase):
    """Moving around."""

    options = {"allowed": "['cat', 'echo', 'mkdir', 'pwd', 'rm', 'rmdir']"}

    def output(self, *lines):
        """Run lines, and return what they show."""
        return self.run_lshell("\n".join(lines), config=self.config(**self.options)).stdout

    def test_variables(self):
        """$PWD and $OLDPWD follow cd."""
        os.mkdir(os.path.join(self.home, "docs"))
        output = self.output("echo $PWD", "cd docs && echo $PWD", "echo $OLDPWD")
        self.assertIn(f"P:~$ {self.home}\n", output)
        self.assertIn(f"P:~$ {self.home}/docs\n", output)
        self.assertIn(f"P:~/docs$ {self.home}\n", output)

    def test_previous_directory(self):
        """cd - shows where it goes, and also works after cd alone."""
        os.mkdir(os.path.join(self.home, "docs"))
        output = self.output("cd docs", "cd", "cd -", "cd -", "cd missing || cd -")
        self.assertIn(f"P:~$ {self.home}/docs\nP:~/docs$ {self.home}\n", output)
        self.assertTrue(output.rstrip().endswith("P:~/docs$"), output)

    def test_directory_that_was_removed(self):
        """The session goes on, and no command runs until the user leaves."""
        message = (
            "lshell: the current directory was removed: "
            "type 'cd' to go back to your home directory\n"
        )
        self.write("kept.txt", "content\n")
        for removal in ("rmdir ../gone", "rmdir ../gone && echo no", "rmdir ../gone; rm *"):
            with self.subTest(removal=removal):
                output = self.output(
                    "mkdir gone", "cd gone", removal, "rm kept.txt", "rm *",
                    "cat ../kept.txt", "[ -d . ]", "cd ..", "cd && echo no", "cd",
                    "cat kept.txt",
                )  # fmt: skip
                self.assertNotIn("Traceback", output)
                self.assertNotIn("no\n", output)
                self.assertGreaterEqual(output.count(message), 5)
                self.assertIn("P:~/gone$ P:~$ content\n", output)
        output = self.output("mkdir gone", "cd gone", "rmdir ../gone", "exit")
        self.assertNotIn("lshell: ", output)


class TestSession(LshellTestCase):
    """The prompt, the history and the ways to leave."""

    def test_prompt_changes_at_once(self):
        """LPS1 applies to the next prompt."""
        output = self.run_lshell(
            "export LPS1='new> '", config=self.config(allowed="['export']")
        ).stdout
        self.assertIn("P:~$ new> ", output)

    def test_clear(self):
        """The screen is empty, and nothing is printed without a terminal."""
        child = self.spawn_lshell()
        child.sendline("clear")
        child.expect_exact("\033[H\033[2J")
        child.expect_exact(PROMPT)
        self.assertNotIn("\033", self.run_lshell("clear").stdout)

    def test_logout(self):
        """It ends the session, like exit."""
        self.assertNotIn("no\n", self.run_lshell("logout\necho no").stdout)

    def test_history_is_kept_when_the_terminal_is_closed(self):
        """At the prompt, and while a command runs."""
        for number, line in enumerate(("echo first", "cat")):
            with self.subTest(line=line):
                name = f".history{number}"
                child = self.spawn_lshell(config=self.config(history_file=f"'{name}'"))
                child.sendline("echo before")
                child.expect_exact(PROMPT)
                child.sendline(line)
                child.expect_exact(f"{line}\r\n")
                child.kill(signal.SIGHUP)
                child.expect(pexpect.EOF)
                child.close()
                self.assertEqual(child.signalstatus, signal.SIGHUP)
                with open(os.path.join(self.home, name), encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), f"echo before\n{line}\n")


class TestConfiguration(LshellTestCase):
    """The configuration changes while users work."""

    def test_user_section(self):
        """[user:NAME] applies after [NAME], as policy-show and harden-init say."""
        extra = f"""
            [{getuser()}]
            allowed : ['cat']
            [user:{getuser()}]
            allowed : + ['true']
            """
        config = self.config(extra=extra)
        output = self.run_lshell("echo no\ncat /dev/null\ntrue", config=config).stdout
        self.assertEqual(output.count("unknown syntax"), 1)

    def test_mistakes(self):
        """An open session keeps its policy until the file can be used again."""
        include = os.path.join(self.tempdir, "one.inc")
        options = {"global_options": f"include_dir : {self.tempdir}/*.inc"}
        path = self.config(**options)
        with open(path, encoding="utf-8") as handle:
            valid = handle.read()
        child = self.spawn_lshell(config=path)

        def ask(line):
            child.sendline(line)
            child.expect_exact(PROMPT)
            return child.before

        def change(content, included, stamp):
            for name, text in ((path, content), (include, included)):
                with open(name, "w", encoding="utf-8") as handle:
                    handle.write(text)
            os.utime(path, (stamp, stamp))

        for stamp, (content, included, message) in enumerate(
            (
                (valid + "garbage\n", "", "invalid config file"),
                (valid.replace("'true']", "'true'"), "", "Incomplete allowed"),
                ("", "", "missing [global] section"),
                (valid, "garbage\n", "invalid config file"),
            ),
            start=1,
        ):
            with self.subTest(content=content, included=included):
                change(content, included, stamp)
                output = ask("echo reached")
                self.assertIn(message, output)
                self.assertNotIn("Traceback", output)
                self.assertIn("\r\nreached\r\n", output)
                self.assertEqual(ask("echo again"), "echo again\r\nagain\r\n")
        os.unlink(path)
        self.assertEqual(ask("echo reached"), "echo reached\r\nreached\r\n")
        change(valid.replace("'echo', ", ""), "", 9)
        self.assertIn("unknown syntax: echo", ask("echo reached"))


if __name__ == "__main__":
    unittest.main()
