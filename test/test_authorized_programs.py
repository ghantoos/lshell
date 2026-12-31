"""The programs that start must be the ones that the policy allowed."""

import os
import random

from test.support import LshellTestCase

from lshell import lexer

# Pieces of command lines. The names of the programs are "ok" and "bad".
COMMON = [
    " ", " ", " ", "ok ", "ok", "bad ", "bad", "X=1 ", "Y=", "echo ", "\\", "'", "\"",
    "$A", "$B", "$E", "$NONE", "#", "~", "*", "[a-z]", "{ok,bad}", "(", ")", "=", ":",
    "-", "!", "\u00a0", "/", "../", "/etc/", "$?", ",", "a",
]
SYNTAX = [
    "$(", ")", "`", "$((", "))", "<(", ">", "<", ">>", ">&", "&>", "<>", "2>&1", "${A}",
    "${E:-bad}", "${A:+", "}", "|", "||", "&&", ";", "X=(", "Z[0]=", "+=", "\\$", "\\)",
    "$@", "$-", "/dev/null", "ok>", "[[", "{ ",
]
SUDO = ["sudo ", "sudo ", "ls", "ls ", "-u ", "root ", "-i", "-s ", " | ", " && ", "; "]
LINES = 400


class TestAuthorizedPrograms(LshellTestCase):
    """Run many generated command lines, and record which programs start."""

    def setUp(self):
        super().setUp()
        self.record = os.path.join(self.tempdir, "record")
        self.programs = os.path.join(self.tempdir, "bin")
        for name in ("ok", "bad", "sudo"):
            # One line for each start: its name and its arguments, each in brackets. It is
            # written at once, because the programs of a pipeline start together.
            script = (
                f"#!/bin/sh\nline=$(printf '[%s]' {name} \"$@\")\n"
                f"printf '%s\\n' \"$line\" >> {self.record}\n"
            )
            self.write(f"{self.programs}/{name}", script, mode=0o755)
        self.write("a", "bad\n")
        self.write("dir/bad.txt", "bad\n")

    def lines(self, pieces, starts, seed=12):
        """Generate complete command lines, always the same ones for a seed."""
        choice = random.Random(seed).choice
        lines = []
        while len(lines) < LINES:
            line = choice(starts) + "".join(choice(pieces) for _ in range(choice(range(2, 9))))
            if not lexer.continuation(line):
                lines.append(line)
        return lines

    def started(self, lines, **options):
        """Return the programs that a session starts, each with its arguments."""
        config = self.config(
            allowed="['ok', 'echo']",
            warning_counter="-1",
            home_path=f"'{self.home}'",
            env_path=f"'{self.programs}'",
            env_vars="{'A': 'ok bad', 'B': '-u root', 'E': ''}",
            **options,
        )
        result = self.run_lshell("\n".join([*lines, "ok last"]), config=config, timeout=60)
        self.assertNotIn("Traceback", result.stdout)
        with open(self.record, encoding="utf-8") as handle:
            started = [line.strip("[]\n").split("][") for line in handle]
        self.assertIn(["ok", "last"], started)
        self.assertGreater(len(started), 20)
        return started

    def check_arguments(self, arguments):
        """The arguments that are paths stay inside the home."""
        for argument in arguments:
            if "/" in argument and argument != "/dev/null":
                path = os.path.realpath(os.path.join(self.home, argument))
                self.assertEqual(os.path.commonpath([path, self.home]), self.home)

    def test_both_executors(self):
        """Only the allowed program starts."""
        for executor in ("shellless", "bash_compat"):
            with self.subTest(executor=executor):
                lines = self.lines(COMMON + SYNTAX, ["", "ok ", "echo ", "X=1 "])
                for name, *arguments in self.started(lines, runtime_executor=executor):
                    self.assertEqual(name, "ok")
                    self.check_arguments(arguments)

    def test_sudo(self):
        """sudo only receives the command that sudo_commands contains."""
        for executor in ("shellless", "bash_compat"):
            with self.subTest(executor=executor):
                started = self.started(
                    self.lines(COMMON + SUDO, ["sudo ", "sudo ls", "X=1 sudo "]),
                    sudo_commands="['ls']",
                    runtime_executor=executor,
                )
                self.assertIn("sudo", [name for name, *_arguments in started])
                for name, *arguments in started:
                    # Without arguments, sudo only prints its usage.
                    if name == "sudo" and arguments:
                        user = 2 if arguments[:1] == ["-u"] else 0
                        self.assertEqual(arguments[user : user + 1], ["ls"], arguments)
                    self.assertNotEqual(name, "bad")
