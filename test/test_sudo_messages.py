"""Tests for the messages of refused sudo commands."""

import glob
import json
import os

from test.support import LshellTestCase

from lshell.config import diagnostics

# What is typed, and what the user is told.
REFUSED = (
    ("sudo id", 'sudo command: "id"'),
    ("sudo cat /etc/passwd", 'sudo command: "cat"'),
    ("sudo -u root id", 'sudo command: "id"'),
    ("sudo /usr/bin/id", 'sudo command: "/usr/bin/id"'),
    ("echo a && sudo id", 'sudo command: "id"'),
    ("sudo -i", 'sudo option: "-i"'),
    ("sudo -n ls", 'sudo option: "-n"'),
    ("sudo -u root -i", 'sudo option: "-i"'),
    ("sudo -u root", 'sudo command: "sudo -u root"'),
    ('sudo ""', 'sudo command: "sudo """'),
)


class TestSudoMessages(LshellTestCase):
    """The user sees what was refused, the log keeps the whole line."""

    def sudo_config(self, **options):
        """Write a configuration where sudo runs ls only."""
        return self.config(
            allowed="['echo', 'sudo']", sudo_commands="['ls']", path="['/']", **options
        )

    def log_text(self):
        """Return the log of the session."""
        (path,) = glob.glob(os.path.join(self.tempdir, "*.log"))
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def test_refused_part_on_screen_and_line_in_log(self):
        """Both engines name the refused command or option."""
        for engine in ("shellless", "bash_compat"):
            config = self.sudo_config(runtime_executor=engine)
            for line, shown in REFUSED:
                with self.subTest(engine=engine, line=line):
                    result = self.run_lshell(line, config=config)
                    self.assertIn(f"lshell: forbidden {shown}\n", result.stdout)
                    self.assertEqual(result.stdout.count("forbidden sudo"), 1)
                    self.assertIn("19 violations remaining", result.stdout)
                    logged = line.rsplit("&& ", maxsplit=1)[-1]
                    self.assertIn(
                        f'lshell: forbidden sudo command: "{logged}"\n', self.log_text()
                    )
        self.assertNotIn("sudo option", self.log_text())

    def test_command_given_with_c(self):
        """lshell -c goes through another check, which has the same messages."""
        config = self.sudo_config()
        for line, shown in REFUSED:
            with self.subTest(line=line):
                result = self.run_lshell("exit", "-c", line, config=config)
                self.assertIn(f"lshell: forbidden {shown.partition(':')[0]}", result.stdout)
                self.assertIn(
                    f'lshell: forbidden sudo command: "{line}"\n', self.log_text()
                )
        result = self.run_lshell("exit", "-c", "echo a && sudo id", config=config)
        self.assertIn('lshell: forbidden sudo command: "id"\n', result.stdout)

    def test_custom_message(self):
        """A custom message receives the refused part."""
        config = self.sudo_config(
            messages="{'forbidden_generic': 'no {messagetype}: {command}'}"
        )
        result = self.run_lshell("sudo id\nsudo -i", config=config)
        self.assertIn("no sudo command: id\n", result.stdout)
        self.assertIn("no sudo option: -i\n", result.stdout)
        self.assertIn("no sudo command: sudo -i\n", self.log_text())

    def test_json_log_keeps_the_line(self):
        """The security events have the whole line."""
        config = self.sudo_config(global_options="security_audit_json : 1")
        self.run_lshell("sudo -u root id", config=config)
        events = [json.loads(line) for line in self.log_text().splitlines()]
        reasons = [event.get("event.reason") for event in events]
        self.assertIn("forbidden sudo command: sudo -u root id", reasons)

    def test_lshow(self):
        """lshow uses the same words."""
        policy = {
            "allowed": ["sudo"],
            "sudo_commands": ["ls"],
            "forbidden": [],
            "strict": 0,
            "path": [["/"], []],
        }
        for line, reason in (
            ("sudo id", "forbidden sudo command 'id'"),
            ("sudo -i", "forbidden sudo option '-i'"),
            ("sudo -u root", "forbidden sudo command (missing target command)"),
        ):
            with self.subTest(line=line):
                decision = diagnostics.policy_command_decision(line, policy)
                self.assertEqual(decision, {"allowed": False, "reason": reason})
