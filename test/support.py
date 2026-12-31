"""Shared helpers for tests that run a real lshell session."""

import os
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch

import pexpect

TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LSHELL = f"{TOPDIR}/bin/lshell"
PROMPT = "P:~$ "

DEFAULT_OPTIONS = {
    "allowed": "['cat', 'echo', 'true']",
    "forbidden": "[]",
    "warning_counter": "20",
    "strict": "0",
    "prompt": "P",
}


class LshellTestCase(unittest.TestCase):
    """Give every test an empty home directory and its own configuration."""

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory(prefix="lshell-test-")
        self.addCleanup(tempdir.cleanup)
        self.tempdir = os.path.realpath(tempdir.name)
        self.home = os.path.join(self.tempdir, "home")
        os.mkdir(self.home)
        # Reading a configuration also applies its env_vars, and enters the home.
        self.addCleanup(os.chdir, os.getcwd())
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)

    def write(self, name, content="", mode=0o644):
        """Create a file, relative to the home directory, and return its path."""
        path = os.path.join(self.home, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(textwrap.dedent(content))
        os.chmod(path, mode)
        return path

    def home_options(self):
        """Return the options that replace the home of the account, also for "~"."""
        return {"home_path": self.home, "env_vars": {"HOME": self.home}}

    def config(self, extra="", global_options="", **options):
        """Write a configuration file and return its path.

        Keyword arguments replace the default options; None removes one.
        extra is added as it is, for further sections.
        """
        values = {**DEFAULT_OPTIONS, **self.home_options(), **options}
        lines = ["[global]", f"logpath : {self.tempdir}", "loglevel : 4"]
        lines += textwrap.dedent(global_options).splitlines()
        lines.append("[default]")
        lines += [f"{key} : {value}" for key, value in values.items() if value is not None]
        lines += textwrap.dedent(extra).splitlines()
        path = os.path.join(self.tempdir, "lshell.conf")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        return path

    def environment(self, **variables):
        """Return the environment of a session.

        It does not depend on how the tests are started, nor on other tests.
        """
        inherited = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("SSH_", "LSHELL_"))
        }
        return {**inherited, "HOME": self.home, "TERM": "dumb", **variables}

    def run_lshell(self, commands, *arguments, config=None, timeout=20, env=None):
        """Run command lines through standard input and return the result.

        Standard error is part of stdout. A session that hangs fails the test.
        """
        return subprocess.run(
            [LSHELL, "--config", config or self.config(), *arguments],
            input=commands if commands.endswith("\n") else f"{commands}\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            cwd=self.home,
            env=self.environment(**(env or {})),
            check=False,
        )

    def run_lshell_script(self, content, *arguments, config=None, timeout=20):
        """Run a .lsh script from the home directory and return the result."""
        self.write("script.lsh", f"#!{LSHELL}\n{content}\n")
        return subprocess.run(
            [LSHELL, "--config", config or self.config(), "./script.lsh", *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            cwd=self.home,
            env=self.environment(),
            check=False,
        )

    def spawn_lshell(self, *arguments, config=None, env=None, **options):
        """Start a session in a terminal and wait for its first prompt."""
        child = pexpect.spawn(
            LSHELL,
            ["--config", config or self.config(), *arguments],
            encoding="utf-8",
            timeout=10,
            env=self.environment(TERM="xterm", **(env or {})),
            **{"cwd": self.home, **options},
        )
        self.addCleanup(child.close, force=True)
        child.expect_exact(PROMPT)
        return child
