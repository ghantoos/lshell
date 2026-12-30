"""Tests for [username] and [user:username] configuration sections."""

import os
import subprocess
from getpass import getuser

from test.support import LSHELL, LshellTestCase


class TestUserSection(LshellTestCase):
    """Sessions and policy-show apply the same user sections."""

    def policy_show_denies(self, config, command):
        """Return True when policy-show refuses a command for the current user."""
        result = subprocess.run(
            [LSHELL, "policy-show", "--config", config, "--user", getuser(), "--command", command],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertIn("Decision", result.stdout)
        return result.returncode == 2

    def test_both_section_names_are_applied(self):
        """Each form restricts the session, as policy-show reports."""
        for section in (getuser(), f"user:{getuser()}"):
            with self.subTest(section=section):
                config = self.config(extra=f"[{section}]\nallowed : ['true']")
                output = self.run_lshell("echo reached", config=config).stdout
                self.assertIn("unknown syntax: echo reached", output)
                self.assertTrue(self.policy_show_denies(config, "echo reached"))

    def test_prefixed_section_is_applied_last(self):
        """[user:username] wins over [username], in both places."""
        user = getuser()
        for first, last, denied in (
            ("['true']", "['true', 'echo']", False),
            ("['true', 'echo']", "['true']", True),
        ):
            with self.subTest(last=last):
                config = self.config(
                    extra=f"[user:{user}]\nallowed : {last}\n[{user}]\nallowed : {first}"
                )
                output = self.run_lshell("echo rea''ched", config=config).stdout
                self.assertEqual("$ reached\n" not in output, denied)
                self.assertEqual(self.policy_show_denies(config, "echo x"), denied)

    def test_policy_show_prints_their_values(self):
        """Each value is under the section that it comes from."""
        config = self.config(
            extra="[alice]\nstrict : 1\ntimer : 5\n[user:alice]\ntimer : 7\n"
        )
        result = subprocess.run(
            [LSHELL, "policy-show", "--config", config, "--user", "alice"],
            stdout=subprocess.PIPE,
            text=True,
            env=self.environment(),
            check=True,
        )
        order, values = result.stdout.split("Resolved Values\n")
        self.assertIn("  > [default]\n  > [alice]\n  > [user:alice]\n", order)
        self.assertIn("\n[alice]\n  strict : 1\n", values)
        self.assertIn("\n[user:alice]\n  timer : 7\n", values)

    def test_sections_of_other_users_are_ignored(self):
        """A section only applies to the user it names."""
        config = self.config(extra="[user:someone-else]\nallowed : ['true']")
        self.assertIn("$ reached\n", self.run_lshell("echo rea''ched", config=config).stdout)

    def test_generated_user_profile_is_enforced(self):
        """A profile written by harden-init --user restricts that user."""
        include_dir = os.path.join(self.tempdir, "conf.d")
        os.mkdir(include_dir)
        subprocess.run(
            [
                LSHELL,
                "harden-init",
                "--profile",
                "sftp-only",
                "--user",
                getuser(),
                "--output",
                os.path.join(include_dir, "user.conf"),
            ],
            capture_output=True,
            check=True,
        )
        config = self.config(global_options=f"include_dir : {include_dir}/*.conf")
        output = self.run_lshell("echo rea''ched", config=config).stdout
        self.assertIn('forbidden command: "echo"', output)
        self.assertNotIn("$ reached\n", output)
        self.assertTrue(self.policy_show_denies(config, "echo reached"))
