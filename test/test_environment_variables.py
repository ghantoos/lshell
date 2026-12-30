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
        ):
            with self.subTest(line=line):
                output = self.run_lshell(f"{line}\nenv", config=config).stdout
                self.assertNotRegex(output, r"(?m)^(OPENSSL_CONF|PERL5LIB|PERL5OPT)=")
                self.assertIn("HOME=", output)


if __name__ == "__main__":
    unittest.main()
