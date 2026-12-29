"""Tests for the maximum number of words that braces may give."""

import unittest

from test.support import LshellTestCase

from lshell import sec


class TestBraceLimit(LshellTestCase):
    """A pattern over the limit must give an error, not wrong arguments."""

    def test_limit(self):
        """256 words are accepted, 257 are refused with a message."""
        for executor in ("shellless", "bash_compat"):
            config = self.config(runtime_executor=executor)
            for pattern, accepted in (
                ("{1..256}", True),
                ("{1..257}", False),
                ("{1..16}{1..16}", True),
                ("{1..16}{1..17}", False),
                ("{0..1000..10}", True),
                ("x{300..1}y", False),
            ):
                with self.subTest(executor=executor, pattern=pattern):
                    output = self.run_lshell(
                        f"echo {pattern}\necho status $?", config=config
                    ).stdout
                    self.assertIn(f"$ status {0 if accepted else 1}\n", output)
                    message = f"lshell: {pattern} gives more than 256 words"
                    self.assertEqual(message in output, not accepted, output)
                    self.assertNotIn(f"$ {pattern}", output)

    def test_paths_over_the_limit_are_refused(self):
        """The path policy cannot check them, so they stay forbidden."""
        self.assertEqual(sec.expand_shell_wildcards("/tmp/" + "{a,b}" * 9), [])
        output = self.run_lshell("cat ./" + "{a,b}" * 9).stdout
        self.assertIn("lshell: forbidden path", output)

    def test_quoted_braces_are_text(self):
        """No limit applies to text that is not expanded."""
        self.assertIn("$ {1..300}\n", self.run_lshell("echo '{1..300}'").stdout)


if __name__ == "__main__":
    unittest.main()
