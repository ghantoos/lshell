"""Checks on the files used to build packages."""

import ast
import glob
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

from test.support import TOPDIR, LshellTestCase

from lshell import variables

PACKAGE_VERSION = runpy.run_path(os.path.join(TOPDIR, "scripts", "package_version.py"))


def read(*names):
    """Return the content of a file of the repository."""
    with open(os.path.join(TOPDIR, *names), encoding="utf-8") as handle:
        return handle.read()


class TestDependencies(unittest.TestCase):
    """Isolated Python finds nothing outside of its own installation."""

    def test_only_the_standard_library_is_imported(self):
        """The packages declare no other dependency."""
        names = set()
        for path in glob.glob(f"{TOPDIR}/lshell/**/*.py", recursive=True):
            for node in ast.walk(ast.parse(read(path))):
                if isinstance(node, ast.Import):
                    names |= {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    names.add(node.module.split(".")[0])
        self.assertEqual(names - sys.stdlib_module_names, {"lshell"})


class TestSmokeTests(unittest.TestCase):
    """--version and --help work without a usable configuration."""

    def test_a_session_runs_a_command(self):
        """Both packages need a real session to prove that they work."""
        for script in (
            ("debian", "scripts", "debian-deb-install-smoke.sh"),
            ("rpm", "scripts", "fedora-rpm-install-smoke.sh"),
        ):
            with self.subTest(script=script):
                self.assertRegex(
                    read(*script), r"\| runuser -u nobody -- lshell --home_path=/tmp\)"
                )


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


class TestWorkflow(unittest.TestCase):
    """The packages are built and tested for every pull request."""

    def test_recipes_of_the_workflow_exist(self):
        """A renamed recipe would only be noticed after a push."""
        workflow = read(".github", "workflows", "lshell-tests.yml")
        recipes = read("justfile")
        for package, distro in (("deb", "debian"), ("rpm", "fedora")):
            self.assertRegex(workflow, rf"package: {package}\n +distro: {distro}\n")
            for step in ("build", "install", "upgrade"):
                with self.subTest(package=package, step=step):
                    self.assertIn(
                        f"just pkg-${{{{ matrix.package }}}}-{step}-${{{{ matrix.distro }}}}",
                        workflow,
                    )
                    self.assertRegex(recipes, rf"(?m)^pkg-{package}-{step}-{distro}:")


class TestMakefile(unittest.TestCase):
    """make has no way of its own to build packages, which nobody would test."""

    def test_package_targets_run_the_recipes(self):
        """They run the same recipes as the documentation."""
        makefile = read("Makefile")
        recipes = read("justfile")
        for target, recipe in (("buildrpm", "pkg-rpm-build"), ("builddeb", "pkg-deb-build")):
            with self.subTest(target=target):
                self.assertRegex(makefile, rf"(?m)^{target}: *\n\t+just {recipe}\n")
                self.assertRegex(recipes, rf"(?m)^{recipe}:")


class TestPackageVersion(unittest.TestCase):
    """Upgrades depend on the version of the packages."""

    def test_pre_releases_sort_before_the_release(self):
        """A tilde makes 0.12.0~rc2 older than 0.12.0."""
        for version, expected in (
            ("0.12.0", "0.12.0"),
            ("0.12.0rc2", "0.12.0~rc2"),
            ("0.12.0b1", "0.12.0~b1"),
            ("0.12.0.dev3", "0.12.0~dev3"),
        ):
            with self.subTest(version=version):
                self.assertEqual(PACKAGE_VERSION["package_version"](version), expected)

    def test_rpm_version_is_the_version_of_lshell(self):
        """An RPM with an old version is never installed as an upgrade."""
        self.assertEqual(PACKAGE_VERSION["current_version"](), variables.__version__)
        spec_version = re.search(r"^Version:\s*(\S+)", read("rpm", "lshell.spec"), re.M)[1]
        self.assertEqual(
            spec_version, PACKAGE_VERSION["package_version"](variables.__version__)
        )

    def test_rpm_installs_the_configuration_where_lshell_reads_it(self):
        """lshell cannot start without /etc/lshell.conf."""
        files = read("rpm", "lshell.spec").partition("%files")[2]
        self.assertIn("%config(noreplace) %{_sysconfdir}/lshell.conf", files)
        self.assertNotIn("%{_prefix}/etc", files)

    def test_rpm_scripts(self):
        """The spec declares their commands, and they leave other files alone."""
        spec = read("rpm", "lshell.spec")
        self.assertIn("Requires(post): shadow-utils", spec)
        build = read("rpm", "scripts", "fedora-rpm-build.sh")
        for name in re.findall(r"^Source[1-9]:\s*(\S+)", spec, re.M):
            self.assertIn(f"/app/rpm/{name} ", build)
            self.assertNotIn("lshell.conf", read("rpm", name))

    def test_rpm_adds_the_shell_on_its_own_line(self):
        """The last line of /etc/shells may not be complete."""
        script = read("rpm", "postinstall")
        script = script[script.index("# On fresh install") :]
        for before in ("/bin/sh\n", "/bin/sh"):
            with self.subTest(before=before), tempfile.TemporaryDirectory() as directory:
                shells = os.path.join(directory, "shells")
                with open(shells, "w", encoding="utf-8") as handle:
                    handle.write(before)
                subprocess.run(
                    ["sh", "-euc", script.replace("/etc/shells", shells), "sh", "1"], check=True
                )
                self.assertEqual(read(shells), "/bin/sh\n/usr/bin/lshell\n")

    def test_deb_build_dependencies(self):
        """The build backend of pyproject.toml must be in Build-Depends."""
        backends = re.search(r"^requires = \[(.*?)\]", read("pyproject.toml"), re.M | re.S)[1]
        depends = re.search(r"^Build-Depends:(.*?)^\S", read("debian", "control"), re.M | re.S)[1]
        for name in re.findall(r"\"([a-z]+)", backends):
            if name != "wheel":  # python3-setuptools builds wheels itself
                self.assertIn(f"python3-{name}", depends)
        self.assertIn("dh-python", depends)
        script = read("debian", "scripts", "debian-deb-build.sh")
        self.assertIn("apt-get build-dep", script)
        self.assertNotIn("python3-setuptools", script)

    def test_deb_changelog_has_an_entry_for_this_release(self):
        """The build script only replaces the version of the first entry."""
        first = re.match(r"lshell \(([\d.]+)[~-]", read("debian", "changelog"))[1]
        release = PACKAGE_VERSION["current_version"]()
        self.assertEqual(first, re.match(r"[\d.]*\d", release)[0])

    def test_deb_version_uses_the_same_form(self):
        """The version in debian/changelog is replaced when the package is built."""
        script = read("debian", "scripts", "debian-deb-build.sh")
        self.assertIn("python3 scripts/package_version.py", script)
        self.assertNotIn("__version__", script)


if __name__ == "__main__":
    unittest.main()
