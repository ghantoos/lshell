"""git over SSH, with the example of the manual."""

import os
import unittest

from test.e2e.support import SSH_OPTIONS, UserTest, on_server


class GitTest(UserTest):
    """An account that has the repositories of one directory."""

    config = """
        prompt               : 'P'
        allowed              : ['ls']
        path                 : ['/srv/git-{user}']
        allowed_shell_escape : ['git-upload-pack','git-receive-pack']
        overssh              : ['git-upload-pack','git-receive-pack']
        warning_counter      : -1
    """

    @classmethod
    def setUpClass(cls):
        cls.config = GitTest.config.replace("{user}", cls.user)
        super().setUpClass()
        on_server(f"""
            rm -rf /srv/git-{cls.user} /srv/private/{cls.user}.git
            mkdir /srv/git-{cls.user}
            git init -q --bare -b main /srv/private/{cls.user}.git
            chown -R {cls.user} /srv/private/{cls.user}.git
            # As the manual asks: this user cannot write to ~/.gitconfig
            chown root: /home/{cls.user}
            """)

    def setUp(self):
        super().setUp()
        self.path = f"/srv/git-{self.user}/{self.id().rpartition('.')[2]}.git"
        on_server(f"git init -q --bare -b main {self.path}; chown -R {self.user} {self.path}")
        self.url = f"{self.account}:{self.path}"

    def git(self, *arguments, fails=False):
        """Run git with an identity, and return its output."""
        identity = [
            "-c",
            "user.name=J",
            "-c",
            "user.email=j@example.com",
            "-c",
            "init.defaultBranch=main",
        ]
        status, output = self.run_client("git", *identity, *arguments)
        self.assertEqual(bool(status), fails, output)
        return output

    def make_project(self):
        """Create a project with one commit, and send it."""
        self.git("clone", "-q", self.url, "one")
        os.chdir("one")
        self.commit("README.md", "first\n")
        self.git("push", "-q", "-u", "origin", "main")

    def commit(self, name, content):
        """Change one file and commit it."""
        self.write(name, content)
        self.git("add", ".")
        self.git("commit", "-qm", f"change {name}")


class TestGit(GitTest):
    """The work of a developer."""

    user = "gina"

    def test_work_of_two_people(self):
        """clone, commit, push, pull, and a push that comes too late."""
        self.make_project()
        self.git("clone", "-q", self.url, "../two")
        self.commit("file.txt", "from one\n")
        self.git("push")
        os.chdir("../two")
        self.commit("other.txt", "from two\n")
        self.assertIn("rejected", self.git("push", fails=True))
        self.git("pull", "-q", "--rebase")
        self.git("push")
        self.assertEqual(self.read("file.txt"), "from one\n")
        os.chdir("../one")
        self.git("fetch", "-q")
        self.assertIn("behind", self.git("status"))
        self.git("pull", "-q", "--ff-only")
        self.assertEqual(self.read("other.txt"), "from two\n")

    def test_branches_and_tags(self):
        """Create them, list them, delete them, and rewrite one."""
        self.make_project()
        self.git("checkout", "-qb", "feature/été")
        self.commit("a.txt", "a\n")
        self.git("push", "-qu", "origin", "HEAD")
        self.git("tag", "-a", "v1.0", "-m", "one")
        self.git("push", "-q", "--tags")
        self.git("push", "-q", "--follow-tags")
        output = self.git("ls-remote", "origin")
        self.assertIn("refs/heads/feature/été", output)
        self.assertIn("refs/tags/v1.0", output)
        self.git("commit", "-q", "--amend", "-m", "again")
        self.git("push", "-q", fails=True)
        self.git("push", "-q", "--force-with-lease")
        self.git("push", "-qf")
        self.git("push", "-q", "origin", "--delete", "feature/été")
        self.git("push", "-q", "origin", ":refs/tags/v1.0")
        self.assertNotIn("v1.0", self.git("ls-remote", self.url))
        self.git("remote", "show", "origin")
        self.git("remote", "prune", "origin")
        self.git("push", "-q", "--dry-run")

    def test_kinds_of_clones(self):
        """Shallow, bare, mirror, one branch, without the large files, and deeper later."""
        self.make_project()
        self.commit("b.txt", "b\n")
        self.git("push", "-q")
        os.chdir("..")
        for options in (
            ["--depth=1"], ["--bare"], ["--mirror"], ["--single-branch", "-b", "main"],
            ["--filter=blob:none"], ["--no-tags"], ["--recurse-submodules"], ["-j4"],
        ):  # fmt: skip
            with self.subTest(options=options):
                name = options[0].strip("-").replace("=", "").replace(":", "")
                self.git("clone", "-q", *options, self.url, name)
        os.chdir("depth1")
        self.git("fetch", "-q", "--unshallow")
        self.assertEqual(self.git("rev-list", "--count", "HEAD").strip(), "2")

    def test_addresses(self):
        """The ways to write the address of a repository."""
        self.make_project()
        os.chdir("..")
        relative = f"../../srv/git-{self.user}/{os.path.basename(self.path)}"
        for number, url in enumerate((
            self.url, self.url.removesuffix(".git"), f"ssh://{self.account}{self.path}",
            f"ssh://{self.account}:22{self.path}", f"{self.url}/", f"{self.account}:{relative}",
        )):  # fmt: skip
            with self.subTest(url=url):
                self.git("clone", "-q", url, f"copy{number}")
                self.assertEqual(self.read(f"copy{number}/README.md"), "first\n")

    def test_large_push(self):
        """Many files, and a large one."""
        self.make_project()
        for number in range(300):
            self.write(f"many/file{number}.txt", f"{number}\n" * 50)
        with open("large.bin", "wb") as handle:
            handle.write(os.urandom(10_000_000))
        self.commit("last.txt", "last\n")
        self.git("push", "-q")
        self.git("clone", "-q", self.url, "../two")
        self.assertEqual(os.path.getsize("../two/large.bin"), 10_000_000)
        self.assertEqual(len(os.listdir("../two/many")), 300)

    def test_old_protocol(self):
        """Older clients speak another version of the protocol."""
        self.make_project()
        for version in ("0", "1", "2"):
            with self.subTest(version=version):
                self.git(
                    "-c", f"protocol.version={version}", "clone", "-q", self.url, f"../v{version}"
                )

    def test_archive_is_not_allowed(self):
        """git archive --remote needs one more command."""
        self.make_project()
        self.assertIn("lshell: ", self.git("archive", f"--remote={self.url}", "main", fails=True))


class TestGitLimits(GitTest):
    """What the account does not have."""

    user = "gary"

    def test_other_repositories(self):
        """The user owns this one: only path refuses it."""
        message = "lshell: forbidden"
        other = f"/srv/private/{self.user}.git"
        self.assertIn(message, self.git("ls-remote", f"{self.account}:{other}", fails=True))
        for command in (
            f"git-upload-pack '/srv/git-{self.user}/../private/{self.user}.git'",
            f"git-upload-pack '~sys/../srv/private/{self.user}.git'",
            f"git-receive-pack {{'~'sys/../srv/private/{self.user}.git,}}",
        ):
            with self.subTest(command=command):
                self.assert_refused(self.ssh(command), message)

    def test_missing_repository(self):
        """The message of git reaches the user."""
        output = self.git("clone", f"{self.account}:/srv/git-{self.user}/missing.git", fails=True)
        self.assertIn("does not appear to be a git repository", output)

    def test_nothing_else(self):
        """No option of git, no other command, no file."""
        self.assert_refused(self.ssh("git-upload-pack --help"), "lshell: forbidden git option")
        self.assert_refused(self.ssh("id"))
        self.assert_line_refused("cat /srv/private/file.txt")
        self.assert_line_refused("git log")

    def test_greeting_of_a_session(self):
        """ssh -T, as people do to check their key."""
        status, output = self.run_client("ssh", *SSH_OPTIONS, "-T", self.account)
        self.assertEqual(status, 0, output)
        self.assertNotIn("Traceback", output)


class TestGitInASession(UserTest):
    """A developer who works on the server."""

    user = "devon"
    config = """
        prompt               : 'P'
        allowed              : ['cat', 'cd', 'echo', 'git', 'head', 'ls', 'mkdir', 'touch', 'vim']
        allowed_shell_escape : ['git']
        env_vars             : {'EDITOR': 'vim'}
        forbidden            : []
        warning_counter      : -1
    """
    files = """
        printf '[user]\\nname = Devon\\nemail = d@example.com\\n' > .gitconfig
        printf '[init]\\ndefaultBranch = main\\n' >> .gitconfig
        git init -q --bare -b main shared.git
    """

    def test_a_change(self):
        """init, add, commit, log, diff, branches, push and pull."""
        window = self.login(dimensions=(24, 80))
        window.run("git init -q project")
        window.run("cd project")
        window.run("touch 'my file.txt' b.txt")
        self.assertIn("my file.txt", window.run("git status"))
        window.run("git add .")
        # A message with a title and a description
        for typed in ('git commit -m "First version', "", "It's a start"):
            window.keys(typed, "\r")
            window.wait(r"\n> $")
        self.assertIn("First version", window.run('- with a list"'))
        self.assertEqual(
            window.run("git log --format=%B | cat").strip(),
            "First version\n\nIt's a start\n- with a list",
        )
        # The message is written in vim
        window.run("git checkout -b topic")
        window.run("git mv b.txt c.txt")
        window.keys("git commit\r")
        window.settle(0.5)
        window.keys("iRename a file\x1b:wq\r")
        self.assertIn("Rename a file", window.wait())
        self.assertIn("b.txt => c.txt", window.run("git show --stat | cat"))
        window.run("git checkout main")
        self.assertIn("Fast-forward", window.run("git merge topic"))
        window.run("git remote add origin ../shared.git")
        self.assertIn("main -> main", window.run("git push -u origin main"))
        self.assertIn("up to date", window.run("git pull").lower())
        window.run("cd ..")
        window.run("git clone -q shared.git copy")
        self.assertIn("c.txt", window.run("ls copy"))

    def test_pager(self):
        """A long log is shown in less."""
        window = self.login(dimensions=(24, 80))
        window.run("git init -q long")
        window.run("cd long")
        on_server("""
            cd /home/devon/long
            runuser -u devon -- bash -c \
                'for i in $(seq 60); do git commit -q --allow-empty -m "change $i"; done'
            """)
        window.keys("git log --oneline\r")
        self.assertIn("change 60", window.visible())
        window.keys("G")
        self.assertIn("change 1\n", window.visible())
        window.keys("q")
        window.wait()
        self.assertIn("change 60", window.run("git log --oneline | head -n 1"))


if __name__ == "__main__":
    unittest.main()
