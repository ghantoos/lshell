"""The system account of the user, which decides whose policy applies."""

import os
import pwd


def find(uid, claimed):
    """Return the entry of an account with this user id, or None when there is none.

    Several accounts can share a user id: claimed is the name used to log in.
    """
    try:
        entry = pwd.getpwnam(claimed or "")
        if entry.pw_uid == uid:
            return entry
    except KeyError:
        pass
    try:
        return pwd.getpwuid(uid)
    except KeyError:
        return None


def update_environment():
    """Set the name and the home of the user, whatever the environment says.

    Without a system account, as in some containers and chroots, the environment is
    all there is.
    """
    entry = find(os.getuid(), os.environ.get("LOGNAME") or os.environ.get("USER"))
    if entry:
        os.environ.update(LOGNAME=entry.pw_name, USER=entry.pw_name, HOME=entry.pw_dir)
