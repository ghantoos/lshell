"""Tests for the path policy of cd and source."""

import os

from test.support import PROMPT, LshellTestCase


class TestDirectoryPolicy(LshellTestCase):
    """cd and source act on the path that was authorized."""

    def session(self, *lines, **options):
        """Run command lines with only /usr and the home directory allowed."""
        options = {"allowed": "['cat', 'echo', 'pwd']", "path": "['/usr']", **options}
        return self.run_lshell("\n".join(lines), config=self.config(**options)).stdout

    def test_nested_quotes_do_not_change_the_target(self):
        """Quotes inside a quoted argument are part of the name."""
        for executor in ("shellless", "bash_compat"):
            for target in ("'/etc'", "'/x/../etc'", "'/usr/../etc'"):
                with self.subTest(executor=executor, target=target):
                    output = self.session(
                        f'cd "{target}"', "pwd", runtime_executor=executor
                    )
                    self.assertIn(f"P:~$ {self.home}\n", output)
                    self.assertNotIn("P:/etc$", output)

    def test_source_does_not_strip_nested_quotes(self):
        """source reads the file it was given, or fails."""
        for target in ("'/etc/environment'", "'/usr/../etc/environment'"):
            with self.subTest(target=target):
                self.assertRegex(
                    self.session(f'source "{target}"'),
                    "forbidden path|unable to read environment file",
                )

    def test_quoted_names_still_work(self):
        """One level of quotes is removed, as in a shell."""
        self.write("a dir/env", "export COLOUR=blue\n")
        output = self.session(
            'cd "a dir"', "pwd", "source 'env'", "echo $COLOUR", "cd ..", "cd 'a dir'", "pwd"
        )
        self.assertEqual(output.count(f"{self.home}/a dir\n"), 2)
        self.assertIn("blue", output)

    def test_name_containing_quotes(self):
        """A directory whose name has quotes can be entered."""
        self.write("'q'/file")
        self.assertIn(f"{self.home}/'q'\n", self.session("cd \"'q'\"", "pwd"))

    def test_cd_checks_symlink_targets_and_the_previous_directory(self):
        """The resolved directory is what counts."""
        os.symlink("/etc", os.path.join(self.home, "link"))
        output = self.session("cd link", "cd /usr", "cd -", "pwd")
        self.assertIn('forbidden path: "/etc/"', output)
        self.assertIn(f"P:~$ {self.home}\n", output)

    def test_cd_to_the_previous_directory_shows_it(self):
        """As in other shells, so the user knows where the session is."""
        os.mkdir(os.path.join(self.home, "docs"))
        output = self.session("cd docs", "cd -", "cd - && echo done")
        self.assertIn(f"$ {self.home}\n", output)
        self.assertIn(f"$ {self.home}/docs\ndone\n", output)

    def test_directory_that_was_removed(self):
        """The session goes on, and no command runs until the user leaves."""
        message = (
            "lshell: the current directory was removed: "
            "type 'cd' to go back to your home directory\n"
        )
        self.write("kept.txt", "content\n")
        options = {"allowed": "['cat', 'echo', 'mkdir', 'rm', 'rmdir']"}
        for removal in ("rmdir ../gone", "rmdir ../gone && echo no", "rmdir ../gone; rm *"):
            with self.subTest(removal=removal):
                output = self.session(
                    "mkdir gone", "cd gone", removal, "rm kept.txt", "rm *", "cat ../kept.txt",
                    "cd ..", "cd && echo no", "help lshow", "cd", "cat kept.txt", **options,
                )  # fmt: skip
                self.assertNotIn("Traceback", output)
                self.assertNotIn("no\n", output)
                self.assertIn(f"P:~/gone$ {message}", output)
                self.assertGreaterEqual(output.count(message), 5)
                self.assertIn("P:~/gone$ P:~$ content\n", output)
        output = self.session("mkdir gone", "cd gone", "rmdir ../gone", "exit", **options)
        self.assertNotIn("lshell: ", output)

    def test_prompt_changes_at_once(self):
        """LPS1 applies to the next prompt."""
        output = self.session("export LPS1='new> '", allowed="['export']")
        self.assertIn("P:~$ new> ", output)

    def test_session_returns_home_when_its_directory_is_no_longer_allowed(self):
        """A session is not stuck after the policy removes its directory."""
        config = self.config(path="['/usr']")
        child = self.spawn_lshell(config=config)
        child.sendline("cd /usr")
        child.expect_exact("P:/usr$ ")

        self.config(path="['/opt']")
        os.utime(config, (1, 1))
        child.sendline("echo first")
        child.expect_exact('forbidden path: "/usr/"')
        child.expect_exact(PROMPT)
        child.sendline("echo sec''ond")
        child.expect_exact("second")
