"""Completion functions for lshell"""

import os
import re
from typing import NamedTuple

from lshell import builtincmd
from lshell import sec
from lshell import utils


def completedefault(*ignored):
    """Method called to complete an input line when no command-specific
    complete_*() method is available.

    By default, it returns an empty list.

    """
    return []


def completenames(conf, text, line, *ignored):
    """This method is meant to override the original completenames method
    to overload it's output with the command available in the 'allowed'
    variable. This is useful when typing 'tab-tab' in the command prompt
    """
    commands = [
        command
        for command in conf["allowed"]
        if command not in builtincmd.UNSUPPORTED_BUILTINS
    ]

    # Handle local relative commands explicitly allowed as "./foo".
    # readline tokenization may provide either "foo" or "./foo" as text,
    # depending on completer delimiters/platform.
    if line.startswith("./") or text.startswith("./"):
        prefix = text[2:] if text.startswith("./") else text
        matches = [cmd for cmd in commands if cmd.startswith(f"./{prefix}")]
        if text.startswith("./"):
            return matches
        return [cmd[2:] for cmd in matches]

    return [cmd for cmd in commands if cmd.startswith(text)]


def complete_sudo(conf, text, line, begidx, endidx):
    """complete sudo command"""
    return [a for a in conf["sudo_commands"] if a.startswith(text)]


def last_command(line):
    """Return the command that is being typed, after the last operator.

    An operator inside quotes, or after a backslash, belongs to a word.
    """
    # pylint: disable=protected-access
    operators = [match.end() for match in re.finditer(r"[&|;]", utils._mask_quoted(line))]
    return line[operators[-1] if operators else 0 :].lstrip()


class _Word(NamedTuple):
    """The word that is being typed."""

    start: int
    raw: str
    value: str
    quote: str


def _word_before_cursor(text):
    """Return the last word of a command line, or None when it ends with a backslash."""
    start = len(text)
    value = []
    quote = ""
    escaped = False
    for index, char in enumerate(text):
        if not quote and not escaped and char in " \t":
            start = len(text)
            value = []
            continue
        start = min(start, index)
        if escaped:
            if quote and char not in '$`"\\':
                value.append("\\")
            value.append(char)
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif char == quote:
            quote = ""
        elif char in "'\"" and not quote:
            quote = char
        else:
            value.append(char)
    if escaped:
        return None
    return _Word(start, text[start:], "".join(value), quote)


def _quote_text(text, quote, at_start):
    """Write the end of a name so that it is read as plain text."""
    if quote == "'":
        return text.replace("'", "'\\''")
    if quote:
        return re.sub(r'["$`\\]', r"\\\g<0>", text)
    text = re.sub(r"[^\w@%+=:,./~^-]", r"\\\g<0>", text)
    return f"\\{text}" if at_start and text.startswith("~") else text


def _completed_words(word, begidx, names):
    """Return what replaces the text after begidx, for each name.

    names starts with what was typed after the last slash. That part is kept as it is,
    with its quotes, and the rest is added in the same way.
    """
    prefix = word.value.rpartition("/")[2]
    kept = max(begidx - word.start, word.raw.rfind("/") + 1)
    results = []
    for name in names:
        # Command lines cannot contain control characters.
        if re.search(r"[\x00-\x1f\x7f]", name):
            continue
        rest = _quote_text(name[len(prefix) :], word.quote, not word.raw)
        end = "" if name.endswith("/") else f"{word.quote} "
        results.append((word.raw + rest + end)[kept:])
    return results


def _directory_and_prefix(conf, word):
    """Return the real directory to list, and the start of the names in it."""
    path = word.value
    if word.raw.startswith("~/"):
        path = conf["home_path"] + path[1:]
    directory, _slash, prefix = path.rpartition("/")
    if _slash:
        directory = directory or "/"
    return os.path.realpath(os.path.join(os.getcwd(), directory)), prefix


def _directory_names(directory, prefix):
    """Return (name, is a directory) for the names that start with prefix."""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return [
        (name, os.path.isdir(os.path.join(directory, name)))
        for name in names
        if name.startswith(prefix)
    ]


def complete_change_dir(conf, text, line, begidx, endidx):
    """complete directories"""
    word = _word_before_cursor(line[:endidx])
    if word is None:
        return []
    if word.raw == "~":
        return ["~/"[max(begidx - word.start, 0) :]]
    directory, prefix = _directory_and_prefix(conf, word)

    # if path is secure, list subdirectories
    if sec.path_allowed(directory, conf):
        names = [
            f"{name}/" for name, is_dir in _directory_names(directory, prefix) if is_dir
        ]
        return _completed_words(word, begidx, names)

    # if path is not secure, add completion based on allowed path
    typed = os.path.join(directory, prefix)
    names = []
    for allowed in conf["path"][0].split("|"):
        if not allowed.startswith(typed):
            continue
        # Suggest the next part of the allowed path, if there is one.
        name = allowed[len(directory) :].lstrip("/").split("/", 1)[0]
        if name and f"{name}/" not in names:
            names.append(f"{name}/")
    return _completed_words(word, begidx, names)


def complete_list_dir(conf, text, line, begidx, endidx):
    """complete with files and directories"""
    word = _word_before_cursor(line[:endidx])
    if word is None:
        return []
    if word.raw == "~":
        return ["~/"[max(begidx - word.start, 0) :]]
    directory, prefix = _directory_and_prefix(conf, word)

    # if path is not secure, return nothing
    if not sec.path_allowed(directory, conf):
        return []
    names = [
        f"{name}/" if is_dir else name
        for name, is_dir in _directory_names(directory, prefix)
    ]
    return _completed_words(word, begidx, names)
