"""help and lshow: what they list, and how."""

import io
import os
import re
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from test.support import LshellTestCase

from lshell import builtincmd, completion
from lshell.config import diagnostics

POLICY = {
    "allowed": ["ls", "echo", "sudo", *sorted(builtincmd.AVAILABLE_BY_DEFAULT)],
    "sudo_commands": ["ls", "id"],
    "aliases": {"ll": "ls -l"},
    "forbidden": [";", "&"],
    "path": [["/home/alice", "/srv"], []],
    "strict": 0,
    "warning_counter": 2,
}


class TestHelp(LshellTestCase):
    """help lists commands in two groups, and describes the built-in ones."""

    def test_two_groups(self):
        """Commands of the configuration come first."""
        output = self.run_lshell("help").stdout
        self.assertIn("Allowed commands\ncat  echo  ls  true\n\n", output)
        self.assertIn(
            "Built-in commands\n"
            "cd  clear  exit  fg  help  history  jobs  lshow  source\n\n",
            output,
        )

    def test_builtins_that_need_to_be_allowed(self):
        """They are only listed when the configuration has them."""
        config = self.config(allowed="['export', 'umask']")
        output = self.run_lshell("help", config=config).stdout
        self.assertIn("Allowed commands\nexport  ls  umask\n", output)

    def test_unsupported_builtins_are_not_listed(self):
        """bg is neither listed nor completed, but explains itself."""
        output = self.run_lshell("help\nbg\nhelp bg").stdout
        self.assertNotRegex(output, r"(?m)^(.*  )?bg(  |$)")
        self.assertIn("lshell: bg not supported\n", output)
        self.assertIn("bg: not supported\n", output)
        names = completion.completenames({"allowed": ["bg", "basename"]}, "b", "b")
        self.assertEqual(names, ["basename"])

    def test_one_command(self):
        """One line describes each built-in command."""
        output = self.run_lshell("help fg\necho status $?\n? cd jobs").stdout
        self.assertIn("$ fg [n]: bring a job to the foreground", output)
        self.assertIn("$ status 0\n", output)
        self.assertIn("$ cd [directory]: ", output)
        self.assertIn("\njobs: list", output)
        self.assertNotIn("Allowed commands", output)

    def test_other_commands(self):
        """help has nothing to say about programs."""
        output = self.run_lshell("help echo\necho status $?").stdout
        self.assertIn("lshell: help: echo: not a built-in command.", output)
        self.assertIn("$ status 1\n", output)

    def test_every_builtin_is_described(self):
        """A new built-in command needs a description, here and in the manual."""
        names = {*builtincmd.builtins_list, *builtincmd.OPTIONAL_BUILTINS} - {"ls"}
        self.assertEqual(names | {"?", "quit", "logout"}, set(builtincmd.BUILTIN_HELP))
        path = os.path.join(os.path.dirname(__file__), "..", "man", "lshell.1")
        with open(path, encoding="utf-8") as handle:
            section = handle.read().split(".SH BUILT-IN COMMANDS")[1].split(".SH ")[0]
        entries = ", ".join(re.findall(r"^\.I (.*)$", section, re.MULTILINE))
        documented = {entry.split()[0] for entry in entries.split(", ")}
        self.assertEqual(documented | {"bg"}, set(builtincmd.BUILTIN_HELP))
        self.assertIn(r"\fIbg\fR is not supported", section)


class TestLshow(unittest.TestCase):
    """lshow prints the policy of the user."""

    def view(self, columns=80, **changes):
        """Return the output for a policy."""
        with patch.dict(os.environ, {"COLUMNS": str(columns)}):
            with redirect_stdout(io.StringIO()) as output:
                diagnostics.print_user_view({**POLICY, **changes})
        return output.getvalue()

    def test_builtin_commands_are_not_listed(self):
        """They are always available. sudo has its own line."""
        output = self.view()
        self.assertIn("  Allowed                 : echo, ls\n", output)
        self.assertIn("  With sudo               : id, ls\n", output)
        self.assertIn("  Aliases                 : ll -> ls -l\n", output)

    def test_sudo_without_sudo_commands(self):
        """Then nothing else shows that sudo is allowed."""
        output = self.view(sudo_commands=[])
        self.assertIn(": echo, ls, sudo\n", output)
        self.assertIn("  With sudo               : none\n", output)

    def test_files(self):
        """One path per line, and denied paths only when there are some."""
        output = self.view()
        self.assertIn(f": /home/alice\n{' ' * 28}/srv\n", output)
        self.assertNotIn("Denied paths", output)
        self.assertIn("  Allowed file extensions : any\n", output)
        output = self.view(path=[["/srv"], ["/srv/x"]], allowed_file_extensions=[".log"])
        self.assertIn("  Denied paths            : /srv/x\n", output)
        self.assertIn("  Allowed file extensions : .log\n", output)

    def test_only_limits_that_are_set(self):
        """A limit of 0 does not apply, nor does a negative warning counter."""
        keys = ("command_timeout", "timer", "max_sessions_per_user")
        keys += ("max_background_jobs", "max_processes")
        output = self.view(**dict.fromkeys(keys, 0), warning_counter=-1)
        self.assertTrue(
            output.split("Restrictions\n")[1].startswith(
                "  Forbidden characters    : & ;\n\n"
            ),
            output,
        )
        output = self.view(**dict.fromkeys(keys, 7), strict=1)
        for row in (
            "Strict mode             : on",
            "Warnings remaining      : 2",
            "Command timeout         : 7s",
            "Session timeout         : 7s",
            "Max sessions            : 7",
            "Max background jobs     : 7",
            "Max processes           : 7",
        ):
            self.assertIn(f"  {row}\n", output)

    def test_lines_fit_the_terminal(self):
        """Names are never cut, not even at a hyphen."""
        names = [f"apt-get-{number}" for number in range(40)]
        for columns in (60, 80, 120):
            with self.subTest(columns=columns):
                output = self.view(columns=columns, allowed=names)
                rows = output.split("Files\n")[0]
                self.assertLessEqual(max(map(len, rows.splitlines())), columns)
                for name in names:
                    self.assertRegex(rows, rf"{name}(,|\n)")


class TestLshowCommand(LshellTestCase):
    """lshow COMMAND only prints the answer."""

    def test_answer(self):
        """One line, in both modes."""
        for strict in ("0", "1"):
            config = self.config(strict=strict, allowed="['echo a', 'cat']")
            for line, answer in (
                ("cat x", "ALLOWED: cat x"),
                ("cd", "ALLOWED: cd"),
                ("rm x", "DENIED: 'rm' is not an allowed command"),
                ("echo b", "DENIED: 'echo b' is not an allowed command"),
            ):
                with self.subTest(strict=strict, line=line):
                    output = self.run_lshell(f"lshow {line}", config=config).stdout
                    self.assertIn(f"$ {answer}\n", output)
                    self.assertNotIn("Restrictions", output)


if __name__ == "__main__":
    unittest.main()
