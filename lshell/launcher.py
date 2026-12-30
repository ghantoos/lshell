"""Run lshell. Only the lshell script starts this file, with its own path first."""

import contextlib
import os
import sys


def run():
    """Start lshell as if Python had been given the script itself."""
    del sys.argv[0]
    # Use the package that has this file, even when another one is installed. The other
    # modules in its directory must not replace those of Python.
    directory = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, directory)
    import lshell  # pylint: disable=import-outside-toplevel,unused-import # noqa: F401

    sys.path.append(sys.path.pop(0))
    # Tools such as pgrep know a process by this name (Linux).
    with contextlib.suppress(OSError):
        with open("/proc/self/comm", "w", encoding="ascii") as comm:
            comm.write("lshell")

    from lshell.cli import main  # pylint: disable=import-outside-toplevel

    main()


if __name__ == "__main__":
    run()
