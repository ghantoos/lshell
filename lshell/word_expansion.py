"""Quote-aware word expansion for the runtime executors.

Authorization happens on the unexpanded command line, so expansion must never
change which program runs. The command word is therefore kept literal, values
are never re-parsed as shell text, and sudo/su operands always stay one word.
The words that will really run are checked again with policy_violation(), as the
command line may stand for other paths: '$X/a' names a file when it is quoted.
"""

import glob
import os
import re
import shlex
from typing import NamedTuple

from lshell import expansion_inspector
from lshell import lexer
from lshell import sec
from lshell import transfer

_VARIABLE_NAME_RE = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*)?")
_WHITESPACE = lexer.WHITESPACE
_NO_FANOUT_COMMANDS = {"sudo", "su"}
# What git clients start over SSH. They only send the path of a repository.
_GIT_SERVER_COMMANDS = {"git-receive-pack", "git-upload-archive", "git-upload-pack"}

# Internal markers. NUL cannot appear in argv or in environment values, and
# U+FDD0 is a Unicode noncharacter.
_FIELD_BREAK = "\0"
_EMPTY_QUOTES = "\ufdd0"

_BRACE_RANGE_RE = re.compile(
    r"\{(?:(-?\d+)\.\.(-?\d+)|([A-Za-z])\.\.([A-Za-z]))(?:\.\.(-?\d+))?\}"
)
# ASCII ranges, as Python's glob has no character classes.
_CHARACTER_CLASSES = {
    "alnum": "A-Za-z0-9",
    "alpha": "A-Za-z",
    "digit": "0-9",
    "lower": "a-z",
    "upper": "A-Z",
    "xdigit": "0-9A-Fa-f",
}


class ExpandedStage(NamedTuple):
    """One pipeline stage, ready to be executed without a shell."""

    argv: list
    assignments: list


def variable_name(text, start):
    """Return the name that follows a "$", or an empty string."""
    return _VARIABLE_NAME_RE.match(text, start)[0]


def _value_tokens(value, literal):
    """Tokenize a variable value; braces and tildes in values stay literal."""
    if literal:
        return [(char, True) for char in value]
    return [
        (_FIELD_BREAK, False) if char in _WHITESPACE else (char, char in "{},~\\")
        for char in value
    ]


def _tokenize_word(raw, fanout, quoted=False):
    """Remove quotes and expand variables, returning (char, is_literal) tokens.

    quoted tells that raw is the operand of a ${...} inside double quotes.
    """
    tokens = []
    position = 0
    for piece in lexer.pieces(raw, quoted):
        if piece.start < position:
            continue
        position = piece.end
        text = raw[piece.start : piece.end]
        value = None
        if piece.kind == lexer.SINGLE_QUOTED:
            tokens.append((_EMPTY_QUOTES, True))
            text = piece.body
        elif piece.kind == lexer.DOUBLE_QUOTE:
            tokens.append((_EMPTY_QUOTES, True))
            text = ""
        elif piece.kind == lexer.ESCAPED:
            text = lexer.unescape(piece, text)
        elif piece.kind == lexer.PARAMETER:
            expanded = _parameter_tokens(piece, fanout)
            if expanded is not None:
                tokens.extend(expanded)
                continue
        elif text == "$":
            name = variable_name(raw, piece.end)
            if name:
                value = os.environ.get(name, "")
                position += len(name)

        if value is not None:
            tokens.extend(_value_tokens(value, piece.in_double or not fanout))
        else:
            literal = piece.in_double or piece.kind != lexer.PLAIN
            tokens.extend((char, literal) for char in text)
    return tokens


def _parameter_tokens(piece, fanout):
    """Expand ${...}, returning (char, is_literal) tokens, or None when unsupported."""
    parameter = expansion_inspector.split_parameter(piece.body)
    if not parameter:
        return None
    name, operator, operand = parameter
    literal = piece.in_double or not fanout
    if name.startswith("#"):
        return [(char, True) for char in str(len(os.environ.get(name[1:], "")))]
    if operator[-1:] in ("=", "?"):
        return None

    value = os.environ.get(name)
    is_set = bool(value) if operator.startswith(":") else value is not None
    if is_set == operator.endswith("+") and operator:
        # Only spaces and wildcards keep their meaning in the operand.
        return [
            (_FIELD_BREAK, False)
            if token[0] in _WHITESPACE and not token[1] and fanout
            else (token[0], token[1] or token[0] in "{},~")
            for token in _tokenize_word(operand, fanout, quoted=piece.in_double)
        ]
    return _value_tokens("" if operator.endswith("+") else value or "", literal)


def _literal_text(tokens):
    return "".join(char for char, _literal in tokens if char != _EMPTY_QUOTES)


def _expand_range(match):
    """Turn a {1..3} or {a..c} match into the equivalent {1,2,3} list."""
    first, last, first_char, last_char, step = match.groups()
    if first is None:
        first, last = ord(first_char), ord(last_char)
        convert = chr
    else:
        padded = any(re.match(r"-?0\d", bound) for bound in (first, last))
        width = max(len(first), len(last)) if padded else 0
        first, last = int(first), int(last)

        def convert(number):
            return f"{number:0{width}d}"

    step = abs(int(step or 1)) or 1
    if abs(last - first) // step >= sec.MAX_BRACE_EXPANSIONS:
        raise sec.BraceExpansionLimit(match.group(0))
    if last < first:
        numbers = range(first, last - 1, -step)
    else:
        numbers = range(first, last + 1, step)
    values = [convert(number) for number in numbers]
    return values[0] if len(values) == 1 else "{" + ",".join(values) + "}"


def _expand_braces(tokens):
    """Expand {a,b} groups, returning one token list per result."""
    if ("{", False) not in tokens:
        return [tokens]

    encoded = "".join(f"\\{char}" if literal else char for char, literal in tokens)
    try:
        results = sec._expand_brace_patterns(
            _BRACE_RANGE_RE.sub(_expand_range, encoded)
        )
    except sec.BraceExpansionLimit as exception:
        # Name the word as it was typed.
        raise sec.BraceExpansionLimit(_literal_text(tokens)) from exception
    if results is None:
        return [tokens]

    return [
        [
            (match[-1], len(match) == 2)
            for match in re.findall(r"\\.|[^\\]", result, re.DOTALL)
        ]
        for result in results
    ]


def _split_fields(tokens):
    """Split tokens at whitespace that came from unquoted variable values."""
    fields = [[]]
    for token in tokens:
        if token[0] == _FIELD_BREAK:
            fields.append([])
        else:
            fields[-1].append(token)
    return [field for field in fields if field]


def _expand_assignment_tildes(tokens):
    """Expand ~ after the first = and after each : of a NAME=value word."""
    name = re.match(r"[A-Za-z_][A-Za-z0-9_]*=", "".join(char for char, _literal in tokens))
    if not name or any(literal for _char, literal in tokens[: name.end()]):
        return tokens

    result = tokens[: name.end()]
    part = []
    for token in tokens[name.end() :] + [None]:
        if token in ((":", False), None):
            result += _expand_tilde(part) + ([token] if token else [])
            part = []
        else:
            part.append(token)
    return result


def _expand_tilde(tokens):
    """Expand an unquoted leading ~ or ~user."""
    if not tokens or tokens[0] != ("~", False):
        return tokens

    end = next(
        (index for index, (char, _literal) in enumerate(tokens) if char == "/"),
        len(tokens),
    )
    if any(literal for _char, literal in tokens[:end]):
        return tokens

    home = os.path.expanduser(_literal_text(tokens[:end]))
    return [(char, True) for char in home] + tokens[end:]


def _bracket_expression(tokens, start):
    """Return (pattern, next index) for the bracket at start.

    Pattern is None when Python's glob would not match what a shell matches.
    """
    index = start + 1
    body = []
    if index < len(tokens) and tokens[index] in (("!", False), ("^", False)):
        # Python's glob only understands '!' as negation.
        body.append("!")
        index += 1

    first = index
    while index < len(tokens):
        char, literal = tokens[index]
        if char == "]" and not literal and index > first:
            return f"[{''.join(body)}]", index + 1
        if char == _EMPTY_QUOTES:
            index += 1
            continue
        if literal and char in "]-!^":
            return None, index
        if char == "[" and tokens[index + 1 : index + 2] == [(":", False)]:
            text = "".join(token[0] for token in tokens[index : index + 10])
            name = re.match(r"\[:(\w+):\]", text)
            if not name or name[1] not in _CHARACTER_CLASSES:
                return None, index
            body.append(_CHARACTER_CLASSES[name[1]])
            index += len(name[0])
            continue
        if char == "[" and tokens[index + 1 : index + 2] in (
            [(".", False)],
            [("=", False)],
        ):
            return None, index
        body.append(char)
        index += 1

    return None, index


def _glob_pattern(tokens):
    """Return a pattern for Python's glob, or None when there is no wildcard."""
    pattern = []
    has_wildcard = False
    index = 0

    while index < len(tokens):
        char, literal = tokens[index]
        if char == "[" and not literal:
            expression, next_index = _bracket_expression(tokens, index)
            if expression is None:
                return None
            pattern.append(expression)
            has_wildcard = True
            index = next_index
            continue
        if char in "*?" and not literal:
            pattern.append(char)
            has_wildcard = True
        elif char != _EMPTY_QUOTES:
            pattern.append(glob.escape(char))
        index += 1

    return "".join(pattern) if has_wildcard else None


def _expand_argument(raw, fanout):
    """Expand one raw argument into the argv entries it stands for."""
    tokens = _tokenize_word(raw, fanout)
    if not fanout:
        return [_literal_text(tokens)]

    results = []
    for candidate in _expand_braces(tokens):
        for field in _split_fields(candidate):
            field = _expand_assignment_tildes(_expand_tilde(field))
            pattern = _glob_pattern(field)
            matches = sorted(glob.glob(pattern)) if pattern else []
            # As in a shell, a pattern without any match is passed through.
            results.extend(matches or [_literal_text(field)])
    return results


def _expand_assignment(raw):
    """Expand NAME=value; the value is never split into several words."""
    tokens = _expand_assignment_tildes(_tokenize_word(raw, fanout=False))
    name, _separator, value = _literal_text(tokens).partition("=")
    return name, value


def expand_assignment_words(raw_words):
    """Expand the arguments of export. A value is never split into several words."""
    return [
        _literal_text(_expand_assignment_tildes(_tokenize_word(raw, fanout=False)))
        for raw in raw_words
    ]


def expand_assignments(command):
    """Return the (name, value) pairs before a command, with their final values."""
    return [_expand_assignment(raw) for raw in lexer.parse_stage(command).assignments]


def expand_stage(stage_text):
    """Expand one pipeline stage, or return None when it cannot be parsed.

    Raise sec.BraceExpansionLimit when a word gives too many arguments.
    """
    try:
        stage = lexer.parse_stage(stage_text)
        # Policy authorized this exact command word: never expand it.
        argv = [lexer.unquote(raw) for raw in stage.words[:1]]
    except lexer.LexError:
        return None
    if not argv or not argv[0] or stage.redirections:
        return None

    fanout = argv[0] not in _NO_FANOUT_COMMANDS
    for raw in stage.words[1:]:
        argv.extend(_expand_argument(raw, fanout))
    return ExpandedStage(argv, [_expand_assignment(raw) for raw in stage.assignments])


def path_violation(paths, conf):
    """Check literal paths, returning (message type, item) or None."""
    for path in paths:
        # Programs such as git replace a "~" at the start by themselves, even a quoted one.
        for name in dict.fromkeys((path, os.path.expanduser(path))):
            resolved = os.path.realpath(name)
            if not sec.path_allowed(resolved, conf):
                return "path", sec._format_path_for_message(resolved)
    return None


def extension_violation(argv, conf):
    """Check the file extensions in argv, returning (message type, item) or None."""
    extensions = conf.get("allowed_file_extensions")
    if extensions and sec.should_enforce_file_extensions(argv[0]):
        allowed, disallowed = sec.check_allowed_file_extensions(
            shlex.join(argv), extensions, literal=True
        )
        if not allowed:
            return f"file extension {disallowed}", " ".join(argv)
    return None


def path_roots(conf):
    """Return the only directories that the user may reach, or [] without a limit."""
    roots = [os.path.normpath(root) for root in conf["path"][0]]
    return [] if os.sep in roots else roots


def hidden_arguments_violation(argv):
    """Refuse arguments that no transfer client sends, returning (message type, item) or None.

    rsync can read others from its input, and an option of git can start other programs.
    """
    if transfer.hides_rsync_arguments(argv):
        return "path", "rsync arguments read from its input"
    if argv and os.path.basename(argv[0]) in _GIT_SERVER_COMMANDS:
        option = next((word for word in argv[1:] if word.startswith("-")), None)
        if option:
            return "git option", option
    return None


def sudo_violation(argv, conf):
    """Check what sudo will run, returning (message type, item) or None."""
    if sec.refused_sudo_command(argv, conf.get("sudo_commands", [])) is None:
        return None
    return "sudo command", " ".join(argv)


def policy_violation(stage, conf):
    """Check the final words of a stage, returning (message type, item) or None."""
    if not conf:
        return None
    paths = sec._argv_path_tokens(stage.argv)
    return (
        sudo_violation(stage.argv, conf)
        or hidden_arguments_violation(stage.argv)
        or path_violation(paths, conf)
        or extension_violation(stage.argv, conf)
    )
