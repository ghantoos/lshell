"""Compare the manual page with the options that lshell knows."""

import re
import unittest

from test.support import TOPDIR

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


if __name__ == "__main__":
    unittest.main()
