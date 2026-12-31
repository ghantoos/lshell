"""Tests for starting the SFTP server, which is outside of the allowed paths."""

import os
from unittest.mock import patch

from test.support import LshellTestCase

from lshell import utils

EXECUTORS = ("shellless", "bash_compat")


class TestTrustedProtocol(LshellTestCase):
    """The path policy does not apply to the command line of the SFTP server."""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tempdir, "outside")
        os.mkdir(self.outside)
        self.server = os.path.join(self.outside, "sftp-server")
        with open(self.server, "w", encoding="utf-8") as handle:
            handle.write('#!/bin/sh\necho "started $*" > "$RESULT"\n')
        os.chmod(self.server, 0o755)
        self.result = os.path.join(self.home, "result")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.home)

    def run_server(self, executor, arguments="", trusted=True):
        """Start the fake server and return (status, what it wrote)."""
        self.write("result")
        conf = {
            "path": [[self.home], []],
            "runtime_executor": executor,
            "warning_counter": 5,
            "strict": 0,
            "quiet": 1,
        }
        environ = patch.dict(os.environ, {"RESULT": self.result})
        with environ, patch("lshell.sec.warn_count", return_value=(1, conf)):
            retcode = utils.exec_cmd(
                f"{self.server} {arguments}".strip(),
                conf=conf,
                trusted_protocol=trusted,
            )
        with open(self.result, encoding="utf-8") as handle:
            return retcode, handle.read().strip()

    def test_server_starts(self):
        """The administrator can also give it arguments in sshd_config."""
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                self.assertEqual(self.run_server(executor), (0, "started"))
                self.assertEqual(
                    self.run_server(executor, f"-d {self.outside}"),
                    (0, f"started -d {self.outside}"),
                )

    def test_other_commands_are_still_checked(self):
        """The same arguments are refused without the trusted protocol."""
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                self.assertEqual(
                    self.run_server(executor, f"-d {self.outside}", trusted=False),
                    (126, ""),
                )

    def test_redirections_are_still_checked(self):
        """Clients cannot use the server to create files elsewhere."""
        target = os.path.join(self.outside, "new")
        for executor in EXECUTORS:
            with self.subTest(executor=executor):
                self.assertEqual(
                    self.run_server(executor, f"> {target}"), (126, "")
                )
                self.assertFalse(os.path.exists(target))
