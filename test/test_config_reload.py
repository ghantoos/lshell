"""Tests for reloading the configuration during a session."""

import os
import unittest

from test.support import PROMPT, LshellTestCase

import pexpect

from lshell import variables
from lshell.config.runtime import CheckConfig


class ReloadTestCase(LshellTestCase):
    """Edit the configuration of a session."""

    def change(self, path, old, new):
        """Edit the configuration and make sure its time stamp changes."""
        mtime = os.path.getmtime(path)
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn(old, content)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content.replace(old, new))
        os.utime(path, (1, mtime - 10))


class TestConfigReload(ReloadTestCase):
    """A changed configuration file is applied to running sessions."""

    def ask(self, child, line):
        """Run a line and return its output."""
        child.sendline(line)
        child.expect_exact(PROMPT)
        return child.before

    def test_command_line_options_stay_in_force(self):
        """--allowed must still restrict the session after a reload."""
        config = self.config()
        child = self.spawn_lshell("--allowed", "['true']", config=config)
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.change(config, "warning_counter : 20", "warning_counter : 15")
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))

    def test_file_changes_are_applied(self):
        """A reload still picks up what changed in the file."""
        config = self.config(allowed="['true']")
        child = self.spawn_lshell(config=config)
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.change(config, "['true']", "['true', 'echo']")
        self.ask(child, "true")
        self.assertIn("\r\nreached\r\n", self.ask(child, "echo reached"))

    def test_relative_config_is_not_looked_up_in_the_home(self):
        """A file of the user with the same name must not become the policy."""
        config = self.config(allowed="['true']")
        name = os.path.basename(config)
        child = self.spawn_lshell(config=name, cwd=os.path.dirname(config))
        with open(config, encoding="utf-8") as handle:
            self.write(name, handle.read().replace("['true']", "['echo']"))
        self.change(config, "['true']", "['true', 'expr']")
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.assertNotIn("\r\nreached\r\n", self.ask(child, "echo reached"))
        self.assertIn("\r\n42\r\n", self.ask(child, "expr 40 + 2"))

    def test_relative_log_does_not_move_to_the_home(self):
        """The commands are still logged where the administrator reads them."""
        config = self.config()
        directory = os.path.join(self.tempdir, "logs")
        os.mkdir(directory)
        os.mkdir(os.path.join(self.home, "logs"))
        child = self.spawn_lshell(
            "--log", "logs", "--loglevel", "4", config=config, cwd=self.tempdir
        )
        self.change(config, "warning_counter : 20", "warning_counter : 15")
        self.ask(child, "echo first")
        self.ask(child, "echo second")
        self.assertEqual(os.listdir(os.path.join(self.home, "logs")), [])
        content = ""
        for name in os.listdir(directory):
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                content += handle.read()
        self.assertIn('CMD: "echo second"', content)


class TestRelativePaths(ReloadTestCase):
    """A reload finds the files of the administrator, not those of the user."""

    def setUp(self):
        super().setUp()
        self.secret = os.path.join(self.tempdir, "secret")
        os.mkdir(self.secret)
        with open(os.path.join(self.secret, "file"), "w", encoding="utf-8") as handle:
            handle.write("SECRET\n")
        os.mkdir(os.path.join(self.home, "work"))

    def reload_in_work(self, *arguments, cwd=None, logpath=None, **options):
        """Start a session, change directory and reload. Return a function to run lines."""
        config = self.config(**options)
        if logpath:
            self.change(config, f"logpath : {self.tempdir}", f"logpath : {logpath}")
        child = self.spawn_lshell(*arguments, config=config, cwd=cwd or self.home)
        child.sendline("cd work")
        child.expect_exact("P:~/work$ ")
        self.change(config, "warning_counter : 20", "warning_counter : 15")

        def ask(line):
            child.sendline(line)
            child.expect_exact("P:~/work$ ")
            return child.before

        ask("true")
        return ask

    def test_path(self):
        """A link with the name of an entry does not add its target."""
        for name in ("docs", "wild1", "more"):
            os.symlink(self.secret, os.path.join(self.home, "work", name))
        for arguments, options in (
            ((), {"path": "['docs']"}),
            ((), {"path": "['wild*']"}),
            ((), {"path": "['/usr'] + ['more']"}),
            (("--path", "['docs']"), {}),
        ):
            with self.subTest(arguments=arguments, options=options):
                ask = self.reload_in_work(*arguments, **options)
                self.assertNotIn("SECRET\r\n", ask(f"cat {self.secret}/file"))

    def test_path_still_applies(self):
        """The entries keep the meaning they had when the session started."""
        shared = os.path.join(self.tempdir, "shared")
        os.mkdir(shared)
        with open(os.path.join(shared, "file"), "w", encoding="utf-8") as handle:
            handle.write("SHARED\n")
        for path in ("['shared']", "['sha*']", "['/usr'] + ['shared']"):
            with self.subTest(path=path):
                ask = self.reload_in_work(path=path, cwd=self.tempdir)
                self.assertIn("SHARED\r\n", ask(f"cat {shared}/file"))
        ask = self.reload_in_work(path="['/'] - ['secret']", cwd=self.tempdir)
        self.assertIn("SHARED\r\n", ask(f"cat {shared}/file"))
        self.assertNotIn("SECRET\r\n", ask(f"cat {self.secret}/file"))

    def test_empty_path_entry(self):
        """It does not stand for the directory where lshell was started."""
        ask = self.reload_in_work(path="['']", cwd=self.tempdir)
        self.assertNotIn("SECRET\r\n", ask(f"cat {self.secret}/file"))

    def test_include_dir(self):
        """Files of the user must not become part of the policy."""
        os.mkdir(os.path.join(self.tempdir, "conf.d"))
        with open(
            os.path.join(self.tempdir, "conf.d", "a.conf"), "w", encoding="utf-8"
        ) as handle:
            handle.write("[default]\nallowed : ['true', 'expr']\n")
        self.write("work/conf.d/a.conf", "[default]\nallowed : ['true', 'echo']\n")
        ask = self.reload_in_work(
            allowed="['true']",
            global_options="include_dir : conf.d/*.conf",
            cwd=self.tempdir,
        )
        self.assertNotIn("\r\nreached\r\n", ask("echo reached"))
        self.assertIn("\r\n42\r\n", ask("expr 40 + 2"))

    def test_logpath(self):
        """The log stays where the administrator reads it."""
        os.mkdir(os.path.join(self.tempdir, "logs"))
        os.mkdir(os.path.join(self.home, "work", "logs"))
        ask = self.reload_in_work(logpath="logs", cwd=self.tempdir)
        ask("echo reached")
        self.assertEqual(os.listdir(os.path.join(self.home, "work", "logs")), [])
        self.assertNotEqual(os.listdir(os.path.join(self.tempdir, "logs")), [])

    def test_allowed_cmd_path(self):
        """Programs of the user do not become allowed."""
        self.write("bin/tool", "#!/bin/sh\necho TOOL\n", 0o755)
        self.write("work/bin/other", "#!/bin/sh\necho OTHER\n", 0o755)
        ask = self.reload_in_work(allowed_cmd_path="['bin']")
        self.assertNotIn("OTHER\r\n", ask("other"))
        self.assertIn("TOOL\r\n", ask("tool"))


class TestInvalidReload(LshellTestCase):
    """An open session goes on when the file cannot be used."""

    def setUp(self):
        super().setUp()
        self.include = os.path.join(self.tempdir, "one.inc")
        with open(self.include, "w", encoding="utf-8") as handle:
            handle.write("[default]\n")
        self.options = {
            "allowed": "['echo']",
            "global_options": f"include_dir : {self.tempdir}/*.inc",
        }
        self.path = self.config(**self.options)
        self.child = self.spawn_lshell(config=self.path)
        self.changes = 0

    def write_config(self, content):
        """Replace the configuration, with a new time stamp."""
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(content)
        self.changes += 1
        os.utime(self.path, (1, self.changes))

    def ask(self, line):
        """Run a line and return its output."""
        self.child.sendline(line)
        self.child.expect_exact(PROMPT)
        return self.child.before

    def assert_policy_is_kept(self):
        """Only echo is allowed, as when the session started."""
        self.assertIn("\r\nreached\r\n", self.ask("echo reached"))
        self.assertIn("unknown syntax: true", self.ask("true"))

    def valid_content(self, allowed):
        """Return a valid configuration with these commands."""
        options = {**self.options, "allowed": allowed}
        with open(self.config(**options), encoding="utf-8") as handle:
            return handle.read()

    def test_mistakes(self):
        """One line tells what is wrong, and a correction is applied."""
        valid = self.valid_content("['true']")
        for content, message in (
            (valid + "garbage\n", "invalid config file"),
            (valid + "strict : 1\n", "option 'strict'"),
            (valid.replace("['true']", "['true'"), "Incomplete allowed"),
            (valid.replace("allowed : ['true']\n", ""), "missing parameter 'allowed'"),
            ("", "missing [global] section"),
        ):
            with self.subTest(message=message):
                self.write_config(content)
                output = self.ask("echo reached")
                self.assertIn(message, output)
                self.assertNotIn("Traceback", output)
                self.assertIn("\r\nreached\r\n", output)
                # The message is not repeated for every command.
                self.assertEqual(self.ask("echo again"), "echo again\r\nagain\r\n")
                self.assert_policy_is_kept()
        self.write_config(valid)
        self.assertNotIn("unknown syntax", self.ask("true"))
        self.assertIn("unknown syntax: echo", self.ask("echo reached"))

    def test_mistake_in_an_included_file(self):
        """Included files are read again with the main one."""
        with open(self.include, "w", encoding="utf-8") as handle:
            handle.write("garbage\n")
        self.write_config(self.valid_content("['true']"))
        self.assertIn("invalid config file", self.ask("echo reached"))
        self.assert_policy_is_kept()

    def test_deleted_file(self):
        """The policy is kept until there is a file again."""
        content = self.valid_content("['true']")
        os.unlink(self.path)
        self.assertEqual(self.ask("echo reached"), "echo reached\r\nreached\r\n")
        self.assert_policy_is_kept()
        self.write_config(content)
        self.assertNotIn("unknown syntax", self.ask("true"))

    def test_problem_that_users_can_cause(self):
        """Users must not be able to keep a policy that has been changed."""
        os.rename(self.home, f"{self.home}.away")
        self.write_config(self.valid_content("['true']"))
        self.child.sendline("echo reached")
        self.child.expect_exact("does not exist")
        self.child.expect(pexpect.EOF)
        self.assertNotIn("reached\r\nreached", self.child.before)


class TestNoexecLibrary(LshellTestCase):
    """path_noexec must name a library that works."""

    def load(self, library):
        """Return the configuration for a noexec library."""
        return CheckConfig(
            [f"--config={self.config(path_noexec=repr(library))}", "--quiet=1"]
        ).returnconf()

    def test_other_files_are_unusable(self):
        """The dynamic loader ignores them, so nothing would be restricted."""
        self.assertNotIn("path_noexec", self.load("/etc/passwd"))

    def test_real_library_is_usable(self):
        """The library installed with sudo passes the same check."""
        library = next(filter(os.path.exists, variables.NOEXEC_LIBRARIES), None)
        if library is None:
            self.skipTest("sudo_noexec.so is not installed")
        self.assertEqual(self.load(library)["path_noexec"], library)


if __name__ == "__main__":
    unittest.main()
