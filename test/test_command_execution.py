"""Functional tests for lshell command execution"""

import os
import random
import time
import unittest
from getpass import getuser
import pexpect

from lshell import variables

TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CONFIG = f"{TOPDIR}/test/testfiles/test.conf"
LSHELL = f"{TOPDIR}/bin/lshell"
USER = getuser()
PROMPT = f"{USER}:~\\$"
PROMPT_ANY_DIR = f"{USER}:.+\\$"


class TestFunctions(unittest.TestCase):
    """Functional tests for lshell"""

    def setUp(self):
        """spawn lshell with pexpect and return the child"""
        self.child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --strict 1")
        self.child.expect(PROMPT)

    def tearDown(self):
        self.child.close()

    def do_exit(self, child):
        """Exit the shell"""
        child.sendline("exit")
        child.expect(pexpect.EOF)

    def test_external_echo_command_num(self):
        """F03 | external echo number"""
        expected = "32"
        self.child.sendline("echo 32")
        self.child.expect(PROMPT)
        result = self.child.before.decode("utf8").split()[2]
        self.assertEqual(expected, result)

    def test_external_echo_command_string(self):
        """F04 | external echo random string"""
        expected = "bla blabla  32 blibli! plop."
        self.child.sendline(f'echo "{expected}"')
        self.child.expect(PROMPT)
        result = self.child.before.decode("utf8").split("\n", 1)[1].strip()
        self.assertEqual(expected, result)

    def test_exitcode_with_separator_external_cmd(self):
        """F16(a) | external command exit codes with separator"""
        child = pexpect.spawn(f"{LSHELL} " f"--config {CONFIG} " '--forbidden "[]"')
        child.expect(PROMPT)

        expected_1 = (
            "ls: cannot access 'nRVmmn8RGypVneYIp8HxyVAvaEaD55': "
            "No such file or directory"
        )
        expected_2 = "blabla"
        expected_3 = "0"
        child.sendline("ls nRVmmn8RGypVneYIp8HxyVAvaEaD55; echo blabla; echo $?")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")
        result_1 = result[1].strip()
        result_2 = result[2].strip()
        result_3 = result[3].strip()
        self.assertEqual(expected_1, result_1)
        self.assertEqual(expected_2, result_2)
        self.assertEqual(expected_3, result_3)
        self.do_exit(child)

    def test_exitcode_with_separator_external_cmd_b(self):
        """F16(b) | external command exit codes with separator"""
        child = pexpect.spawn(f"{LSHELL} " f"--config {CONFIG} " '--forbidden "[]"')
        child.expect(PROMPT)

        expected_1 = (
            "ls: cannot access 'nRVmmn8RGypVneYIp8HxyVAvaEaD55': "
            "No such file or directory"
        )
        expected_2 = "2"
        child.sendline("ls nRVmmn8RGypVneYIp8HxyVAvaEaD55; echo $?")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")
        result_1 = result[1].strip()
        result_2 = result[2].strip()
        self.assertEqual(expected_1, result_1)
        self.assertEqual(expected_2, result_2)
        self.do_exit(child)

    def test_exitcode_without_separator_external_cmd(self):
        """F17 | external command exit codes without separator"""
        child = pexpect.spawn(f"{LSHELL} " f"--config {CONFIG} " '--forbidden "[]"')
        child.expect(PROMPT)

        expected = "2"
        child.sendline("ls nRVmmn8RGypVneYIp8HxyVAvaEaD55")
        child.expect(PROMPT)
        child.sendline("echo $?")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")[1].strip()
        self.assertEqual(expected, result)
        self.do_exit(child)

    def test_cd_and_command(self):
        """F24 | cd && command should not be interpreted by internal function"""
        child = pexpect.spawn(f"{LSHELL} " f"--config {CONFIG} --forbidden \"-['&']\"")
        child.expect(PROMPT)

        expected = "OK"
        child.sendline('cd ~ && echo "OK"')
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")[1].strip()
        self.assertEqual(expected, result)
        self.do_exit(child)

    def test_ls_non_existing_directory_and_echo(self):
        """Test: ls non_existing_directory && echo nothing"""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG}")
        child.expect(PROMPT)

        child.sendline("ls non_existing_directory && echo nothing")
        child.expect(PROMPT)

        output = child.before.decode("utf8").split("\n", 1)[1].strip()
        # Since ls fails, echo nothing shouldn't run
        self.assertNotIn("nothing", output)
        self.do_exit(child)

    def test_ls_and_echo_ok(self):
        """Test: ls && echo OK"""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --forbidden \"-['&']\"")
        child.expect(PROMPT)

        child.sendline("ls && echo OK")
        child.expect(PROMPT)

        output = child.before.decode("utf8").split("\n", 1)[1].strip()
        # ls succeeds, echo OK should run
        self.assertIn("OK", output)
        self.do_exit(child)

    def test_ls_non_existing_directory_or_echo_ok(self):
        """Test: ls non_existing_directory || echo OK"""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG} --forbidden \"-['|']\"")
        child.expect(PROMPT)

        child.sendline("ls non_existing_directory || echo OK")
        child.expect(PROMPT)

        output = child.before.decode("utf8").split("\n", 1)[1].strip()
        # ls fails, echo OK should run
        self.assertIn("OK", output)
        self.do_exit(child)

    def test_ls_or_echo_nothing(self):
        """Test: ls || echo nothing"""
        child = pexpect.spawn(f"{LSHELL} --config {CONFIG}")
        child.expect(PROMPT)

        child.sendline("ls || echo nothing")
        child.expect(PROMPT)

        output = child.before.decode("utf8").split("\n", 1)[1].strip()
        # ls succeeds, echo nothing should not run
        self.assertNotIn("nothing", output)
        self.do_exit(child)

    def test_multicmd_with_wrong_arg_should_fail(self):
        """F20 | Allowing 'echo asd': Test 'echo qwe' should fail"""
        child = pexpect.spawn(
            f"{LSHELL} " f"--config {CONFIG} " "--allowed \"['echo asd']\""
        )
        child.expect(PROMPT)

        expected = "lshell: unknown syntax: echo qwe"

        child.sendline("echo qwe")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")[1].strip()
        self.assertEqual(expected, result)
        self.do_exit(child)

    def test_multicmd_with_near_exact_arg_should_fail(self):
        """F41 | Allowing 'echo asd': Test 'echo asds' should fail"""
        child = pexpect.spawn(
            f"{LSHELL} " f"--config {CONFIG} " "--allowed \"['echo asd']\""
        )
        child.expect(PROMPT)

        expected = "lshell: unknown syntax: echo asds"

        child.sendline("echo asds")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")[1].strip()
        self.assertEqual(expected, result)
        self.do_exit(child)

    def test_multicmd_without_arg_should_fail(self):
        """F42 | Allowing 'echo asd': Test 'echo' should fail"""
        child = pexpect.spawn(
            f"{LSHELL} " f"--config {CONFIG} " "--allowed \"['echo asd']\""
        )
        child.expect(PROMPT)

        expected = "lshell: unknown syntax: echo"

        child.sendline("echo")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")[1].strip()
        self.assertEqual(expected, result)
        self.do_exit(child)

    def test_multicmd_asd_should_pass(self):
        """F43 | Allowing 'echo asd': Test 'echo asd' should pass"""

        child = pexpect.spawn(
            f"{LSHELL} " f"--config {CONFIG} " "--allowed \"['echo asd']\""
        )
        child.expect(PROMPT)

        expected = "asd"

        child.sendline("echo asd")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n")[1].strip()
        self.assertEqual(expected, result)
        self.do_exit(child)

    def test_pipeline_is_shell_compatible(self):
        """F45 | Pipeline should pass stdout between commands."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} "
            "--forbidden \"-['|']\" --allowed \"+['printf', 'wc']\""
        )
        child.expect(PROMPT)

        child.sendline("printf foo | wc -c")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n", 1)[1].strip()
        self.assertEqual("3", result)
        self.do_exit(child)

    def test_redirection_is_shell_compatible(self):
        """F46 | Redirections should fail closed in shellless execution mode."""
        output_path = "/tmp/lshell_redir_test"
        if os.path.exists(output_path):
            os.remove(output_path)

        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 1 --path \"['/tmp']\" "
            "--forbidden \"-['>','<','&']\" --allowed \"+['cat']\""
        )
        child.expect(PROMPT)

        child.sendline(f"ls does_not_exist >{output_path} 2>&1")
        child.expect(PROMPT)
        rejected = child.before.decode("utf8")
        self.assertIn(
            "lshell: unsupported shell syntax: redirection operators", rejected
        )
        self.assertNotIn("unknown syntax", rejected)

        child.sendline(f"cat {output_path}")
        child.expect(PROMPT)
        result = child.before.decode("utf8").split("\n", 1)[1]
        self.assertIn("No such file or directory", result)
        self.do_exit(child)

    def test_allowed_missing_binary_uses_lshell_error(self):
        """F47 | Allowed command missing on PATH should use lshell error format."""
        random_suffix = random.randint(100000, 999999)
        missing_cmd = f"lshell_missing_cmd_{random_suffix}"
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} "
            f"--allowed \"+['{missing_cmd}']\" "
            '--forbidden "[]"'
        )
        child.expect(PROMPT)

        child.sendline(missing_cmd)
        child.expect(PROMPT)
        output = child.before.decode("utf8").split("\n", 1)[1]
        expected = f'lshell: command not found: "{missing_cmd}"'
        self.assertIn(expected, output)
        self.assertEqual(output.count(expected), 1)
        self.assertNotIn("bash:", output)
        self.do_exit(child)

    def test_bash_compat_allows_historic_substitution_behavior(self):
        """F68 | bash_compat should allow command/process substitution semantics."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 0 --forbidden \"[]\" "
            "--allowed \"+['printf','cat','tee']\" "
            "--runtime_executor bash_compat"
        )
        child.expect(PROMPT)
        try:
            cases = [
                ("echo $(printf CMD_OK)", "CMD_OK"),
                ("echo `printf TICK_OK`", "TICK_OK"),
                ("cat <(printf PROC_OK)", "PROC_OK"),
                ("printf PROCW_OK | tee >(cat)", "PROCW_OK"),
            ]
            for command, expected in cases:
                child.sendline(command)
                child.expect(PROMPT)
                output = child.before.decode("utf8")
                self.assertNotIn("lshell: unknown syntax:", output)
                self.assertIn(expected, output)

            self.do_exit(child)
        finally:
            if child.isalive():
                child.close()

    def test_bash_compat_keeps_nested_substitution_allowlist_checks(self):
        """F68b | Enabled substitutions must still enforce nested allow-list rules."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 1 --forbidden \"[]\" "
            "--allowed \"['echo']\" "
            "--runtime_executor bash_compat"
        )
        child.expect(PROMPT)
        child.sendline("echo $(id)")
        child.expect(PROMPT)
        output = child.before.decode("utf8")
        self.assertIn('lshell: forbidden command: "id"', output)
        self.do_exit(child)

    def test_operator_matrix_fuzz(self):
        """F69 | Operator and expansion matrix should remain stable."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 1 "
            "--path \"['/tmp']\" "
            '--forbidden "[]" '
            "--allowed \"+['printf','wc','cat','pwd','true','false']\""
        )
        temp_file = f"/tmp/lshell_matrix_{os.getpid()}.txt"

        def expect_clean_prompt():
            child.expect(PROMPT_ANY_DIR)
            output = child.before.decode("utf8", errors="replace")
            self.assertNotIn("Traceback (most recent call last)", output)
            self.assertNotIn("Exception:", output)
            return output

        try:
            child.expect(PROMPT)
            matrix = [
                ("echo MATRIX_START", ["MATRIX_START"]),
                ("echo 'a b c' | wc -w", ["3"]),
                ("printf matrix | wc -c", ["6"]),
                ("true && echo branch_true", ["branch_true"]),
                ("false || echo branch_false", ["branch_false"]),
                ("cd /tmp && pwd", ["/tmp"]),
                ('NAME=ALPHA echo "$NAME"', ["ALPHA"]),
                ("echo ${HOME}", ["/"]),
            ]

            for command, expected_bits in matrix:
                child.sendline(command)
                output = expect_clean_prompt()
                for expected in expected_bits:
                    self.assertIn(expected, output)

            rejected_matrix = [
                (
                    f"echo one > {temp_file}",
                    ["lshell: unsupported shell syntax: redirection operators"],
                ),
                (
                    "echo $(printf nested_ok)",
                    [
                        "lshell: unsupported shell syntax:",
                        "unsupported shell syntax: command substitution",
                    ],
                ),
            ]

            for command, expected_bits in rejected_matrix:
                child.sendline(command)
                output = expect_clean_prompt()
                for expected in expected_bits:
                    self.assertIn(expected, output)

            self.do_exit(child)
        finally:
            if os.path.exists(temp_file):
                os.remove(temp_file)
            if child.isalive():
                child.close()

    def test_multiline_and_interrupt_storm(self):
        """F70 | Repeated multiline and Ctrl-C should recover cleanly."""
        child = pexpect.spawn(f'{LSHELL} --config {CONFIG} --strict 1 --forbidden "[]"')

        def expect_clean_prompt():
            child.expect(PROMPT)
            output = child.before.decode("utf8", errors="replace")
            self.assertNotIn("Traceback (most recent call last)", output)
            self.assertNotIn("Exception:", output)
            return output

        def interrupt():
            # Python keeps a Ctrl+C that comes just before it waits for a key until the
            # next key, so wait until the process sleeps.
            stat = f"/proc/{child.pid}/stat"
            deadline = time.monotonic() + 20
            while os.path.exists(stat) and time.monotonic() < deadline:
                with open(stat, encoding="utf-8") as handle:
                    if handle.read().rpartition(")")[2].split()[0] == "S":
                        break
                time.sleep(0.01)
            child.sendcontrol("c")

        try:
            child.expect(PROMPT)
            for idx in range(10):
                child.sendline(f"echo iteration_{idx} \\")
                child.expect(">")
                if idx % 2 == 0:
                    interrupt()
                    expect_clean_prompt()
                else:
                    child.sendline(f'"tail_{idx}"')
                    output = expect_clean_prompt()
                    self.assertIn(f"iteration_{idx} tail_{idx}", output)

            child.sendline('echo "unterminated')
            child.expect(">")
            interrupt()
            expect_clean_prompt()

            child.sendline("echo AFTER_STORM")
            output = expect_clean_prompt()
            self.assertIn("AFTER_STORM", output)
            self.do_exit(child)
        finally:
            if child.isalive():
                child.close()

    def test_history_randomized_session_consistency(self):
        """F71 | History should retain randomized interactive command stream."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 1 "
            '--forbidden "[]" '
            "--allowed \"+['printf','wc','pwd','true','false']\""
        )
        rng = random.Random(7101)
        executed_commands = []

        def expect_clean_prompt():
            child.expect(PROMPT)
            output = child.before.decode("utf8", errors="replace")
            self.assertNotIn("Traceback (most recent call last)", output)
            self.assertNotIn("Exception:", output)
            return output

        try:
            child.expect(PROMPT)
            command_pool = [
                "pwd",
                "true && echo HIST_TRUE",
                "false || echo HIST_FALSE",
                "echo plain_text",
                "printf abc | wc -c",
            ]
            for _ in range(25):
                command = rng.choice(command_pool)
                executed_commands.append(command)
                child.sendline(command)
                expect_clean_prompt()

            child.sendline("history")
            history_out = expect_clean_prompt()
            for command in executed_commands[-8:]:
                self.assertIn(command, history_out)

            self.do_exit(child)
        finally:
            if child.isalive():
                child.close()

    def test_background_job_lifecycle(self):
        """F72 | Background jobs should appear and then complete cleanly."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 1 "
            '--forbidden "[]" '
            "--allowed \"+['sleep']\""
        )

        def expect_clean_prompt():
            child.expect(PROMPT)
            output = child.before.decode("utf8", errors="replace")
            self.assertNotIn("Traceback (most recent call last)", output)
            self.assertNotIn("Exception:", output)
            return output

        try:
            child.expect(PROMPT)
            child.sendline("sleep 1 &")
            expect_clean_prompt()

            child.sendline("jobs")
            jobs_before = expect_clean_prompt()
            self.assertIn("sleep 1", jobs_before)

            child.sendline("sleep 2")
            expect_clean_prompt()

            child.sendline("jobs")
            jobs_after = expect_clean_prompt()
            self.assertNotIn("sleep 1", jobs_after)
            self.do_exit(child)
        finally:
            if child.isalive():
                child.close()

    @unittest.skipUnless(
        any(os.path.exists(path) for path in variables.NOEXEC_LIBRARIES),
        "sudo_noexec.so is not installed",
    )
    def test_bash_compat_applies_noexec_to_commands_only(self):
        """bash_compat must run commands, and still stop them from running others."""
        child = pexpect.spawn(
            f"{LSHELL} --config {CONFIG} --strict 0 --forbidden \"[]\" "
            "--allowed \"+['cat','env','unset']\" "
            "--runtime_executor bash_compat"
        )
        child.expect(PROMPT)
        child.sendline("echo COMMANDS_RUN | cat | cat")
        child.expect(PROMPT)
        self.assertIn("\r\nCOMMANDS_RUN", child.before.decode("utf8"))

        for command in (
            "env echo ESCAPED",
            "env -u LD_PRELOAD echo ESCAPED",
            "cat <(unset LD_PRELOAD; env echo ESCAPED)",
        ):
            child.sendline(command)
            child.expect(PROMPT)
            self.assertNotIn("\r\nESCAPED", child.before.decode("utf8"), command)
        self.do_exit(child)
