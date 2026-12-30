"""Resolve and inspect effective lshell configuration for diagnostics.

This module powers ``policy-show`` style diagnostics:
- resolve effective config using the same resolver as runtime
- preserve a trace of section/key transformations for explainability
- render user-facing and machine-facing diagnostics output

Unlike runtime loading, diagnostics raises ``ValueError`` on invalid config.
"""

import argparse
import configparser
import json
import os
import pwd
import shutil
import sys
from getpass import getuser

from lshell import builtincmd
from lshell import containment
from lshell.config import schema
from lshell.config import resolve
from lshell import variables

DISPLAY_KEY_ORDER = [
    "allowed",
    "allowed_shell_escape",
    "allowed_file_extensions",
    "forbidden",
    "sudo_commands",
    "runtime_executor",
    "strict",
    "warning_counter",
    "path",
    "home_path",
    "env_path",
    "allowed_cmd_path",
    "overssh",
    "scp",
    "scp_upload",
    "scp_download",
    "sftp",
    "umask",
    "aliases",
    "messages",
    "winscp",
    "disable_exit",
    "disabled_builtins",
    "timer",
    "history_size",
    "history_file",
    "prompt",
    "prompt_short",
    "intro",
]


def _safe_eval(value, key=""):
    """Safely parse config values with shared schema validation."""
    return schema.parse_config_value(value, key)


def _read_config_with_sources(configfile, include_dir):
    """Load config files and return parser + key source mapping."""
    parser = configparser.ConfigParser(interpolation=None)
    read_files = [configfile]
    include_files = []
    if include_dir:
        include_files = resolve.include_files(include_dir)
        read_files.extend(include_files)
    resolve.read_files(parser, read_files)

    key_sources = {}
    for file_path in read_files:
        file_parser = configparser.ConfigParser(interpolation=None)
        resolve.read_files(file_parser, file_path)
        for section in file_parser.sections():
            for key, _ in file_parser.items(section):
                key_sources[(section, key)] = file_path
    return parser, include_files, key_sources


def _merge_error(message):
    """Raise merge-time errors in diagnostics mode."""
    raise ValueError(message)


def _user_home(username):
    """Return the home that a session of this user starts with, or None."""
    if username == getuser() and os.environ.get("HOME"):
        return os.environ["HOME"]
    try:
        return pwd.getpwnam(username).pw_dir
    except KeyError:
        return None


def _enter_home(policy):
    """Go to the home of the user, as a session does, and return a warning or None.

    The checks of a command read "~", $HOME and relative paths from there.
    """
    home = _user_home(policy["username"])
    if home:
        os.environ["HOME"] = home
    try:
        os.chdir(policy["home_path"])
    except OSError as exception:
        return (
            f"cannot enter {policy['home_path']}: {exception.strerror}. "
            f"Relative paths are read from {os.getcwd()}"
        )
    return None


def _build_runtime_policy(conf_raw, username):
    """Convert raw merged config values into effective runtime policy."""
    policy = {}

    for item in [
        "allowed",
        "allowed_shell_escape",
        "allowed_file_extensions",
        "forbidden",
        "sudo_commands",
        "warning_counter",
        "overssh",
        "strict",
        "runtime_executor",
        "aliases",
        "messages",
        "allowed_cmd_path",
        "winscp",
        "scp_upload",
        "scp_download",
        "disabled_builtins",
    ]:
        try:
            policy[item] = _safe_eval(conf_raw[item], item)
        except KeyError:
            if item in [
                "allowed",
                "allowed_shell_escape",
                "allowed_file_extensions",
                "overssh",
                "sudo_commands",
                "allowed_cmd_path",
                "disabled_builtins",
            ]:
                policy[item] = []
            elif item in ["scp_upload", "scp_download"]:
                policy[item] = 1
            elif item in ["runtime_executor"]:
                policy[item] = schema.RUNTIME_EXECUTOR_SHELLLESS
            elif item in ["aliases", "messages"]:
                policy[item] = {}
            else:
                policy[item] = 0

    schema.validate_runtime_executor(policy["runtime_executor"])
    builtincmd.validate_disabled_builtins(policy["disabled_builtins"])

    policy["username"] = username

    if "home_path" in conf_raw:
        home_path = conf_raw["home_path"].replace("%u", username)
        policy["home_path"] = os.path.normpath(_safe_eval(home_path, "home_path"))
    else:
        policy["home_path"] = _user_home(username) or f"/home/{username}"

    if "path" in conf_raw:
        policy["path"] = resolve.parse_paths(conf_raw["path"])
    else:
        policy["path"] = [[], []]
    policy["path"][0].append(os.path.realpath(policy["home_path"]))

    policy["allowed"] += list(set(builtincmd.builtins_list) - set(["export"]))
    if policy["sudo_commands"]:
        policy["allowed"].append("sudo")

    for path in policy.get("allowed_cmd_path", []):
        if os.path.isdir(path):
            for item in os.listdir(path):
                cmd = os.path.join(path, item)
                if os.access(cmd, os.X_OK):
                    policy["allowed"].append(item)

    builtincmd.remove_disabled_builtins(policy)

    if "sudo_commands" in conf_raw and schema.is_all_literal(
        str(conf_raw["sudo_commands"])
    ):
        exclude = [cmd for cmd in builtincmd.builtins_list if cmd != "ls"] + ["sudo"]
        policy["sudo_commands"] = list(
            dict.fromkeys(x for x in policy["allowed"] if x not in exclude)
        )

    policy["allowed"] += policy["allowed_shell_escape"]

    if policy.get("winscp") == 1:
        policy["allowed"].extend(["scp", "env", "pwd", "groups", "unset", "unalias"])
        policy["scp_upload"] = 1
        policy["scp_download"] = 1
        policy["allowed"] = list(set(policy["allowed"]))
        if ";" in policy["forbidden"]:
            policy["forbidden"].remove(";")

    runtime_limits = containment.get_runtime_limits(conf_raw)
    for key in containment.RUNTIME_LIMIT_INT_KEYS:
        policy[key] = getattr(runtime_limits, key)
    return policy


def resolve_policy(configfile, username, groups):
    """Resolve effective policy and detailed merge trace for policy-show mode."""
    parser = configparser.ConfigParser(interpolation=None)
    resolve.read_files(parser, configfile)
    if not parser.has_section("global"):
        raise ValueError("Config file missing [global] section")

    include_dir = None
    if parser.has_option("global", "include_dir"):
        include_dir = parser.get("global", "include_dir")

    parser, include_files, key_sources = _read_config_with_sources(configfile, include_dir)

    conf_raw = {}
    trace = []
    precedence_chain = ["default"]
    effective_groups = list(groups)
    fallback_group_section = f"grp:{username}"
    if not effective_groups and parser.has_section(fallback_group_section):
        effective_groups = [username]

    group_sections = [f"grp:{group_name}" for group_name in effective_groups]
    precedence_chain.extend(reversed(group_sections))
    precedence_chain.append(username)
    precedence_chain.append(f"user:{username}")
    applied_sections = []

    for section in precedence_chain:
        if parser.has_section(section):
            applied_sections.append(section)
            resolve.merge_section(
                conf_raw=conf_raw,
                section=section,
                section_items=list(parser.items(section)),
                parse_value=_safe_eval,
                expand_all_value=lambda: resolve.expand_all(
                    os.environ.get("PATH", "")
                ),
                on_error=_merge_error,
                trace=trace,
                key_sources=key_sources,
            )

    for required_key in variables.required_config:
        if required_key not in conf_raw:
            raise ValueError(
                f"Missing parameter '{required_key}' in [{username}] or [default]"
            )

    warnings = [
        schema.unknown_option_warning(section, key)
        for section in ["global", *applied_sections]
        for key in parser.options(section)
    ]
    if include_dir and not include_files:
        warnings.append(resolve.no_included_file(include_dir))
    policy = _build_runtime_policy(conf_raw, username)
    if "home_path" not in conf_raw and not _user_home(username):
        warnings.append(f"no user named '{username}': using {policy['home_path']} as home")
    return {
        "warnings": [warning for warning in warnings if warning],
        "configfile": configfile,
        "include_files": include_files,
        "precedence_chain": precedence_chain,
        "applied_sections": applied_sections,
        "trace": trace,
        "conf_raw": conf_raw,
        "policy": policy,
    }


def _decide(command_line, policy):
    """Return the decision of the policy engine for a command line."""
    from lshell.engine import authorizer as engine_authorizer  # pylint: disable=import-outside-toplevel
    from lshell.engine import normalizer as engine_normalizer  # pylint: disable=import-outside-toplevel
    from lshell.engine import parser as engine_parser  # pylint: disable=import-outside-toplevel

    parsed = engine_parser.parse(command_line)
    canonical = engine_normalizer.normalize(parsed)
    decision = engine_authorizer.authorize(
        canonical,
        policy,
        mode="policy",
        check_current_dir=False,
    )
    if decision.allowed:
        decision = engine_authorizer.execution_denial(canonical, policy) or decision
    return decision


def policy_command_decision(command_line, policy):
    """Determine whether a command would be allowed and why."""
    from lshell.engine import reasons as engine_reasons  # pylint: disable=import-outside-toplevel

    decision = _decide(command_line, policy)
    return {
        "allowed": decision.allowed,
        "reason": engine_reasons.to_policy_message(decision.reason),
    }


def _parse_groups(group_values):
    groups = []
    for entry in group_values:
        for group_name in entry.split(","):
            group_name = group_name.strip()
            if group_name:
                groups.append(group_name)
    return groups


def _resolve_user_groups(username, explicit_groups):
    """Resolve target groups from CLI input or system user/group database."""
    parsed_groups = _parse_groups(explicit_groups)
    if parsed_groups:
        return parsed_groups

    try:
        user_entry = pwd.getpwnam(username)
    except KeyError:
        return []

    primary_gid = user_entry.pw_gid
    return resolve.group_names(primary_gid, os.getgrouplist(username, primary_gid))


def _resolve_key_value_display(conf_raw, key):
    if key == "path":
        return resolve.parse_paths(conf_raw[key])
    try:
        value = _safe_eval(conf_raw[key], key)
        if isinstance(value, list):
            return sorted(value, key=lambda item: str(item))
        return value
    except Exception:  # pragma: no cover - fallback for unusual string formats
        return conf_raw[key]


def _ordered_keys(conf_raw):
    ordered = [key for key in DISPLAY_KEY_ORDER if key in conf_raw]
    remaining = sorted([key for key in conf_raw.keys() if key not in DISPLAY_KEY_ORDER])
    return ordered + remaining


def _build_resolved_rows(result):
    latest_by_key = {}
    for event in result["trace"]:
        latest_by_key[event["key"]] = event

    rows = []
    for key in _ordered_keys(result["conf_raw"]):
        event = latest_by_key.get(key, {})
        value = _resolve_key_value_display(result["conf_raw"], key)
        rows.append(
            {
                "section": event.get("section", "unknown"),
                "key": key,
                "value": value,
            }
        )
    return rows


def _build_grouped_rows(result):
    rows = _build_resolved_rows(result)
    grouped = {section: [] for section in result["applied_sections"]}
    for row in rows:
        section = row["section"]
        if section not in grouped:
            grouped[section] = []
        grouped[section].append(row)
    return grouped


def _use_color():
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


def _paint(text, style, enabled):
    if not enabled:
        return text
    styles = {
        "bold": "\033[1m",
        "dim": "\033[2m",
        "cyan": "\033[36m",
        "green": "\033[32m",
        "red": "\033[31m",
        "yellow": "\033[33m",
    }
    reset = "\033[0m"
    return f"{styles.get(style, '')}{text}{reset}"


def _render_value(value):
    if isinstance(value, str) and any(ord(char) < 32 for char in value):
        return value.encode("unicode_escape").decode("ascii")
    return str(value)


def heading(title):
    """Return a title for the output of help and lshow."""
    return _paint(title, "bold", _use_color())


def _print_row(label, values, separator=", "):
    """Print a label and its values, on as many lines as the terminal needs."""
    indent = 28
    width = max(shutil.get_terminal_size().columns, indent + 20)
    values = [_render_value(value) for value in values] or ["none"]
    lines = [values[0]]
    for value in values[1:]:
        longer = f"{lines[-1]}{separator}{value}"
        # One column is left for the separator at the end of the line.
        if separator != "\n" and indent + len(longer) < width:
            lines[-1] = longer
        else:
            lines[-1] += separator.rstrip()
            lines.append(value)
    print(f"  {label:<{indent - 5}} : " + f"\n{' ' * indent}".join(lines))


def _print_text(result, command_line=None, decision=None):
    color = _use_color()
    username = result["policy"]["username"]

    print(_paint("LSHELL POLICY", "bold", color))
    print(f"Target user   : {_paint(username, 'cyan', color)}")
    print(f"Main config   : {result['configfile']}")

    if result["include_files"]:
        print("Include files :")
        for include_file in result["include_files"]:
            print(f"  - {include_file}")
    else:
        print(f"Include files : {_paint('none', 'dim', color)}")

    print("")
    print(_paint("Resolution Order", "bold", color))
    if result["applied_sections"]:
        for section in result["applied_sections"]:
            print(f"  {_paint('>', 'dim', color)} [{section}]")
    else:
        print("  none")

    print("")
    print(_paint("Resolved Values", "bold", color))
    grouped = _build_grouped_rows(result)
    for section in result["applied_sections"]:
        section_rows = grouped.get(section, [])
        if not section_rows:
            continue
        print(_paint(f"[{section}]", "cyan", color))
        key_width = max(len(row["key"]) for row in section_rows)
        for row in section_rows:
            print(f"  {row['key']:<{key_width}} : {_render_value(row['value'])}")
        print("")

    if command_line is not None and decision is not None:
        verdict = "ALLOW" if decision["allowed"] else "DENY"
        verdict_style = "green" if decision["allowed"] else "red"
        print(_paint("Command Check", "bold", color))
        print(f"Command       : {command_line}")
        print(
            "Decision      : "
            + _paint(verdict, verdict_style, color)
            + f" ({decision['reason']})"
        )


def _user_limits(policy):
    """Return the limits that apply to the user, as (label, value)."""
    limits = []
    if policy.get("strict"):
        limits.append(("Strict mode", "on"))
    if policy.get("warning_counter", 0) >= 0:
        limits.append(("Warnings remaining", policy.get("warning_counter", 0)))
    for label, key, unit in (
        ("Command timeout", "command_timeout", "s"),
        ("Session timeout", "timer", "s"),
        ("Max sessions", "max_sessions_per_user", ""),
        ("Max background jobs", "max_background_jobs", ""),
        ("Max processes", "max_processes", ""),
    ):
        value = int(policy.get(key) or 0)
        if value > 0:
            limits.append((label, f"{value}{unit}"))
    return limits


def print_user_view(policy):
    """Print what the policy lets the user do, for lshow."""
    # The built-in commands are not part of the policy: help lists them.
    hidden = set(builtincmd.AVAILABLE_BY_DEFAULT)
    sudo_commands = sorted(set(policy.get("sudo_commands") or []), key=str)
    if sudo_commands:
        # It has its own line.
        hidden.add("sudo")
    allowed = sorted(set(policy.get("allowed", [])) - hidden, key=str)
    aliases = policy.get("aliases") or {}
    allowed_paths, denied_paths = map(sorted, policy.get("path", [[], []]))

    print(heading("Commands"))
    _print_row("Allowed", allowed)
    _print_row("With sudo", sudo_commands)
    _print_row("Aliases", [f"{name} -> {aliases[name]}" for name in sorted(aliases)])

    print(f"\n{heading('Files')}")
    _print_row("Allowed paths", allowed_paths, separator="\n")
    if denied_paths:
        _print_row("Denied paths", denied_paths, separator="\n")
    extensions = sorted(set(policy.get("allowed_file_extensions") or []), key=str)
    _print_row("Allowed file extensions", extensions or ["any"])

    print(f"\n{heading('Restrictions')}")
    forbidden = sorted(set(policy.get("forbidden") or []), key=str)
    _print_row("Forbidden characters", forbidden, separator=" ")
    for label, value in _user_limits(policy):
        _print_row(label, [value])

    hint = "Type 'lshow <command>' to check a command"
    if "help" not in policy.get("disabled_builtins", []):
        hint += ", or 'help' for built-in commands"
    print(f"\n{hint}.")


def print_user_decision(command_line, policy):
    """Print whether a command is allowed, for lshow, and return the exit status."""
    from lshell.engine import reasons as engine_reasons  # pylint: disable=import-outside-toplevel

    decision = _decide(command_line, policy)
    color = _use_color()
    if decision.allowed:
        print(f"{_paint('ALLOWED', 'green', color)}: {command_line}")
        return 0
    message = engine_reasons.to_user_message(decision.reason)
    print(f"{_paint('DENIED', 'red', color)}: {message}")
    return 2


def main(argv):
    """Entry point for `lshell policy-show`."""
    parser = argparse.ArgumentParser(
        prog="lshell policy-show",
        description="Explain effective lshell policy resolution and command decision.",
    )
    parser.add_argument(
        "--config",
        default=variables.configfile,
        help=f"Config file location (default: {variables.configfile})",
    )
    parser.add_argument(
        "--user",
        default=getuser(),
        help="Target username (default: current user)",
    )
    parser.add_argument(
        "--group",
        action="append",
        default=[],
        help="Target group (repeatable, or comma-separated). First group has highest precedence.",
    )
    parser.add_argument(
        "--command",
        help="Command line to evaluate against resolved policy.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output.",
    )
    parser.add_argument(
        "command_args",
        nargs=argparse.REMAINDER,
        help="Optional command to evaluate, as trailing args after --",
    )
    args = parser.parse_args(argv)

    command_line = args.command
    if not command_line and args.command_args:
        if args.command_args and args.command_args[0] == "--":
            args.command_args = args.command_args[1:]
        command_line = " ".join(args.command_args).strip()
    configfile = os.path.realpath(args.config)
    if not os.path.exists(configfile):
        sys.stderr.write("lshell: config file doesn't exist\n")
        return 1

    groups = _resolve_user_groups(args.user, args.group)
    try:
        result = resolve_policy(configfile, args.user, groups)
        decision = None
        if command_line:
            result["warnings"] += filter(None, [_enter_home(result["policy"])])
            decision = policy_command_decision(command_line, result["policy"])
    except (OSError, ValueError) as exception:
        sys.stderr.write(f"lshell: {exception}\n")
        return 1

    for warning in result["warnings"]:
        sys.stderr.write(f"lshell: warning: {warning}\n")

    if args.json:
        payload = {
            "target": {"user": args.user, "groups": groups},
            "resolution": result,
            "command": command_line,
            "decision": decision,
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        _print_text(result, command_line, decision)

    if decision is None:
        return 0
    return 0 if decision["allowed"] else 2
