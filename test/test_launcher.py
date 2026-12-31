"""Tests for the script that packages install."""

import os
import shutil
import subprocess
import sys
import unittest

from test.support import TOPDIR, LshellTestCase

from lshell import variables


def read(*names):
    """Return the content of a file of the repository."""
    with open(os.path.join(TOPDIR, *names), encoding="utf-8") as handle:
        return handle.read()


class TestLauncher(LshellTestCase):
    """The script that packages install, in the directories where they put it."""

    def setUp(self):
        super().setUp()
        self.version = f"python{sys.version_info[0]}.{sys.version_info[1]}"

    def install(self, prefix="prefix", library=None, interpreter=None):
        """Lay out an installation, and return the path of its script."""
        prefix = os.path.join(self.tempdir, prefix)
        packages = os.path.join(prefix, "lib", library or f"{self.version}/site-packages")
        os.makedirs(packages)
        os.makedirs(os.path.join(prefix, "bin"))
        os.symlink(os.path.join(TOPDIR, "lshell"), os.path.join(packages, "lshell"))
        self.write_interpreter(os.path.join(prefix, "bin", interpreter or self.version))
        return shutil.copy(os.path.join(TOPDIR, "launcher", "lshell"), f"{prefix}/bin/")

    @staticmethod
    def write_interpreter(path):
        """Give access to the Python that runs the tests, with all its modules."""
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        os.chmod(path, 0o755)

    def run_script(self, script, *arguments, **options):
        """Run lshell with an isolated configuration."""
        return subprocess.run(
            [script, *arguments],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=20,
            cwd=self.home,
            env=self.environment(**options.pop("env", {})),
            check=False,
            **options,
        )

    def test_python_files_of_the_user_are_ignored(self):
        """Neither the home directory nor PYTHON* variables add code to lshell."""
        packages = f".local/lib/{self.version}/site-packages"
        for name in ("usercustomize", "sitecustomize"):
            self.write(f"{packages}/{name}.py", "print('read from the home')\n")
        self.write(f"{packages}/user.pth", "import usercustomize\n")
        result = self.run_script(
            self.install(),
            "--config",
            self.config(),
            input="echo done\n",
            env={"PYTHONPATH": os.path.join(self.home, packages), "PYTHONINSPECT": "1"},
        )
        self.assertIn("done", result.stdout)
        self.assertNotIn("read from the home", result.stdout)

    def test_python_options(self):
        """Python does not depend on the home, nor on the locale of the login."""
        script = self.install()
        path = os.path.join(self.tempdir, "prefix", "bin", self.version)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write('#!/bin/sh\necho "$@"\n')
        result = self.run_script(script, "--version")
        self.assertRegex(result.stdout, r"^-I -X utf8 /.*/launcher\.py /.* --version\n$")

    def test_layouts(self):
        """pip, Debian packages and virtual environments use other directories."""
        for number, (library, interpreter) in enumerate(
            (
                (f"{self.version}/site-packages", self.version),
                (f"{self.version}/dist-packages", self.version),
                ("python3/dist-packages", "python3"),
            )
        ):
            with self.subTest(library=library):
                script = self.install(f"with space {number}", library, interpreter)
                link = os.path.join(self.tempdir, f"link{number}")
                os.symlink(script, link)
                for path in (script, link):
                    result = self.run_script(path, "--version")
                    self.assertEqual(
                        result.stdout, f"lshell-{variables.__version__} - Limited Shell\n"
                    )

    def test_arguments_and_status(self):
        """The script gives them to lshell, and back, as they are."""
        script = self.install()
        config = self.config(allowed="['echo', 'false']")
        result = self.run_script(script, "--config", config, "-c", "echo 'a  b' \"c\"")
        self.assertEqual((result.stdout, result.returncode), ("a  b c\n", 0))
        result = self.run_script(script, "--config", config, "-c", "false")
        self.assertEqual(result.returncode, 1)

    def test_scripts_run(self):
        """A .lsh script names lshell in its first line."""
        script = self.install()
        path = self.write("hello.lsh", f"#!{script} --config={self.config()}\necho hello\n", 0o755)
        result = self.run_script(path)
        self.assertEqual((result.stdout, result.returncode), ("hello\n", 0))

    def test_missing_package(self):
        """The error is clear, for example after an upgrade of Python."""
        script = self.install()
        os.remove(f"{self.tempdir}/prefix/lib/{self.version}/site-packages/lshell")
        result = self.run_script(script, "--version")
        self.assertEqual(result.returncode, 1)
        self.assertIn("lshell: cannot find the lshell package", result.stdout)

    def test_it_is_the_only_script(self):
        """An entry point would run Python without its options."""
        project = read("pyproject.toml")
        self.assertIn('script-files = ["launcher/lshell"]', project)
        self.assertNotIn("[project.scripts]", project)
        for name in (("debian", "rules"), ("rpm", "lshell.spec")):
            self.assertNotIn("bin/env python", read(*name))


if __name__ == "__main__":
    unittest.main()
