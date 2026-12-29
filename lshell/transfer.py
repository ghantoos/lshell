"""Validation of scp and rsync commands received over SSH.

A remote scp or rsync client always asks the server to run a specific "server"
form of the command. Only that form is accepted here: the other forms are
clients, whose options can select further programs to run.

Some rsync requests never appear in the command: names and filters are sent once the
server has started, and links can be created during the transfer. When the path policy
limits the user, rsync is asked to enforce that part itself (--confine-root).
"""

import os
import re
import shlex
import subprocess
from typing import NamedTuple

from lshell import utils

# Flags sent by scp clients: -f/-t (direction), -d, -p, -q, -r and -v.
_SCP_SERVER_FLAGS = set("dfpqrtv")
_SUBSTITUTIONS = ("$(", "`", "<(", ">(")

# What rsync clients send to the server, as in rrsync, the restricted shell of rsync.
# Everything else is refused: -s (--secluded-args, --protect-args) hides the real
# arguments, and --daemon or --log-file are never sent by a client on its own.
_RSYNC_FLAGS = re.compile(
    r"-(?=.)([ACDEHIJKLNORSUWXbcdgklmnopqrtuvxyz]*)(?:e\d*\.\w*)?|-[@B]\d+", re.ASCII
)
_RSYNC_OPTIONS = frozenset(
    """
    append copy-unsafe-links delay-updates delete delete-after delete-before
    delete-delay delete-during delete-excluded delete-missing-args dirs existing
    fake-super force from0 fsync fuzzy group hard-links ignore-errors ignore-existing
    ignore-missing-args ignore-times inplace links list-only mkpath msgs2stderr
    munge-links new-compress no-W no-implied-dirs no-msgs2stderr no-r no-relative
    no-specials numeric-ids old-compress one-file-system open-noatime owner partial
    perms preallocate recursive remove-sent-files remove-source-files safe-links sender
    size-only specials stats super times use-qsort
    """.split()
)
_RSYNC_OPTIONS_WITH_VALUE = frozenset(
    """
    backup-dir block-size bwlimit checksum-choice checksum-seed compare-dest
    compress-choice compress-level compress-threads copy-dest files-from groupmap iconv
    info link-dest log-format max-alloc max-delete max-size min-size modify-window
    partial-dir skip-compress stderr suffix temp-dir timeout usermap
    """.split()
)
# These follow links that leave the allowed paths, and --confine-root allows it.
_RSYNC_LINK_FLAGS = set("KLk")
_RSYNC_LINK_OPTIONS = {"copy-unsafe-links", "temp-dir"}
# These follow them too, unless --confine-root is used.
_RSYNC_CONFINED_OPTIONS = {
    "backup-dir",
    "compare-dest",
    "copy-dest",
    "files-from",
    "link-dest",
    "no-implied-dirs",
    "no-relative",
}
_RAW_WORD = re.compile(r"""(?:[^\s\\'"]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+""")


class TransferError(ValueError):
    """Raised when a transfer command is not an accepted server command."""


class ScpRequest(NamedTuple):
    """One validated scp server command."""

    position: int
    words: list
    direction: str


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


def _rsync_can_confine(program):
    """Return True when this rsync has --confine-root (3.5.0, or a security update)."""
    try:
        result = subprocess.run(
            [program, "--help"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return b"--confine-root" in result.stdout


def _split_rsync_options(words):
    """Return the options before ".", as (name, value) pairs, and the index of "."."""
    options = []
    index = 0
    while index < len(words) and words[index] != ".":
        word = words[index]
        flags = _RSYNC_FLAGS.fullmatch(word)
        name, equal, value = word[2:].partition("=")
        if flags:
            options += [(flag, None) for flag in flags.group(1) or ""]
        elif word.startswith("--") and name in _RSYNC_OPTIONS and not equal:
            options.append((name, None))
        elif word.startswith("--") and name in _RSYNC_OPTIONS_WITH_VALUE:
            if not equal:
                index += 1
                value = words[index] if index < len(words) else ""
            reads_stdin = name == "files-from" and value == "-"
            if not value or "$" in value or (value[0] == "-" and not reads_stdin):
                raise TransferError(f"rsync option without a clear value: {word}")
            options.append((name, value))
        else:
            raise TransferError(f"rsync option not accepted: {word}")
        index += 1
    if index + 1 >= len(words):
        raise TransferError("rsync server command without a path")
    return options, index


def _confinement_root(operand, roots):
    """Return the allowed directory that contains the first path of the transfer."""
    path = re.split(r"[*?\[{]", operand)[0]
    if path != operand:
        path = os.path.dirname(path)
    path = os.path.realpath(os.path.expanduser(path or "."))
    containing = [root for root in roots if os.path.commonpath([path, root]) == root]
    if not containing:
        raise TransferError("rsync path outside the allowed paths")
    return min(containing, key=len)


def _secure_rsync(command, words, start, roots):
    """Validate an rsync server command, and return the command to run instead.

    words[start] is rsync. Its options are quoted, so that nothing in them is expanded,
    and "--" is added: a file called "-s" is not an option.
    """
    arguments = words[start + 1 :]
    if arguments[:1] != ["--server"]:
        raise TransferError("not an rsync server command")
    options, dot = _split_rsync_options(arguments[1:])
    dot += start + 2

    confinement = []
    quiet = []
    if roots:
        for name, _ in options:
            if name in _RSYNC_LINK_FLAGS or name in _RSYNC_LINK_OPTIONS:
                raise TransferError(f"rsync option not accepted with a path policy: {name}")
        root = _confinement_root(words[dot + 1], roots)
        if _rsync_can_confine(words[start]):
            confinement = [f"--confine-root={root}"]
        else:
            for name, value in options:
                nested = name == "partial-dir" and "/" in value
                if name in _RSYNC_CONFINED_OPTIONS or nested:
                    raise TransferError(f"rsync is too old to accept safely: {name}")
            # A filter can read a file through a link, and -vvv would show its content.
            quiet = ["--no-v"]

    raw_words = list(_RAW_WORD.finditer(command))
    if len(raw_words) != len(words):
        raise TransferError("malformed rsync command")
    secured = words[: start + 2] + confinement
    for word, raw in zip(words[start + 2 : dot], raw_words[start + 2 : dot]):
        # The shell replaces "~" at the start of a value, as in --backup-dir ~/old.
        secured.append(os.path.expanduser(word) if raw.group()[0] == "~" else word)
    paths = command[raw_words[dot].start() :]
    return " ".join([shlex.quote(word) for word in secured + quiet] + ["--", paths])


def hides_rsync_arguments(words):
    """Return True when rsync would read its real arguments from its input (-s).

    words are the arguments that the command receives, in an SSH command or a session.
    """
    if "--server" not in words or "rsync" not in map(os.path.basename, words):
        return False
    return any(
        word.startswith(("--secluded-args", "--protect-args"))
        or (re.match(r"-[^-]", word) and not _RSYNC_FLAGS.fullmatch(word))
        for word in words
    )


def check_transfer_commands(line, allowlist=(), sudo_commands=(), roots=()):
    """Validate every scp/rsync command in line.

    Return the scp requests, and the line to run: rsync commands are rewritten. roots
    are the directories that the path policy allows, or nothing when it allows them all.

    An rsync command listed in full in allowlist was chosen by the administrator, and
    is accepted as is.
    """
    mentions_transfer = re.search(r"scp|rsync", line)
    if mentions_transfer and any(item in line for item in _SUBSTITUTIONS):
        raise TransferError("substitution in transfer command")

    requests = []
    end = 0
    for position, command in enumerate(utils.split_commands(line)):
        # Follow every command: an earlier one can contain the same text.
        begin = line.find(command, end)
        if begin < 0:
            raise TransferError("malformed command line")
        end = begin + len(command)
        try:
            words = shlex.split(command, posix=True)
        except ValueError as exception:
            if mentions_transfer:
                raise TransferError("malformed transfer command") from exception
            continue

        start = 0
        while start < len(words) and utils._is_assignment_word(words[start]):
            start += 1
        assignments = start
        accepted_programs = allowlist
        if words[start : start + 1] == ["sudo"]:
            # The forms that lshell accepts: "sudo command" and "sudo -u user command".
            start += 3 if words[start + 1 : start + 2] == ["-u"] else 1
            accepted_programs = sudo_commands
        if start >= len(words):
            continue

        program = os.path.basename(words[start])
        if program not in ("scp", "rsync"):
            continue
        if assignments:
            raise TransferError("variable assignment before transfer command")
        if command in allowlist and (program == "rsync" or start):
            continue
        if program == "scp":
            request = _check_scp(words[start:], position)
            requests.append(request._replace(words=words))
            continue
        # The policy has not been applied yet: do not run a program it could refuse.
        if not utils.is_command_name_listed(words[start], accepted_programs):
            raise TransferError("rsync is not allowed")
        secured = _secure_rsync(command, words, start, roots)
        line = line[:begin] + secured + line[end:]
        end = begin + len(secured)
    return requests, line
