"""Unit tests for scp/rsync command validation over SSH."""

import io
import os
import shlex
import tempfile
import unittest
from unittest.mock import patch

from test.support import LshellTestCase

from lshell import hardeninit
from lshell.config.runtime import CheckConfig
from lshell.shellcmd import ShellCmd
from lshell.transfer import TransferError, _rsync_can_confine, check_transfer_commands

TOPDIR = f"{os.path.dirname(os.path.realpath(__file__))}/../"
CONFIG = f"{TOPDIR}/test/testfiles/test.conf"
RSYNC = ["rsync"]


def confine(supported):
    """Choose whether the rsync of the server has --confine-root."""
    return patch("lshell.transfer._rsync_can_confine", return_value=supported)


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
                requests, line = check_transfer_commands(command)
                self.assertEqual(line, command)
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
            "scp -tS a",
            "scp -f a -S./x",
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
        """Accept what rsync clients send, and end the options with "--"."""
        for options, paths in (
            ("-logDtpre.iLsfxCIvu --delete", "/srv/in/"),
            ("-vvvlogDtprze.iLsfxCIvu --partial --timeout=5 -B700", "in\\ dir/"),
            ("--sender -vlogDtpre.iLsfxCIvu", "'/srv/a b/' src/*.txt"),
            ("--sender -lLKkogDtpre31.14iLsfxC --copy-unsafe-links", "*"),
            ("--sender -logDtpRe.LsfxCIvu --files-from=- --from0", "o/*"),
            ("-ulWogDtprcIxx --log-format=%i --iconv=latin1", "-odd"),
            ("-blogDtpr --backup-dir old --suffix=.b --link-dest ../prev", "a"),
        ):
            command = f"rsync --server {options} . {paths}"
            with self.subTest(command=command):
                self.assertEqual(
                    check_transfer_commands(command, RSYNC),
                    ([], f"rsync --server {options} -- . {paths}"),
                )

    def test_rsync_options_are_not_expanded(self):
        """Wildcards and lists in options stay as they were checked."""
        home = os.path.expanduser("~")
        for option, secured in (
            ("--usermap=\\*:a", "'--usermap=*:a'"),
            ("--suffix={a,--daemon}", "'--suffix={a,--daemon}'"),
            ("--backup-dir x{,/../y}", "--backup-dir 'x{,/../y}'"),
            ("--backup-dir ~/old", f"--backup-dir {shlex.quote(home)}/old"),
            ("--backup-dir \\~/old", "--backup-dir '~/old'"),
        ):
            with self.subTest(option=option):
                self.assertEqual(
                    check_transfer_commands(f"rsync --server {option} . a", RSYNC)[1],
                    f"rsync --server {secured} -- . a",
                )

    def test_rejects_other_rsync_commands(self):
        """Refuse client and daemon commands, and hidden options."""
        for command in (
            "rsync --version",
            "rsync -a a b",
            "rsync -r -r . a",
            "rsync -e ./x a h:b",
            "rsync --rsh=./x a h:b",
            "RSYNC_RSH=./x rsync a h:b",
            "rsync -e ./x --server a h:b",
            "rsync --server --daemon .",
            'rsync --server --"dae"mon .',
            "rsync --server",
            "rsync --server .",
            "rsync --server -re.i",
            "rsync --server -re.i a",
            "rsync --server $X . a",
            "rsync --server {--daemon,-r} . a",
            "rsync --server * . a",
            "rsync --server --suffix=$X . a",
            "rsync --server --rsh=x . a",
            "rsync --server --log-file=x . a",
            "rsync --server --config=x . a",
            "rsync --server --write-devices . a",
            "rsync --server --copy-devices . a",
            "rsync --server --confine-root=/ . a",
            "rsync --server -e x . a",
            "rsync --server -re . a",
            "rsync --server -re.i>x . a",
            "rsync --server - . a",
            "rsync --server -- . a",
        ):
            with self.subTest(command=command):
                with self.assertRaises(TransferError):
                    check_transfer_commands(command, RSYNC)

    def test_rejects_arguments_that_rsync_reads_from_its_input(self):
        """-s sends the real arguments once the server runs: they cannot be checked."""
        for option in (
            "-s",
            "-vs",
            "-slogDtpre.iLsfxCIvu",
            "-logDtprse.iLsfxCIvu",
            "'-'s",
            "--secluded-args",
            "--protect-args",
            "--backup-dir -s",
            "--backup-dir --secluded-args",
            "--suffix= -s",
            "--timeout -s",
            "--delete=x -s",
        ):
            for end in ("", " . a"):
                command = f"rsync --server {option}{end}"
                with self.subTest(command=command):
                    with self.assertRaises(TransferError):
                        check_transfer_commands(command, RSYNC)

    def test_rsync_commands_with_sudo_are_checked(self):
        """sudo does not hide the command, or the option."""
        allowed, sudo = ["sudo", "sudo rsync --version"], ["rsync"]
        for prefix in ("sudo", "sudo -u bob"):
            with self.subTest(prefix=prefix):
                self.assertEqual(
                    check_transfer_commands(f"{prefix} rsync --server -r . a", allowed, sudo),
                    ([], f"{prefix} rsync --server -r -- . a"),
                )
                for command in ("rsync --server -s", "rsync -e x a h:b", "scp -S x a h:b"):
                    with self.assertRaises(TransferError):
                        check_transfer_commands(f"{prefix} {command}", allowed, sudo)
        command = "sudo rsync --version"
        self.assertEqual(check_transfer_commands(command, allowed, sudo), ([], command))

    def test_every_rsync_command_of_a_line_is_rewritten(self):
        """The other commands of the line are left as they are."""
        self.assertEqual(
            check_transfer_commands(
                "mkdir -p 'a  b' && rsync --server -r . a; rsync --server -r . a", RSYNC
            )[1],
            "mkdir -p 'a  b' && rsync --server -r -- . a; rsync --server -r -- . a",
        )

    def test_same_text_before_the_command(self):
        """The rsync that runs is rewritten, not a copy of its text."""
        command, secured = "rsync --server -r . a", "rsync --server -r -- . a"
        for before in (f"echo {command} && ", f"echo '{command}'; ", f"scp -t '{command}' && "):
            with self.subTest(before=before):
                self.assertEqual(
                    check_transfer_commands(before + command, RSYNC)[1], before + secured
                )
        self.assertEqual(
            check_transfer_commands(f"rsync --server -r . '{command}' && {command}", RSYNC)[1],
            f"rsync --server -r -- . '{command}' && {secured}",
        )

    def test_rsync_command_listed_in_full_is_accepted(self):
        """An exact allowlist entry is an administrator decision."""
        allowlist = ["rsync", "rsync --version"]
        self.assertEqual(
            check_transfer_commands("rsync --version", allowlist), ([], "rsync --version")
        )
        with self.assertRaises(TransferError):
            check_transfer_commands("rsync --version -e x", allowlist)

    def test_programs_that_are_not_allowed_are_not_run(self):
        """A program of the user must not run while its command is checked."""
        with tempfile.TemporaryDirectory() as directory:
            program, proof = f"{directory}/rsync", f"{directory}/proof"
            with open(program, "w", encoding="utf-8") as script:
                script.write(f"#!/bin/sh\ntouch {proof}\n")
            os.chmod(program, 0o755)
            command = f"{program} --server -r . {directory}/a"
            with self.assertRaises(TransferError):
                check_transfer_commands(command, RSYNC, roots=[directory])
            self.assertFalse(os.path.exists(proof))
            check_transfer_commands(command, [program], roots=[directory])
            self.assertTrue(os.path.exists(proof))

    def test_ignores_other_commands(self):
        """Other commands are left to the regular policy."""
        for command in ("ls -l $X", "echo 'a", "cat rsync.log", "ls `pwd`"):
            with self.subTest(command=command):
                self.assertEqual(check_transfer_commands(command), ([], command))


class TestRsyncPathPolicy(unittest.TestCase):
    """rsync enforces the path policy on what lshell cannot see."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = os.path.realpath(directory.name)
        os.mkdir(f"{self.root}/sub dir")
        os.symlink("/", f"{self.root}/link")

    def _check(self, arguments, roots=None):
        return check_transfer_commands(
            f"rsync --server {arguments}", RSYNC, roots=roots or [self.root]
        )[1]

    def test_rsync_is_confined_to_the_allowed_directory(self):
        """--confine-root is the allowed directory that contains the transfer."""
        root = self.root
        for paths in (root, f"{root}/new/", f"{root}/sub\\ dir", f"{root}/s*", f"{root}/{{a,b}}"):
            for roots in ([root], ["/nonexistent", root], [f"{root}/sub dir", root]):
                with self.subTest(paths=paths, roots=roots), confine(True):
                    self.assertEqual(
                        self._check(f"-r --link-dest ../a . {paths}", roots),
                        f"rsync --server --confine-root={root} -r --link-dest ../a -- . {paths}",
                    )

    def test_paths_outside_are_refused(self):
        """A path that leaves the allowed directories is not a reason to skip this."""
        for paths in ("/", "/usr", f"{self.root}/link/usr", f"{self.root}x", f"{self.root}/../*"):
            for supported in (True, False):
                with self.subTest(paths=paths), confine(supported):
                    with self.assertRaises(TransferError):
                        self._check(f"-r . {paths}")

    def test_options_that_follow_links_are_refused(self):
        """A user can create links to the files that the policy protects."""
        for option in ("-rL", "-rK", "-rk", "--copy-unsafe-links", "--temp-dir a"):
            for supported in (True, False):
                with self.subTest(option=option), confine(supported):
                    with self.assertRaises(TransferError):
                        self._check(f"{option} . {self.root}")

    def test_old_rsync_versions(self):
        """Without --confine-root, the options that need it are refused.

        Verbose messages are turned off: with -vvv, they show the files that filters read.
        """
        for option in (
            "--files-from=-",
            "--backup-dir a",
            "--link-dest=../a",
            "--copy-dest a",
            "--compare-dest a",
            "--partial-dir a/b",
            "--no-implied-dirs",
            "--no-relative",
        ):
            with self.subTest(option=option), confine(False):
                with self.assertRaises(TransferError):
                    self._check(f"-r {option} . {self.root}")
        with confine(False):
            for command in ("-logDtpre.iLsfxC --delete --partial-dir .p", "-vvvre.iLsfxC"):
                self.assertEqual(
                    self._check(f"{command} . {self.root}"),
                    f"rsync --server {command} --no-v -- . {self.root}",
                )

    def test_confine_root_is_detected(self):
        """lshell asks the rsync of the server."""
        with tempfile.TemporaryDirectory() as directory:
            for name, text, expected in (
                ("new", "--confine-root=DIR", True),
                ("old", "--copy-links", False),
            ):
                program = os.path.join(directory, name)
                with open(program, "w", encoding="utf-8") as handle:
                    handle.write(f"#!/bin/sh\necho ' {text}'\n")
                os.chmod(program, 0o755)
                self.assertEqual(_rsync_can_confine(program), expected)
            self.assertFalse(_rsync_can_confine(os.path.join(directory, "missing")))


class TestTransferPolicyOverSsh(unittest.TestCase):
    """The checks apply with and without a terminal."""

    def _run(self, command, options=(), tty=False, path=()):
        env = {key: value for key, value in os.environ.items() if key != "SSH_TTY"}
        env["SSH_CLIENT"] = "192.0.2.1 1 22"
        env["HOME"] = os.path.realpath(TOPDIR)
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
            conf["path"] = [list(path), []]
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
            for command in (
                "scp a h:b",
                "rsync a h:b",
                "X=1 rsync --server . a",
                "rsync --server -s",
            ):
                with self.subTest(command=command, tty=tty):
                    self.assertEqual(self._run(command, tty=tty), (1, None))

    def test_server_commands_are_executed(self):
        """Server commands still reach execution."""
        for tty in (False, True):
            for command, executed in (
                ("scp -t .", "scp -t ."),
                ("scp -f a", "scp -f a"),
                ("rsync --server -re.i . a", "rsync --server -re.i -- . a"),
            ):
                with self.subTest(command=command, tty=tty):
                    self.assertEqual(self._run(command, tty=tty), (0, executed))

    def test_rsync_is_confined_by_the_path_policy(self):
        """The directories of path are given to rsync."""
        root = os.path.realpath(TOPDIR)
        command = f"rsync --server -re.i . {root}/new"
        for tty in (False, True):
            for path in ([root], [f"{root}/", "/usr/lib/"]):
                with self.subTest(path=path, tty=tty), confine(True):
                    self.assertEqual(
                        self._run(command, tty=tty, path=path),
                        (0, f"rsync --server --confine-root={root} -re.i -- . {root}/new"),
                    )
            for path in ([], ["/"], [f"{root}/", "/"]):
                with self.subTest(path=path, tty=tty), confine(True):
                    self.assertEqual(
                        self._run(command, tty=tty, path=path),
                        (0, f"rsync --server -re.i -- . {root}/new"),
                    )

    def test_added_options_are_not_file_names(self):
        """The options added to rsync pass allowed_file_extensions."""
        root = os.path.realpath(TOPDIR)
        options = ["--allowed_file_extensions=['.txt']"]
        for supported, executed in (
            (True, f"rsync --server --confine-root={root} -re.i -- . ."),
            (False, "rsync --server -re.i --no-v -- . ."),
        ):
            with self.subTest(supported=supported), confine(supported):
                self.assertEqual(
                    self._run("rsync --server -re.i . .", options, path=[root]), (0, executed)
                )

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
                self.assertEqual(
                    self._run("ls && scp -t a", [f"--scpforce='{TOPDIR}'"], tty), (1, None)
                )


class TestRsyncInSessions(LshellTestCase):
    """rsync cannot hide its arguments in a login session either."""

    def test_hidden_arguments_are_refused(self):
        """The words that rsync receives are checked, however they are written."""
        tool = os.path.join(self.tempdir, "rsync")
        with open(tool, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\necho started\n")
        os.chmod(tool, 0o755)
        for executor in ("shellless", "bash_compat"):
            config = self.config(
                allowed=f"['{tool}']", path="['/']", runtime_executor=executor
            )
            for arguments, started in (
                ("--server -s", False),
                ("--server --sender -vse.L . a", False),
                ("--ser\"ver\" -'s'", False),
                ("{--server,-s}", False),
                ("--server --secluded-args", False),
                ("--protect-args --server", False),
                ("-s a b", True),
                ("--server -re.iLsfx . a", True),
            ):
                with self.subTest(arguments=arguments, executor=executor):
                    output = self.run_lshell(f"{tool} {arguments}", config=config).stdout
                    self.assertEqual("started" in output, started, output)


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
