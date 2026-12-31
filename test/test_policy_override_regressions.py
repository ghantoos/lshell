"""Regressions for ways a restricted user could replace or sidestep the policy."""

import os
import tempfile
import unittest
from unittest.mock import patch

from test.support import LshellTestCase

from lshell import builtincmd
from lshell import sec
from lshell import variables

TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class TestForbiddenEnvironment(unittest.TestCase):
    """Variables that change how a child lshell behaves cannot be set."""

    NAMES = (
        "HOME",
        "LOGNAME",
        "USER",
        "SHELL",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONUSERBASE",
        "LSHELL_ARGS",
        "LSHELL_SESSION_DIR",
        "SSH_CLIENT",
        "BASH_ENV",
        "BASHOPTS",
        "GIT_CONFIG_COUNT",
        "GIT_SSH_COMMAND",
        "GLOBIGNORE",
        "IFS",
        "INPUTRC",
        "PATH",
        "PS4",
        "JAVA_TOOL_OPTIONS",
        "LD_PRELOAD",
        "LUA_INIT",
        "NODE_OPTIONS",
        "OPENSSL_CONF",
        "OPENSSL_MODULES",
        "PERL5LIB",
        "PERL5OPT",
        "PERLLIB",
        "RUBYLIB",
        "RUBYOPT",
        "TAR_OPTIONS",
        "TERMINFO",
        "XDG_CONFIG_HOME",
    )

    def test_export_refuses_forbidden_variables(self):
        """export (and therefore source) rejects each name and leaves it unset."""
        for name in self.NAMES:
            with self.subTest(name=name), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    builtincmd.cmd_export(f"export {name}=x"), (1, name)
                )
                self.assertNotIn(name, os.environ)

    def test_ordinary_variables_are_still_allowed(self):
        """The guard does not block unrelated names."""
        for name in ("FOO", "LPS1", "MY_HOME", "SSH_AUTH_SOCK", "NODE_ENV", "TERM", "LANG"):
            with self.subTest(name=name):
                self.assertFalse(variables.is_forbidden_environment_variable(name))


class TestEnvironmentOfSessions(LshellTestCase):
    """The environment does not carry options."""

    def test_library_and_module_variables(self):
        """They are refused in every place where a session can set a variable."""
        self.write("variables", "export OPENSSL_CONF=x\nexport KEPT=y\n")
        lines = (
            "OPENSSL_CONF=x",
            "OPENSSL_CONF=x env",
            "true | PERL5LIB=x env",
            "export PERL5OPT=x",
            "source variables",
            "echo $(RUBYOPT=x env)",
            "GIT_AUTHOR_NAME=x env",
            "export GIT_AUTHOR_NAME=x",
            "TAR_OPTIONS=x env",
            "export TAR_OPTIONS=x",
        )
        names = (
            r"(?m)^(OPENSSL_CONF|PERL5LIB|PERL5OPT|RUBYOPT|GIT_AUTHOR_NAME|TAR_OPTIONS)="
        )
        for executor in ("shellless", "bash_compat"):
            config = self.config(
                allowed="['echo', 'env', 'export', 'true']", runtime_executor=executor
            )
            for line in lines:
                with self.subTest(executor=executor, line=line):
                    output = self.run_lshell(f"{line}\nenv", config=config).stdout
                    self.assertNotRegex(output, names)
                    self.assertIn("HOME=", output)

    def test_readline_settings_of_the_user(self):
        """Only the settings of the system are read: they can name other files."""
        included = self.write("included", "NAME=value\n")
        self.write(".inputrc", f"$include {included}\n")
        for variables_of_login in ({}, {"INPUTRC": included}):
            with self.subTest(environment=variables_of_login):
                output = self.run_lshell("echo hi", env=variables_of_login).stdout
                self.assertIn("hi", output)
                self.assertNotIn("NAME=value", output)

    def test_message_appears_once(self):
        """The refusal is one line on the terminal, whatever the log level is."""
        message = "lshell: forbidden environment variable: PERL5LIB"
        for executor in ("shellless", "bash_compat"):
            config = self.config(allowed="['env', 'export']", runtime_executor=executor)
            for level in ("0", "4"):
                for line in ("PERL5LIB=x", "PERL5LIB=x env", "export PERL5LIB=x"):
                    with self.subTest(executor=executor, level=level, line=line):
                        output = self.run_lshell(line, "--loglevel", level, config=config).stdout
                        self.assertEqual(output.count(message), 1, output)

    def test_env_vars_of_the_administrator(self):
        """The configuration can set the variables that users cannot."""
        for executor in ("shellless", "bash_compat"):
            with self.subTest(executor=executor):
                config = self.config(
                    allowed="['env']",
                    env_vars="{'GIT_AUTHOR_NAME': 'Alice'}",
                    runtime_executor=executor,
                )
                output = self.run_lshell("env", config=config).stdout
                self.assertIn("GIT_AUTHOR_NAME=Alice\n", output)

    def test_lshell_args_is_ignored(self):
        """It used to add options to those of the administrator."""
        options = "['--allowed', '[\"id\"]']"
        result = self.run_lshell("id\necho done", env={"LSHELL_ARGS": options})
        self.assertNotIn("uid=", result.stdout)
        self.assertIn("$ done\n", result.stdout)


class TestBarewordPathPolicy(unittest.TestCase):
    """Arguments naming existing entries are subject to the path policy."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(workdir.cleanup)
        root = os.path.realpath(workdir.name)
        home = os.path.join(root, "home")
        os.makedirs(os.path.join(home, "private"))
        with open(os.path.join(root, "secret"), "w", encoding="utf-8") as handle:
            handle.write("secret")
        os.symlink(os.path.join(root, "secret"), os.path.join(home, "link"))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(home)
        self.conf = {"path": [[home], [f"{home}/private"]]}

    def _denied(self, line):
        return sec.check_path(line, self.conf, completion=1)[0] == 1

    def test_bare_names_resolving_outside_the_policy_are_denied(self):
        """Symlinks and denied subdirectories are checked for any command."""
        for line in (
            "cat link",
            "od -c link",
            "ls private",
            "grep -f link x",
            "grep -flink x",
            "wc --files0-from=link",
            "dd if=link",
        ):
            with self.subTest(line=line):
                self.assertTrue(self._denied(line))

    def test_ordinary_arguments_are_still_allowed(self):
        """Words, options, delimiters and grep patterns are not treated as paths."""
        for line in (
            "echo hello",
            "ls -la",
            "cut -d/ -f1",
            "sort --field-separator=/",
            "grep link x",
        ):
            with self.subTest(line=line):
                self.assertFalse(self._denied(line))


if __name__ == "__main__":
    unittest.main()
