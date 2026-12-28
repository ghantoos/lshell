"""Tests for ~ in the value of a variable."""

from test.support import LshellTestCase

EXECUTORS = ("shellless", "bash_compat")


class TestAssignmentTilde(LshellTestCase):
    """A shell expands it when the variable is set."""

    def value(self, assignment, executor):
        """Set X and return what a command gets for "$X"."""
        config = self.config(
            allowed="['echo', 'export']", runtime_executor=executor
        )
        output = self.run_lshell(f'{assignment}\necho "<$X>"', config=config).stdout
        self.assertIn("<", output)
        return output.split("<", 1)[1].split(">", 1)[0]

    def test_expanded(self):
        """At the start of the value, and after a colon, as for PATH."""
        for executor in EXECUTORS:
            for text, expected in (
                ("X=~", self.home),
                ("X=~/a.txt", f"{self.home}/a.txt"),
                ("X=~/a:~/b", f"{self.home}/a:{self.home}/b"),
                ("X=~/'a  b'", f"{self.home}/a  b"),
            ):
                for assignment in (text, f"export {text}", f"A=1 {text}"):
                    with self.subTest(executor=executor, assignment=assignment):
                        self.assertEqual(self.value(assignment, executor), expected)

    def test_kept(self):
        """Quoted, escaped, or in the middle of a word, ~ is text."""
        for executor in EXECUTORS:
            for text, expected in (
                ("X='~/a'", "~/a"),
                ('X="~/a"', "~/a"),
                ("X=\\~/a", "~/a"),
                ("X=a~", "a~"),
                ("X=", ""),
                ("X='a  b;c'", "a  b;c"),
                ("X=$TERM/$TERM", "dumb/dumb"),
                ("X='$TERM'", "$TERM"),
                ("X=*", "*"),
            ):
                for assignment in (text, f"export {text}"):
                    with self.subTest(executor=executor, assignment=assignment):
                        self.assertEqual(self.value(assignment, executor), expected)

    def test_value_is_usable_as_a_path(self):
        """The case that users meet."""
        self.write("a.txt", "TEXT\n")
        output = self.run_lshell('X=~/a.txt\ncat "$X"').stdout
        self.assertIn("$ TEXT\n", output)

    def test_protected_variables(self):
        """They stay protected."""
        output = self.run_lshell("HOME=~/a\necho $HOME").stdout
        self.assertIn("forbidden environment variable: HOME", output)
        self.assertIn(f"$ {self.home}\n", output)
