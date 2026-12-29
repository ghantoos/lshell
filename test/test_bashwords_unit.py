"""lshell must expand words as bash does, or refuse them."""

import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lshell import bashwords


def expand(text):
    """Return the arguments that lshell expects bash to make of a text."""
    return [
        argument for word in bashwords.split_words(text) for argument in bashwords.expand(word)
    ]


def bash(text):
    """Return the arguments that bash makes of a text."""
    result = subprocess.run(
        ["bash", "-c", f"printf '%s\\0' {text}"],
        stdout=subprocess.PIPE,
        universal_newlines=True,
        check=True,
    )
    return result.stdout.split("\0")[:-1]


class TestBashWords(unittest.TestCase):
    """Compare with the bash of the system."""

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory(prefix="lshell-words-")
        self.addCleanup(tempdir.cleanup)
        self.home = os.path.realpath(tempdir.name)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.home)
        environment = patch.dict(os.environ, {"HOME": self.home})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("a", "b", ".h", "x y", "$x", "[a]", "a-b"):
            os.makedirs(os.path.join(name, "d"))

    def test_same_words_as_bash(self):
        """Quotes, lists, parameters, "~" and wildcards."""
        for text in (
            "a 'b c' \"d e\" f\\ g",
            "'$x' \\$x \"\\$x\" \"\\a\"",
            "{a,b}/c {a,{b,c}}d a{,b}",
            "'{a,b}' {a','b} \\{a,b} {a} {a,b",
            "{1..3} {03..1} {a..e..2} {3..1}x",
            "a/$1.. $@x $0 a$ '$1' $#",
            "~ ~/a '~' \\~/a a~",
            "* */d ?/d [ab]/d [!a]/d [^a]/d '*'/d",
            "'[a]'/d [a]/d '$x'/* none*",
        ):
            with self.subTest(text=text):
                self.assertEqual(sorted(expand(text)), sorted(bash(text)))

    def test_every_reading_of_a_tilde_after_equals(self):
        """Bash expands some of them: the one it chooses must be checked."""
        for text in ("a=~/x", "a=b:~/x", "a=~{,b}", "\\a=~/x"):
            with self.subTest(text=text):
                self.assertLessEqual(set(bash(text)), set(expand(text)))

    def test_unpredictable_words_are_refused(self):
        """Text that only bash can interpret is not guessed."""
        for text in ("$'\\x2f'", '$"a"', "$[1]", "~-/a", "~+/a", "~1", "$-", "a/$$",
                     "[[:alpha:]]*", "$HOME", "{1..99999}", "'a"):
            with self.subTest(text=text):
                with self.assertRaises(bashwords.UnpredictableWord):
                    expand(text)

    def test_parent_directory_in_wildcards(self):
        """Before bash 5.2, ".*" also matches ".."."""
        with patch("lshell.bashwords._bash_skips_dots", return_value=False):
            with self.assertRaises(bashwords.UnpredictableWord):
                expand(".*/d")
        with patch("lshell.bashwords._bash_skips_dots", return_value=True):
            self.assertEqual(expand(".*/d"), [".h/d"])

    def test_targets_of_redirections_are_words(self):
        """They are marked, as they always name a file."""
        words = bashwords.split_words("cat <a 2>&1 >>'b c'|d")
        self.assertEqual(
            [(word.text(), word.redirection) for word in words],
            [("cat", False), ("a", True), ("2", False), ("1", False), ("b c", True), ("d", False)],
        )


if __name__ == "__main__":
    unittest.main()
