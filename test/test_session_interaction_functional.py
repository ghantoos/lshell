"""Functional interaction regression tests for user-visible shell behavior."""

import os
import re
import subprocess
import tempfile
import textwrap
import time
import unittest
from getpass import getuser

import pexpect


TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CONFIG = f"{TOPDIR}/test/testfiles/test.conf"
LSHELL = f"{TOPDIR}/bin/lshell"
USER = getuser()
PROMPT = f"{USER}:~\\$"


class TestSessionInteractionFunctional(unittest.TestCase):
    """Cover session lifecycle and user-facing interaction edge cases."""

    def _clean_env(self, extra=None):
        """Return a sanitized environment for deterministic subprocess behavior."""
        env = os.environ.copy()
        env.pop("LSHELL_ARGS", None)
        env.pop("LPS1", None)
        if extra:
            env.update(extra)
        return env

    def _spawn_shell(self, extra_args="", env=None, timeout=10, prompt=PROMPT):
        command = f"{LSHELL} --config {CONFIG} {extra_args}".strip()
        child = pexpect.spawn(
            command,
            encoding="utf-8",
            timeout=timeout,
            env=self._clean_env(env),
        )
        child.expect(prompt)
        return child

    def _run_command(self, child, command, prompt=PROMPT):
        child.sendline(command)
        child.expect(prompt)
        return child.before.split("\n", 1)[1]

    def _safe_exit(self, child):
        if not child.isalive():
            return
        child.sendline("exit")
        try:
            child.expect(pexpect.EOF, timeout=3)
        except pexpect.TIMEOUT:
            child.close(force=True)

    def _last_non_empty_line(self, text):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return lines[-1] if lines else ""

    def test_login_script_runs_before_first_prompt(self):
        """Startup login_script should execute before the first interactive prompt."""
        with tempfile.TemporaryDirectory(prefix="lshell-login-script-") as tempdir:
            config_path = os.path.join(tempdir, "lshell.conf")
            with open(config_path, "w", encoding="utf-8") as handle:
                handle.write(
                    textwrap.dedent(
                        """
                        [global]
                        logpath : /tmp
                        loglevel : 0

                        [default]
                        allowed : ['echo']
                        forbidden : []
                        warning_counter : 2
                        strict : 0
                        login_script : 'echo LOGIN_SCRIPT_RAN'
                        """
                    ).strip()
                    + "\n"
                )

            child = pexpect.spawn(
                f"{LSHELL} --config {config_path}",
                encoding="utf-8",
                timeout=10,
                env=self._clean_env(),
            )
            try:
                child.expect(PROMPT)
                startup = child.before
                self.assertIn("LOGIN_SCRIPT_RAN", startup)
                child.sendline("exit")
                child.expect(pexpect.EOF)
            finally:
                child.close(force=True)

    def test_quit_exits_session(self):
        """`quit` and `logout` should terminate the session like `exit`."""
        for line, status in (("quit", 0), ("logout", 0), ("quit 3", 3), ("logout 3", 3)):
            with self.subTest(line=line):
                child = self._spawn_shell()
                try:
                    child.sendline(line)
                    child.expect(pexpect.EOF)
                finally:
                    child.close(force=True)
                self.assertEqual(child.exitstatus, status)

    def test_ctrl_d_exits_session_without_stopped_jobs(self):
        """Ctrl-D on an idle prompt should exit the shell."""
        child = self._spawn_shell()
        try:
            child.sendeof()
            child.expect(pexpect.EOF)
        finally:
            child.close(force=True)

    def test_disable_exit_blocks_quit_and_ctrl_d(self):
        """disable_exit should keep session alive for both quit and Ctrl-D."""
        child = self._spawn_shell("--disable_exit 1")
        try:
            child.sendline("quit")
            child.expect(PROMPT)

            child.sendeof()
            child.expect(PROMPT)

            output = self._run_command(child, "echo STILL_HERE")
            self.assertIn("STILL_HERE", output)
        finally:
            child.close(force=True)

    def test_timer_expiry_prints_message_and_ends_session(self):
        """Timer expiry should end session with the user-facing timeout message."""
        child = self._spawn_shell("--timer 1", timeout=12)
        try:
            child.expect("Time is up\\.", timeout=8)
            child.expect(pexpect.EOF, timeout=5)
        finally:
            child.close(force=True)

    def test_unknown_command_user_message_differs_by_strict_mode(self):
        """Unknown-command output should differ between strict and non-strict modes."""
        non_strict = self._spawn_shell("--strict 0 --warning_counter 2 --quiet 0")
        try:
            non_strict_output = self._run_command(non_strict, "id")
            self.assertIn("lshell: unknown syntax: id", non_strict_output)
            self.assertNotIn("lshell: warning:", non_strict_output)
        finally:
            self._safe_exit(non_strict)
            non_strict.close(force=True)

        strict = self._spawn_shell("--strict 1 --warning_counter 2 --quiet 0")
        try:
            strict_output = self._run_command(strict, "id")
            self.assertIn('lshell: forbidden command: "id"', strict_output)
            self.assertIn("lshell: warning: 1 violation remaining", strict_output)
        finally:
            self._safe_exit(strict)
            strict.close(force=True)

    def test_bg_builtin_reports_not_supported(self):
        """`bg` should report explicit unsupported status to the user."""
        child = self._spawn_shell()
        try:
            output = self._run_command(child, "bg")
            self.assertIn("lshell: bg not supported", output)
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_lshow_allowed_command_sets_shell_visible_success(self):
        """Allowed `lshow <command>` decision should leave a success exit status."""
        child = self._spawn_shell('--forbidden "[]" --strict 0')
        try:
            allow_output = self._run_command(child, "lshow echo HELLO")
            self.assertRegex(allow_output, r"ALLOWED\S*: echo HELLO")

            allow_status = self._run_command(child, "echo $?")
            self.assertEqual(self._last_non_empty_line(allow_status), "0")
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_lshow_denied_command_prints_decision_and_keeps_session(self):
        """Denied `lshow <command>` should print decision and leave the session open."""
        child = self._spawn_shell('--forbidden "[]" --strict 0')
        try:
            output = self._run_command(child, "lshow id")
            self.assertRegex(output, r"DENIED\S*: 'id' is not an allowed command")
        finally:
            child.close(force=True)

    def test_forbidden_sudo_subcommand_shows_policy_denial(self):
        """Unauthorized sudo subcommand should be denied with user-visible warning text."""
        child = self._spawn_shell(
            "--allowed \"['sudo']\" "
            "--sudo_commands \"['ls']\" "
            "--forbidden \"[]\" "
            "--strict 1 --warning_counter 2 --quiet 0"
        )
        try:
            output = self._run_command(child, "sudo cat /etc/passwd")
            self.assertIn(
                'lshell: forbidden sudo command: "cat"',
                output,
            )
            self.assertIn("lshell: warning: 1 violation remaining", output)
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_alias_expansion_smuggling_is_blocked_and_session_recovers(self):
        """Alias expansion should not bypass forbidden-operator enforcement."""
        child = self._spawn_shell(
            "--strict 1 --warning_counter 5 --quiet 0 "
            "--aliases \"{'safe':'echo SAFE; id'}\""
        )
        try:
            attack_output = self._run_command(child, "safe")
            self.assertIn('lshell: forbidden character: ";"', attack_output)
            self.assertNotIn("uid=", attack_output)

            post_attack = self._run_command(child, "echo AFTER_ALIAS_BLOCK")
            self.assertIn("AFTER_ALIAS_BLOCK", post_attack)
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_forbidden_environment_assignments_ld_family_and_tmpdir(self):
        """Dangerous env assignment prefixes should be blocked and shell should stay usable."""
        child = self._spawn_shell(
            "--strict 1 --warning_counter 5 --quiet 0 "
            "--forbidden \"[]\" --allowed \"+['printenv','echo']\""
        )
        try:
            for var_name in ("LD_PRELOAD", "LD_LIBRARY_PATH", "TMPDIR"):
                with self.subTest(var_name=var_name):
                    output = self._run_command(
                        child,
                        f"{var_name}=/tmp printenv {var_name}",
                    )
                    self.assertIn(
                        f"lshell: forbidden environment variable: {var_name}",
                        output,
                    )
                    lines = [line.strip() for line in output.splitlines() if line.strip()]
                    self.assertNotIn("/tmp", lines)

            post_attack = self._run_command(child, "echo ENV_GUARD_OK")
            self.assertIn("ENV_GUARD_OK", post_attack)
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_assignment_only_command_persists_in_live_session(self):
        """Assignment-only input should update interactive shell env and chained command view."""
        child = self._spawn_shell('--strict 1 --forbidden "[]" --allowed "+[\'echo\']"')
        try:
            assignment_output = self._run_command(child, "LSHELL_INTERACTIVE_ASSIGN=LIVE")
            self.assertEqual(self._last_non_empty_line(assignment_output), "")

            value_output = self._run_command(child, "echo $LSHELL_INTERACTIVE_ASSIGN")
            self.assertEqual(self._last_non_empty_line(value_output), "LIVE")

            chained_output = self._run_command(
                child,
                "LSHELL_CHAIN_ASSIGN=CHAINED && echo $LSHELL_CHAIN_ASSIGN",
            )
            self.assertEqual(self._last_non_empty_line(chained_output), "CHAINED")
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_config_reload_applies_new_policy_mid_session(self):
        """Config mtime change should reload policy and affect next user command."""
        with tempfile.TemporaryDirectory(prefix="lshell-config-reload-") as tempdir:
            config_path = os.path.join(tempdir, "lshell.conf")

            def write_config(allowed):
                with open(config_path, "w", encoding="utf-8") as handle:
                    handle.write(
                        textwrap.dedent(
                            f"""
                            [global]
                            logpath : /tmp
                            loglevel : 0

                            [default]
                            allowed : {allowed}
                            forbidden : []
                            warning_counter : 5
                            strict : 1
                            """
                        ).strip()
                        + "\n"
                    )

            write_config("['echo']")
            child = pexpect.spawn(
                f"{LSHELL} --config {config_path}",
                encoding="utf-8",
                timeout=10,
                env=self._clean_env(),
            )
            try:
                child.expect(PROMPT)

                first_attempt = self._run_command(child, "id")
                self.assertIn('lshell: forbidden command: "id"', first_attempt)

                # Config reload check uses mtime comparison; ensure a visible timestamp bump.
                time.sleep(1.1)
                write_config("['echo','id']")
                os.utime(config_path, None)

                second_attempt = self._run_command(child, "id")
                self.assertIn("uid=", second_attempt)
            finally:
                self._safe_exit(child)
                child.close(force=True)

    def test_leading_trailing_operator_sequences_fail_closed(self):
        """Leading/trailing operators should not execute payloads and should show syntax denial."""
        child = self._spawn_shell('--strict 0 --forbidden "[]" --allowed "+[\'echo\']"')
        try:
            leading = self._run_command(child, "|| echo PAYLOAD")
            self.assertIn("lshell: unknown syntax:", leading)
            leading_lines = [line.strip() for line in leading.splitlines() if line.strip()]
            self.assertNotIn("PAYLOAD", leading_lines)

            trailing = self._run_command(child, "echo SAFE &&")
            self.assertIn("lshell: unknown syntax:", trailing)

            post_probe = self._run_command(child, "echo AFTER_OPERATOR_PROBE")
            self.assertIn("AFTER_OPERATOR_PROBE", post_probe)
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_allowed_cmd_path_resolves_and_allows_executable(self):
        """allowed_cmd_path should expose discovered binaries as runnable allowed commands."""
        with tempfile.TemporaryDirectory(prefix="lshell-allowed-cmd-path-") as bindir:
            command_name = "lshell_allowed_cmd_probe"
            script_path = os.path.join(bindir, command_name)
            with open(script_path, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\necho ALLOWED_CMD_PATH_OK\n")
            os.chmod(script_path, 0o700)

            child = self._spawn_shell(
                f'--forbidden "[]" --allowed "[]" --allowed_cmd_path "[\'{bindir}\']"'
            )
            try:
                output = self._run_command(child, command_name)
                self.assertIn("ALLOWED_CMD_PATH_OK", output)
            finally:
                self._safe_exit(child)
                child.close(force=True)

    def test_env_path_resolves_allowed_command_binary(self):
        """env_path should extend PATH for allowed command lookup in live session."""
        with tempfile.TemporaryDirectory(prefix="lshell-env-path-") as bindir:
            command_name = "lshell_env_path_probe"
            script_path = os.path.join(bindir, command_name)
            with open(script_path, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\necho ENV_PATH_OK\n")
            os.chmod(script_path, 0o700)

            child = self._spawn_shell(
                f'--forbidden "[]" --allowed "[\'{command_name}\']" --env_path {bindir}'
            )
            try:
                output = self._run_command(child, command_name)
                self.assertIn("ENV_PATH_OK", output)
            finally:
                self._safe_exit(child)
                child.close(force=True)

    def test_malformed_sudo_dash_u_is_denied_and_session_recovers(self):
        """Malformed `sudo -u` forms should be denied without killing the session."""
        child = self._spawn_shell(
            "--allowed \"['sudo','echo']\" "
            "--sudo_commands \"['ls']\" "
            "--forbidden \"[]\" "
            "--strict 1 --warning_counter 5 --quiet 0"
        )
        try:
            for malformed in ("sudo -u", "sudo -u root"):
                with self.subTest(malformed=malformed):
                    output = self._run_command(child, malformed)
                    self.assertIn(f'lshell: forbidden sudo command: "{malformed}"', output)

            post_probe = self._run_command(child, "echo SUDO_MALFORMED_OK")
            self.assertIn("SUDO_MALFORMED_OK", post_probe)
        finally:
            self._safe_exit(child)
            child.close(force=True)

    def test_lps1_prompt_override_persists_across_prompt_refresh(self):
        """LPS1 environment prompt override should remain stable after commands."""
        custom_prompt = "LSHELL_PROMPT> "
        env = os.environ.copy()
        env["LPS1"] = custom_prompt

        child = self._spawn_shell(env=env, prompt=re.escape(custom_prompt))
        try:
            child.sendline("cd /tmp")
            child.expect(re.escape(custom_prompt))

            child.sendline("echo PROMPT_OK")
            child.expect(re.escape(custom_prompt))
            self.assertIn("PROMPT_OK", child.before)
        finally:
            child.close(force=True)

    def test_builtins_without_executable(self):
        """umask and unset work when allowed, but cannot weaken the session."""
        child = self._spawn_shell(
            "--strict 0 --umask 0027 --forbidden \"[]\" "
            "--allowed \"+['umask','unset','unalias','printenv']\""
        )
        try:
            self.assertIn("0027", self._run_command(child, "umask"))
            self.assertIn("not supported", self._run_command(child, "umask 0; umask"))
            self.assertIn("0027", self._run_command(child, "umask"))
            output = self._run_command(child, "A=here; unset A B; unalias x; echo [$A] $?")
            self.assertIn("[] 0", output)
            output = self._run_command(child, "unset SHELL; printenv SHELL")
            self.assertIn("forbidden environment variable: SHELL", output)
            self.assertIn("/", self._last_non_empty_line(output))
        finally:
            self._safe_exit(child)

    def test_builtin_output_can_be_piped(self):
        """lshell's own builtins can start a pipeline, in both executor modes."""
        for mode in ("shellless", "bash_compat"):
            with self.subTest(mode=mode):
                child = self._spawn_shell(
                    "--strict 0 --forbidden \"[]\" --allowed \"+['grep']\" "
                    f"--runtime_executor {mode}"
                )
                try:
                    self._run_command(child, "echo HISTORY_MARK")
                    output = self._run_command(child, "history | grep HISTORY_MARK")
                    self.assertRegex(output, r"\d+:  echo HISTORY_MARK")
                    output = self._run_command(child, "help | grep -c lshow")
                    self.assertEqual(self._last_non_empty_line(output), "1")
                    output = self._run_command(child, "lshow | grep -ci policy")
                    self.assertRegex(self._last_non_empty_line(output), r"^\d+$")
                    output = self._run_command(child, "echo STILL_ON_TERMINAL")
                    self.assertIn("STILL_ON_TERMINAL", output)
                finally:
                    self._safe_exit(child)

    def test_pwd_follows_cd(self):
        """PWD and OLDPWD are up to date for commands and expansions."""
        child = self._spawn_shell(
            "--forbidden \"[]\" --allowed \"+['printenv']\" --path \"['/']\""
        )
        try:
            output = self._run_command(
                child, "cd /tmp; printenv PWD OLDPWD; echo =$PWD=; cd"
            )
            home = os.path.realpath(os.path.expanduser("~"))
            tmp = os.path.realpath("/tmp")
            self.assertIn(f"{tmp}\r\n{home}\r\n={tmp}=", output)
        finally:
            self._safe_exit(child)

    def test_winscp_command_sequence(self):
        """Every WinSCP command must end with its numeric exit code."""
        for mode in ("shellless", "bash_compat"):
            with self.subTest(mode=mode):
                child = self._spawn_shell(f"--winscp 1 --strict 0 --runtime_executor {mode}")
                marker = 'echo "WinSCP: this is end-of-file:$?"'
                try:
                    for command, code in (
                        ("unset nomatch", 0),
                        ("unalias ls", 0),
                        ("pwd", 0),
                        ("ls nonexistent_file", 2),
                    ):
                        output = self._run_command(child, f"{command} ; {marker}")
                        self.assertIn(f"WinSCP: this is end-of-file:{code}\r", output)
                finally:
                    self._safe_exit(child)

    def test_winscp_reads_only_the_output_of_its_commands(self):
        """WinSCP has no terminal: no prompt is printed, and each command is answered."""
        marker = "WinSCP: this is end-of-file:"
        exchanges = (
            (f'echo "{marker}0"', f"{marker}0"),
            (f'echo "$status" ; echo "{marker}0"', f"\n{marker}0"),
            (f'echo "$?" ; echo "{marker}0"', f"0\n{marker}0"),
            # Refused commands: unknown, forbidden path, forbidden character.
            (f'printenv LANG ; echo "{marker}$?"', f"{marker}1"),
            (f'cd "/etc" ; echo "{marker}$?"', f"{marker}126"),
            (f'ls -la "/etc" ; echo "{marker}$?"', f"{marker}126"),
            (f'echo a|b ; echo "{marker}$?"', f"{marker}126"),
            (f'pwd ; echo "{marker}$?"', f"{os.path.expanduser('~')}\n{marker}0"),
            (f'echo ok ; echo "{marker}$(id)"', "ok"),
        )
        for mode in ("shellless", "bash_compat"):
            with self.subTest(mode=mode):
                result = subprocess.run(
                    [LSHELL, "--config", CONFIG, "--winscp", "1", "--strict", "0"]
                    + ["--quiet", "0", "--warning_counter", "-1", "--intro", "'hello'"]
                    + ["--forbidden", "[';','|','$(']", "--runtime_executor", mode],
                    input="\n".join(command for command, _ in exchanges) + "\n",
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    cwd=os.path.expanduser("~"),
                    env=self._clean_env(),
                    timeout=30,
                    check=False,
                )
                expected = "\n".join(["hello"] + [answer for _, answer in exchanges])
                self.assertEqual(result.stdout.rstrip("\n"), expected)

    def test_nul_characters_are_refused(self):
        """A NUL character ended the session with an error, or split a word in two."""
        lines = ("A=~\0", "A=/a\0b", "A=~A=~-\0\0", "echo a\0b", "ls ~\0", "help\0")
        for mode in ("shellless", "bash_compat"):
            with self.subTest(mode=mode):
                result = subprocess.run(
                    [LSHELL, "--config", CONFIG, "--strict", "0"]
                    + ["--warning_counter", "-1", "--runtime_executor", mode],
                    input="".join(f"{line}\necho $?\n" for line in lines),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    env=self._clean_env(),
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.stdout.count("126\n"), len(lines), result.stderr)
                self.assertEqual(
                    result.stderr.count("lshell: forbidden control char"), len(lines)
                )


if __name__ == "__main__":
    unittest.main()
