"""Tests for allowed entries that contain arguments."""

import unittest

from test.support import LshellTestCase

ENTRIES = "['cat a.txt', 'echo  two', 'echo x y']"


class TestAllowedArguments(LshellTestCase):
    """Only the given arguments are allowed, whatever the spaces between them."""

    def setUp(self):
        super().setUp()
        for name in ("a.txt", "b.txt"):
            self.write(name, f"content of {name}\n")

    def output(self, line, executor, *arguments):
        """Run one line, typed or with -c."""
        config = self.config(allowed=ENTRIES, runtime_executor=executor)
        return self.run_lshell(line, *arguments, config=config).stdout

    def test_spaces_do_not_matter(self):
        """More or fewer spaces than in the entry are accepted."""
        for line, expected in (
            ("cat a.txt", "content of a.txt\n"),
            ("cat  a.txt", "content of a.txt\n"),
            ("  cat    a.txt  ", "content of a.txt\n"),
            ("echo two", "two\n"),
            ("echo   x  y", "x y\n"),
        ):
            for executor in ("shellless", "bash_compat"):
                with self.subTest(line=line, executor=executor):
                    self.assertIn(f"$ {expected}", self.output(line, executor))
                    self.assertEqual(self.output("", executor, "-c", line), expected)

    def test_other_arguments_are_refused(self):
        """Nothing else becomes allowed."""
        for line in (
            "cat",
            "cat  b.txt",
            "cat  a.txt b.txt",
            "cat  a.txt  b.txt",
            "cat 'a.txt '",
            "cat a.txt\\ ",
            "cat  -n a.txt",
            "cat  *.txt",
            "cata.txt",
            'echo "x  y"',
            'echo  "x y"',
            "echo x  y  z",
        ):
            for executor in ("shellless", "bash_compat"):
                with self.subTest(line=line, executor=executor):
                    output = self.output(line, executor)
                    self.assertIn("lshell: unknown syntax", output)
                    self.assertNotIn("content", output)


if __name__ == "__main__":
    unittest.main()
