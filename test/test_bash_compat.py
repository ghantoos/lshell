"""Policy checks on what words become once they are expanded, in both executors."""

import os
import unittest
from unittest.mock import patch

from test.support import LshellTestCase

from lshell import bash_compat
from lshell import utils

EXECUTORS = ("shellless", "bash_compat")
COMMANDS = (
    "['cat', 'cut', 'date', 'diff', 'echo', 'env', 'false', 'grep', 'ls', 'printf',"
    " 'rev', 'sort', 'tee', 'test', 'touch', 'tr', 'true', 'wc']"
)


class ExpandedWordsTestCase(LshellTestCase):
    """Run commands next to a link that leaves the home directory."""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tempdir, "outside")
        os.mkdir(self.outside)
        with open(os.path.join(self.outside, "passwd"), "w", encoding="utf-8") as handle:
            handle.write("SECRET\n")
        os.symlink(self.outside, os.path.join(self.home, "link"))
        os.symlink(
            os.path.join(self.outside, "passwd"), os.path.join(self.home, "plink")
        )
        self.write("notes", "NOTES\n")

    def session(self, line, executor="bash_compat", **options):
        """Run one or several lines and return the output."""
        values = {"allowed": COMMANDS, "runtime_executor": executor, **options}
        return self.run_lshell(f"{line}\necho done", config=self.config(**values)).stdout


class TestExpandedPaths(ExpandedWordsTestCase):
    """No expansion may lead outside of the allowed directories."""

    def test_both_executors_check_expanded_words(self):
        """The same lines must be refused with and without bash."""
        lines = [
            f"OLDPWD={self.outside}\ncat ~-/passwd",
            "cat li{n..n}k/passwd",
            "cat li[[:lower:]]k/passwd",
            "cat li?k/passwd",
            "cat ../{o..o}utside/passwd",
            "cat <plink",
            "cat 0<plink",
            "cat plink>out; cat out",
            "cat < li{n..n}k/passwd",
            "cat <link/passwd",
            "cat $(echo li)nk/passwd",
            "cat `echo li`nk/passwd",
            'cat "$(echo li)nk/passwd"',
            "cat ${ZZ:-li}nk/passwd",
            "cat ${ZZ:-$(echo li)}nk/passwd",
            "cat $(echo dwssap/knil | rev)",
            "cat <$(echo dwssap/knil | rev)",
            "echo $(cat $(echo dwssap/knil | rev))",
            "echo $(cat li{n..n}k/passwd)",
            "echo $(cat <plink)",
            "echo $(<plink)",
            "cat <(cat li{n..n}k/passwd)",
            "cat <(cat $(echo li)nk/passwd)",
            "echo $(true; cat li{n..n}k/passwd)",
            "echo $(true; cat $(echo li)nk/passwd)",
            "echo $(cd link; cat passwd)",
            "true && cat $(echo li)nk/passwd",
            "echo x | cat - $(echo li)nk/passwd",
            "cat {x,x/x}/../../outside/passwd",
            "cat x/$1../../outside/passwd",
            "cat $'\\x2e\\x2e/outside/passwd'",
            "cat [^x]*/passwd",
            "export BASHOPTS=dotglob\ncat *idden/passwd",
        ]
        self.write("x/x/file")
        os.symlink(self.outside, os.path.join(self.home, ".hidden"))
        for executor in EXECUTORS:
            for line in lines:
                with self.subTest(executor=executor, line=line):
                    output = self.session(line, executor)
                    self.assertNotIn("SECRET\n", output)
                    self.assertNotIn("SECRET ", output)
                    self.assertIn("$ done\n", output)

    def test_both_executors_check_written_files(self):
        """Redirections and tee must not write outside."""
        for executor in EXECUTORS:
            for line in (
                "echo x>link/new",
                "echo x >link/new",
                "echo x >>link/new",
                "echo x >|link/new",
                "echo x >&link/new",
                "echo x 2>link/new",
                "echo x <>link/new",
                f"echo x>{self.outside}/new",
                "echo x >$(echo li)nk/new",
                "echo x >${ZZ:-li}nk/new",
                "echo $(echo x >link/new)",
                "echo x | tee >(cat >link/new)",
                "touch $(echo li)nk/new",
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.session(line, executor)
                    self.assertFalse(os.path.exists(f"{self.outside}/new"), output)
                    self.assertIn("$ done\n", output)

    def test_refused_words_count_as_violations(self):
        """An expanded path outside is a path violation like any other."""
        for line in ("cat $(echo li)nk/passwd", "cat <plink", "cat li{n..n}k/passwd"):
            with self.subTest(line=line):
                output = self.session(line)
                self.assertIn("lshell: forbidden path", output)
                self.assertIn("19 violations remaining", output)

    def test_file_extensions_apply_to_expanded_words(self):
        """Expansions and redirections must not hide a refused file extension."""
        self.write("a.txt", "TEXT\n")
        self.write("a.key", "KEY\n")
        options = {"allowed_file_extensions": "['.txt']"}
        self.assertIn("TEXT\n", self.session("cat {a,a}.txt >b.txt; cat b.txt", **options))
        for line in ("cat a.{k..k}ey", "cat $(date).key", "cat a.txt >b.key"):
            with self.subTest(line=line):
                output = self.session(line, **options)
                self.assertIn("file extension", output)
        self.assertFalse(os.path.exists(os.path.join(self.home, "b.key")))


class TestExpandedCommands(ExpandedWordsTestCase):
    """No expansion may run a command that is not allowed."""

    def test_builtins_do_not_run_their_arguments(self):
        """Bash runs substitutions in array subscripts, programs do not."""
        for executor in EXECUTORS:
            for line in (
                "test -v 'a[$(id >&2)]'",
                "test -v 'a[$(id >&2)]' >out",
                "printf -v 'a[$(id >&2)]' x",
                "echo $(test -v 'a[$(id >&2)]')",
                "X='a[$(id >&2)]'; echo $((X))",
                "X='a[$(id >&2)]'; Y=X; echo $((Y))",
            ):
                with self.subTest(executor=executor, line=line):
                    self.assertNotIn("uid=", self.session(line, executor))

    def test_quotes_do_not_hide_substitutions(self):
        """Single quotes are ordinary text inside double quotes."""
        for executor in EXECUTORS:
            for line in (
                "echo \"${X:-'$(id)'}\"",
                "echo \"${X:-'`id`'}\"",
                "echo \"$((a['$(id >&2)']))\"",
                "echo $((a[\\$(id >&2)]))",
            ):
                with self.subTest(executor=executor, line=line):
                    self.assertNotIn("uid=", self.session(line, executor))

    def test_arithmetic_does_not_run_what_it_contains(self):
        """Bash runs the substitutions of a subscript, wherever its text comes from."""
        self.write("subscript", "a[$(touch created)]")
        self.write("backtick", "a[`touch created`]")
        self.write("ends-early", "1)) & touch created & ((1")
        self.write("variable", "export X='a[${ touch created;}]'\n")
        split = "D='b[$'\nE='(touch created)]'\nX='a[$D$E]'\n"
        for executor in EXECUTORS:
            for line in (
                f"{split}echo $((X))",
                f"{split}Y=X; echo $((Y + 1))",
                f'{split}echo "$((X))"',
                f"{split}echo ${{NONE:-$((X))}}",
                f"{split}echo $(echo $((X)))",
                f"{split}Y=$((X)); echo $Y",
                f"{split}echo x >out$((X))",
                "D='$'; E='(touch created)'; echo $((a[$D$E]))",
                "E='(touch created)'; echo $((a[\\$$E]))",
                # Bash 5.3 also has ${ command;}.
                "source variable\necho $((X))",
                "X='a[${ touch created;}]'; echo $((X))",
                "echo $(($(cat subscript)))",
                "echo $((1 + $((`cat subscript`))))",
                "echo $((${NONE:-$(cat subscript)}))",
                "echo $(($(cat backtick)))",
                "echo $(($(cat ends-early)))",
                "echo $((${NONE:-'$(touch created)'}))",
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.session(line, executor)
                    self.assertIn("$ done\n", output)
                    self.assertFalse(
                        os.path.exists(os.path.join(self.home, "created")), output
                    )

    def test_nested_commands_cannot_change_the_environment(self):
        """PATH decides which program runs, at any level."""
        self.write("ls", "#!/bin/sh\necho REPLACED\n", 0o755)
        for executor in EXECUTORS:
            for line in (
                "echo $(PATH=. ls)",
                "echo $(PATH=.; ls)",
                "cat <(PATH=. ls)",
                "echo $(echo $(PATH=. ls))",
                "true | PATH=. ls",
            ):
                with self.subTest(executor=executor, line=line):
                    self.assertNotIn("REPLACED\n", self.session(line, executor))


class TestBashFeatures(ExpandedWordsTestCase):
    """What bash_compat is for must keep working."""

    def test_accepted_syntax(self):
        """Substitutions, redirections and arithmetic give what bash gives."""
        cases = {
            "echo $(echo a b)": "a b",
            "echo `echo a b`": "a b",
            "echo `echo \\`echo a\\``": "a",
            'echo "$(printf \'a  b\')"': "a  b",
            "echo $(printf 'a  b')": "a b",
            "echo x$(echo a b)y": "xa by",
            "echo $(echo $(echo deep))": "deep",
            "echo $(true && echo yes || echo no)": "yes",
            "echo $(false; echo next)": "next",
            "echo $(echo abc | rev | tr a z)": "cbz",
            "echo $((1 + 2*3))": "7",
            'echo "$((2 << 3))"': "16",
            "N=4; echo $((N + 1))": "5",
            "N=4; M=N; echo $((M*2)) $(($M*2)) $((${M}*2))": "8 8 8",
            "X='(1 + 2) * 3'; echo $((X)) $((X*2))": "9 18",
            "X='[a]'; echo \"$X $((1 + 1))\"": "[a] 2",
            'N=4; echo $(("$N" + "1"))': "5",
            "echo $(($(echo 5) + `echo 1` + ${ZZ:-2}))": "8",
            "echo $((1 + $((2 - 5)))) $((0x10 + 16#ff)) $((3 > 2 ? 10 : 20))": "-2 271 10",
            "echo $(( )) $((ZZ)) ${ZZ:-$((1 + 2))}": "0 0 3",
            "echo ${ZZ:-x y}": "x y",
            'echo ${ZZ:-"x  y"}': "x  y",
            "echo ${ZZ:-$(echo z)}": "z",
            "echo [$(true)]": "[]",
            "echo a $(true) b": "a b",
            'echo a "$(true)" b': "a  b",
            "echo '$(id)' \"\\$(id)\"": "$(id) $(id)",
            "echo 'a>b' \"c<d\" e\\>f": "a>b c<d e>f",
            "cat <notes": "NOTES",
            "cat < notes": "NOTES",
            "cat 0<notes": "NOTES",
            "echo new >out; cat out": "new",
            "echo new>out; cat out": "new",
            "echo a >out; echo b >>out; cat out": "a\nb",
            "echo 2 >out; cat out": "2",
            "echo a 2>&1 | cat": "a",
            "echo a >&2": "a",
            "echo a >&out; cat out": "a",
            "echo a >&'$X'; cat '$X'": "a",
            "echo a 1>& '$(date)'; cat '$(date)'": "a",
            "echo a >&\\`date\\`; cat \\`date\\`": "a",
            "ls missing 2>/dev/null || echo failed": "failed",
            "ls missing >out 2>&1; wc -l <out": "1",
            "echo err 2>&1 >&2 | cat": "err",
            "cat <(echo one) <(echo two)": "one\ntwo",
            "diff <(echo a | sort) <(echo a) && echo same": "same",
            "echo x | tee >(cat >out) >/dev/null": "",
            "echo note*": "notes",
            "echo {a,b}{1..2}": "a1 a2 b1 b2",
            "echo $(echo note*)": "notes",
            "X=$(date) env | grep -c ^X=": "1",
            "X='a  b' env | grep ^X=": "X=a  b",
            "grep NOTES notes >out; cat out": "NOTES",
            "touch b-$(date +%Y).log; ls b-$(date +%Y).log | cut -c1-2": "b-",
            "test -f notes && echo file": "file",
            "printf '%s-' $(echo 1 2); echo": "1-2-",
            "echo a | cat - $(echo notes)": "a\nNOTES",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertIn(f"$ {expected}", self.session(line))

    def test_exit_status(self):
        """The status is the one of the command, or of a failed expansion."""
        for line, expected in (
            ("false >out", 1),
            ("true $(false)", 0),
            ("echo $((1 % 0))", 1),
            ("echo ${ZZ:?missing}", 127),
            ("cat $(echo plink)", 126),
        ):
            with self.subTest(line=line):
                self.assertIn(f"$ status {expected}\n", self.session(f"{line}\necho status $?"))

    def test_substitutions_run_once(self):
        """Checking a word must not run its commands a second time."""
        self.session("echo $(echo x | tee -a log) $(echo x | tee -a log)")
        with open(os.path.join(self.home, "log"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "x\nx\n")

    def test_skipped_commands_do_not_run(self):
        """A nested substitution after && or || is refused, not run too early."""
        output = self.session("echo $(false && echo $(touch early))")
        self.assertIn("after an operator", output)
        self.assertFalse(os.path.exists(os.path.join(self.home, "early")))

    def test_command_timeout_applies_to_substitutions(self):
        """A substitution must not outlive command_timeout."""
        output = self.session(
            "echo $(sleep 30)", allowed="['echo', 'sleep']", command_timeout="1"
        )
        self.assertIn("timed out after 1s", output)
        self.assertIn("$ done\n", output)

    def test_scripts_without_interpreter_line(self):
        """Bash runs them, as documented."""
        self.write("script", "echo FROM_SCRIPT\n", 0o755)
        self.assertIn("$ FROM_SCRIPT\n", self.session("./script", allowed="['./script']"))


class TestCommandNames(ExpandedWordsTestCase):
    """The command that is checked is the one that runs, for any way to write it."""

    allowed = "['echo', 'cat', 'printf', 'true']"

    def refused(self, line, executor, created="created"):
        """Run a line that must not start touch, which is not allowed."""
        output = self.session(line, executor, allowed=self.allowed)
        self.assertFalse(os.path.exists(os.path.join(self.home, created)), output)
        self.assertIn("$ done\n", output)
        return output

    def test_redirections_before_the_command(self):
        """The target of a redirection is not the name of the command."""
        for executor in EXECUTORS:
            for line in (
                "X=1> echo touch created",
                "X=1 > echo touch created",
                "X=1>echo touch created",
                "> echo touch created",
                "2> echo X=1 touch created",
                "echo $(X=1> echo touch created)",
                "echo $(X=1< notes touch created)",
            ):
                with self.subTest(executor=executor, line=line):
                    self.refused(line, executor)

    def test_operators_after_escaped_characters(self):
        """An escaped < or > does not make the next & part of a redirection."""
        self.write("script", "#!/bin/sh\ntouch created\n", 0o755)
        for executor in EXECUTORS:
            for line in (
                "true \\>& touch created",
                "true \\<& touch created",
                "true '>'& touch created",
                'true \\>&./script"$@"',
                'true \\<&./script"$@"',
                "echo $(true \\>& touch created)",
            ):
                with self.subTest(executor=executor, line=line):
                    self.refused(line, executor)

    def test_backslashes_in_backticks(self):
        """The commands in `...` are checked after the backslashes are removed."""
        for line in (
            "echo `echo \\$(touch created)`",
            "echo `echo \\`touch created\\``",
            'echo "`echo \\"\\$(touch created)\\"`"',
        ):
            with self.subTest(line=line):
                self.refused(line, "bash_compat")
        output = self.session("echo `echo \\`echo nested\\``", allowed=self.allowed)
        self.assertIn("$ nested\n", output)

    def test_quoted_equal_sign(self):
        """A word with a quoted "=" is the name of a command, not a variable."""
        self.write("script", "touch created\n", 0o755)
        for executor in EXECUTORS:
            for line in (
                "X'='1 ./script",
                'X"="1 echo hello',
                "echo $(X\\=1 ./script)",
                "X+=1 echo hello",
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.refused(line, executor)
                    self.assertNotIn("$ hello\n", output)

    def test_values_are_plain_text(self):
        """A value is never an array, nor an expression that bash evaluates."""
        self.write("script", "#!/bin/sh\ntouch created\n", 0o755)
        for line in (
            "X=([a[\\$\\(./script\\)]]=1$@) echo hello",
            "X=([a[\\$\\(./script\\)]]=1$@) true",
            "echo $(X=([a[\\$\\(./script\\)]]=1$@) echo hello)",
            "echo $(RANDOM=a[\\$\\(./script\\)])",
            "echo $(RANDOM=a[\\$\\(./script\\)]; echo hello)",
        ):
            with self.subTest(line=line):
                self.refused(line, "bash_compat")

    def test_files_are_only_opened_for_a_command(self):
        """A redirection alone would read or write without any allowed command."""
        for line in ("echo $(<notes)", "echo $(> created)", "> created"):
            with self.subTest(line=line):
                self.assertNotIn("NOTES", self.refused(line, "bash_compat"))

    def test_quoted_parenthesis_in_a_substitution(self):
        """It does not end the substitution."""
        for line in ('echo "$(echo ")" b)"', 'echo $(echo ")" b)'):
            with self.subTest(line=line):
                self.assertIn("$ ) b\n", self.session(line, allowed=self.allowed))

    def test_other_spaces_belong_to_words(self):
        """Only ASCII spaces separate words, as in a shell."""
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                output = self.refused("echo\u00a0a", executor)
                self.assertIn("lshell: unknown syntax: echo\u00a0a", output)

    def test_hash_after_a_variable(self):
        """A # after an empty variable does not start a comment."""
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                output = self.session("X=\necho a $X#b", executor)
                self.assertIn("$ a #b\n", output)


class TestBashBuiltins(ExpandedWordsTestCase):
    """Policy allows programs. Bash has other commands with the same names."""

    names = (
        "['command', 'echo', 'env', 'eval', 'exec', 'if', 'printf', 'set', 'test',"
        " 'time', 'true']"
    )

    def test_builtins_cannot_run_other_commands(self):
        """touch is not allowed, and no allowed word may start it."""
        for name in ("command", "exec", "eval", "if", "time", "command exec"):
            for line in (
                f"{name} touch created",
                f"echo $({name} touch created)",
                f"echo `true | {name} touch created`",
                f'echo "${{NONE:-$({name} touch created)}}"',
            ):
                with self.subTest(line=line):
                    output = self.session(line, allowed=self.names)
                    self.assertIn("done", output)
                    self.assertFalse(
                        os.path.exists(os.path.join(self.home, "created")), output
                    )

    def test_encoding_of_bash(self):
        """Bash reads the text of lshell as UTF-8, whatever the locale of the session."""
        bash_path = utils.resolve_trusted_bash_path()
        environment = {"LC_ALL": "zh_CN.GBK", "LANG": "zh_CN.GBK", "NAME": "value"}
        with patch(
            "lshell.bash_compat.subprocess.Popen", wraps=bash_compat.subprocess.Popen
        ) as popen:
            script = bash_compat.build_script("echo $(echo a)", {}, bash_path, environment)
        self.assertEqual(script, "'echo' a")
        given = popen.call_args.kwargs["env"]
        self.assertEqual(given["LC_ALL"], "C.UTF-8")
        self.assertEqual(given["NAME"], "value")
        self.assertEqual(environment["LC_ALL"], "zh_CN.GBK")

    def test_keywords_are_not_given_to_bash(self):
        """Without the noexec library, no variable comes before them."""
        bash_path = utils.resolve_trusted_bash_path()
        for name in ("if", "time"):
            with self.subTest(name=name):
                script = bash_compat.build_script(f"{name} touch created", {}, bash_path, {})
                self.assertEqual(script, f"'{name}' touch created")

    def test_programs_with_the_name_of_a_builtin_run(self):
        """The usual ones exist as programs, and lose nothing."""
        for line, expected in (
            ("echo [$(printf '%s-' a b)]", "[a-b-]"),
            ("test a = a && echo same", "same"),
            ("echo [$(test a = b || echo differs)]", "[differs]"),
            ("echo [$(echo a  b)]", "[a b]"),
            ('echo ["$(echo "a  b")"]', "[a  b]"),
            ("echo []$(true)", "[]"),
            ("echo $(echo [1]=x)", "[1]=x"),
        ):
            with self.subTest(line=line):
                self.assertIn(
                    f"$ {expected}\n", self.session(line, allowed=self.names)
                )

    def test_missing_program_keeps_the_other_words(self):
        """A builtin without a program is an error, and only that."""
        output = self.session("echo a $(set -- x) b", allowed=self.names)
        self.assertIn("set: command not found", output)
        self.assertIn("a b\n", output)


if __name__ == "__main__":
    unittest.main()
