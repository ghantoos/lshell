"""The value of a variable must stay data, like in a shell."""

import subprocess
import unittest

from test.support import LshellTestCase

VALUES = (
    "a|id",
    "a;id",
    "a&&id",
    "a||id",
    "a&id",
    "a>out",
    "a<in",
    "$(id)",
    "`id`",
    "$HOME",
    "${HOME}",
    "(id)",
    'say "hi there"',
    '"',
    "back\\slash",
    "#comment",
    "a #b",
    "a  b",
    "100%",
    "x=1",
)


class TestVariableValues(LshellTestCase):
    """Compare lshell with a POSIX shell."""

    LINES = ("echo $V", 'echo "$V"', "echo a$V", 'echo "a${V}b" $V', "echo '$V' $V | cat")

    def test_values_print_like_in_a_shell(self):
        """Values contain no operators, quotes or substitutions."""
        for executor in ("shellless", "bash_compat"):
            config = self.config(allowed="['cat', 'echo', 'id']", runtime_executor=executor)
            for value in VALUES:
                script = "\n".join(self.LINES)
                environment = self.environment(V=value)
                expected = subprocess.run(
                    ["bash", "-c", script],
                    env=environment,
                    cwd=self.home,
                    stdout=subprocess.PIPE,
                    text=True,
                    check=True,
                ).stdout.splitlines()
                with self.subTest(executor=executor, value=value):
                    output = self.run_lshell(script, config=config, env={"V": value}).stdout
                    printed = [
                        line.removeprefix("P:~$ ")
                        for line in output.splitlines()
                        if line.startswith("P:~$ ")
                    ]
                    self.assertEqual(printed, [*expected, ""], output)

    def test_assigned_values(self):
        """The same applies to variables set in the session, and to builtins."""
        for executor in ("shellless", "bash_compat"):
            config = self.config(
                allowed="['echo', 'export', 'id', 'ls']", runtime_executor=executor
            )
            for line, expected in (
                ("X='a|id'; echo $X", "a|id"),
                ("export X='a;id'; echo $X", "a;id"),
                ("X='a|id'; Y=$X; echo $Y", "a|id"),
                ("X=ec; Y=ho; $X$Y ok", "ok"),
                ("echo \\(id\\)", "(id)"),
                ("X='echo ok'; $X", "ok"),
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.run_lshell(line, config=config).stdout
                    self.assertIn(f"$ {expected}\n", output)

    def test_values_follow_the_path_policy(self):
        """Escaping a value must not hide a path."""
        for executor in ("shellless", "bash_compat"):
            config = self.config(runtime_executor=executor)
            for value in ("/etc/passwd", "a /etc/passwd", "/etc/pass*", "../../../etc/passwd"):
                with self.subTest(executor=executor, value=value):
                    output = self.run_lshell("cat $V", config=config, env={"V": value}).stdout
                    self.assertIn("lshell: forbidden path", output)

    def test_forbidden_characters_apply_to_values(self):
        """forbidden also covers what a variable contains."""
        config = self.config(forbidden="['|', '$(']")
        for value in ("a|id", "$(id)"):
            with self.subTest(value=value):
                output = self.run_lshell("echo $V", config=config, env={"V": value}).stdout
                self.assertIn("lshell: forbidden character", output)


if __name__ == "__main__":
    unittest.main()
