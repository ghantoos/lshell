"""disabled_builtins turns off built-in commands of lshell."""

import io
import json
import os
import subprocess
import unittest
from contextlib import redirect_stdout

from test.support import LSHELL, LshellTestCase

from lshell import builtincmd, variables
from lshell.config import diagnostics

EXECUTORS = ("shellless", "bash_compat")


def value(names):
    """Write names as a list of the configuration file."""
    return str(sorted(names))


class TestSessions(LshellTestCase):
    """A disabled command is refused, whatever way it is typed."""

    def session(self, lines, disabled, *arguments, env=None, **options):
        """Run lines and return the output."""
        config = self.config(disabled_builtins=value(disabled), **options)
        return self.run_lshell(lines, *arguments, config=config, env=env).stdout

    def test_disabled_commands_are_refused(self):
        """Every name that the setting accepts."""
        for name in sorted(builtincmd.DISABLEABLE_BUILTINS):
            with self.subTest(name=name):
                output = self.session(f"{name}\necho status $?", [name])
                self.assertIn(f"lshell: unknown syntax: {name}", output)
                self.assertNotIn("$ status 0\n", output)
                output = self.session(f"{name} x", [name], strict="1")
                self.assertIn(f'lshell: forbidden command: "{name}"', output)
                self.assertIn("19 violations remaining", output)

    def test_other_ways_to_type_them(self):
        """Quotes, other names, lists of commands, pipes and substitutions."""
        for executor in EXECUTORS:
            for line in (
                "?",
                "? lshow",
                "'help'",
                "help | cat",
                "true && help",
                "A=1 help",
                "lshow | cat",
                "lshow echo a",
                "echo $(lshow)",
            ):
                with self.subTest(executor=executor, line=line):
                    output = self.session(
                        line, ["help", "lshow"], runtime_executor=executor
                    )
                    self.assertIn("lshell: ", output)
                    self.assertNotIn("Built-in commands", output)
                    self.assertNotIn("Restrictions", output)
                    self.assertNotIn("ALLOWED", output)

    def test_nothing_is_disabled_by_default(self):
        """Without the option, or with an empty one."""
        for options in ({}, {"disabled_builtins": "[]"}, {"disabled_builtins": ""}):
            with self.subTest(options=options):
                config = self.config(**options)
                output = self.run_lshell("help\nlshow echo", config=config).stdout
                self.assertIn(variables.INTRO, output)
                self.assertIn("jobs  lshow  source\n", output)
                self.assertIn("ALLOWED: echo\n", output)

    def test_programs_with_the_same_name(self):
        """Fedora has /usr/bin/jobs: 'all' must not allow it instead."""
        programs = os.path.join(self.tempdir, "programs")
        os.mkdir(programs)
        for name in ("jobs", "ls", "other"):
            path = os.path.join(programs, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\necho PROGRAM\n")
            os.chmod(path, 0o755)
        env = {"PATH": f"{programs}:{os.environ['PATH']}"}
        for executor in EXECUTORS:
            for options in (
                {"allowed": "'all'"},
                {"allowed_cmd_path": f"['{programs}']"},
            ):
                options["runtime_executor"] = executor
                for line in ("jobs", "ls", "true | jobs", "jobs | cat", "jobs &"):
                    with self.subTest(line=line, **options):
                        output = self.session(line, ["jobs", "ls"], env=env, **options)
                        self.assertIn("lshell: unknown syntax: ", output)
                        self.assertNotIn("PROGRAM", output)
                output = self.session("other", ["jobs", "ls"], env=env, **options)
                self.assertIn("PROGRAM\n", output)

    def test_scripts(self):
        """The rules of a session apply to its scripts."""
        config = self.config(disabled_builtins="['lshow']")
        output = self.run_lshell_script("lshow\necho reached", config=config).stdout
        self.assertIn("lshell: unknown syntax: lshow", output)
        self.assertIn("reached\n", output)

    def test_command_line_option(self):
        """As the other options of the configuration."""
        output = self.run_lshell("lshow", "--disabled_builtins", "['lshow']").stdout
        self.assertIn("lshell: unknown syntax: lshow", output)

    def test_reload(self):
        """An open session follows the changes, and ignores a mistake."""
        config = self.config()
        child = self.spawn_lshell(config=config)

        def ask(line):
            child.sendline(line)
            child.expect_exact("P:~$ ")
            return child.before

        self.assertIn("ALLOWED", ask("lshow echo"))
        for stamp, (names, allowed) in enumerate(
            (("['lshow']", False), ("['lshwo']", False), ("[]", True)), start=1
        ):
            with self.subTest(names=names):
                self.config(disabled_builtins=names)
                os.utime(config, (stamp, stamp))
                ask("true")  # built-in commands do not reload the configuration
                self.assertEqual("ALLOWED" in ask("lshow echo"), allowed)


class TestLists(LshellTestCase):
    """Nothing lists, completes or suggests a disabled command."""

    def test_help(self):
        """help does not describe them either."""
        config = self.config(disabled_builtins="['lshow', 'source', 'ls']")
        output = self.run_lshell("help\nhelp source fg cat", config=config).stdout
        self.assertIn("Allowed commands\ncat  echo  true\n\n", output)
        self.assertIn(
            "Built-in commands\ncd  clear  exit  fg  help  history  jobs\n\n", output
        )
        self.assertIn("lshell: help: source: disabled\nfg [n]: ", output)
        self.assertIn("lshell: help: cat: not a built-in command.\n", output)
        self.assertNotIn("lshow", output)

    def test_introduction_and_lshow(self):
        """They do not tell the user to type help."""
        config = self.config(disabled_builtins="['help']")
        output = self.run_lshell("lshow", config=config).stdout
        self.assertIn("You are in a limited shell.\n", output)
        self.assertIn("Type 'lshow <command>' to check a command.\n", output)
        self.assertNotIn("help", output)

    def test_lshow(self):
        """lshow gives the answer of the session."""
        config = self.config(disabled_builtins="['source', 'ls']")
        output = self.run_lshell("lshow\nlshow source x\nlshow ls", config=config).stdout
        self.assertIn(" : cat, echo, true\n", output)
        self.assertIn("DENIED: 'source' is not an allowed command\n", output)
        self.assertRegex(output, r"DENIED: '?ls")

    def test_running_jobs(self):
        """The message at the end of a session does not suggest jobs."""
        for disabled, expected in (
            ("[]", "Use 'jobs' to list them or 'exit' to stop them and exit shell."),
            ("['jobs']", "Use 'exit' to stop them and exit shell."),
        ):
            with self.subTest(disabled=disabled):
                config = self.config(allowed="['sleep']", disabled_builtins=disabled)
                output = self.run_lshell("sleep 5 &\nexit\nexit", config=config).stdout
                self.assertIn(f"There are running jobs. {expected}\n", output)

    def test_completion(self):
        """Neither the names, nor the directories after cd."""
        os.mkdir(os.path.join(self.home, "directory"))
        for disabled, completed in (("[]", True), ("['lshow', 'cd']", False)):
            with self.subTest(disabled=disabled):
                child = self.spawn_lshell(config=self.config(disabled_builtins=disabled))
                for typed, rest in (("lsh", "ow"), ("cd dir", "ectory/")):
                    child.send(f"{typed}\t")
                    child.send("#\r")
                    child.expect_exact("#")
                    self.assertEqual(f"{typed}{rest}" in child.before, completed)
                    child.expect_exact("P:")


class TestOtherLists(LshellTestCase):
    """How the setting works with the other ones."""

    def test_priority_over_the_lists_of_commands(self):
        """A command that another option allows is still disabled."""
        for options in (
            {"allowed": "['echo', 'lshow']"},
            {"allowed": "['echo', 'lshow echo']"},
            {"allowed": "['echo', '\"lshow\" echo']"},
            {"allowed_shell_escape": "['lshow']"},
        ):
            with self.subTest(options=options):
                config = self.config(disabled_builtins="['lshow']", **options)
                output = self.run_lshell('lshow echo\n"lshow" echo', config=config).stdout
                self.assertEqual(output.count("lshell: unknown syntax: "), 2, output)
                self.assertNotIn("ALLOWED", output)

    def test_ssh(self):
        """overssh has its own list."""
        for name in ("help", "lshow", "ls"):
            for disabled, refused in (([], False), ([name], True)):
                with self.subTest(name=name, disabled=disabled):
                    config = self.config(
                        overssh=value([name]), disabled_builtins=value(disabled)
                    )
                    result = self.run_lshell(
                        "",
                        "-c",
                        name,
                        config=config,
                        env={"SSH_CLIENT": "192.0.2.1 1 22"},
                    )
                    self.assertEqual("forbidden" in result.stdout, refused, result.stdout)
                    self.assertEqual(result.returncode != 0, refused)

    def test_sudo(self):
        """'all' follows the setting. A list of sudo commands is explicit."""
        for sudo_commands, expected in (("'all'", "cat, echo, true"), ("['ls']", "ls")):
            with self.subTest(sudo_commands=sudo_commands):
                config = self.config(
                    disabled_builtins="['ls']", sudo_commands=sudo_commands
                )
                output = self.run_lshell("lshow", config=config).stdout
                self.assertIn(f"  With sudo               : {expected}\n", output)

    def test_sections(self):
        """A user section can add and remove names."""
        for change, disabled in (
            ("+ ['jobs']", {"lshow", "source", "jobs"}),
            ("- ['lshow']", {"source"}),
            ("+ ['jobs'] - ['lshow', 'source']", {"jobs"}),
            ("['clear']", {"clear"}),
        ):
            with self.subTest(change=change):
                user = diagnostics.getuser()
                config = self.config(
                    extra=f"[{user}]\ndisabled_builtins : {change}\n",
                    disabled_builtins="['lshow', 'source']",
                )
                output = self.run_lshell("help", config=config).stdout
                listed = set(
                    output.split("Built-in commands\n")[1].split("\n\n")[0].split()
                )
                expected = builtincmd.AVAILABLE_BY_DEFAULT - {"bg"} - disabled
                self.assertEqual(listed, expected)
                policy = diagnostics.resolve_policy(config, user, [])["policy"]
                self.assertEqual(set(policy["disabled_builtins"]), disabled)
                self.assertFalse(disabled & set(policy["allowed"]))


class TestMistakes(LshellTestCase):
    """A typo must not leave a command enabled."""

    def test_wrong_names(self):
        """Sessions do not start, and policy-show gives the same message."""
        for name, hint in (
            ("lshwo", "the possible values are bg, cd, clear, fg, help, history, jobs"),
            ("?", "the possible values are "),
            ("exit", "use 'disable_exit' instead"),
            ("quit", "use 'disable_exit' instead"),
            ("export", "remove it from 'allowed' instead"),
            ("umask", "remove it from 'allowed' instead"),
        ):
            with self.subTest(name=name):
                config = self.config(disabled_builtins=f"['lshow', '{name}']")
                message = f"'disabled_builtins' cannot contain '{name}': {hint}"
                result = self.run_lshell("echo reached", config=config)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"lshell: config: {message}", result.stdout)
                self.assertNotIn("reached", result.stdout)
                with self.assertRaises(ValueError) as caught:
                    diagnostics.resolve_policy(config, "nobody", [])
                self.assertIn(message, str(caught.exception))


class TestPolicyShow(LshellTestCase):
    """policy-show reports the setting and follows it."""

    def policy_show(self, *arguments):
        """Return the result for a configuration without lshow."""
        config = self.config(disabled_builtins="['lshow']", home_path=f"'{self.home}'")
        return subprocess.run(
            [LSHELL, "policy-show", "--config", config, "--user", "nobody", *arguments],
            stdout=subprocess.PIPE,
            text=True,
            timeout=20,
            cwd=self.home,
            env=self.environment(),
            check=False,
        )

    def test_decision(self):
        """The disabled command is denied, the others are not."""
        result = self.policy_show("--command", "lshow echo")
        self.assertEqual(result.returncode, 2)
        self.assertRegex(result.stdout, r"disabled_builtins +: \['lshow'\]")
        self.assertIn("DENY", result.stdout)
        self.assertEqual(self.policy_show("--command", "help").returncode, 0)

    def test_json(self):
        """Tools can read the setting."""
        policy = json.loads(self.policy_show("--json").stdout)["resolution"]["policy"]
        self.assertEqual(policy["disabled_builtins"], ["lshow"])
        self.assertNotIn("lshow", policy["allowed"])


class TestUserView(unittest.TestCase):
    """The view of lshow also works for a policy without the option."""

    def test_missing_option(self):
        """Then help is available."""
        with redirect_stdout(io.StringIO()) as output:
            diagnostics.print_user_view({"allowed": ["echo"]})
        self.assertIn("or 'help' for built-in commands.\n", output.getvalue())


if __name__ == "__main__":
    unittest.main()
