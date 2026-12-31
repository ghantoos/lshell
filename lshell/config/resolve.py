"""Resolve final raw configuration values from layered config sections.

This module is the canonical implementation shared by runtime and diagnostics.
It handles:
- ``+/-`` list operations
- ``all`` expansion for allow-lists
- path glob expansion into allow/deny path entries
- per-section application with optional source/trace recording

The functions are callback-driven so callers control parsing, errors, and logs.
"""

import ast
import configparser
import contextlib
import glob
import grp
import io
import os
import re
import tokenize

from lshell import configured_files
from lshell.config import schema


MERGE_LIST_KEYS = {
    "path",
    "overssh",
    "allowed",
    "allowed_shell_escape",
    "allowed_file_extensions",
    "forbidden",
    "disabled_builtins",
}

_MERGE_TOKEN_SPLIT = re.compile(r"((?:\+|-)\s*\[[^\]]+\])")


def _ends_with_comment(text):
    """Return True when Python ignores the end of the last line of a value."""
    last = None
    try:
        for token in tokenize.generate_tokens(io.StringIO(text.lstrip()).readline):
            if token.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE) and token.string:
                last = token
    except (tokenize.TokenError, SyntaxError):
        return False  # The value itself is refused later.
    return last is not None and last.type == tokenize.COMMENT


def read_files(parser, files):
    """Read configuration files, and raise ValueError when one is invalid."""
    try:
        parser.read(files)
    except (configparser.Error, UnicodeDecodeError) as exception:
        # Some messages have several lines, and not all of them name the file.
        reason = " ".join(str(exception).split())
        if isinstance(exception, UnicodeDecodeError):
            reason = f"{files}: {reason}"
        raise ValueError(f"invalid config file: {reason}") from exception


def _glob(pattern, start_directory):
    """Return the sorted paths that match a pattern relative to start_directory."""
    return [
        os.path.join(start_directory, path)
        for path in sorted(glob.glob(pattern, root_dir=start_directory or None))
    ]


def _directory(path):
    """Return a path of the policy: without links, and with a final slash."""
    return os.path.join(os.path.realpath(path), "")


def _matching_directories(pattern, start_directory):
    """Return the paths of the policy that one entry of the path option stands for.

    Users may be able to create what a wildcard matches. A link that does not belong to
    root is left out there, as it could lead anywhere.
    """
    matches = _glob(pattern, start_directory)
    if not glob.has_magic(pattern):
        return [_directory(path) for path in matches]

    fixed = os.path.join(start_directory, pattern)
    while glob.has_magic(fixed):
        fixed = os.path.dirname(fixed)
    directories = []
    for path in matches:
        rest = os.path.relpath(path, fixed or ".")
        start = os.path.realpath(fixed)
        _real, made_by_user = configured_files.follow_links(os.path.join(start, rest))
        if not made_by_user:
            directories.append(_directory(path))
    return directories


def parse_paths(raw):
    """Return the allowed and the denied paths from a merged path option."""
    allowed, denied = ast.literal_eval(raw)
    return [allowed, denied]


def include_files(include_dir, start_directory=""):
    """Return the files selected by include_dir, sorted by name.

    A relative value starts from start_directory, by default the current directory.

    Raise OSError when one of them cannot be read: ConfigParser would skip it, and
    the restrictions it contains.
    """
    if not include_dir.strip():
        return []

    directory = os.path.dirname(include_dir)
    if directory:
        directory = os.path.join(start_directory, directory)
        if os.path.isdir(directory):
            os.listdir(directory)

    # Without a wildcard, the value is a directory or the start of file names.
    has_wildcard = any(char in include_dir for char in "*?[")
    pattern = include_dir if has_wildcard else f"{include_dir}*"
    files = []
    for path in _glob(pattern, start_directory):
        if os.path.isdir(path):
            continue
        with contextlib.suppress(FileNotFoundError):  # a dangling link
            with open(path, "rb"):
                files.append(path)
    return files


def no_included_file(include_dir):
    """Return the warning for an include_dir that selects nothing."""
    return f"include_dir: no file matches {include_dir}"


def group_names(primary_gid, group_ids):
    """Return the names of a user's groups, the one with the highest priority first.

    The primary group comes first, then the others by increasing number.
    """
    names = []
    for gid in [primary_gid] + sorted(set(group_ids) - {primary_gid}):
        with contextlib.suppress(KeyError):
            names.append(grp.getgrgid(gid)[0])
    return names


_SHELL_BUILTINS_FOR_ALL = [
    "bg",
    "break",
    "case",
    "cd",
    "continue",
    "eval",
    "exec",
    "exit",
    "fg",
    "if",
    "jobs",
    "kill",
    "login",
    "logout",
    "set",
    "shift",
    "stop",
    "suspend",
    "umask",
    "unset",
    "wait",
    "while",
]


def expand_all(path_env, on_missing_path=None):
    """Expand 'all' into shell builtins and executable names from PATH."""
    expanded_all = list(_SHELL_BUILTINS_FOR_ALL)
    for directory in path_env.split(":"):
        if not directory:
            continue
        if os.path.exists(directory):
            for item in os.listdir(directory):
                if os.access(os.path.join(directory, item), os.X_OK):
                    expanded_all.append(item)
        elif on_missing_path:
            on_missing_path(directory)
    return str(expanded_all)


def minusplus(
    conf_raw,
    key,
    extra,
    parse_value,
    on_missing_remove=None,
    start_directory="",
):
    """Apply +/- list merge operation for a single token."""
    if key == "path":
        current = parse_paths(conf_raw[key]) if key in conf_raw else [[], []]
    elif key in conf_raw:
        current = parse_value(conf_raw[key], key)
    else:
        current = []

    sublist = parse_value(extra[1:], key)
    if extra.startswith("+"):
        if key == "path":
            for path in sublist:
                current[0].append(_directory(os.path.join(start_directory, path)))
        else:
            for item in sublist:
                current.append(item)
    elif extra.startswith("-"):
        if key == "path":
            for path in sublist:
                current[1].append(_directory(os.path.join(start_directory, path)))
        else:
            for item in sublist:
                if item in current:
                    current.remove(item)
                elif on_missing_remove:
                    on_missing_remove(key, item)

    return {key: str(current)}


def merge_section(
    conf_raw,
    section,
    section_items,
    parse_value,
    expand_all_value,
    on_error,
    trace=None,
    key_sources=None,
    on_missing_remove=None,
    start_directory="",
):
    """Merge one section into conf_raw with optional trace recording.

    Relative entries of path start from start_directory, by default the current one.
    """
    for key, value in section_items:
        source = None
        if key_sources is not None:
            source = key_sources.get((section, key))

        split = [""]
        if isinstance(value, str):
            split = _MERGE_TOKEN_SPLIT.split(value)

        previous = conf_raw.get(key)

        def _trace_event(op, token):
            if trace is None:
                return
            trace.append(
                {
                    "section": section,
                    "source": source,
                    "key": key,
                    "op": op,
                    "token": token,
                    "before": previous,
                    "after": conf_raw.get(key),
                }
            )

        if len(split) > 1 and key in MERGE_LIST_KEYS:
            for index, token in enumerate(split):
                if not token.strip():
                    continue

                if index + 1 < len(split) and _ends_with_comment(token):
                    # What follows looks like a comment, but would apply.
                    on_error(f"'{key}' has a comment before {split[index + 1]}")

                if token.startswith("-") or token.startswith("+"):
                    conf_raw.update(
                        minusplus(
                            conf_raw,
                            key,
                            token,
                            parse_value,
                            on_missing_remove=on_missing_remove,
                            start_directory=start_directory,
                        )
                    )
                    _trace_event(token[0], token[1:])
                    previous = conf_raw.get(key)
                    continue

                if schema.is_all_literal(token):
                    if key == "allowed":
                        conf_raw.update({key: expand_all_value()})
                        _trace_event("set_all", token)
                        previous = conf_raw.get(key)
                    elif key == "allowed_shell_escape":
                        on_error("'allowed_shell_escape' cannot be set to 'all'")
                    else:
                        on_error(f"'{key}' cannot be set to 'all'")
                    continue

                if key == "path":
                    allowed = [
                        directory
                        for pattern in parse_value(token, key)
                        for directory in _matching_directories(pattern, start_directory)
                    ]
                    conf_raw.update({key: str([allowed, []])})
                    _trace_event("set", token)
                    previous = conf_raw.get(key)
                    continue

                parsed_token = parse_value(token, key)
                if isinstance(parsed_token, list):
                    conf_raw.update({key: token})
                    _trace_event("set", token)
                    previous = conf_raw.get(key)
            continue

        if key == "allowed" and schema.is_all_literal(split[0]):
            conf_raw.update({key: expand_all_value()})
            _trace_event("set_all", split[0])
            continue

        if key == "allowed_shell_escape" and schema.is_all_literal(split[0]):
            on_error("'allowed_shell_escape' cannot be set to 'all'")
            continue

        if key == "path":
            allowed = [
                directory
                for pattern in parse_value(value, key)
                for directory in _matching_directories(pattern, start_directory)
            ]
            conf_raw.update({key: str([allowed, []])})
            _trace_event("set", value)
            continue

        conf_raw[key] = value
        _trace_event("set", value)
