"""Sessions must not leave the restrictions of their configuration."""

import os
import subprocess
import tempfile
import unittest

TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LSHELL = f"{TOPDIR}/bin/lshell"

DEFAULT_OPTIONS = {
    "allowed": "['ls','echo','touch','mkdir','cat','export','grep']",
    "forbidden": "[';','&','|','`','>','<','$(','${']",
    "warning_counter": "20",
    "strict": "0",
}


class RestrictionTestCase(unittest.TestCase):
    """Run sessions with a home directory next to a forbidden one."""

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory(prefix="lshell-test-")
        self.addCleanup(tempdir.cleanup)
        self.tempdir = os.path.realpath(tempdir.name)
        self.home = os.path.join(self.tempdir, "home")
        self.secret = os.path.join(self.tempdir, "secret")
        os.mkdir(self.home)
        os.mkdir(self.secret)
        self.write(os.path.join(self.secret, "file"), "SECRET\n")

    @staticmethod
    def write(path, content, mode=0o644):
        """Create a file."""
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(path, mode)

    def run_lshell(self, commands, *arguments, env=None, **options):
        """Run command lines and return what the session prints."""
        config = os.path.join(self.tempdir, "lshell.conf")
        lines = ["[global]", f"logpath : {self.tempdir}", "loglevel : 4", "[default]"]
        values = dict(DEFAULT_OPTIONS, **options)
        lines += [f"{key} : {value}" for key, value in values.items()]
        self.write(config, "\n".join(lines) + "\n")
        inherited = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("SSH_", "LSHELL_"))
        }
        environment = dict(inherited, HOME=self.home, TERM="dumb", **(env or {}))
        return subprocess.run(
            [LSHELL, "--config", config, *arguments],
            input=f"{commands}\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            cwd=self.home,
            env=environment,
            timeout=30,
            check=False,
        ).stdout


class TestCommands(RestrictionTestCase):
    """Only allowed commands run."""

    def test_environment_does_not_carry_options(self):
        """LSHELL_ARGS used to add options to those of the administrator."""
        output = self.run_lshell("id", env={"LSHELL_ARGS": "['--allowed', '[\"id\"]']"})
        self.assertNotIn("uid=", output)

    def test_variables_that_lshell_or_bash_read(self):
        """Neither export nor an assignment can change them."""
        for name in ("HOME", "SHELL", "LSHELL_ARGS", "PYTHONPATH", "BASHOPTS", "BASH_FUNC_ls"):
            for command in (f"export {name}=/x", f"{name}=/x"):
                with self.subTest(command=command):
                    output = self.run_lshell(f'{command}\necho "value=${name}"')
                    self.assertNotIn("value=/x", output)

    def test_one_command_is_one_log_line(self):
        """A line break in a command must not add a line to the log."""
        self.run_lshell("", "-c", "ls\nFAKE", env={"SSH_CLIENT": "1 2 3"})
        logs = [name for name in os.listdir(self.tempdir) if name.endswith(".log")]
        self.assertTrue(logs)
        with open(os.path.join(self.tempdir, logs[0]), encoding="utf-8") as handle:
            lines = handle.read().split("\n")
        self.assertTrue(any("ls\\nFAKE" in line for line in lines))
        self.assertFalse(any(line.startswith("FAKE") for line in lines))


if __name__ == "__main__":
    unittest.main()
