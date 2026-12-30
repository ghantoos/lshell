"""policy-show must give the answer of a session."""

import subprocess

from test.support import LSHELL, LshellTestCase


class TestPolicyShowParity(LshellTestCase):
    """Compare both on the same configuration."""

    def decision(self, line, config):
        """Return whether policy-show allows the line, with its explanation."""
        result = subprocess.run(
            [LSHELL, "policy-show", "--config", config, "--user", "nobody"]
            + ["--command", line],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=20,
            cwd=self.home,
            env=self.environment(),
            check=False,
        )
        text = next(row for row in result.stdout.splitlines() if "Decision " in row)
        self.assertEqual("ALLOW" in text, result.returncode == 0, result.stdout)
        return result.returncode == 0, text

    def check(self, executor, lines):
        """Check each line against (allowed, part of the explanation)."""
        config = self.config(
            allowed="['cat', 'echo', 'export', 'sudo']",
            sudo_commands="['ls']",
            home_path=f"'{self.home}'",
            runtime_executor=executor,
        )
        for line, reason in lines:
            with self.subTest(executor=executor, line=line):
                allowed, text = self.decision(line, config)
                self.assertEqual(allowed, reason is None, text)
                self.assertIn(reason or "allowed by final policy", text)
                output = self.run_lshell(line, config=config).stdout
                refused = "lshell: " in output.replace("lshell: command not", "")
                self.assertEqual(refused, not allowed, output)

    def test_shellless(self):
        """Syntax that only bash has is refused by both."""
        self.check(
            "shellless",
            [
                ("echo a > out", "redirection operators"),
                ("echo a && cat < out", "redirection operators"),
                ("echo $(echo x)", "command substitution"),
                ("echo a | cat `echo x`", "backtick"),
                ("cat <(echo x)", "process substitution"),
                ("echo $((1+1))", "arithmetic expansion"),
                ("echo $1", "special parameter $1"),
                ("echo {1..300}", "more than 256 words"),
                ("LD_PRELOAD=x echo hi", "environment variable assignment 'LD_PRELOAD'"),
                ("export HOME=/", "environment variable assignment 'HOME'"),
                ("export A=1", None),
                ("A=1 echo hi", None),
                ("echo '$(x) > $1' {1..3} $?", None),
                ("echo a | cat && echo ${HOME}", None),
            ],
        )

    def test_bash_compat(self):
        """The same syntax works, except with sudo."""
        self.check(
            "bash_compat",
            [
                ("echo a > out", None),
                ("echo $(echo x) `echo y` $((1+1)) $1", None),
                ("echo {1..300}", "more than 256 words"),
                ("echo $(LD_PRELOAD=x echo hi)", "assignment 'LD_PRELOAD'"),
                ("echo a; sudo ls > out", "redirection operators"),
            ],
        )

    def test_quoted_names_that_look_like_variables(self):
        """The words that a command receives are checked as well."""
        self.write("$X/a.txt")
        self.check(
            "shellless",
            [("cat '$X/a.txt'", None), ("cat '$X/../../other'", "forbidden path")],
        )

    def test_lshow_in_a_session(self):
        """The command of the session gives the same answer."""
        output = self.run_lshell("lshow echo a > out\nlshow echo a").stdout
        self.assertIn("DENIED: unsupported shell syntax: redirection", output)
        self.assertIn("ALLOWED: echo a\n", output)
