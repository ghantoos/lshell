"""Tests for a dollar sign next to a quote."""

from test.support import LshellTestCase

EXECUTORS = ("shellless", "bash_compat")


class TestDollarQuotes(LshellTestCase):
    """Only an unquoted $ gives a quote another meaning."""

    def setUp(self):
        super().setUp()
        self.write("a.txt", "alpha beta\nbeta alpha\n")

    def output(self, line, executor):
        """Run one line and return the output."""
        config = self.config(
            allowed="['echo', 'grep']",
            runtime_executor=executor,
        )
        return self.run_lshell(line, config=config).stdout

    def test_dollar_inside_double_quotes_is_text(self):
        """It is the end of a line for grep, and an amount for people."""
        for executor in EXECUTORS:
            for line, expected in (
                ('grep "beta$" a.txt', "alpha beta"),
                ('echo "5$"', "5$"),
                ('echo "5$" "$TERM$"', "5$ dumb$"),
                ("echo \"$'a'\"", "$'a'"),
                ('echo "a$"b', "a$b"),
                ("""echo 'a$' "it's 5$" """, "a$ it's 5$"),
            ):
                with self.subTest(line=line, executor=executor):
                    self.assertIn(f"$ {expected}\n", self.output(line, executor))

    def test_commands_after_the_dollar_are_still_checked(self):
        """The quote closes, and the rest of the line keeps its meaning."""
        for executor in EXECUTORS:
            for line in ('echo "5$" && id', 'echo "5$"; id', 'echo "5$" "$(id)"'):
                with self.subTest(line=line, executor=executor):
                    self.assertNotIn("uid=", self.output(line, executor))

    def test_special_quotes_are_still_refused(self):
        """$'...' and $"..." are not supported."""
        for executor in EXECUTORS:
            for line in ("echo $'a'", 'echo $"a"', "echo \"5$\" $'a'"):
                with self.subTest(line=line, executor=executor):
                    self.assertIn(
                        "unsupported shell syntax: $'...' and $\"...\" quoting",
                        self.output(line, executor),
                    )
