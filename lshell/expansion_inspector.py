"""Shared expansion scanner/inspector used by sec and authorizer."""

import re
from typing import NamedTuple

from lshell import lexer

MAX_EXPANSION_RECURSION = 8
MAX_EXPANSION_SCAN_CHARS = 32768
MAX_EXPANSION_TOKENS = 512

_PARAMETER_RE = re.compile(r"#?[A-Za-z_][A-Za-z0-9_]*")
_PARAMETER_OPERATOR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(:?[-+=?])(.*)", re.DOTALL)


class _ShellExpansion(NamedTuple):
    """Parsed shell expansion from an input line."""

    kind: str
    body: str


class _ExpansionInspection(NamedTuple):
    """Security-oriented view of shell expansions in one command line."""

    executable_expansions: tuple
    parameter_path_probes: tuple
    malformed: bool


def _hides_substitution(body):
    """Return True when quotes in a ${...} or $((...)) body may hide a command.

    Whether a shell honors these quotes depends on the text around the expansion:
    it runs the command in "${NAME:-'$(command)'}".
    """
    return ("'" in body or "\\" in body) and ("$(" in body or "`" in body)


def split_parameter(body):
    """Return (name, operator, operand) for the body of a supported ${...}, or None.

    The operator and the operand are empty in ${NAME} and ${#NAME}.
    """
    if _PARAMETER_RE.fullmatch(body):
        return body, "", ""
    match = _PARAMETER_OPERATOR_RE.fullmatch(body)
    return match.groups() if match else None


def rejected_syntax_reason(line):
    """Describe the syntax that makes a line malformed, or return None."""
    if len(line) > MAX_EXPANSION_SCAN_CHARS:
        return f"a command line of more than {MAX_EXPANSION_SCAN_CHARS} characters"
    try:
        for piece in lexer.pieces(line):
            if _is_dollar_quote(line, piece):
                return "$'...' and $\"...\" quoting"
            if _is_here_document(line, piece):
                return "here-documents and here-strings (<<, <<<)"
            if piece.kind == lexer.PARAMETER and not split_parameter(piece.body):
                return f"parameter expansion ${{{piece.body}}}"
    except lexer.LexError:
        pass
    return None


def _is_dollar_quote(text, piece):
    return (
        lexer.is_active(piece)
        and text[piece.start] == "$"
        and text[piece.end : piece.end + 1] in ("'", '"')
    )


def _is_here_document(text, piece):
    return lexer.is_active(piece) and text.startswith("<<", piece.start)


def _direct_expansions(text, quoted, is_command):
    """Return the expansions of text, without those that are inside another one.

    Raise lexer.LexError when lshell does not support the text.
    """
    expansions = []
    for piece in lexer.pieces(text, quoted):
        if _is_dollar_quote(text, piece) or (is_command and _is_here_document(text, piece)):
            raise lexer.LexError("unsupported syntax")
        if piece.kind in lexer.EXPANSIONS:
            expansions.append(piece)
            if len(expansions) > MAX_EXPANSION_TOKENS:
                raise lexer.LexError("too many expansions")
    return expansions


def inspect_shell_expansions(line, max_parameter_depth=MAX_EXPANSION_RECURSION):
    """Collect recursive expansion checks for security policy evaluation."""
    executable_expansions = []
    parameter_path_probes = []
    malformed = len(line) > MAX_EXPANSION_SCAN_CHARS
    scanned_expansions = 0

    def _walk(text, depth, quoted):
        nonlocal malformed, scanned_expansions

        if depth > max_parameter_depth:
            malformed = True
            return
        try:
            expansions = _direct_expansions(text, quoted, is_command=depth == 0)
        except lexer.LexError:
            malformed = True
            return

        for piece in expansions:
            scanned_expansions += 1
            if scanned_expansions > MAX_EXPANSION_TOKENS:
                malformed = True
                return

            if piece.kind in (lexer.COMMAND, lexer.BACKTICK, lexer.PROCESS):
                if piece.body.strip(lexer.WHITESPACE):
                    executable_expansions.append(_ShellExpansion(piece.kind, piece.body))
                continue

            if _hides_substitution(piece.body):
                malformed = True
                continue

            if piece.kind == lexer.ARITHMETIC:
                _walk(piece.body, depth + 1, quoted=True)
                continue

            parameter = split_parameter(piece.body)
            if not parameter:
                malformed = True
                continue
            operand = parameter[2]
            if operand.strip(lexer.WHITESPACE):
                parameter_path_probes.append(operand)
                _walk(operand, depth + 1, quoted=piece.in_double)

    if not malformed:
        _walk(line, depth=0, quoted=False)
    return _ExpansionInspection(
        executable_expansions=tuple(executable_expansions),
        parameter_path_probes=tuple(parameter_path_probes),
        malformed=malformed,
    )


__all__ = [
    "MAX_EXPANSION_RECURSION",
    "inspect_shell_expansions",
    "rejected_syntax_reason",
    "split_parameter",
]
