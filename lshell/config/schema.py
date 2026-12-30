"""Parse and validate typed lshell configuration values.

This module provides safe literal parsing, key-specific type enforcement,
and user-facing validation messages for both runtime and diagnostics paths.
"""

import ast
import difflib

from lshell import messages


LIST_VALUE_KEYS = {
    "allowed",
    "allowed_shell_escape",
    "allowed_file_extensions",
    "forbidden",
    "overssh",
    "sudo_commands",
    "env_vars_files",
    "allowed_cmd_path",
    "path",
    "disabled_builtins",
}
LIST_OF_STRING_KEYS = {
    "allowed",
    "allowed_shell_escape",
    "allowed_file_extensions",
    "forbidden",
    "overssh",
    "sudo_commands",
    "env_vars_files",
    "allowed_cmd_path",
    "path",
    "disabled_builtins",
}
INT_VALUE_KEYS = {
    "warning_counter",
    "timer",
    "scp",
    "scp_upload",
    "scp_download",
    "sftp",
    "strict",
    "history_size",
    "winscp",
    "disable_exit",
    "quiet",
    "loglevel",
    "security_audit_json",
    "max_sessions_per_user",
    "max_background_jobs",
    "command_timeout",
    "max_processes",
}
DICT_VALUE_KEYS = {"aliases", "env_vars", "messages"}
STRING_VALUE_KEYS = {
    "intro",
    "prompt",
    "home_path",
    "env_path",
    "history_file",
    "path_noexec",
    "scpforce",
    "logfilename",
    "syslogname",
    "runtime_executor",
}
SUPPORTED_KEYS = (
    LIST_VALUE_KEYS
    | INT_VALUE_KEYS
    | DICT_VALUE_KEYS
    | STRING_VALUE_KEYS
    | {"include_dir", "login_script", "logpath", "prompt_short", "umask"}
)

# Values that the system stores in 32 bits.
BOUNDED_INT_KEYS = {"timer", "history_size", "max_processes"}
MAX_BOUNDED_INT = 2**31 - 1

DEDUP_LIST_KEYS = {
    "allowed",
    "allowed_shell_escape",
    "allowed_file_extensions",
    "forbidden",
    "overssh",
    "sudo_commands",
    "disabled_builtins",
}

RUNTIME_EXECUTOR_SHELLLESS = "shellless"
RUNTIME_EXECUTOR_BASH_COMPAT = "bash_compat"
RUNTIME_EXECUTOR_VALUES = {
    RUNTIME_EXECUTOR_SHELLLESS,
    RUNTIME_EXECUTOR_BASH_COMPAT,
}


def unknown_option_warning(section, key):
    """Return a message when lshell has no such option, or None."""
    if key in SUPPORTED_KEYS:
        return None
    message = f"unknown option '{key}' in [{section}] is ignored"
    similar = difflib.get_close_matches(key, sorted(SUPPORTED_KEYS), n=1)
    return f"{message}, did you mean '{similar[0]}'?" if similar else message


def is_all_literal(raw_value):
    """Return True when the config value denotes the literal 'all'."""
    if not isinstance(raw_value, str):
        return False
    return raw_value.strip() in {"all", "'all'", '"all"'}


def _is_string_literal(text):
    stripped = text.strip()
    return (
        len(stripped) >= 2
        and stripped[0] in ("'", '"')
        and stripped[-1] == stripped[0]
    )


def _empty_value(key):
    """Return the value of an option that is present without a value."""
    if key in LIST_VALUE_KEYS:
        return []
    if key in DICT_VALUE_KEYS:
        return {}
    if key == "history_size":
        return -1
    if key in INT_VALUE_KEYS:
        return 0
    if key in STRING_VALUE_KEYS or key == "login_script":
        return ""
    raise ValueError(f"'{key}' has no value")


def _validate_dictionary(key, value):
    """Check the entries of aliases and env_vars."""
    for name, content in value.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"'{key}' names must be non-empty strings")
        if key == "aliases" and not isinstance(content, str):
            raise ValueError(f"'{key}' values must be strings: '{name}'")
        if key == "env_vars" and ("=" in name or "\0" in f"{name}{content}"):
            raise ValueError(f"'{key}' contains an invalid entry: {name!r}")


def parse_config_value(value, key=""):
    """Safely parse config value and enforce key schema.

    Raises ValueError with user-friendly field-level errors.
    """
    if (
        isinstance(value, str)
        and key in {"allowed", "sudo_commands"}
        and is_all_literal(value)
    ):
        return "all"

    if isinstance(value, str) and not value.strip():
        return _empty_value(key)

    try:
        evaluated = ast.literal_eval(value)
    except (SyntaxError, TypeError, ValueError) as exception:
        if key in STRING_VALUE_KEYS and isinstance(value, str):
            evaluated = value.strip()
        elif isinstance(exception, SyntaxError):
            raise ValueError(f"Incomplete {key} field in configuration file") from exception
        else:
            raise ValueError(f"Invalid value for '{key}' in configuration file") from exception

    if key in INT_VALUE_KEYS and not isinstance(evaluated, int):
        raise ValueError(f"'{key}' must be an integer")

    if key in BOUNDED_INT_KEYS and abs(evaluated) > MAX_BOUNDED_INT:
        raise ValueError(f"'{key}' is out of range")

    if key in LIST_VALUE_KEYS and not isinstance(evaluated, list):
        raise ValueError(f"'{key}' must be a list")

    if key in DICT_VALUE_KEYS and not isinstance(evaluated, dict):
        raise ValueError(f"'{key}' must be a dictionary")

    if key in ("aliases", "env_vars"):
        _validate_dictionary(key, evaluated)

    if key == "messages":
        evaluated = messages.validate_messages_config(evaluated)

    if key == "intro" and not isinstance(evaluated, str):
        # Values such as None or 0 are in use to have no introduction.
        evaluated = ""

    if key == "login_script" and not isinstance(evaluated, str):
        if evaluated:
            raise ValueError(f"'{key}' must be a string")
        evaluated = ""

    if key in STRING_VALUE_KEYS:
        if isinstance(evaluated, str):
            if _is_string_literal(evaluated):
                try:
                    evaluated = ast.literal_eval(evaluated)
                except (SyntaxError, ValueError):
                    pass
        else:
            raise ValueError(f"'{key}' must be a string")

    if key in LIST_OF_STRING_KEYS and any(not isinstance(item, str) for item in evaluated):
        raise ValueError(f"'{key}' list entries must be strings")

    if isinstance(evaluated, list) and key in DEDUP_LIST_KEYS:
        evaluated = list(set(evaluated))

    return evaluated


def validate_runtime_executor(runtime_executor):
    """Validate runtime-executor mode."""
    if runtime_executor not in RUNTIME_EXECUTOR_VALUES:
        valid_values = ", ".join(sorted(RUNTIME_EXECUTOR_VALUES))
        raise ValueError(f"runtime_executor must be one of: {valid_values}")
