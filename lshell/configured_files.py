"""Files that the configuration names, and that lshell opens itself."""

import os
import stat

from lshell import sec

_MAX_LINKS = 40


def resolve(path, conf):
    """Return the real path of a file that lshell opens itself, or None.

    The configuration names the file, but users can put a link in its place, or in place
    of a directory above it. Such a link must not leave the allowed paths. Links that
    belong to root were made by the administrator, and can lead anywhere.
    """
    real = "/"
    names = os.path.join(os.getcwd(), path).split("/")[::-1]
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
            return None
        made_by_user = made_by_user or status.st_uid != 0
        if target.startswith("/"):
            real = "/"
        names += target.split("/")[::-1]
    if made_by_user and not sec.path_allowed(real, conf):
        return None
    return real
