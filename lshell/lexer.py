"""Read command lines like a shell does.

This is the only place that knows what quotes, backslashes and nested expansions mean.
The policy and both runtime executors use it, so that the words that are authorized are
the words that run. Nothing here depends on the configuration or on the environment.
"""

import re
from typing import NamedTuple

# What a shell uses to separate words. Other spaces of Unicode belong to words.
WHITESPACE = " \t\r\n"
OPERATORS = ("&&", "||", "|", ";", "&")
MAX_NESTING = 32

# Kinds of pieces.
PLAIN = "plain"  # one character that is not escaped, also inside double quotes
ESCAPED = "escaped"  # a backslash and the next character
SINGLE_QUOTED = "single-quoted"  # '...', with its quotes
DOUBLE_QUOTE = "double-quote"  # a " that starts or ends a quoted text
COMMAND = "command_substitution"  # $(...)
BACKTICK = "backtick"  # `...`
ARITHMETIC = "arithmetic_expansion"  # $((...))
PARAMETER = "parameter_expansion"  # ${...}
PROCESS = "process_substitution"  # <(...) and >(...)
EXPANSIONS = (COMMAND, BACKTICK, ARITHMETIC, PARAMETER, PROCESS)

_ASSIGNMENT_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")
_REDIRECTION_RE = re.compile(r"<<<|<<-|<<|>>|>\||>&|<&|<>|<|>")
_DESCRIPTOR_RE = re.compile(r"[0-9]+")
_DUPLICATE_RE = re.compile(r"[0-9]+-?|-")
_CONTROL_RE = re.compile(r"[\x00-\x1F\x7F]")


class LexError(ValueError):
    """The text is not complete, or not valid.

    missing tells what to add: "quote", "backslash" (the next character), or None.
    """

    def __init__(self, message, missing=None):
        super().__init__(message)
        self.missing = missing


class Piece(NamedTuple):
    """The smallest part of a command line that has one meaning."""

    start: int
    end: int
    kind: str
    in_double: bool
    body: str = ""  # the text inside '...' or inside an expansion


class Redirection(NamedTuple):
    """A redirection operator, with its file descriptor, and its raw target."""

    operator: str
    target: str


class Stage(NamedTuple):
    """One command of a pipeline. All its words are raw: they still have their quotes."""

    assignments: list
    words: list
    redirections: list


def _read_piece(text, index, in_double, depth):
    """Return the piece that starts at index."""
    char = text[index]
    pair = text[index : index + 2]
    if char == "\\":
        if index + 1 == len(text):
            raise LexError("a backslash ends the line", "backslash")
        return Piece(index, index + 2, ESCAPED, in_double)
    if char == '"':
        return Piece(index, index + 1, DOUBLE_QUOTE, in_double)
    if char == "'" and not in_double:
        end = text.find("'", index + 1)
        if end < 0:
            raise LexError("unterminated quote", "quote")
        return Piece(index, end + 1, SINGLE_QUOTED, False, text[index + 1 : end])
    if char == "`":
        return _read_backtick(text, index, in_double)

    if text.startswith("$((", index):
        # Quotes mean the same as inside double quotes.
        end = _find_end(text, index + 3, ")", True, depth + 1)
        if text[end + 1 : end + 2] != ")":
            raise LexError("unterminated arithmetic expansion")
        return Piece(index, end + 2, ARITHMETIC, in_double, text[index + 3 : end])
    if pair == "$(" or (pair in ("<(", ">(") and not in_double):
        kind = COMMAND if char == "$" else PROCESS
        end = _find_end(text, index + 2, ")", False, depth + 1)
        return Piece(index, end + 1, kind, in_double, text[index + 2 : end])
    if pair == "${":
        end = _find_end(text, index + 2, "}", in_double, depth + 1)
        return Piece(index, end + 1, PARAMETER, in_double, text[index + 2 : end])
    return Piece(index, index + 1, PLAIN, in_double)


def _read_backtick(text, index, in_double):
    """Return the `...` at index, whose body loses one level of backslashes."""
    end = index + 1
    while text[end : end + 1] not in ("`", ""):
        end += 2 if text[end] == "\\" else 1
    if end >= len(text):
        raise LexError("unterminated backtick")
    escaped = r'\\([$`"\\])' if in_double else r"\\([$`\\])"
    body = re.sub(escaped, r"\1", text[index + 1 : end])
    return Piece(index, end + 1, BACKTICK, in_double, body)


def _find_end(text, index, closing, quoted, depth):
    """Return the position of the character that closes an expansion."""
    if depth > MAX_NESTING:
        raise LexError(f"more than {MAX_NESTING} nested expansions")
    in_double = False
    parentheses = 0
    while index < len(text):
        char = text[index]
        if not in_double:
            if char == closing and parentheses == 0:
                return index
            if closing == ")":
                parentheses += {"(": 1, ")": -1}.get(char, 0)
        piece = _read_piece(text, index, quoted or in_double, depth)
        if piece.kind == DOUBLE_QUOTE:
            in_double = not in_double
        index = piece.end
    if in_double:
        raise LexError("unterminated quote", "quote")
    raise LexError("unterminated expansion")


def pieces(text, quoted=False):
    """Yield the pieces of text in order, or raise LexError where it stops being valid.

    Expansions are one piece: use pieces() again to read their body. quoted tells that
    text is the body of an expansion inside double quotes.
    """
    in_double = False
    index = 0
    while index < len(text):
        piece = _read_piece(text, index, quoted or in_double, 0)
        yield piece
        if piece.kind == DOUBLE_QUOTE:
            in_double = not in_double
        index = piece.end
    if in_double:
        raise LexError("unterminated quote", "quote")


def is_active(piece):
    """Return True for one character that is neither quoted nor escaped."""
    return piece.kind == PLAIN and not piece.in_double


def replace_body(piece, text, body):
    """Return the text of an expansion, with another body."""
    if piece.kind == BACKTICK:
        special = r'[`"\\]' if piece.in_double else r"[`\\]"
        return "`" + re.sub(special, r"\\\g<0>", body) + "`"
    if piece.kind == ARITHMETIC:
        return f"$(({body}))"
    return text[:2] + body + text[-1]


def strip_comment(line):
    """Remove an unquoted # comment, which must start a word."""
    start_of_word = True
    try:
        for piece in pieces(line):
            active = is_active(piece)
            char = line[piece.start]
            if active and char == "#" and start_of_word:
                return line[: piece.start]
            start_of_word = active and char in WHITESPACE + ";|&()<>"
    except LexError:
        pass  # The caller reads the line again, and reports it.
    return line


def has_unquoted_control(line):
    """Return True for a control character that is not a tab or a line break in quotes.

    A shell would read an unquoted line break as the end of the command. The commands of
    $(...) and `...` are left out: they are read again on their own.
    """
    if not _CONTROL_RE.search(line):
        return False
    if _CONTROL_RE.search(line.replace("\n", "").replace("\t", "")):
        return True
    try:
        for piece in pieces(line):
            quoted = piece.kind == SINGLE_QUOTED or (piece.kind == PLAIN and piece.in_double)
            if quoted or piece.kind in (COMMAND, BACKTICK, PROCESS):
                continue
            if _CONTROL_RE.search(line, piece.start, piece.end):
                return True
    except LexError:
        return True
    return False


def join_lines(line, reason):
    """Return what is typed so far, ready for the next line. See continuation()."""
    # A shell removes a final backslash, but a line break in quotes belongs to the text.
    return line[:-1] if reason == "backslash" else line + "\n"


def continuation(line):
    """Return "quote" or "backslash" when a line goes on, or None when it is complete."""
    try:
        for _piece in pieces(strip_comment(line)):
            pass
    except LexError as error:
        return error.missing
    return None


def _operator_at(line, index, previous):
    """Return the operator that separates two commands at index, or None."""
    after = previous if previous in ("<", ">") else None
    for operator in OPERATORS:
        if line.startswith(operator, index):
            # The end of a redirection: 2>&1, <&3, >|file.
            is_target = (after and operator[0] == "&") or (after == ">" and operator == "|")
            return None if is_target else operator
    return None


def split_sequence(line):
    """Return the commands and operators of a line, or None when it is not valid."""
    tokens = []
    start = end = None
    operator_end = 0
    previous = None  # the previous character, when a shell gives it a meaning

    def add_command():
        if start is not None:
            tokens.append(line[start:end])

    try:
        for piece in pieces(line):
            if piece.start < operator_end:
                continue
            char = line[piece.start] if is_active(piece) else None
            operator = _operator_at(line, piece.start, previous) if char else None
            previous = char
            if operator:
                add_command()
                tokens.append(operator)
                start = None
                operator_end = piece.start + len(operator)
            elif char is None or char not in WHITESPACE:
                start = piece.start if start is None else start
                end = piece.end
    except LexError:
        return None
    add_command()

    for position, token in enumerate(tokens):
        if token in OPERATORS and (position == 0 or tokens[position - 1] in OPERATORS):
            return None
    if tokens and tokens[-1] in ("&&", "||", "|"):
        return None
    return tokens


def split_words(text):
    """Return the raw words of text. A redirection operator is no separator here."""
    words = []
    start = None
    end = 0
    for piece in pieces(text):
        end = piece.end
        if is_active(piece) and text[piece.start] in WHITESPACE:
            if start is not None:
                words.append(text[start : piece.start])
                start = None
        elif start is None:
            start = piece.start
    if start is not None:
        words.append(text[start:end])
    return words


def duplicates_descriptor(redirection):
    """Return True for a redirection like 2>&1, which opens no file."""
    return bool(
        redirection.operator.endswith("&")
        and _DUPLICATE_RE.fullmatch(redirection.target)
    )


def _split_redirections(text):
    """Return the raw words and the redirection operators of text, in order."""
    items = []
    start = None
    position = 0
    for piece in pieces(text):
        if piece.start < position:
            if piece.end > position:
                raise LexError("ambiguous redirection")
            continue
        active = is_active(piece)
        char = text[piece.start]
        position = piece.end
        if active and char in "<>":
            word = text[start : piece.start] if start is not None else ""
            descriptor = word if _DESCRIPTOR_RE.fullmatch(word) else ""
            if word and not descriptor:
                items.append(word)
            operator = _REDIRECTION_RE.match(text, piece.start)[0]
            items.append(Redirection(descriptor + operator, ""))
            position = piece.start + len(operator)
            start = None
        elif active and char in WHITESPACE:
            if start is not None:
                items.append(text[start : piece.start])
                start = None
        elif start is None:
            start = piece.start
    if start is not None:
        items.append(text[start:])
    return items


def parse_stage(text):
    """Read one command of a pipeline, or raise LexError."""
    stage = Stage([], [], [])
    items = iter(_split_redirections(text))
    for item in items:
        if isinstance(item, Redirection):
            target = next(items, None)
            if not isinstance(target, str):
                raise LexError("redirection without a target")
            stage.redirections.append(item._replace(target=target))
        elif not stage.words and assignment_name(item):
            stage.assignments.append(item)
        else:
            stage.words.append(item)
    return stage


def assignment_name(raw):
    """Return the variable that a raw word sets, when it is before a command, or None.

    As in a shell, the name and the "=" are not quoted: "X"=1 is the name of a command.
    """
    match = _ASSIGNMENT_RE.match(raw)
    return match[1] if match else None


def unescape(piece, text):
    """Return what an ESCAPED piece stands for."""
    if piece.in_double and text[1] not in '$`"\\':
        return text
    return text[1]


def unquote(raw):
    """Return a raw word without its quotes. Expansions keep their text."""
    result = []
    for piece in pieces(raw):
        text = raw[piece.start : piece.end]
        if piece.kind == SINGLE_QUOTED:
            text = piece.body
        elif piece.kind == DOUBLE_QUOTE:
            text = ""
        elif piece.kind == ESCAPED:
            text = unescape(piece, text)
        result.append(text)
    return "".join(result)
