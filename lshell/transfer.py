"""Validation of scp and rsync commands received over SSH.

A remote scp or rsync client always asks the server to run a specific "server"
form of the command. Only that form is accepted here: the other forms are
clients, whose options can select further programs to run.
"""

import fnmatch
import os
import re
import shlex
from typing import NamedTuple

from lshell import utils

# Flags sent by scp clients: -f/-t (direction), -d, -p, -q, -r and -v.
_SCP_SERVER_FLAGS = set("dfpqrtv")
_SUBSTITUTIONS = ("$(", "`", "<(", ">(")


class TransferError(ValueError):
    """Raised when a transfer command is not an accepted server command."""


class ScpRequest(NamedTuple):
    """One validated scp server command."""

    position: int
    words: list
    direction: str


def _may_expand_to_option(word):
    """Return True when shell expansion of word could produce an option.

    Validation happens before variables and wildcards are expanded.
    """
    if "$" in word or word.startswith(("{", "[")):
        return True
    return word.startswith(("*", "?", "-")) and (
        "[" in word or "{" in word or fnmatch.fnmatchcase("--daemon", word)
    )


def _check_scp(words, position):
    flags = set()
    index = 1
    while index < len(words) and re.match(r"-[^-]", words[index]):
        flags.update(words[index][1:])
        index += 1
    if flags - _SCP_SERVER_FLAGS or len(flags & {"f", "t"}) != 1:
        raise TransferError("not an scp server command")

    paths = words[index:]
    if paths and paths[0] == "--":
        paths = paths[1:]
    elif any(path.startswith("-") for path in paths):
        # Some getopt implementations accept options after operands.
        raise TransferError("scp option after path")
    if not paths:
        raise TransferError("missing scp path")

    if "f" in flags:
        return ScpRequest(position, words, "download")
    if len(paths) != 1 or "$" in paths[0] or paths[0].startswith(("*", "?", "[", "{")):
        raise TransferError("ambiguous scp target")
    return ScpRequest(position, words, "upload")


def _check_rsync(words):
    if len(words) < 2 or words[1] != "--server":
        raise TransferError("not an rsync server command")
    for word in words[2:]:
        if word.startswith("--daemon") or _may_expand_to_option(word):
            raise TransferError("rsync server option")


def check_transfer_commands(line, allowlist=()):
    """Validate every scp/rsync command in line and return the scp requests.

    An rsync command listed in full in allowlist was chosen by the
    administrator, and is accepted as is.
    """
    mentions_transfer = re.search(r"scp|rsync", line)
    if mentions_transfer and any(item in line for item in _SUBSTITUTIONS):
        raise TransferError("substitution in transfer command")

    requests = []
    for position, command in enumerate(utils.split_commands(line)):
        try:
            words = shlex.split(command, posix=True)
        except ValueError as exception:
            if mentions_transfer:
                raise TransferError("malformed transfer command") from exception
            continue

        start = 0
        while start < len(words) and utils._is_assignment_word(words[start]):
            start += 1
        if start == len(words):
            continue

        program = os.path.basename(words[start])
        if program not in ("scp", "rsync"):
            continue
        if start:
            raise TransferError("variable assignment before transfer command")
        if program == "scp":
            requests.append(_check_scp(words, position))
        elif command.strip() not in allowlist:
            _check_rsync(words)
    return requests
