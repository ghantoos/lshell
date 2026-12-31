"""policy-show must give the answer of a session."""

import os
import pwd
import subprocess

from test.support import LSHELL, LshellTestCase


class TestPolicyShowParity(LshellTestCase):
    """Compare both on the same configuration."""

    def decision(self, line, config):
        """Return whether policy-show allows the line, with its explanation."""
        result = subprocess.run(
            [LSHELL, "policy-show", "--config", config]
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

    def test_home_of_the_target_user(self):
        """It is the one of --user, not of the administrator who runs the command."""
        config = self.config(home_path=None, env_vars=None)
        entry = pwd.getpwnam("root" if os.geteuid() else "nobody")

        def check(user, line):
            result = subprocess.run(
                [LSHELL, "policy-show", "--config", config, "--user", user]
                + ["--command", line],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=20,
                cwd=self.home,
                env=self.environment(),
                check=False,
            )
            return result.returncode, result.stdout

        for path, status in ((entry.pw_dir, 0), ("~", 0), (self.home, 2)):
            with self.subTest(path=path):
                code, output = check(entry.pw_name, f"cat {path}/a.txt")
                self.assertEqual(code, status, output)
                self.assertNotIn("no user named", output)
        code, output = check("no-such-user", "cat /home/no-such-user/a.txt")
        self.assertEqual(code, 0, output)
        self.assertIn("no user named 'no-such-user'", output)
        self.assertEqual(check("no-such-user", f"cat {self.home}/a.txt")[0], 2)

    def test_values_of_variables(self):
        """Both read them, as in env_vars, before they check the line."""
        config = self.config(
            allowed="['cat', 'echo a']",
            forbidden="['|']",
            env_vars="{'C': 'cat', 'A': 'a', 'P': 'x|y', 'N': '/etc/hostname'}",
            home_path=f"'{self.home}'",
        )
        self.write("a", "text of the file\n")
        for line, reason in (
            ("$C a", None),
            ("echo $A", None),
            ("echo $C", "unknown syntax 'echo cat'"),
            ("cat $P", "forbidden character '|'"),
            ("cat $N", "forbidden path"),
            ("cat a$?", None),
        ):
            with self.subTest(line=line):
                allowed, text = self.decision(line, config)
                self.assertEqual(allowed, reason is None, text)
                self.assertIn(reason or "allowed by final policy", text)
                output = self.run_lshell(f"lshow {line}\n{line}", config=config).stdout
                shown = "ALLOWED" if allowed else "DENIED"
                self.assertIn(f"{shown}: ", output)
                self.assertEqual("lshell: " in output, not allowed, output)

    def test_comments(self):
        """They can contain anything, and the session goes on."""
        for comment in ("# it's", "# ${", "#x $(", "# `"):
            with self.subTest(comment=comment):
                output = self.run_lshell(f"lshow echo a {comment}\necho next").stdout
                self.assertIn("ALLOWED: echo a", output)
                self.assertIn("$ next\n", output)

    def test_lshow_in_a_session(self):
        """The command of the session gives the same answer."""
        output = self.run_lshell("lshow echo a > out\nlshow echo a").stdout
        self.assertIn("DENIED: unsupported shell syntax: redirection", output)
        self.assertIn("ALLOWED: echo a\n", output)
