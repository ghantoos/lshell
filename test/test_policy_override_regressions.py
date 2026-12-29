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
        "GLOBIGNORE",
        "IFS",
        "PATH",
        "PS4",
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
        for name in ("FOO", "LPS1", "MY_HOME", "SSH_AUTH_SOCK"):
            with self.subTest(name=name):
                self.assertFalse(variables.is_forbidden_environment_variable(name))


class TestEnvironmentOfSessions(LshellTestCase):
    """The environment does not carry options."""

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
        self.conf = {"path": [f"{home}|", f"{home}/private|"]}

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
