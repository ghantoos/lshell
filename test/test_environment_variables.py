"""Tests for the variables that users cannot set."""

import unittest

from test.support import LshellTestCase

from lshell import variables


class TestEnvironmentVariables(LshellTestCase):
    """Users cannot make the allowed programs load other code or files."""

    def test_names(self):
        """Those of libraries and interpreters are refused, but not the others."""
        for name in (
            "GCONV_PATH",
            "GIT_CONFIG_COUNT",
            "GIT_SSH_COMMAND",
            "JAVA_TOOL_OPTIONS",
            "LD_PRELOAD",
            "LUA_INIT",
            "NODE_OPTIONS",
            "OPENSSL_CONF",
            "PATH",
            "PERL5LIB",
            "PERL5OPT",
            "PERLLIB",
            "PYTHONPATH",
            "RUBYOPT",
            "TAR_OPTIONS",
            "TERMINFO",
        ):
            with self.subTest(name=name):
                self.assertTrue(variables.is_forbidden_environment_variable(name))
        for name in ("FOO", "LANG", "LPS1", "MY_HOME", "NODE_ENV", "SSH_AUTH_SOCK", "TERM"):
            with self.subTest(name=name):
                self.assertFalse(variables.is_forbidden_environment_variable(name))

    def test_every_way_to_set_them(self):
        """The rule is the same wherever a session can set a variable."""
        self.write("variables", "export OPENSSL_CONF=x\nexport KEPT=y\n")
        config = self.config(allowed="['echo', 'env', 'export', 'true']")
        for line in (
            "OPENSSL_CONF=x",
            "OPENSSL_CONF=x env",
            "true | PERL5LIB=x env",
            "export PERL5OPT=x",
            "source variables",
            "GIT_AUTHOR_NAME=x env",
            "export GIT_AUTHOR_NAME=x",
            "TAR_OPTIONS=x env",
            "export TAR_OPTIONS=x",
            "echo $(export GIT_AUTHOR_NAME=x; env)",
            'echo $(export "PERL5LIB=x"; env)',
            "echo $(export $(echo PERL5LIB=x); env)",
            "echo ${GIT_AUTHOR_NAME:=x} $(export GIT_AUTHOR_NAME; env)",
        ):
            with self.subTest(line=line):
                output = self.run_lshell(f"{line}\nenv", config=config).stdout
                names = "OPENSSL_CONF|PERL5LIB|PERL5OPT|GIT_AUTHOR_NAME|TAR_OPTIONS"
                self.assertNotRegex(output, rf"(?m)(^|\s)({names})=x\s")
                self.assertIn("HOME=", output)

    def test_env_vars_of_the_administrator(self):
        """The configuration can set them, and users cannot change them."""
        config = self.config(
            allowed="['echo', 'env', 'export', 'read']",
            env_vars="{'GIT_AUTHOR_NAME': 'Alice'}",
        )
        self.write("name", "Bob\n")
        for line in ("env", "echo $(read GIT_AUTHOR_NAME <name; env)"):
            with self.subTest(line=line):
                output = self.run_lshell(f"{line}\nenv", config=config).stdout
                self.assertIn("GIT_AUTHOR_NAME=Alice\n", output)
                self.assertNotIn("GIT_AUTHOR_NAME=Bob", output)

    def test_other_variables_in_substitutions(self):
        """export still works there."""
        config = self.config(allowed="['echo', 'env', 'export']")
        output = self.run_lshell("echo $(export KEPT=yes; env)", config=config).stdout
        self.assertIn(" KEPT=yes", output)


if __name__ == "__main__":
    unittest.main()
