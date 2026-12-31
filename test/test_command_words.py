"""The policy and bash find the same commands and arguments in a command line."""

import os
import unittest

from test.support import LshellTestCase

from lshell import bashwords
from lshell import policy
from lshell import sec

COMMANDS = "['cat', 'echo', 'ls', 'printf', 'read', 'sudo', 'test', 'true', 'unset']"
UNKNOWN = "unknown syntax"


class CommandWordsTestCase(LshellTestCase):
    """Run command lines in a home directory that contains one file."""

    def setUp(self):
        super().setUp()
        self.write("notes", "NOTES\n")

    def session(self, line, **options):
        """Run one or several lines and return the output."""
        values = {"allowed": COMMANDS, "sudo_commands": "['ls']", **options}
        return self.run_lshell(f"{line}\necho done", config=self.config(**values)).stdout

    def assert_refused(self, reasons, **options):
        """Check the message of every line, and that the session goes on."""
        for line, reason in reasons.items():
            with self.subTest(line=line):
                output = self.session(line, **options)
                self.assertIn(reason, output)
                self.assertIn("$ done", output)

    def assert_prints(self, cases, **options):
        """Check the output of every line."""
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertIn(f"$ {expected}\n", self.session(line, **options))


class TestSubstitutions(CommandWordsTestCase):
    """The commands of substitutions follow the policy at every level."""

    def test_nested_commands_are_checked(self):
        """A command that is not allowed is refused wherever it is."""
        lines = [
            "echo $(echo $(uname))",
            "echo $(echo `uname`)",
            "echo $(echo a; echo $(uname))",
            "echo `echo $(uname)`",
            'echo "$(echo "$(uname)")"',
            "cat <(uname)",
            "cat <(echo $(uname))",
            "echo $(cat <(uname))",
            "true; $(echo a) uname",
        ]
        for line in lines:
            with self.subTest(line=line):
                output = self.session(line)
                self.assertRegex(output, "forbidden|unknown syntax")
                self.assertNotIn("Linux", output)
                self.assertNotIn("Darwin", output)

    def test_allowed_commands_run(self):
        """Substitutions with allowed commands give their output."""
        self.assert_prints(
            {
                "echo $(echo a)": "a",
                "echo `echo a`": "a",
                "echo $(echo $(echo a))": "a",
                'echo "$(echo "$(echo "a  b")")"': "a  b",
                "echo $(echo a | cat; echo b)": "a b",
                "cat <(echo a)": "a",
                "echo '$(uname)'": "$(uname)",
                "echo \\$\\(uname\\)": "$(uname)",
                'echo $(echo ")")': ")",
            }
        )


class TestWords(CommandWordsTestCase):
    """Bash receives nothing more than commands and their arguments."""

    def test_other_syntax_is_refused(self):
        """Refuse the forms that evaluate their text again."""
        self.assert_refused(
            {
                "X=a; echo ${X@P}": UNKNOWN,
                "X=a; echo ${X[0]}": UNKNOWN,
                "X=a; echo ${X:Y}": UNKNOWN,
                "echo a {X}>out": UNKNOWN,
                "echo a >&'$X'": UNKNOWN,
                "echo a >& '$X'": UNKNOWN,
                "echo a >&${HOME}/out": UNKNOWN,
                "true | (echo a)": UNKNOWN,
            }
        )

    def test_usual_syntax(self):
        """The common forms of variables and redirections still work."""
        self.assert_prints(
            {
                "X=a; echo ${X} ${#X} ${X:-b} ${Y:-b}": "a 1 a b",
                "X=abc; echo ${X:1:1} ${X%c} ${X/b/d}": "b ab adc",
                "echo a 2>&1": "a",
                "echo a >&out; cat out": "a",
                "echo a 2>out | cat": "a",
                "echo 2 >out; cat out": "2",
                "echo a >out 2>&1; cat out": "a",
                "cat <notes": "NOTES",
                "X=1 echo a": "a",
                "echo {a,b}{1..2}": "a1 a2 b1 b2",
                "echo 'a;b' \"c&d\" e\\|f": "a;b c&d e|f",
                "echo a && echo b": "a\nb",
            }
        )

    def test_empty_command(self):
        """A command that expands to nothing does not end the session."""
        for line in ("$NONE ", "$NONE", "echo a; $NONE ", "X=1 $NONE "):
            with self.subTest(line=line):
                output = self.session(line)
                self.assertNotIn("Traceback", output)
                self.assertIn("$ done", output)

    def test_values_cannot_add_commands(self):
        """The value of a variable is no command."""
        for value in ("&& echo b", "; echo b", "| cat"):
            with self.subTest(value=value):
                line = f"X='{value}'\necho a $X"
                output = self.session(line, allowed_shell_escape="['echo']")
                self.assertIn(f"$ a {value}\n", output)
                self.assertIn("$ done", output)

    def test_encoding(self):
        """Bash reads the text as UTF-8 where another encoding would change its meaning."""
        options = {"allowed": "['echo', 'env', 'export', 'grep']"}
        for word, expected in (
            ("\u00e9", "POSIX"),
            ("\u00e9 '|'", "POSIX"),
            ("\u00e9\\|", "C.UTF-8"),
            ("'\u00e9{'", "C.UTF-8"),
            ("\u00e9`echo`", "C.UTF-8"),
        ):
            with self.subTest(word=word):
                line = f"export LC_ALL=POSIX\necho $(env | grep ^LC_ALL=) {word}"
                self.assertIn(f"$ LC_ALL={expected} \u00e9", self.session(line, **options))
        line = "echo $(export LC_ALL=POSIX; env | grep ^LC_ALL=) \u00e9\\|"
        self.assertNotIn("LC_ALL=POSIX", self.session(line, **options))

    def test_time_is_a_program(self):
        """The keyword of bash is not used."""
        self.write("bin/time", "#!/bin/sh\necho program\n", mode=0o755)
        environment = {"PATH": f"{self.home}/bin:{os.environ['PATH']}"}
        config = self.config(allowed="['echo', 'time']")
        for line in (
            "time uname",
            "echo a; $NONE time uname",
            "echo a && $NONE time uname",
            "echo a | time uname",
            "echo a | $NONE time uname",
        ):
            with self.subTest(line=line):
                output = self.run_lshell(line, config=config, env=environment).stdout
                self.assertIn("program\n", output)
                self.assertNotIn("real", output)
        output = self.run_lshell("echo $(time uname)", config=config, env=environment).stdout
        self.assertIn(UNKNOWN, output)


class TestBuiltins(CommandWordsTestCase):
    """Builtins of bash do not evaluate names of variables."""

    def test_names_with_brackets(self):
        """Refuse a[1] as the name of a variable."""
        self.assert_refused(
            {
                "read 'a[1]' <notes": "forbidden argument",
                "true | unset 'a[1]'": "forbidden argument",
                "true | read $(echo a)": "forbidden argument",
            }
        )

    def test_programs_replace_builtins(self):
        """printf and test are the programs of the system."""
        self.assert_prints(
            {
                "printf '%s-%s\\n' a b": "a-b",
                "test -f notes && echo file": "file",
            }
        )
        self.assertNotIn("set\n", self.session("test -v HOME && echo set"))


class TestCommandNames(CommandWordsTestCase):
    """An entry with arguments allows this command line only."""

    def test_entry_with_arguments(self):
        """The entry is not the name of a program."""
        options = {"allowed": "['echo', 'true', 'cat notes']"}
        self.assert_prints(
            {"cat notes": "NOTES", "echo $(cat notes)": "NOTES"}, **options
        )
        self.assert_refused(
            {
                'true && "cat notes"': UNKNOWN,
                "true | cat\\ notes": UNKNOWN,
                'echo $("cat notes")': UNKNOWN,
                "echo `true; cat\\ notes`": UNKNOWN,
            },
            **options,
        )

    def test_program_with_a_space(self):
        """The entry is written as in a command line."""
        path = self.write("my tool", "#!/bin/sh\necho tool\n", mode=0o755)
        entry = path.replace(" ", "\\\\ ")
        options = {"allowed": f"['echo', '{entry}']", "allowed_shell_escape": f"['{entry}']"}
        self.assert_prints({f"echo a; '{path}'": "a\ntool"}, **options)


class TestSudo(CommandWordsTestCase):
    """sudo_commands applies to the arguments that sudo receives."""

    def test_final_arguments(self):
        """Lists and empty words are taken into account."""
        lines = [
            "sudo cat notes",
            "X=1 sudo -u {root,cat} ls",
            "true | sudo -u {root,cat} ls",
            "true | sudo -u {,ls} notes",
            "true | sudo -u $@ ls notes",
            'true | sudo -u "$@" ls notes',
            "true | sudo $(echo ls)",
            "echo $(sudo -u {root,cat} ls)",
            "sudo -u root",
        ]
        self.assert_refused({line: "forbidden sudo command" for line in lines})

    def test_unit(self):
        """Return the refused word."""
        cases = {
            "sudo": None,
            "sudo ls": None,
            "sudo -u root ls": None,
            "ls": None,
            "": None,
            "sudo cat": "cat",
            "sudo -u ls": "",
            "sudo -u root cat ls": "cat",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(sec.refused_sudo_command(line.split(), ["ls"]), expected)


class TestPolicyShow(unittest.TestCase):
    """policy-show gives the same answers."""

    def test_decisions(self):
        """Compare with what sessions do."""
        rules = {
            "allowed": ["echo", "true", "sudo", "cat notes"],
            "forbidden": [],
            "sudo_commands": ["ls"],
            "path": ["", ""],
            "strict": 0,
        }
        cases = {
            "echo $(echo a)": True,
            "sudo -u root ls": True,
            "cat notes": True,
            "true | sudo -u {root,cat} ls": False,
            "true | 'cat notes'": False,
            "echo ${X@P}": False,
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                decision = policy.policy_command_decision(line, rules)
                self.assertEqual(decision["allowed"], expected, decision)


class TestSplitWords(unittest.TestCase):
    """The strict mode accepts one simple command."""

    def test_strict(self):
        """Separators and incomplete substitutions are errors."""
        for text in ("a; b", "a & b", "a | b", "a (b)", "a\nb", "a $(b", "a `b", "a x<(b)"):
            with self.subTest(text=text):
                with self.assertRaises(bashwords.UnexpectedSyntax):
                    bashwords.split_words(text, strict=True)
        words = bashwords.split_words("a 'b;c' 2>&1 >d", strict=True)
        self.assertEqual([word.text() for word in words], ["a", "b;c", "1", "d"])

    def test_substitutions(self):
        """Return the text of every substitution, but not of quoted ones."""
        cases = {
            "a $(b $(c)) `d` <(e)": ["b $(c)", "d", "e"],
            "a '$(b)' \\$(c \"$(d)\"": ["d"],
            'a $(b ")")': ['b ")"'],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(bashwords.substitutions(text), expected)


if __name__ == "__main__":
    unittest.main()
