"""Unit tests for scp/rsync command validation over SSH."""

import io
import os
import unittest
from unittest.mock import patch

from lshell import hardeninit
from lshell.checkconfig import CheckConfig
from lshell.shellcmd import ShellCmd
from lshell.transfer import TransferError, check_transfer_commands

TOPDIR = f"{os.path.dirname(os.path.realpath(__file__))}/../"
CONFIG = f"{TOPDIR}/test/testfiles/test.conf"


class TestTransferCommands(unittest.TestCase):
    """Only the commands sent by transfer clients are accepted."""

    def test_accepts_scp_server_commands(self):
        """Accept separate and grouped flags, wildcards and '--'."""
        for command, direction in (
            ("scp -t .", "upload"),
            ("scp -v -r -p -d -t /srv/in", "upload"),
            ("scp -qrt '/srv/my files'", "upload"),
            ("scp -t -- -odd", "upload"),
            ("scp -f *.txt ~/c.log", "download"),
            ("scp -pf -- -odd", "download"),
            ("/usr/bin/scp -f a", "download"),
        ):
            with self.subTest(command=command):
                requests = check_transfer_commands(command)
                self.assertEqual([item.direction for item in requests], [direction])

    def test_rejects_other_scp_commands(self):
        """Refuse client commands, prefixes and unclear directions."""
        for command in (
            "scp",
            "scp a b",
            "scp -S ./x a h:b",
            "'scp' -S ./x a h:b",
            "scp -oProxyCommand=x a h:b",
            "scp -t -S ./x a",
            "scp -f",
            "scp -tf a",
            "scp -t a -f b",
            "scp -t a b",
            "scp -t $X",
            "scp -t *",
            "scp -$X a",
            "X=1 scp -f a",
            "ls && scp a h:b",
            "ls `scp a h:b`",
            "scp -f 'a",
        ):
            with self.subTest(command=command):
                with self.assertRaises(TransferError):
                    check_transfer_commands(command)

    def test_accepts_rsync_server_commands(self):
        """Accept what rsync clients send, including -e after --server."""
        for command in (
            "rsync --server -logDtpre.iLsfxCIvu --delete . /srv/in/",
            "rsync --server --sender -vlogDtpre.iLsfxCIvu . '/srv/a b/' src/*.txt",
            "rsync --server --sender -e.LsfxCIvu --usermap=*:bob . *.txt",
        ):
            with self.subTest(command=command):
                self.assertEqual(check_transfer_commands(command), [])

    def test_rejects_other_rsync_commands(self):
        """Refuse client and daemon commands, and hidden options."""
        for command in (
            "rsync",
            "rsync --version",
            "rsync -a a b",
            "rsync -e ./x a h:b",
            "rsync --rsh=./x a h:b",
            "RSYNC_RSH=./x rsync a h:b",
            "rsync -e ./x --server a h:b",
            "rsync --server --daemon .",
            'rsync --server --"dae"mon .',
            "rsync --server . $X",
            "rsync --server . {--daemon,a}",
            "rsync --server . *",
            "rsync --server . --d*",
            "rsync --server . ?[[:punct:]]daemon",
        ):
            with self.subTest(command=command):
                with self.assertRaises(TransferError):
                    check_transfer_commands(command)

    def test_rsync_command_listed_in_full_is_accepted(self):
        """An exact allowlist entry is an administrator decision."""
        allowlist = ["rsync", "rsync --version"]
        self.assertEqual(check_transfer_commands("rsync --version", allowlist), [])
        with self.assertRaises(TransferError):
            check_transfer_commands("rsync --version -e x", allowlist)

    def test_ignores_other_commands(self):
        """Other commands are left to the regular policy."""
        for command in ("ls -l $X", "echo 'a", "cat rsync.log", "ls `pwd`"):
            with self.subTest(command=command):
                self.assertEqual(check_transfer_commands(command), [])


class TestTransferPolicyOverSsh(unittest.TestCase):
    """The checks apply with and without a terminal."""

    def _run(self, command, options=(), tty=False):
        env = {key: value for key, value in os.environ.items() if key != "SSH_TTY"}
        env["SSH_CLIENT"] = "192.0.2.1 1 22"
        if tty:
            env["SSH_TTY"] = "/dev/pts/0"
        with patch.dict(os.environ, env, clear=True):
            conf = CheckConfig(
                [
                    f"--config={CONFIG}",
                    "--quiet=1",
                    "--strict=0",
                    "--allowed=['ls','scp','rsync']",
                    "--overssh=['ls','scp','rsync']",
                    *options,
                ]
            ).returnconf()
            conf["path"] = ["", ""]
            conf["ssh"] = command
            streams = {name: io.StringIO() for name in ("stdin", "stdout", "stderr")}
            with patch(
                "lshell.shellcmd.utils.cmd_parse_execute", return_value=0
            ) as execute:
                with self.assertRaises(SystemExit) as caught:
                    ShellCmd(conf, args=[], **streams)
        executed = execute.call_args[0][0] if execute.called else None
        return caught.exception.code, executed

    def test_client_commands_are_refused(self):
        """Client commands never reach execution."""
        for tty in (False, True):
            for command in ("scp a h:b", "rsync a h:b", "X=1 rsync --server . a"):
                with self.subTest(command=command, tty=tty):
                    self.assertEqual(self._run(command, tty=tty), (1, None))

    def test_server_commands_are_executed(self):
        """Server commands still reach execution."""
        for tty in (False, True):
            for command in ("scp -t .", "scp -f a", "rsync --server -re.i . a"):
                with self.subTest(command=command, tty=tty):
                    self.assertEqual(self._run(command, tty=tty), (0, command))

    def test_direction_flags_cover_every_spelling(self):
        """scp_download/scp_upload do not depend on how flags are written."""
        for tty in (False, True):
            for option, command in (
                ("--scp_download=0", "scp -pf a"),
                ("--scp_download=0", "ls && scp -f a"),
                ("--scp_upload=0", "scp -rt ."),
            ):
                with self.subTest(command=command, tty=tty):
                    self.assertEqual(self._run(command, [option], tty), (1, None))

    def test_scpforce_covers_every_spelling(self):
        """scpforce applies to grouped flags and quoted targets."""
        forced = os.path.realpath(TOPDIR)
        for tty in (False, True):
            with self.subTest(tty=tty):
                self.assertEqual(
                    self._run("scp -pt '/a b'", [f"--scpforce='{TOPDIR}'"], tty),
                    (0, f"scp -pt {forced}"),
                )


class TestHardenedTransferProfiles(unittest.TestCase):
    """Hardened profiles only offer transfers over SSH."""

    def test_transfer_tools_are_not_available_in_sessions(self):
        """scp and rsync are in overssh, not in allowed."""
        for name in ("rsync-backup", "deploy-minimal"):
            policy = hardeninit.get_profile(name)["default"]
            self.assertIn("rsync", policy["overssh"])
            self.assertFalse({"scp", "rsync"} & set(policy["allowed"]))

    def test_missing_noexec_library_is_reported(self):
        """harden-init warns when allowed commands would not be contained."""
        for paths, warned in ((("/nonexistent",), True), ((CONFIG,), False)):
            stderr = io.StringIO()
            with patch("lshell.variables.NOEXEC_LIBRARIES", paths), patch(
                "sys.stderr", stderr
            ), patch("sys.stdout", io.StringIO()):
                hardeninit.main(["--profile", "rsync-backup", "--stdout"])
            self.assertEqual("sudo_noexec.so" in stderr.getvalue(), warned)


if __name__ == "__main__":
    unittest.main()
