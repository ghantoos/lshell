"""Checks on the files used to build packages."""

import os
import re
import runpy
import unittest

from test.support import TOPDIR

from lshell import variables

PACKAGE_VERSION = runpy.run_path(os.path.join(TOPDIR, "scripts", "package_version.py"))


def read(*names):
    """Return the content of a file of the repository."""
    with open(os.path.join(TOPDIR, *names), encoding="utf-8") as handle:
        return handle.read()


class TestSmokeTests(unittest.TestCase):
    """--version and --help work without a usable configuration."""

    def test_a_session_runs_a_command(self):
        """Both packages need a real session to prove that they work."""
        for script in (
            ("debian", "scripts", "debian-deb-install-smoke.sh"),
            ("rpm", "scripts", "fedora-rpm-install-smoke.sh"),
        ):
            with self.subTest(script=script):
                self.assertRegex(read(*script), r"\| runuser -u nobody -- env HOME=/tmp lshell\)")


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
