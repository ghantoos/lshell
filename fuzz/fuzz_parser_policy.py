#!/usr/bin/env python3
"""Atheris fuzz target for parser/policy security primitives."""

import sys
import tempfile

try:
    import atheris
except ImportError as exc:  # pragma: no cover - optional dependency
    raise SystemExit(
        "atheris is not installed. Install fuzz deps with: pip install -r requirements-fuzz.txt"
    ) from exc

with atheris.instrument_imports():
    from lshell.engine import normalizer as engine_normalizer
    from lshell.engine import parser as engine_parser
    from lshell.config import diagnostics as policy
    from lshell import sec
    from lshell import lexer
    from lshell import utils


class _NullLog:
    """Minimal logger required by security helpers during fuzzing."""

    def critical(self, _message, extra=None):  # pylint: disable=unused-argument
        """Discard critical log messages during fuzzing."""
        return None

    def error(self, _message):
        """Discard error log messages during fuzzing."""
        return None

    def warning(self, _message):
        """Discard warning log messages during fuzzing."""
        return None

    def info(self, _message):
        """Discard info log messages during fuzzing."""
        return None


_FUZZ_TMP = tempfile.mkdtemp(prefix="lshell-fuzz-")

def _base_conf():
    """Build an isolated, permissive config for parser/policy fuzz entrypoints."""
    return {
        "allowed": [
            "echo",
            "printf",
            "cat",
            "ls",
            "pwd",
            "true",
            "false",
            "cd",
            "sudo",
        ],
        "allowed_file_extensions": [],
        "forbidden": [";", "&", "|", "`", ">", "<", "$(", "${"],
        "sudo_commands": ["ls"],
        "overssh": ["ls", "pwd", "echo"],
        "warning_counter": 64,
        "path": [["/"], []],
        "home_path": _FUZZ_TMP,
        "promptprint": "",
        "logpath": _NullLog(),
    }


def _fuzz_one_line(line):
    """Exercise parser and security check surfaces on one fuzzed command line."""
    conf = _base_conf()
    runtime_policy = {
        "forbidden": conf["forbidden"],
        "allowed": conf["allowed"],
        "strict": 0,
        "sudo_commands": conf["sudo_commands"],
        "allowed_file_extensions": conf["allowed_file_extensions"],
        "path": conf["path"],
    }
    try:
        parsed = engine_parser.parse(line)
        engine_normalizer.normalize(parsed)

        lexer.split_sequence(line)
        utils.split_commands(line)
        if not parsed.parse_error:
            utils.expand_variables(parsed.line)
            utils.expand_variables(parsed.line, escape_values=True)
        sec._path_tokens_from_line(line)
        sec.check_forbidden_chars(line, conf, strict=0)
        sec.check_path(line, conf, completion=1, strict=0)
        sec.check_secure(line, conf, strict=0)
        sec.check_allowed_file_extensions(line, [".txt", ".log"])
        policy.policy_command_decision(line, runtime_policy)
    except SystemExit:
        # check_secure/check_path may terminate on warning exhaustion; ignore.
        pass


def test_one_input(data):
    """Atheris entrypoint."""
    line = data.decode("latin-1")
    if not line:
        return
    _fuzz_one_line(line[:512])


def main():
    """Run Atheris fuzzing loop."""
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
