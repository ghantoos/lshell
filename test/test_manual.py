"""Compare the manual page with the options that lshell knows."""

import re
import unittest

from getpass import getuser

from test.support import TOPDIR, LshellTestCase

from lshell import hardeninit
from lshell.config import schema

# Accepted for old configuration files, without any effect.
WITHOUT_EFFECT = {"quiet"}


class TestManual(unittest.TestCase):
    """The manual describes the options of the configuration file."""

    def test_options(self):
        """Every option is documented, and nothing else is."""
        with open(f"{TOPDIR}/man/lshell.1", encoding="utf-8") as handle:
            manual = handle.read()
        start = manual.index(".SS [global]")
        options = manual[start : manual.index(".SH ", start)]
        documented = set(re.findall(r"^\.I ([a-z_]+)(?: \(.*)?$", options, re.MULTILINE))
        self.assertEqual(documented, schema.SUPPORTED_KEYS - WITHOUT_EFFECT)

    def test_harden_init_example(self):
        """The example is what the command prints, without the comments."""
        with open(f"{TOPDIR}/man/lshell.1", encoding="utf-8") as handle:
            manual = handle.read()
        start = manual.index("[global]\n", manual.index("# /etc/lshell.d/sftp-only.conf"))
        example = manual[start : manual.index(".ft", start)]
        profile = hardeninit.get_profile("sftp-only")
        rendered = hardeninit.render_profile(
            "sftp-only", profile, groups=["sftpusers"], users=["alice"]
        )
        lines = [line for line in rendered.splitlines() if line and line[0] != "#"]
        self.assertEqual([line for line in example.splitlines() if line], lines)


class TestExampleConfiguration(LshellTestCase):
    """Administrators copy the example of the documentation."""

    def example(self, name):
        """Return the example configuration of a file, for this test."""
        with open(f"{TOPDIR}/{name}", encoding="utf-8") as handle:
            text = handle.read()
        text = re.search(
            r"# CONFIGURATION START\n(.*)# CONFIGURATION END", text, re.DOTALL
        )[1]
        if name.startswith("man/"):
            text = text.replace("\\-", "-")
        self.assertIn("'/home/users'", text)
        return text.replace("/var/log/lshell/", self.tempdir).replace(
            "/home/users", self.home
        )

    def session(self, text, user):
        """Start a session as one of the users of the example."""
        path = f"{self.tempdir}/example.conf"
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace(f"[{user}]", f"[{getuser()}]"))
        return self.run_lshell("pwd\nls -d /usr/local\nls -d /usr", config=path).stdout

    def test_sessions_follow_the_example(self):
        """foo can list /usr but not /usr/local, and bar cannot use pwd."""
        for name in ("man/lshell.1", "README.md"):
            with self.subTest(name=name):
                output = self.session(self.example(name), "foo")
                self.assertIn(f"$ {self.home}\n", output)
                self.assertIn('lshell: forbidden path: "/usr/local/"', output)
                self.assertRegex(output, r"\$ .*/usr\b.*\n")
                output = self.session(self.example(name), "bar")
                self.assertIn('lshell: forbidden command: "pwd"', output)


if __name__ == "__main__":
    unittest.main()
