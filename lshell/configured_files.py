"""Files that the configuration names, and that lshell opens itself."""

import errno
import glob
import os
import stat
import sys

from lshell import sec

_MAX_LINKS = 40


def prepare_log(path, personal):
    """Create a log file if needed, or raise OSError when it cannot be trusted.

    Users can create files in the directory of the logs, and give them the name of
    somebody else's. personal tells that the file is only for the current user.
    """
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK
    mode = 0o600 if personal else 0o660
    try:
        made_by_user = os.lstat(path).st_uid != 0
    except FileNotFoundError:
        made_by_user = True
    # A link that belongs to root was made by the administrator.
    descriptor = os.open(path, flags | (os.O_NOFOLLOW if made_by_user else 0), mode)
    try:
        status = os.fstat(descriptor)
        owners = (0, os.geteuid())
        if not stat.S_ISREG(status.st_mode) or personal and status.st_uid not in owners:
            sys.stderr.write(f"lshell: {path} belongs to another user: nothing is logged\n")
            raise PermissionError(errno.EPERM, "not a log file of this user", path)
        if status.st_uid == os.geteuid():
            os.fchmod(descriptor, mode)
    finally:
        os.close(descriptor)


def resolve(path, conf):
    """Return the real path of a file that lshell opens itself, or None.

    The configuration names the file, but users can put a link in its place, or in place
    of a directory above it. Such a link must not leave the allowed paths. Links that
    belong to root were made by the administrator, and can lead anywhere.
    """
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    real, made_by_user = follow_links(path)
    if real is None or (made_by_user and not sec.path_allowed(real, conf)):
        return None
    return real


def follow_links(path):
    """Return the real path, and whether a link on the way does not belong to root.

    The path is None when there are too many links.
    """
    real = "/"
    names = path.split("/")[::-1]
    links = 0
    made_by_user = False
    while names:
        name = names.pop()
        if name in ("", "."):
            continue
        if name == "..":
            real = os.path.dirname(real)
            continue
        candidate = os.path.join(real, name)
        try:
            status = os.lstat(candidate)
            target = os.readlink(candidate) if stat.S_ISLNK(status.st_mode) else None
        except OSError:
            target = None
        if target is None:
            real = candidate
            continue
        links += 1
        if links > _MAX_LINKS:
            return None, True
        made_by_user = made_by_user or status.st_uid != 0
        if target.startswith("/"):
            real = "/"
        names += target.split("/")[::-1]
    return real, made_by_user


def path_entries(patterns):
    """Return the allowed paths that the patterns of the path option stand for.

    Users may be able to create what a wildcard matches. Two names are left out there:
    a link that does not belong to root, as it could lead anywhere, and a name with "|",
    which separates the entries.
    """
    entries = ""
    for pattern in patterns:
        fixed = pattern
        while glob.has_magic(fixed):
            fixed = os.path.dirname(fixed)
        for path in glob.glob(pattern):
            real = os.path.realpath(path)
            if fixed != pattern:
                rest = os.path.relpath(path, fixed or ".")
                start = os.path.realpath(fixed)
                if "|" in real or follow_links(os.path.join(start, rest))[1]:
                    continue
            entries += os.path.join(real, "") + "|"
    return entries
