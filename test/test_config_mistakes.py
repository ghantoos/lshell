"""Tests for mistakes in the configuration file.

An administrator must be told what to correct, in one line, and a small mistake
must not end in a Python traceback.
"""

import concurrent.futures
import json
import os
import re
import subprocess
import unittest
from unittest.mock import patch

from test.support import LSHELL, TOPDIR, LshellTestCase

from lshell import variables
from lshell.config import diagnostics
from lshell.config import policy
from lshell.config import schema

TYPED_KEYS = {
    "a list": schema.LIST_VALUE_KEYS,
    "a dictionary": schema.DICT_VALUE_KEYS,
    "an integer": schema.INT_VALUE_KEYS,
    "a string": schema.STRING_VALUE_KEYS - {"intro"} | {"login_script"},
}
ALL_KEYS = set().union(*TYPED_KEYS.values(), {"intro"})


class TestSchema(unittest.TestCase):
    """Every error names the option."""

    def assert_refused(self, key, value):
        """The value gives an error that contains the name of the option."""
        with self.assertRaises(ValueError) as caught:
            schema.parse_config_value(value, key)
        self.assertIn(key, str(caught.exception))

    def test_wrong_type(self):
        """A value of another type is refused."""
        values = {
            "a list": "['x']",
            "a dictionary": "{'x': 'y'}",
            "an integer": "3",
            "a string": "'x'",
        }
        for expected, keys in TYPED_KEYS.items():
            for given, value in values.items():
                for key in keys if given != expected else ():
                    with self.subTest(key=key, value=value):
                        self.assert_refused(key, value)

    def test_incomplete_value(self):
        """An open bracket and an impossible dictionary are refused."""
        for key in ALL_KEYS - schema.STRING_VALUE_KEYS:
            for value in ("['x'", "{[]: 1}"):
                with self.subTest(key=key, value=value):
                    self.assert_refused(key, value)

    def test_no_value(self):
        """An option without a value is an empty one."""
        for expected, keys in (
            ([], schema.LIST_VALUE_KEYS),
            ({}, schema.DICT_VALUE_KEYS),
            (0, schema.INT_VALUE_KEYS - {"history_size"}),
            ("", schema.STRING_VALUE_KEYS | {"login_script"}),
        ):
            for key in keys:
                for value in ("", "  "):
                    with self.subTest(key=key, value=value):
                        self.assertEqual(schema.parse_config_value(value, key), expected)
        self.assertEqual(schema.parse_config_value("", "history_size"), -1)

    def test_no_introduction(self):
        """Any other type means that there is nothing to print."""
        for value in ("None", "0", "[]"):
            self.assertEqual(schema.parse_config_value(value, "intro"), "")
            self.assertEqual(schema.parse_config_value(value, "login_script"), "")

    def test_dictionary_entries(self):
        """aliases and env_vars check what they contain."""
        for key, value in (
            ("aliases", "{'x': 1}"),
            ("aliases", "{1: 'x'}"),
            ("aliases", "{'': 'x'}"),
            ("env_vars", "{1: 'x'}"),
            ("env_vars", "{'a=b': 'x'}"),
            ("env_vars", "{'a': '\\0'}"),
        ):
            with self.subTest(key=key, value=value):
                self.assert_refused(key, value)
        self.assertEqual(schema.parse_config_value("{'A': 1}", "env_vars"), {"A": 1})

    def test_range(self):
        """Values that a system call would refuse are refused before."""
        for key in schema.BOUNDED_INT_KEYS:
            with self.subTest(key=key):
                self.assert_refused(key, "9" * 20)
                self.assertEqual(schema.parse_config_value("2147483647", key), 2**31 - 1)


class TestSessions(LshellTestCase):
    """Start sessions with configurations that contain a mistake."""

    def error(self, config):
        """Return the only line that a refused session prints."""
        result = self.run_lshell("echo reached", config=config)
        self.assertNotIn("reached", result.stdout)
        self.assertNotEqual(result.returncode, 0)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, result.stdout)
        return lines[0]

    def test_options_without_a_value(self):
        """The session starts."""
        for key in ("sudo_commands", "env_vars", "aliases", "timer", "login_script"):
            with self.subTest(key=key):
                config = self.config(**{key: ""})
                self.assertIn("$ reached\n", self.run_lshell("echo reached", config=config).stdout)

    def test_empty_allowed_only_leaves_the_builtins(self):
        """The commands of the session itself stay available."""
        config = self.config(allowed="")
        output = self.run_lshell("true\nhelp", config=config).stdout
        self.assertIn("unknown syntax: true", output)
        self.assertIn("lshow", output)

    def test_comment_before_a_list_to_add(self):
        """What looks like a comment does not extend the policy."""
        for key, value, following in (
            ("allowed", "['echo'] # + ['true']", "+ ['true']"),
            ("allowed", "['echo', 'true'] # - ['true']", "- ['true']"),
            ("path", "['/tmp'] #+['/etc']", "+['/etc']"),
        ):
            with self.subTest(value=value):
                config = self.config(**{key: value})
                error = f"'{key}' has a comment before {following}"
                self.assertEqual(self.error(config), f"lshell: config: {error}")
                shown = subprocess.run(
                    [LSHELL, "policy-show", "--config", config],
                    capture_output=True,
                    text=True,
                    env=self.environment(),
                    check=False,
                )
                self.assertEqual((shown.returncode, shown.stderr), (1, f"lshell: {error}\n"))

    def test_other_comments_in_a_list(self):
        """They have no effect."""
        for value in (
            "['echo'] # + the rest",
            "['echo', # text\n  'true'] + ['cat']",
            "['echo'] # text\n  + ['cat']",
            "['#', 'echo'] + ['cat']",
        ):
            with self.subTest(value=value):
                config = self.config(allowed=value)
                self.assertIn("$ reached\n", self.run_lshell("echo reached", config=config).stdout)

    def test_empty_value_can_be_extended(self):
        """+[...] in a later section adds to the empty list."""
        user = os.environ.get("USER") or os.popen("id -un").read().strip()
        config = self.config(f"[{user}]\nallowed : +['echo']", allowed="")
        self.assertIn("$ reached\n", self.run_lshell("echo reached", config=config).stdout)

    def test_missing_command_directory(self):
        """The directory is skipped, the others are used."""
        tools = os.path.join(self.tempdir, "tools")
        os.mkdir(tools)
        os.rename(self.write("say", "#!/bin/sh\necho reached\n", 0o755), f"{tools}/say")
        config = self.config(allowed_cmd_path=f"['/nope', '{tools}']")
        output = self.run_lshell("say", config=config).stdout
        self.assertIn("$ reached\n", output)

    def test_wrong_entries(self):
        """The line names the option."""
        self.assertIn("'aliases'", self.error(self.config(aliases="{'x':1}")))
        self.assertIn("'env_vars'", self.error(self.config(env_vars="{1:'x'}")))
        self.assertIn("'timer'", self.error(self.config(timer="9" * 20)))

    def test_noexec_library(self):
        """The protection is only turned off by an explicit empty string."""
        for value in ("", "lib.so", "'lib.so'", "[]", "1"):
            with self.subTest(value=value):
                self.write("lib.so")
                self.assertIn("'path_noexec'", self.error(self.config(path_noexec=value)))
        config = self.config(path_noexec="''")
        self.assertIn("$ reached\n", self.run_lshell("echo reached", config=config).stdout)

    def test_invalid_file(self):
        """The line names the file, and what is wrong in it."""
        for extra, reason in (
            ("strict : 1", "option 'strict'"),
            ("[default]", "section 'default'"),
            ("no separator", "no separator"),
        ):
            with self.subTest(extra=extra):
                config = self.config(extra)
                line = self.error(config)
                self.assertIn("lshell: invalid config file: ", line)
                self.assertIn(config, line)
                self.assertIn(reason, line)

    def test_policy_show_reports_the_same(self):
        """The diagnostics do not fail on such a file either."""
        for options, reason in (
            ({"extra": "strict : 1"}, "option 'strict'"),
            ({"aliases": "{'x':1}"}, "'aliases'"),
        ):
            with self.subTest(options=options):
                result = subprocess.run(
                    [LSHELL, "policy-show", "--config", self.config(**options)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
                self.assertIn(reason, result.stdout)

    def test_no_option_gives_a_traceback(self):
        """Try several mistakes in every option."""
        values = ("", "x", "-5", "9" * 20, "['x'", "[1]", "['/nope']", "{'x':1}", "{1:1}", "None")
        cases = [(key, value) for key in sorted(ALL_KEYS) for value in values]
        configs = []
        for number, (key, value) in enumerate(cases):
            path = os.path.join(self.tempdir, f"{number}.conf")
            os.rename(self.config(**{key: value}), path)
            configs.append(path)

        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = pool.map(
                lambda path: self.run_lshell("echo a\nnope\ncd /etc", config=path, timeout=60),
                configs,
            )
            for case, result in zip(cases, results):
                with self.subTest(case=case):
                    self.assertIsNone(
                        re.search("Traceback|Exception", result.stdout), result.stdout
                    )


class TestUnknownOptions(LshellTestCase):
    """A misspelled option is not lost silently."""

    def configuration(self):
        """Write a file with misspelled options, one of them for another user."""
        return self.config(
            "[someone-else]\npromt : 'x'",
            global_options="sylogname : x",
            forbiden="[';']",
            zzz="1",
        )

    def test_log(self):
        """The session starts, and the log has a line for each option."""
        output = self.run_lshell("echo reached", config=self.configuration()).stdout
        self.assertIn("$ reached\n", output)
        self.assertNotIn("unknown option", output)
        (name,) = (name for name in os.listdir(self.tempdir) if name.endswith(".log"))
        with open(os.path.join(self.tempdir, name), encoding="utf-8") as handle:
            log = handle.read()
        self.assertIn(
            "unknown option 'sylogname' in [global] is ignored, did you mean 'syslogname'?",
            log,
        )
        self.assertIn(
            "unknown option 'forbiden' in [default] is ignored, did you mean 'forbidden'?",
            log,
        )
        self.assertIn("unknown option 'zzz' in [default] is ignored\n", log)
        self.assertEqual(log.count("unknown option"), 3, log)

    def test_policy_show(self):
        """The diagnostics print them apart from the JSON document."""
        result = subprocess.run(
            [LSHELL, "policy-show", "--json", "--config", self.configuration()],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("lshell: warning: unknown option"), 3)
        self.assertEqual(len(json.loads(result.stdout)["resolution"]["warnings"]), 3)

    def test_policy_show_checks_the_noexec_library(self):
        """Without it, allowed commands can start other programs."""
        warning = "sudo_noexec.so not found"
        for libraries, options, expected in (
            (["/nonexistent"], {}, [warning]),
            ([TOPDIR], {}, []),
            (["/nonexistent"], {"path_noexec": "''"}, []),
            ([TOPDIR], {"path_noexec": "/none.so"}, ["path_noexec: /none.so does not exist"]),
        ):
            for section in ("[global]", "[default]") if options else ("[default]",):
                with self.subTest(libraries=libraries, options=options, section=section):
                    line = "".join(f"{key} : {value}" for key, value in options.items())
                    config = (
                        self.config(global_options=line)
                        if section == "[global]"
                        else self.config(line)
                    )
                    with patch("lshell.variables.NOEXEC_LIBRARIES", libraries):
                        result = diagnostics.resolve_policy(config, "nobody", [])
                    found = result["warnings"]
                    self.assertEqual(len(found), len(expected), found)
                    for text, start in zip(found, expected):
                        self.assertTrue(text.startswith(start), text)

    def test_policy_show_finds_the_mistakes_of_a_session(self):
        """Both build the policy in the same way."""
        for options in ({"prompt_short": "7"}, {"max_processes": "-1"}):
            with self.subTest(options=options):
                config = self.config(**options)
                result = subprocess.run(
                    [LSHELL, "policy-show", "--config", config],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(next(iter(options)), result.stderr)
                message = result.stderr.strip().removeprefix("lshell: ")
                self.assertIn(message, self.run_lshell("true", config=config).stdout)

    def test_account_without_a_home(self):
        """An empty name would be the current directory."""
        conf = {"allowed": "['ls']"}
        with self.assertRaisesRegex(ValueError, "no home directory"):
            policy.build(conf, "user", "", schema.parse_config_value, print)

    @unittest.skipIf(os.geteuid() == 0, "root can enter every directory")
    def test_home_that_cannot_be_entered(self):
        """The message names the directory."""
        closed = self.write("closed/file")[: -len("/file")]
        os.chmod(closed, 0)
        self.addCleanup(os.chmod, closed, 0o700)
        result = self.run_lshell("echo no", config=self.config(home_path=closed))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout, f'lshell: home directory "{closed}": Permission denied\n'
        )

    def test_logpath_has_a_default(self):
        """A session starts without this option."""
        config = self.config()
        with open(config, encoding="utf-8") as handle:
            lines = [line for line in handle if not line.startswith("logpath")]
        with open(config, "w", encoding="utf-8") as handle:
            handle.writelines(lines)
        result = self.run_lshell("echo hi", config=config)
        self.assertIn("hi", result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        self.assertEqual(result.returncode, 0)

    def test_known_options(self):
        """Every option of the command line and of the sample file is known."""
        with open(f"{TOPDIR}/etc/lshell.conf", encoding="utf-8") as handle:
            names = set(re.findall(r"^#?([a-z_]+)\s*:", handle.read(), re.MULTILINE))
        self.assertGreater(len(names), 30)
        names |= {name.rstrip("=") for name in variables.configparams}
        names -= {"config", "help", "log", "version"}
        self.assertEqual(names - schema.SUPPORTED_KEYS, set())


class TestLimitsAndEscapes(LshellTestCase):
    """Options that depend on the system."""

    def test_shell_escape_without_the_library(self):
        """allowed_shell_escape allows its commands in both cases."""
        for library in ("''", None):
            with self.subTest(library=library):
                config = self.config(
                    allowed="['true']", allowed_shell_escape="['echo']", path_noexec=library
                )
                output = self.run_lshell("echo reached", config=config).stdout
                self.assertIn("$ reached\n", output)

    def test_large_process_limit(self):
        """A limit above the one of the system does not stop the commands."""
        config = self.config(max_processes=str(2**31 - 1))
        output = self.run_lshell("echo reached", config=config).stdout
        self.assertIn("$ reached\n", output)
        self.assertIn("'max_processes'", self.error_line("9" * 20))

    def error_line(self, value):
        """Return what a session prints with this process limit."""
        config = self.config(max_processes=value)
        return self.run_lshell("echo reached", config=config).stdout


class TestIncludedFiles(LshellTestCase):
    """A mistake in one of the included files."""

    def session(self, content):
        """Start a session with one included file."""
        directory = os.path.join(self.tempdir, "lshell.d")
        os.makedirs(directory, exist_ok=True)
        self.included = os.path.join(directory, "one.conf")
        with open(self.included, "wb") as handle:
            handle.write(content)
        config = self.config(global_options=f"include_dir : {directory}/*.conf")
        return self.run_lshell("echo reached", config=config).stdout

    def test_invalid_file_stops_the_session(self):
        """Its restrictions are unknown, so the session does not start."""
        for content in (
            b"allowed : []\n",
            b"[default]\nallowed : []\nallowed : []\n",
            b"[default]\nnonsense\n",
            b"[default]\nprompt : \xff\n",
        ):
            with self.subTest(content=content):
                output = self.session(content)
                self.assertNotIn("reached", output)
                self.assertEqual(len(output.splitlines()), 1, output)
                self.assertIn("lshell: invalid config file: ", output)
                self.assertIn(self.included, output)

    def test_empty_include_dir(self):
        """It selects nothing, in particular not the current directory."""
        self.write("mine.conf", "[default]\nallowed : ['true']\n")
        config = self.config(global_options="include_dir :")
        self.assertIn("$ reached\n", self.run_lshell("echo reached", config=config).stdout)


if __name__ == "__main__":
    unittest.main()
