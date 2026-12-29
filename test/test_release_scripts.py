"""Tests for scripts/release, with real git repositories and a fake GitHub."""

import os
import shutil
import subprocess
import tempfile
import time
import unittest

TOPDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS = os.path.join(TOPDIR, "scripts", "release")

CHANGELOG = """# CHANGELOG

### v0.12.0 (UNRELEASED)
- Next: `other`.

### v0.11.2 (UNRELEASED)
- Fix: One & "two" \\ three.
- Fix: Second.

### v0.11.1 21/03/2026
- Old.
"""

# The fake gh writes its arguments and its input to a file. $TESTS is the result of CI.
GH = """#!/bin/sh
echo "gh $*" >> "$CALLS"
case "$1 $2" in
    "run list") echo 7 ;;
    "run view") case "$*" in *url*) echo https://example.com/run ;; *) echo "$TESTS" ;; esac ;;
    "release view") exit "${NO_RELEASE:-1}" ;;
    "release create") cat >> "$CALLS" ;;
    "repo view") echo https://example.com/lshell ;;
esac
"""


@unittest.skipUnless(
    os.path.isdir(SCRIPTS) and shutil.which("git") and shutil.which("bash"),
    "needs the scripts directory, git and bash",
)
class ReleaseTestCase(unittest.TestCase):
    """Give every test a clone on main, after 0.11.1, and its remote."""

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory(prefix="lshell-test-")
        self.addCleanup(tempdir.cleanup)
        self.calls = os.path.join(tempdir.name, "calls")
        self.remote = os.path.join(tempdir.name, "remote")
        self.repo = os.path.join(tempdir.name, "repo")
        programs = os.path.join(tempdir.name, "bin")
        os.mkdir(programs)
        self.write(os.path.join(programs, "gh"), GH)
        os.chmod(os.path.join(programs, "gh"), 0o755)
        self.write(self.calls, "")
        self.env = {
            "PATH": f"{programs}:{os.environ['PATH']}",
            "HOME": tempdir.name,
            "CALLS": self.calls,
            "TESTS": "success",
            "GIT_AUTHOR_NAME": "T",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "T",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self.git("init", "--quiet", "--bare", self.remote, cwd=tempdir.name)
        self.git("init", "--quiet", self.repo, cwd=tempdir.name)
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("remote", "add", "origin", self.remote)
        shutil.copytree(SCRIPTS, os.path.join(self.repo, "scripts", "release"))
        self.write("CHANGELOG.md", CHANGELOG)
        self.write("lshell/variables.py", '"""V"""\n\n__version__ = "0.11.1"\n')
        self.write("rpm/lshell.spec", "Name:           lshell\nVersion:        0.11.1\n")
        self.commit("Release version 0.11.1")
        self.git("tag", "0.11.1")
        self.git("tag", "0.12.0rc1")
        self.write("fix", "")
        self.commit("Fix something")
        self.git("push", "--quiet", "--tags", "origin", "main")

    def write(self, name, content):
        """Write a file of the clone."""
        path = os.path.join(self.repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)

    def read(self, name):
        """Read a file of the clone."""
        with open(os.path.join(self.repo, name), encoding="utf-8") as handle:
            return handle.read()

    def git(self, *arguments, cwd=None):
        """Run git and return its output."""
        return subprocess.run(
            ["git", *arguments],
            cwd=cwd or self.repo,
            env=self.env,
            stdout=subprocess.PIPE,
            universal_newlines=True,
            check=True,
        ).stdout.strip()

    def commit(self, message):
        """Commit everything."""
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", message)

    def run_script(self, name, *arguments, answers="", **env):
        """Run a script and return its exit status and output."""
        result = subprocess.run(
            [os.path.join(self.repo, "scripts", "release", name), *arguments],
            cwd=self.repo,
            env={**self.env, **env},
            input=answers,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            timeout=60,
            check=False,
        )
        return result.returncode, result.stdout

    def remote_state(self):
        """Return the main commit and the tags of the remote."""
        return self.git("ls-remote", self.remote, "refs/heads/main", "refs/tags/*")


class TestRelease(ReleaseTestCase):
    """just release, release-minor and release-major."""

    def assert_nothing_changed(self, before):
        """No commit, no edit and nothing pushed."""
        self.assertEqual(self.remote_state(), before)
        self.assertEqual(self.git("log", "-1", "--format=%s"), "Fix something")
        self.assertEqual(self.read("CHANGELOG.md"), CHANGELOG)

    def test_fix_release(self):
        """The commit has the date and the version, and the tag is on it."""
        days = {time.strftime("%d/%m/%Y")}
        status, output = self.run_script("release.sh", "minor", answers="y\ny\n")
        days.add(time.strftime("%d/%m/%Y"))
        self.assertEqual(status, 0, output)
        self.assertIn("Fix something", output)
        self.assertIn('- Fix: One & "two" \\ three.\n- Fix: Second.\n', output)
        self.assertNotIn("- Next", output)
        self.assertIn(
            self.read("CHANGELOG.md"),
            [CHANGELOG.replace("v0.11.2 (UNRELEASED)", f"v0.11.2 {day}") for day in days],
        )
        self.assertIn('__version__ = "0.11.2"\n', self.read("lshell/variables.py"))
        self.assertIn("Version:        0.11.2\n", self.read("rpm/lshell.spec"))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("log", "-1", "--format=%s"), "Release version 0.11.2")
        commit = self.git("rev-parse", "HEAD")
        self.assertIn(f"{commit}\trefs/heads/main", self.remote_state())
        self.assertIn(f"{commit}\trefs/tags/0.11.2^{{}}", self.remote_state())

    def test_other_versions(self):
        """Without an argument, the second number goes up."""
        status, output = self.run_script("release.sh", answers="y\ny\n")
        self.assertEqual(status, 0, output)
        self.assertIn("refs/tags/0.12.0\n", self.remote_state())
        before = self.remote_state()
        status, output = self.run_script("release.sh", "major", answers="y\ny\n")
        self.assertNotEqual(status, 0)
        self.assertIn("no section for 1.0.0", output)
        self.assertIn("v0.11.2 (UNRELEASED)", output)
        self.assertEqual(self.remote_state(), before)

    def test_answers(self):
        """Only two clear answers release."""
        before = self.remote_state()
        for answers in ("", "n\n", "\n", "y\n", "y\nn\n", "y\n\n"):
            with self.subTest(answers=answers):
                status, output = self.run_script("release.sh", "minor", answers=answers)
                self.assertNotEqual(status, 0)
                self.assertIn("Nothing was changed", output)
                self.assert_nothing_changed(before)

    def test_failed_tests_publish_nothing(self):
        """The same command continues once they pass."""
        status, output = self.run_script(
            "release.sh", "minor", answers="y\ny\n", TESTS="failure"
        )
        self.assertNotEqual(status, 0)
        self.assertIn("Nothing was published", output)
        self.assertNotIn("refs/tags/0.11.2", self.remote_state())
        commit = self.git("rev-parse", "HEAD")
        status, output = self.run_script("release.sh", "minor", answers="y\n")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.git("rev-parse", "HEAD"), commit)
        self.assertIn(f"{commit}\trefs/tags/0.11.2^{{}}", self.remote_state())

    def test_refused_states(self):
        """It starts from a clean main that is on GitHub."""
        before = self.remote_state()
        self.write("fix", "changed")
        status, output = self.run_script("release.sh", "minor", answers="y\ny\n")
        self.assertNotEqual(status, 0)
        self.assertIn("Commit or stash", output)
        self.git("checkout", "--quiet", "fix")
        self.git("checkout", "--quiet", "-b", "other")
        status, output = self.run_script("release.sh", "minor", answers="y\ny\n")
        self.assertNotEqual(status, 0)
        self.assertIn("Release from main", output)
        self.git("checkout", "--quiet", "main")
        self.assert_nothing_changed(before)
        self.write("fix", "changed")
        self.commit("Not pushed")
        status, output = self.run_script("release.sh", "minor", answers="y\ny\n")
        self.assertNotEqual(status, 0)
        self.assertIn("not the same as origin/main", output)
        self.assertEqual(self.remote_state(), before)

    def test_changelog_can_be_uncommitted(self):
        """The last corrections are part of the release commit."""
        self.write("CHANGELOG.md", CHANGELOG.replace("Second", "Corrected"))
        status, output = self.run_script("release.sh", "minor", answers="y\ny\n")
        self.assertEqual(status, 0, output)
        self.assertIn("- Fix: Corrected.", self.git("show", "HEAD:CHANGELOG.md"))


class TestPublish(ReleaseTestCase):
    """The GitHub release that the workflow creates."""

    def test_release_has_the_notes_of_its_version(self):
        """Nothing from the versions around it."""
        status, output = self.run_script("publish.sh", "0.11.1")
        self.assertEqual(status, 0, output)
        calls = self.read(self.calls)
        self.assertIn("gh release create 0.11.1 --verify-tag --title lshell 0.11.1", calls)
        self.assertTrue(calls.endswith("--notes-file -\n- Old.\n"), calls)

    def test_nothing_to_create(self):
        """Release candidates and existing releases are not errors."""
        for tag, no_release in (("0.12.0rc1", "1"), ("0.11.1", "0")):
            with self.subTest(tag=tag):
                status, output = self.run_script("publish.sh", tag, NO_RELEASE=no_release)
                self.assertEqual(status, 0, output)
                self.assertNotIn("release create", self.read(self.calls))

    def test_wrong_versions(self):
        """The tag, the version and the changelog must agree."""
        status, output = self.run_script("publish.sh", "0.11.2")
        self.assertNotEqual(status, 0)
        self.assertIn("does not say 0.11.2", output)
        self.write("lshell/variables.py", '__version__ = "0.11.2"\n')
        status, output = self.run_script("publish.sh", "0.11.2")
        self.assertNotEqual(status, 0)
        self.assertIn("no release date", output)
        self.assertNotIn("release create", self.read(self.calls))


if __name__ == "__main__":
    unittest.main()
