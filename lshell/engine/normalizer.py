"""Canonical AST normalizer for v2 engine."""

from lshell import utils
from lshell.engine.ast import CanonicalAST, CanonicalCommand
from lshell.lexer import OPERATORS


def normalize(parsed_ast):
    """Normalize parse output into canonical command nodes."""
    commands = []
    parse_error = parsed_ast.parse_error
    for index, item in enumerate(parsed_ast.sequence):
        if item in OPERATORS:
            continue

        # The runtime executors read the same words from the same text.
        executable, argument, words, assignments = utils._parse_command(item)
        if executable is None:
            parse_error = True
            break

        commands.append(
            CanonicalCommand(
                index=index,
                raw=item,
                executable=executable,
                argument=argument,
                args=tuple(words[len(assignments) + 1 :]),
                assignments=tuple(assignments),
                full_command=utils.command_text(item),
            )
        )

    return CanonicalAST(
        line=parsed_ast.line,
        sequence=parsed_ast.sequence,
        commands=tuple(commands),
        parse_error=parse_error,
        error="unknown syntax" if parse_error else "",
    )
