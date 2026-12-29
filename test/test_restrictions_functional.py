"""Sessions must not leave the restrictions of their configuration."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest

from lshell import utils, variables

TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LSHELL = f"{TOPDIR}/bin/lshell"

DEFAULT_OPTIONS = {
    "allowed": "['ls','echo','touch','mkdir','cat','export','grep']",
    "forbidden": "[';','&','|','`','>','<','$(','${']",
    "warning_counter": "20",
    "strict": "0",
}


class RestrictionTestCase(unittest.TestCase):
    """Run sessions with a home directory next to a forbidden one."""

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory(prefix="lshell-test-")
        self.addCleanup(tempdir.cleanup)
        self.tempdir = os.path.realpath(tempdir.name)
        self.home = os.path.join(self.tempdir, "home")
        self.secret = os.path.join(self.tempdir, "secret")
        os.mkdir(self.home)
        os.mkdir(self.secret)
        self.write(os.path.join(self.secret, "file"), "SECRET\n")

    @staticmethod
    def write(path, content, mode=0o644):
        """Create a file."""
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(path, mode)

    def run_lshell(self, commands, *arguments, env=None, **options):
        """Run command lines and return what the session prints."""
        config = os.path.join(self.tempdir, "lshell.conf")
        lines = ["[global]", f"logpath : {self.tempdir}", "loglevel : 4", "[default]"]
        values = dict(DEFAULT_OPTIONS, **options)
        lines += [f"{key} : {value}" for key, value in values.items()]
        self.write(config, "\n".join(lines) + "\n")
        inherited = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("SSH_", "LSHELL_"))
        }
        environment = dict(inherited, HOME=self.home, TERM="dumb", **(env or {}))
        return subprocess.run(
            [LSHELL, "--config", config, *arguments],
            input=f"{commands}\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            cwd=self.home,
            env=environment,
            timeout=30,
            check=False,
        ).stdout


class TestPaths(RestrictionTestCase):
    """The path policy applies to what the commands receive."""

    def test_words_that_bash_expands(self):
        """Every spelling of a forbidden file is refused."""
        os.symlink(self.secret, os.path.join(self.home, "link"))
        os.symlink(self.secret, os.path.join(self.home, ".hidden"))
        os.symlink(f"{self.secret}/file", os.path.join(self.home, "key"))
        for commands in (
            "cat ../secret/file",
            "mkdir '$X'\nX=a/b/c/d\ncat '$X/../../secret/file'",
            "mkdir x\ncat {x,a/b/c}/../../secret/file",
            "mkdir a\ncat a/$1../../secret/file",
            "cat $'\\x2e\\x2e/secret/file'",
            f"OLDPWD={self.secret}\ncat ~-/file",
            "cat link/file",
            "cat [^x]*/file",
            "cat [[:alpha:]]*/file",
            "export BASHOPTS=dotglob\ncat *idden/file",
            f"grep --file={self.secret}/file link",
            f"grep -hf{self.secret}/file own",
            "grep --file=key own",
            "grep -fkey own",
            "grep -hfkey own",
        ):
            with self.subTest(commands=commands):
                self.write(os.path.join(self.home, "own"), "SECRET\n")
                output = self.run_lshell(commands)
                self.assertNotIn("SECRET", output)
                self.assertIn("forbidden", output)
                for name in os.listdir(self.home):
                    path = os.path.join(self.home, name)
                    if os.path.isdir(path) and not os.path.islink(path):
                        shutil.rmtree(path)

    def test_value_that_names_a_variable(self):
        """bash must not expand it once more, after the check."""
        os.symlink(f"{self.secret}/file", os.path.join(self.home, "key"))
        output = self.run_lshell("export X=key\nexport A='$X'\ncat $A")
        self.assertNotIn("SECRET", output)
        self.assertIn("$X", output)

    def test_bare_name_of_a_link(self):
        """It does not look like a path, but it leads to one."""
        os.symlink(f"{self.secret}/file", os.path.join(self.home, "link"))
        os.symlink(self.secret, os.path.join(self.home, "folder"))
        self.assertNotIn("SECRET", self.run_lshell("cat link"))
        self.assertIn("forbidden path", self.run_lshell("ls folder"))
        self.assertIn("forbidden path", self.run_lshell("touch folder/new"))
        self.assertEqual(os.listdir(self.secret), ["file"])

    def test_redirections(self):
        """When they are allowed, their files follow the policy too."""
        for command in (f"cat <{self.secret}/file", f"echo x >{self.secret}/new"):
            with self.subTest(command=command):
                output = self.run_lshell(command, forbidden="[]")
                self.assertNotIn("SECRET", output)
                self.assertEqual(os.listdir(self.secret), ["file"])
        output = self.run_lshell("echo own text >f\ncat <f 2>/dev/null", forbidden="[]")
        self.assertIn("own text", output)

    def test_allowed_names_still_work(self):
        """Special characters inside the allowed directory are fine."""
        for name in ("plain", "with space", "$X", "{a,b}", "a*b", ".hidden"):
            self.write(os.path.join(self.home, name), f"content of {name}\n")
        for word, name in (
            ("plain", "plain"),
            ("pl*n", "plain"),
            ("{plain,.hidden}", "plain"),
            ("~/plain", "plain"),
            ("$HOME/plain", "plain"),
            ("'with space'", "with space"),
            ("with\\ space", "with space"),
            ("'$X'", "$X"),
            ("'{a,b}'", "{a,b}"),
            ("'a*b'", "a*b"),
        ):
            with self.subTest(word=word):
                self.assertIn(f"content of {name}\n", self.run_lshell(f"cat {word}"))

    def test_history_file(self):
        """A link in its place must not be read nor overwritten."""
        # Without a line break at the end, writing the same history changes the file.
        self.write(f"{self.secret}/file", "SECRET")
        os.symlink(f"{self.secret}/file", os.path.join(self.home, ".lhistory"))
        for commands in ("", "history"):
            with self.subTest(commands=commands):
                self.assertNotIn("SECRET", self.run_lshell(commands))
                with open(f"{self.secret}/file", encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), "SECRET")

    def test_environment_files(self):
        """Files of env_vars_files and source must not be read through a link."""
        self.write(f"{self.secret}/env", "export LEAK=SECRET\n")
        self.write(f"{self.home}/env", "export OWN=mine\n")
        os.symlink(f"{self.secret}/env", f"{self.home}/link")
        os.symlink(self.secret, f"{self.home}/folder")
        for name, refused in (("link", True), ("folder/env", True), ("env", False)):
            with self.subTest(name=name):
                output = self.run_lshell(
                    'echo "$LEAK $OWN"', env_vars_files=f"['{self.home}/{name}']"
                )
                self.assertNotIn("SECRET", output)
                self.assertEqual("link to a forbidden path" in output, refused)
                self.assertEqual("mine" in output, not refused)
        for command in (
            "source link",
            f"source {self.secret}/env",
            "export X=link\nsource '$X'",
        ):
            with self.subTest(command=command):
                output = self.run_lshell(f'{command}\necho "$LEAK"')
                self.assertNotIn("SECRET", output)
                self.assertIn("forbidden path", output)
        self.assertIn("is link", self.run_lshell('export X=link\necho "is $X"'))


class TestCommands(RestrictionTestCase):
    """Only allowed commands run."""

    PIPE = "[';','&','`','$(','${']"

    def program(self, name, content="#!/bin/sh\necho PROGRAM-RAN\n"):
        """Create a program that is not allowed."""
        path = os.path.join(self.home, name)
        self.write(path, content, stat.S_IRWXU)
        return path

    def test_builtins_of_lshell_in_a_pipeline(self):
        """bash has its own version, which can run any command."""
        program = self.program("program")
        self.write(os.path.join(self.home, "commands"), f"{program}\n")
        for command in (
            "echo | jobs -x ./program",
            "source commands | cat",
            "source ./commands | cat",
        ):
            with self.subTest(command=command):
                output = self.run_lshell(command, forbidden=self.PIPE)
                self.assertNotIn("PROGRAM-RAN", output)
                self.assertIn("not available here", output)
        output = self.run_lshell("echo $(source ./commands)", forbidden="[]")
        self.assertNotIn("PROGRAM-RAN", output)

    def test_variables_in_a_substitution(self):
        """They must not replace an allowed program."""
        self.program("ls")
        output = self.run_lshell(f"echo $(PATH={self.home} ls)", forbidden="[]")
        self.assertNotIn("PROGRAM-RAN", output)

    def test_functions_from_the_environment(self):
        """bash would run them in place of the allowed commands."""
        self.write(f"{self.home}/own", "own text\n")
        output = self.run_lshell("cat own", env={"BASH_FUNC_cat%%": "() { echo RAN; }"})
        self.assertIn("own text", output)
        self.assertNotIn("RAN", output)

    def test_protections_cannot_be_undone(self):
        """What lshell prepares in bash stays in place while the commands run."""
        conf = {"path_noexec": "", "allowed_shell_escape": ["env"]}
        library = dict(conf, path_noexec="/nonexistent.so")
        for stages, policy in (
            (["unset -f jobs; jobs -x echo CHANGED"], conf),
            (["LD_PRELOAD=; echo CHANGED"], library),
            (["env true", "LD_PRELOAD=; echo CHANGED"], library),
        ):
            with self.subTest(stages=stages):
                output = subprocess.run(
                    ["bash", "-c", utils._bash_script(stages, policy)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    universal_newlines=True,
                    check=False,
                ).stdout
                self.assertNotIn("CHANGED", output)

    def test_environment_does_not_carry_options(self):
        """LSHELL_ARGS used to add options to those of the administrator."""
        output = self.run_lshell("id", env={"LSHELL_ARGS": "['--allowed', '[\"id\"]']"})
        self.assertNotIn("uid=", output)

    def test_variables_that_lshell_or_bash_read(self):
        """Neither export nor an assignment can change them."""
        # "x" is an allowed path, so only the name of the variable can be refused.
        for name in (
            "HOME",
            "USER",
            "LOGNAME",
            "SHELL",
            "SSH_CLIENT",
            "LSHELL_ARGS",
            "PYTHONPATH",
            "BASHOPTS",
            "BASH_FUNC_ls",
        ):
            for command in (f"export {name}=x", f"{name}=x"):
                with self.subTest(command=command):
                    output = self.run_lshell(f'{command}\necho "value=${name}"')
                    self.assertNotIn("value=x", output)
                    self.assertIn("forbidden environment variable", output)
        for command in ("export OTHER=x", "OTHER=x"):
            with self.subTest(command=command):
                output = self.run_lshell(f'{command}\necho "value=$OTHER"')
                self.assertIn("value=x", output)

    def test_shell_variable(self):
        """A child lshell would not know that --config names another file."""
        self.assertIn("is /usr/bin/false", self.run_lshell('echo "it is $SHELL"'))

    def test_one_command_is_one_log_line(self):
        """A line break in a command must not add a line to the log."""
        self.run_lshell("", "-c", "ls\nFAKE", env={"SSH_CLIENT": "1 2 3"})
        logs = [name for name in os.listdir(self.tempdir) if name.endswith(".log")]
        self.assertTrue(logs)
        with open(os.path.join(self.tempdir, logs[0]), encoding="utf-8") as handle:
            lines = handle.read().split("\n")
        self.assertTrue(any("ls\\nFAKE" in line for line in lines))
        self.assertFalse(any(line.startswith("FAKE") for line in lines))


@unittest.skipUnless(
    any(os.path.exists(path) for path in variables.NOEXEC_LIBRARIES),
    "sudo_noexec.so is not installed",
)
class TestNoexec(RestrictionTestCase):
    """Allowed commands do not start other programs."""

    OPTIONS = {"allowed": "['env','echo','cat','awk']", "forbidden": "[]"}
    AWK = "awk 'BEGIN{system(\"id\")}'"

    def test_allowed_commands_cannot_start_programs(self):
        """The library must be used, on its own and in every kind of command."""
        for command in (
            "env id",
            self.AWK,
            f"echo | {self.AWK}",
            f"{self.AWK} | cat",
            f"echo $({self.AWK})",
            f"echo $(LD_PRELOAD= {self.AWK})",
        ):
            with self.subTest(command=command):
                self.assertNotIn("uid=", self.run_lshell(command, **self.OPTIONS))

    def test_ordinary_commands_work(self):
        """The library is not loaded in bash, which has to start the commands."""
        output = self.run_lshell("echo one | cat\nenv | cat", **self.OPTIONS)
        self.assertIn("one", output)
        self.assertIn("LD_PRELOAD=", output)

    def test_allowed_shell_escape(self):
        """It applies to the listed command only, not to the whole pipeline."""
        options = dict(self.OPTIONS, allowed_shell_escape="['env']")
        self.assertIn("uid=", self.run_lshell("env id", **options))
        self.assertIn("uid=", self.run_lshell("env id | cat", **options))
        self.assertNotIn("uid=", self.run_lshell(f"env true | {self.AWK}", **options))

    def test_library_that_does_nothing(self):
        """A file that is not a library must not be taken for protection."""
        self.run_lshell("echo", path_noexec="'/etc/passwd'")
        logs = [name for name in os.listdir(self.tempdir) if name.endswith(".log")]
        with open(os.path.join(self.tempdir, logs[0]), encoding="utf-8") as handle:
            self.assertIn("disabling incompatible noexec library", handle.read())


if __name__ == "__main__":
    unittest.main()
