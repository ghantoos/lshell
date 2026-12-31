"""Tests for the only reader of quotes and expansions in command lines."""

import os
import shutil
import subprocess
import unittest

from lshell import lexer


def kinds(line, quoted=False):
    """Return the expansions of a line, as (kind, body)."""
    return [
        (piece.kind, piece.body)
        for piece in lexer.pieces(line, quoted)
        if piece.kind in lexer.EXPANSIONS
    ]


class TestPieces(unittest.TestCase):
    """Find where quotes and expansions end."""

    def test_expansions(self):
        """A closing character inside quotes or a nested expansion does not count."""
        for line, expected in (
            ("$(echo ')')", [(lexer.COMMAND, "echo ')'")]),
            ('$(echo ")" b)', [(lexer.COMMAND, 'echo ")" b')]),
            ("$(echo \\))", [(lexer.COMMAND, "echo \\)")]),
            ("$(a $(b (c)) d)e", [(lexer.COMMAND, "a $(b (c)) d")]),
            ('"$(echo \'"\')"', [(lexer.COMMAND, "echo '\"'")]),
            ("${X:-$(echo })}", [(lexer.PARAMETER, "X:-$(echo })")]),
            ("${X:-'}'}", [(lexer.PARAMETER, "X:-'}'")]),
            ('"${X:-it\'s}"', [(lexer.PARAMETER, "X:-it's")]),
            ("$((1+(2)))", [(lexer.ARITHMETIC, "1+(2)")]),
            ("<(ls a) >(cat)", [(lexer.PROCESS, "ls a"), (lexer.PROCESS, "cat")]),
            ('"<(ls)" \'$(ls)\' \\$(ls)', []),
        ):
            with self.subTest(line=line):
                self.assertEqual(kinds(line), expected)

    def test_backtick_bodies_lose_one_level_of_backslashes(self):
        """The body is the command that a shell would run."""
        for line, expected in (
            ("`echo \\$X`", "echo $X"),
            ("`echo \\`date\\``", "echo `date`"),
            ("`echo \\\\\\$X`", "echo \\$X"),
            ('`echo \\"a`', 'echo \\"a'),
            ('"`echo \\"a\\"`"', 'echo "a"'),
        ):
            with self.subTest(line=line):
                self.assertEqual(kinds(line), [(lexer.BACKTICK, expected)])
                piece = next(p for p in lexer.pieces(line) if p.kind == lexer.BACKTICK)
                text = line[piece.start : piece.end]
                same = lexer.replace_body(piece, text, piece.body)
                self.assertEqual(
                    kinds(same, piece.in_double), [(lexer.BACKTICK, expected)]
                )

    def test_incomplete_text(self):
        """The error tells whether another line can complete the text."""
        for line, missing in (
            ("'a", "quote"),
            ('"a', "quote"),
            ('$(echo "a', "quote"),
            ("a\\", "backslash"),
            ("$(a", None),
            ("`a", None),
            ("${a", None),
            ("$((1)", None),
        ):
            with self.subTest(line=line):
                with self.assertRaises(lexer.LexError) as raised:
                    list(lexer.pieces(line))
                self.assertEqual(raised.exception.missing, missing)
                self.assertIsNone(lexer.split_sequence(line))

    def test_nesting_is_limited(self):
        """A deeply nested line gives an error, and quickly."""
        for opening in ("$(", "${X:-", '"$('):
            with self.assertRaises(lexer.LexError):
                list(lexer.pieces(opening * 10000))


class TestSequence(unittest.TestCase):
    """Separate the commands of a line."""

    def test_redirections_are_not_operators(self):
        """The "&" and "|" that end a redirection do not separate commands."""
        for line, expected in (
            ("a 2>&1", ["a 2>&1"]),
            ("a <&3", ["a <&3"]),
            ("a >|b", ["a >|b"]),
            ("a \\>&b", ["a \\>", "&", "b"]),
            ("a \\<&b", ["a \\<", "&", "b"]),
            ("a '>'&b", ["a '>'", "&", "b"]),
            ("a > &b", ["a >", "&", "b"]),
            ("a >b|c", ["a >b", "|", "c"]),
        ):
            with self.subTest(line=line):
                self.assertEqual(lexer.split_sequence(line), expected)

    def test_spaces_around_commands(self):
        """Only the spaces that separate words are removed."""
        for line, expected in (
            (" a ; b\t", ["a", ";", "b"]),
            ("a\\ ;b", ["a\\ ", ";", "b"]),
            ("a\u00a0;b", ["a\u00a0", ";", "b"]),
            (" ", []),
        ):
            with self.subTest(line=line):
                self.assertEqual(lexer.split_sequence(line), expected)


class TestStage(unittest.TestCase):
    """Read the words of one command."""

    def test_assignments_and_redirections(self):
        """The name of the command is the first word that is neither."""
        for text, assignments, words, redirections in (
            ("X=1 a b", ["X=1"], ["a", "b"], []),
            ("X=1> f a b", ["X=1"], ["a", "b"], [(">", "f")]),
            ("X=1>f a", ["X=1"], ["a"], [(">", "f")]),
            ("2>f X=1 a", ["X=1"], ["a"], [("2>", "f")]),
            ("a2>f", [], ["a2"], [(">", "f")]),
            ("a 2>f 2>&1", [], ["a"], [("2>", "f"), ("2>&", "1")]),
            ("a \\2>f", [], ["a", "\\2"], [(">", "f")]),
            ('"X"=1 a', [], ['"X"=1', "a"], []),
            ('X"="1 a', [], ['X"="1', "a"], []),
            ("X\\=1 a", [], ["X\\=1", "a"], []),
            ("\u00c9=1 a", [], ["\u00c9=1", "a"], []),
            ("a X=1", [], ["a", "X=1"], []),
            ("a $(b > c) d", [], ["a", "$(b > c)", "d"], []),
            ("a ${X:-b c}", [], ["a", "${X:-b c}"], []),
            ("a\u00a0b", [], ["a\u00a0b"], []),
        ):
            with self.subTest(text=text):
                stage = lexer.parse_stage(text)
                self.assertEqual(stage.assignments, assignments)
                self.assertEqual(stage.words, words)
                self.assertEqual([tuple(item) for item in stage.redirections], redirections)

    def test_invalid_redirections(self):
        """A redirection needs one target."""
        for text in ("a >", "a > > b", "a >>(b)", "a <<(b)"):
            with self.subTest(text=text), self.assertRaises(lexer.LexError):
                lexer.parse_stage(text)

    def test_words_are_those_of_bash(self):
        """Quotes, backslashes and nested quotes give the words that bash finds."""
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash is not installed")
        text = r"""a\ b 'c d' "e\"f" "\$g\h" i"j k"'l'm \\ "" 'n\o' "it's" p\'q "r\\s" """
        output = subprocess.run(
            [bash, "-c", f"printf '%s\\0' {text}"],
            capture_output=True,
            check=True,
            env={"PATH": os.environ["PATH"]},
        ).stdout.decode()
        words = [lexer.unquote(raw) for raw in lexer.split_words(text)]
        self.assertEqual("".join(f"{word}\0" for word in words), output)


if __name__ == "__main__":
    unittest.main()
