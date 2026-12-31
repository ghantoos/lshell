"""Tests for what users see when a transfer is refused."""

import json
import os
import unittest

from test.support import LshellTestCase


class TestTransferMessages(LshellTestCase):
    """The reason reaches the client, which prints the errors of the server."""

    def transfer(self, command, **options):
        """Start the server side of a transfer like sshd does."""
        return self.run_lshell(
            "",
            "-c",
            command,
            config=self.config("", "security_audit_json : 1", scp="1", **options),
            env={"SSH_CLIENT": "192.0.2.1 1 22"},
        )

    def audit_reasons(self):
        """Return the reasons of the refused commands in the audit log."""
        (name,) = (name for name in os.listdir(self.tempdir) if name.endswith(".log"))
        with open(os.path.join(self.tempdir, name), encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle]
        return [
            event["event.reason"]
            for event in events
            if event.get("event.outcome") == "failure"
        ]

    def test_git_only_receives_a_repository(self):
        """Git clients send no option to the server."""
        for name in ("git-upload-pack", "git-receive-pack"):
            self.write(f"bin/{name}", "#!/bin/sh\necho \"started $*\"\n", 0o755)
        options = {
            "env_path": f"'{self.home}/bin'",
            "allowed_shell_escape": "['git-upload-pack', 'git-receive-pack']",
            "overssh": "['git-upload-pack', 'git-receive-pack']",
        }
        for executor in ("shellless", "bash_compat"):
            for name in ("git-upload-pack", "git-receive-pack"):
                for arguments, accepted in (
                    ("'project.git'", True),
                    ("--help", False),
                    ('"--he"lp', False),
                    ("{--help,project.git}", False),
                ):
                    with self.subTest(executor=executor, name=name, arguments=arguments):
                        line = f"{name} {arguments}"
                        config = {**options, "runtime_executor": executor}
                        ssh = self.transfer(line, **config).stdout
                        typed = self.run_lshell(line, config=self.config(**config)).stdout
                        for output in (ssh, typed):
                            self.assertEqual("started project.git" in output, accepted, output)
                            if not accepted:
                                self.assertNotIn("started", output)
                                self.assertIn('lshell: forbidden git option: "--help"', output)

    def test_git_path_with_a_tilde(self):
        """Git replaces the ~ of a path itself, also when it was quoted."""
        self.write("bin/git-upload-pack", "#!/bin/sh\necho \"started $*\"\n", 0o755)
        options = {
            "env_path": f"'{self.home}/bin'",
            "allowed_shell_escape": "['git-upload-pack']",
            "overssh": "['git-upload-pack']",
        }
        for executor in ("shellless", "bash_compat"):
            for arguments, accepted in (
                ("'~/project.git'", True),
                ("~/project.git", True),
                ("'~root/project.git'", False),
                ("{'~'root/project.git,}", False),
                ("{'~'root/../project.git,}", False),
            ):
                with self.subTest(executor=executor, arguments=arguments):
                    line = f"git-upload-pack {arguments}"
                    config = {**options, "runtime_executor": executor}
                    ssh = self.transfer(line, **config).stdout
                    typed = self.run_lshell(line, config=self.config(**config)).stdout
                    for output in (ssh, typed):
                        self.assertEqual("started" in output, accepted, output)
                        self.assertEqual("lshell: forbidden path" in output, not accepted)

    def test_refused_direction(self):
        """The message says which direction is not allowed."""
        for command, option, message in (
            ("scp -t .", "scp_upload", "SCP upload"),
            ("scp -f file", "scp_download", "SCP download"),
        ):
            with self.subTest(command=command):
                result = self.transfer(command, **{option: "0"})
                self.assertEqual(
                    result.stdout,
                    f"lshell: forbidden {message}\nThis incident has been reported.\n",
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.audit_reasons()[-1], f"forbidden {message}")

    def test_custom_message(self):
        """The message can be changed like the one for scp : 0."""
        messages = "{'forbidden_scp_over_ssh': 'Ask us about: {message}'}"
        result = self.transfer("scp -t .", scp_upload="0", messages=messages)
        self.assertIn("Ask us about: SCP upload\n", result.stdout)

    def test_other_direction(self):
        """Forbidding one direction leaves the other one alone."""
        self.write("file", "content\n")
        result = self.transfer("scp -f missing", scp_upload="0")
        self.assertNotIn("forbidden", result.stdout)


if __name__ == "__main__":
    unittest.main()
