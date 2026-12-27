"""Print the version of lshell in the form used by Debian and RPM packages.

Package managers sort 0.12.0rc2 after 0.12.0. With a tilde, 0.12.0~rc2 comes first.
"""

import pathlib
import re


def package_version(version):
    """Convert a Python version such as 0.12.0rc2."""
    return re.sub(r"\.?(a|b|rc|dev)(\d+)$", r"~\1\2", version)


def current_version():
    """Read the version without importing lshell."""
    source = pathlib.Path(__file__).parent.parent / "lshell" / "variables.py"
    return re.search(r'^__version__ = "(.+)"', source.read_text("utf-8"), re.M)[1]


if __name__ == "__main__":
    print(package_version(current_version()))
