"""Tests for word expansion and launch failures in the shellless executor."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import MagicMock, patch

from lshell import utils
from lshell import word_expansion
from lshell.engine import authorizer

TOPDIR = os.path.realpath(f"{os.path.dirname(os.path.realpath(__file__))}/../")
CONFIG = f"{TOPDIR}/test/testfiles/test.conf"


class WordExpansionTestCase(unittest.TestCase):
    """Run every test from a temporary directory with known files."""

    files = ("a.txt", "b.txt", "c.log", "with space.txt", ".hidden.txt")

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.workdir = os.path.realpath(tempdir.name)
        previous_dir = os.getcwd()
        self.addCleanup(os.chdir, previous_dir)
        os.chdir(self.workdir)
        for name in self.files:
            self.write(name, name)

        environ = patch.dict(os.environ, {"HOME": self.workdir})
        environ.start()
        self.addCleanup(environ.stop)

    def write(self, name, content, mode=0o644):
        """Create one file in the working directory."""
        with open(name, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(name, mode)

    def argv(self, line):
        """Return the expanded argv for one stage."""
        return word_expansion.expand_stage(line).argv


class TestWordExpansion(WordExpansionTestCase):
    """Expansion semantics, independent from policy."""

    def test_wildcards_expand_to_sorted_matches(self):
        """Unquoted wildcards expand and skip hidden files."""
        self.assertEqual(
            self.argv("ls *.txt"), ["ls", "a.txt", "b.txt", "with space.txt"]
        )
        self.assertEqual(self.argv("ls ?.log"), ["ls", "c.log"])
        self.assertEqual(self.argv("ls [ab].txt"), ["ls", "a.txt", "b.txt"])

    def test_negated_brackets_never_select_the_excluded_files(self):
        """[^a] must mean 'not a', as in a shell."""
        self.assertEqual(self.argv("rm [^a].*"), ["rm", "b.txt", "c.log"])
        self.assertEqual(self.argv("rm [!a].*"), ["rm", "b.txt", "c.log"])

    def test_unsupported_classes_stay_literal(self):
        """Classes Python's glob would misread are not expanded."""
        for word in ("[[:punct:]].txt", "[[.a.]].txt", "[[:alpha]].txt"):
            with self.subTest(word=word):
                self.assertEqual(self.argv(f"rm {word}"), ["rm", word])

    def test_quoted_patterns_stay_literal(self):
        """Quotes and backslashes disable expansion."""
        for word in ("'*.txt'", '"*.txt"', "\\*.txt"):
            with self.subTest(word=word):
                self.assertEqual(self.argv(f"ls {word}"), ["ls", "*.txt"])
        self.assertEqual(self.argv("ls '~' \\~"), ["ls", "~", "~"])

    def test_unmatched_pattern_is_passed_through(self):
        """A pattern without match is kept as typed."""
        self.assertEqual(self.argv("ls *.none"), ["ls", "*.none"])

    def test_tilde_expands_only_at_word_start(self):
        """~ and ~/path expand to HOME."""
        self.assertEqual(
            self.argv("ls ~ ~/a.txt x~"),
            ["ls", self.workdir, f"{self.workdir}/a.txt", "x~"],
        )

    def test_braces_expand(self):
        """Comma lists expand; find-style {} stays literal."""
        self.assertEqual(self.argv("echo {a,b}.txt {}"), ["echo", "a.txt", "b.txt", "{}"])

    def test_empty_words(self):
        """Quoted empty words are kept, empty expansions are dropped."""
        self.assertEqual(self.argv("echo '' ${LSHELL_UNSET} \"\""), ["echo", "", ""])

    def test_matches_bash(self):
        """Expansion must agree with bash for the supported syntax."""
        bash = utils.resolve_trusted_bash_path()
        if not bash:
            self.skipTest("bash is not available")

        os.mkdir("dir")
        self.write("dir/d.txt", "d")
        words = [
            "*", "*.txt", ".*.txt", "*/", "*/*.txt", "./*.txt", "**", "[a-b]*",
            "[!a]*", "[^a]*", "[]a]*", '"a"*', "a'*'", '"["ab].txt', "~", "~/*.log",
            '"~"', "~/'a b'", "{a,b}", "{a,b}.txt", "{a,{b,c}}*", "'{a,b}'", "{a}",
            "{a,b", "a{,.txt}", "{~,x}", "${V}", '"${V}"', "x${V}y", "${G}", '"${G}"',
            "${B}", "${T}", "${Q}", '"\\${V}"', "\\${V}", '"a\\b"', '"a\\"b"',
            "${E}", '"${E}"', "x${E}", "${V:-z}", "${E:-z}", "--opt=*.txt",
            "[[:lower:]].txt", "[![:upper:]]*", "[_[:digit:]]*", "[:lower:]", "[:upper:]",
            "f{1..3}", "{3..1}", "{01..10..3}", "{-1..1}", "{a..e..2}", "{c..a}", "{2..2}",
            "{a,{1..2}}", "'{1..3}'", "{1..a}", "{1..}", '{1.."3"}', "{09..11}",
            "a=~/x", "a=x:~/y:~", 'a="~"', "a=x~", "a-b=~", '"a"=~', "a=b=~", "--o=~/x",
        ]  # fmt: skip
        values = {
            "V": "one  two", "G": "*.txt", "B": "{a,b}", "T": "~", "Q": "a'b\"c", "E": "",
        }  # fmt: skip
        with patch.dict(os.environ, {**values, "LC_ALL": "C"}):
            for word in words:
                with self.subTest(word=word):
                    expected = subprocess.run(
                        [bash, "-c", f"printf '%s\\0' {word}"],
                        capture_output=True,
                        check=True,
                    ).stdout.decode()
                    actual = "".join(f"{arg}\0" for arg in self.argv(f"x {word}")[1:])
                    self.assertEqual(actual or "\0", expected)


class TestExpansionCannotBypassPolicy(WordExpansionTestCase):
    """Expansion happens after authorization, so it must not widen it."""

    def test_assignment_value_cannot_become_the_command(self):
        """A=${X} must not be re-split into a different command."""
        with patch.dict(os.environ, {"X": "1 whoami"}):
            stage = word_expansion.expand_stage("A=${X} echo ok")
        self.assertEqual(stage.argv, ["echo", "ok"])
        self.assertEqual(stage.assignments, [("A", "1 whoami")])

    def test_spaces_inside_parameter_default_do_not_shift_the_command(self):
        """The command word must be the one seen by the authorizer."""
        line = "A=${X:- echo } whoami"
        self.assertEqual(utils._parse_command(line)[0], "whoami")
        self.assertEqual(self.argv(line)[0], "whoami")

    def test_command_word_is_never_expanded(self):
        """Variables, wildcards and tildes stay literal in command position."""
        with patch.dict(os.environ, {"X": "whoami"}):
            for word in ("${X}", "*", "~/a.txt", "{whoami,x}"):
                with self.subTest(word=word):
                    self.assertEqual(self.argv(f"{word} arg")[0], word)

    def test_sudo_arguments_never_fan_out(self):
        """File names or variables must not add words to a sudo command line."""
        self.write("root", "")
        self.write("sh", "")
        with patch.dict(os.environ, {"X": "root sh"}):
            for word, expected in (("*", "*"), ("${X}", "root sh"), ("{root,sh}", "{root,sh}")):
                with self.subTest(word=word):
                    self.assertEqual(
                        self.argv(f"sudo -u {word} ls"), ["sudo", "-u", expected, "ls"]
                    )

    def test_final_sudo_arguments_are_checked(self):
        """The executor accepts the same sudo commands as the authorizer."""
        conf = {"sudo_commands": ["ls"], "path": [[], []]}
        for line, accepted in (
            ("sudo", True),
            ("sudo ls -l", True),
            ("sudo -u root ls", True),
            ("sudo touch a", False),
            ("sudo -u root touch a", False),
            ("sudo -u root", False),
            ("sudo -n ls", False),
            ("sudo ls\u00a0a", False),
            ("sudo )", False),
            ("sudo ls)", False),
        ):
            with self.subTest(line=line):
                violation = word_expansion.policy_violation(
                    word_expansion.expand_stage(line), conf
                )
                self.assertEqual(violation is None, accepted)
                decision = authorizer.authorize_line(
                    line, {**conf, "allowed": ["sudo"], "forbidden": []}
                )
                self.assertEqual(decision.allowed, accepted)

    def test_bash_compat_never_hands_sudo_to_bash(self):
        """bash must not expand sudo operands, in pipelines or when nested."""
        self.write("root", "")
        self.write("sh", "")
        self.write(
            "sudo", f"#!{sys.executable}\nimport sys\nprint('SUDO', sys.argv[1:])\n", 0o755
        )
        conf = {"runtime_executor": "bash_compat", "sudo_commands": ["ls"]}
        path = f"{self.workdir}:{os.environ['PATH']}"
        real_popen = subprocess.Popen
        lines = {
            "sudo -u * ls": 0,
            "A=1 sudo -u * ls": 0,
            "echo x | sudo -u * ls": 0,
            "echo $(sudo -u * ls)": 126,
            'echo "`sudo -u * ls`"': 126,
            "echo $(echo $(true; sudo -u * ls))": 126,
            "cat <(sudo -u * ls)": 126,
            "echo ${X:-$(sudo -u * ls)}": 126,
        }
        for line, expected in lines.items():
            with (
                self.subTest(line=line),
                patch.dict(os.environ, {"PATH": path}),
                patch("lshell.utils.subprocess.Popen", side_effect=real_popen) as popen,
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(utils.exec_cmd(line, conf=conf), expected)
                started = [call.args[0] for call in popen.call_args_list]
                self.assertFalse([argv for argv in started if "-c" in argv])
                if expected == 0:
                    self.assertEqual(started[-1], ["sudo", "-u", "*", "ls"])

    def _run(self, line, conf):
        settings = {
            "logpath": MagicMock(),
            "warning_counter": 2,
            "strict": 0,
            "path": [[], []],
            **conf,
        }
        stderr = io.StringIO()
        with (
            patch("lshell.utils.subprocess.Popen") as popen,
            patch("lshell.utils.audit.log_command_event") as audit_event,
            redirect_stderr(stderr),
        ):
            ret = utils.exec_cmd(line, conf=settings)
        popen.assert_not_called()
        self.assertFalse(audit_event.call_args.kwargs["allowed"])
        self.assertEqual(settings["warning_counter"], 1)
        return ret

    def test_split_value_is_checked_against_path_acl(self):
        """A path hidden behind a space in a variable must be denied."""
        with patch.dict(os.environ, {"X": "a.txt /etc/hosts"}):
            ret = self._run("cat ${X}", {"path": [[self.workdir], []]})
        self.assertEqual(ret, 126)

    def test_wildcard_symlink_is_checked_against_path_acl(self):
        """Matches are resolved before the path check."""
        os.symlink("/etc/hosts", "link.txt")
        ret = self._run("cat *.txt", {"path": [[self.workdir], []]})
        self.assertEqual(ret, 126)

    def test_split_value_is_checked_against_file_extensions(self):
        """A forbidden extension hidden in a variable must be denied."""
        with patch.dict(os.environ, {"X": "c.log b"}):
            ret = self._run("cat ${X}.txt", {"allowed_file_extensions": [".txt"]})
        self.assertEqual(ret, 126)


class TestShelllessSession(WordExpansionTestCase):
    """End-to-end behavior through the lshell command line."""

    def run_session(self, commands, *options):
        """Feed commands to a real lshell process."""
        return subprocess.run(
            [
                sys.executable,
                f"{TOPDIR}/bin/lshell",
                "--config",
                CONFIG,
                "--forbidden",
                "[]",
                "--home_path",
                self.workdir,
                "--env_vars",
                str({"HOME": self.workdir}),
                *options,
            ],
            input="\n".join(commands) + "\n",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env={**os.environ, "PYTHONPATH": TOPDIR},
        )

    def test_script_without_shebang_does_not_end_the_session(self):
        """An ENOEXEC failure is reported and the session continues."""
        self.write("script.sh", "echo ran\n", mode=0o755)
        result = self.run_session(
            ["./script.sh", "echo $?", "echo STILL_ALIVE"],
            "--allowed",
            "+['./script.sh']",
        )
        output = result.stdout + result.stderr
        self.assertNotIn("Traceback", output)
        self.assertIn('cannot execute "./script.sh"', output)
        self.assertIn("126", result.stdout)
        self.assertIn("STILL_ALIVE", output)

    def test_wildcard_and_tilde_reach_the_command_expanded(self):
        """echo *.log and echo ~ work in the default executor."""
        result = self.run_session(["echo *.log", "echo ~", "echo '*.log'"])
        self.assertIn("c.log", result.stdout)
        self.assertIn(self.workdir, result.stdout)
        self.assertIn("*.log", result.stdout)

    def test_pipe_after_sudo_is_not_passed_to_the_sudo_command(self):
        """Issue #287: 'sudo dmesg | less' must pipe sudo's output into less."""
        self.write(
            "sudo", f"#!{sys.executable}\nimport sys\nprint('ARGS', sys.argv[1:])\n", 0o755
        )
        self.write(
            "less",
            f"#!{sys.executable}\nimport sys\nprint('LESS got', sys.stdin.read())\n",
            0o755,
        )
        self.write("dmesg", "#!/bin/sh\n", 0o755)
        for mode in ("shellless", "bash_compat"):
            with (
                self.subTest(mode=mode),
                patch.dict(os.environ, {"PATH": f"{self.workdir}:{os.environ['PATH']}"}),
            ):
                result = self.run_session(
                    ["sudo  dmesg | less"],
                    "--allowed",
                    "+['dmesg','less']",
                    "--sudo_commands",
                    "['dmesg']",
                    "--runtime_executor",
                    mode,
                )
                self.assertIn("LESS got ARGS ['dmesg']", result.stdout)

    def test_scp_download_expands_remote_wildcard(self):
        """scp host:*.txt runs 'scp -f *.txt' on the server."""
        self.write(
            "scp", f"#!{sys.executable}\nimport sys\nprint('ARGS', sys.argv[1:])\n", 0o755
        )
        with patch.dict(
            os.environ,
            {
                "SSH_CLIENT": "192.0.2.1 1 22",
                "PATH": f"{self.workdir}:{os.environ['PATH']}",
            },
        ):
            result = self.run_session([], "--scp", "1", "-c", "scp -f ?.txt ~/c.log")
        self.assertIn(
            f"ARGS ['-f', 'a.txt', 'b.txt', '{self.workdir}/c.log']", result.stdout
        )


if __name__ == "__main__":
    unittest.main()
