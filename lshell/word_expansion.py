"""Quote-aware word expansion for the shellless runtime executor.

Authorization happens on the unexpanded command line, so expansion must never
change which program runs. The command word is therefore kept literal, values
are never re-parsed as shell text, and sudo/su operands always stay one word.
Arguments changed by expansion can be re-checked with policy_violation().
"""

import glob
import os
import re
import shlex
from typing import NamedTuple

from lshell import sec
from lshell import utils

_WHITESPACE = " \t\r\n"
_NO_FANOUT_COMMANDS = {"sudo", "su"}

# Internal markers. NUL cannot appear in argv or in environment values, and
# U+FDD0 is a Unicode noncharacter.
_FIELD_BREAK = "\0"
_EMPTY_QUOTES = "\ufdd0"


class ExpandedStage(NamedTuple):
    """One pipeline stage, ready to be executed without a shell."""

    argv: list
    assignments: list
    expanded_args: list


def _split_raw_words(text):
    """Split on unquoted whitespace (same boundaries as shlex), keeping quotes."""
    words = []
    current = []
    quote = None
    escaped = False

    for char in text:
        if quote is None and not escaped and char in _WHITESPACE:
            if current:
                words.append("".join(current))
                current = []
            continue

        current.append(char)
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote is not None:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char

    if current:
        words.append("".join(current))
    return words


def _value_tokens(value, literal):
    """Tokenize a variable value; braces and tildes in values stay literal."""
    if literal:
        return [(char, True) for char in value]
    return [
        (_FIELD_BREAK, False) if char in _WHITESPACE else (char, char in "{},~\\")
        for char in value
    ]


def _tokenize_word(raw, fanout):
    """Remove quotes and expand variables, returning (char, is_literal) tokens."""
    tokens = []
    quote = None
    index = 0

    while index < len(raw):
        char = raw[index]

        if quote == "'":
            if char == "'":
                quote = None
            else:
                tokens.append((char, True))
            index += 1
            continue

        if char == "\\" and index + 1 < len(raw):
            following = raw[index + 1]
            if quote == '"' and following not in '$`"\\':
                tokens.append((char, True))
            tokens.append((following, True))
            index += 2
            continue

        if char == quote:
            quote = None
            index += 1
            continue

        if char in "'\"" and quote is None:
            quote = char
            tokens.append((_EMPTY_QUOTES, True))
            index += 1
            continue

        if char == "$":
            value, consumed = utils._consume_env_var(raw, index)
            if value is not None:
                tokens.extend(_value_tokens(value, quote == '"' or not fanout))
                index += consumed
                continue
            if raw[index + 1 : index + 2] == "{":
                # Unsupported ${...} form: keep it literal, not a brace pattern.
                tokens.extend([("$", True), ("{", True)])
                index += 2
                continue

        tokens.append((char, quote is not None))
        index += 1

    return tokens


def _literal_text(tokens):
    return "".join(char for char, _literal in tokens if char != _EMPTY_QUOTES)


def _expand_braces(tokens):
    """Expand {a,b} groups, returning one token list per result."""
    if ("{", False) not in tokens:
        return [tokens]

    encoded = "".join(f"\\{char}" if literal else char for char, literal in tokens)
    results = sec._expand_brace_patterns(encoded)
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
        if char == "[" and tokens[index + 1 : index + 2] in (
            [(":", False)],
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
            field = _expand_tilde(field)
            pattern = _glob_pattern(field)
            matches = sorted(glob.glob(pattern)) if pattern else []
            # As in a shell, a pattern without any match is passed through.
            results.extend(matches or [_literal_text(field)])
    return results


def _expand_assignment(raw):
    """Expand NAME=value; the value is never split into several words."""
    tokens = _tokenize_word(raw, fanout=False)
    separator = next(i for i, (char, _literal) in enumerate(tokens) if char == "=")
    return (
        _literal_text(tokens[:separator]),
        _literal_text(_expand_tilde(tokens[separator + 1 :])),
    )


def expand_stage(stage_text):
    """Expand one pipeline stage, or return None when it cannot be parsed."""
    try:
        words = shlex.split(stage_text, posix=True)
    except ValueError:
        return None

    raw_words = _split_raw_words(stage_text)
    if len(raw_words) != len(words):
        return None

    position = 0
    assignments = []
    while position < len(words) and utils._is_assignment_word(words[position]):
        assignments.append(_expand_assignment(raw_words[position]))
        position += 1

    if position >= len(words) or not words[position]:
        return None

    # Policy authorized this exact command word: never expand it.
    argv = [words[position]]
    expanded_args = []
    fanout = argv[0] not in _NO_FANOUT_COMMANDS
    for raw, word in zip(raw_words[position + 1 :], words[position + 1 :]):
        results = _expand_argument(raw, fanout)
        argv.extend(results)
        if results != [word]:
            expanded_args.extend(results)

    return ExpandedStage(argv, assignments, expanded_args)


def policy_violation(stage, conf):
    """Re-check expanded arguments, returning (message type, item) or None."""
    if not conf or not stage.expanded_args:
        return None

    path_acl = conf.get("path")
    if path_acl:
        allowed_roots = sec._split_path_acl_entries(path_acl[0])
        denied_roots = sec._split_path_acl_entries(path_acl[1])
        for arg in stage.expanded_args:
            if not (sec._looks_like_path_token(arg) or os.path.lexists(arg)):
                continue
            resolved = os.path.realpath(arg)
            if not sec._is_path_allowed(resolved, allowed_roots, denied_roots):
                return "path", sec._format_path_for_message(resolved)

    extensions = conf.get("allowed_file_extensions")
    if extensions and sec.should_enforce_file_extensions(stage.argv[0]):
        allowed, disallowed = sec.check_allowed_file_extensions(
            shlex.join(stage.argv), extensions
        )
        if not allowed:
            return f"file extension {disallowed}", " ".join(stage.argv)

    return None
