"""The policy of a user, built from the merged options of the configuration file.

Sessions and policy-show both use it, so that they give the same answers.
"""

import copy
import os

from lshell import builtincmd
from lshell import containment
from lshell import variables
from lshell.config import resolve
from lshell.config import schema

# The value of the options that no section sets.
DEFAULTS = {
    "aliases": {},
    "allowed": [],
    "allowed_cmd_path": [],
    "allowed_file_extensions": [],
    "allowed_shell_escape": [],
    "disable_exit": 0,
    "disabled_builtins": [],
    "env_vars": {},
    "env_vars_files": [],
    "forbidden": [],
    "history_size": -1,
    "login_script": 0,
    "messages": {},
    "overssh": [],
    "prompt_short": 0,
    "quiet": 0,
    "runtime_executor": schema.RUNTIME_EXECUTOR_SHELLLESS,
    "scp": 0,
    "scp_download": 1,
    "scp_upload": 1,
    "security_audit_json": 0,
    "sftp": 0,
    "strict": 0,
    "sudo_commands": [],
    "timer": 0,
    "warning_counter": 0,
    "winscp": 0,
    **{key: 0 for key in containment.RUNTIME_LIMIT_INT_KEYS},
}
# The commands that WinSCP needs in its SCP mode.
WINSCP_COMMANDS = ["scp", "env", "pwd", "groups", "unset", "unalias"]


def missing_noexec_warning():
    """Return the warning for a system without the noexec library, or None."""
    if any(os.path.exists(path) for path in variables.NOEXEC_LIBRARIES):
        return None
    return (
        "sudo_noexec.so not found on this system. Without it, allowed commands can start "
        "other programs. Install sudo, or set path_noexec."
    )


def build(conf_raw, username, home, parse_value, warn):
    """Return the policy of a user, or raise ValueError for a mistake.

    home applies when home_path is not set. parse_value reads the value of an option, and
    warn receives the mistakes that do not prevent a session.
    """
    policy = copy.deepcopy(DEFAULTS)
    for key in (*DEFAULTS, "prompt"):
        if key in conf_raw:
            policy[key] = parse_value(conf_raw[key], key)

    if policy["prompt_short"] not in [0, 1, 2]:
        raise ValueError("'prompt_short' must be 0, 1, or 2")
    schema.validate_runtime_executor(policy["runtime_executor"])
    builtincmd.validate_disabled_builtins(policy["disabled_builtins"])
    containment.validate_runtime_config(policy)

    policy["username"] = username
    if "home_path" in conf_raw:
        home = parse_value(conf_raw["home_path"].replace("%u", username), "home_path")
        home = os.path.normpath(home)
    if not home:
        # An empty name is the current directory, and the user can use the home.
        raise ValueError("no home directory: the account has none, and home_path is not set")
    policy["home_path"] = home

    policy["path"] = [[], []]
    if "path" in conf_raw:
        policy["path"] = resolve.parse_paths(conf_raw["path"])
    policy["path"][0].append(os.path.realpath(home))

    _add_commands(policy, warn)
    if schema.is_all_literal(str(conf_raw.get("sudo_commands", ""))):
        # Keep shell-internal builtins out of sudo all-expansion while
        # preserving `ls`, which is executed via exec_cmd in lshell.
        exclude = [cmd for cmd in builtincmd.builtins_list if cmd != "ls"] + ["sudo"]
        policy["sudo_commands"] = list(
            dict.fromkeys(cmd for cmd in policy["allowed"] if cmd not in exclude)
        )
    policy["sudo_commands"].sort()

    if policy["winscp"] == 1:
        policy["allowed"] = list({*policy["allowed"], *WINSCP_COMMANDS})
        policy["scp_upload"] = policy["scp_download"] = 1
        if ";" in policy["forbidden"]:
            policy["forbidden"].remove(";")

    # These commands are allowed whether the noexec library is used or not.
    policy["allowed"] += policy["allowed_shell_escape"]
    return policy


def _add_commands(policy, warn):
    """Add the commands that other options than allowed give to the user."""
    policy["allowed"] += list(set(builtincmd.builtins_list) - {"export"})
    if policy["sudo_commands"]:
        policy["allowed"].append("sudo")

    for name in policy["allowed_cmd_path"] or []:
        # lshell starts in the home, but a reload can happen anywhere.
        directory = os.path.join(policy["home_path"], name)
        try:
            items = os.listdir(directory)
        except OSError as exception:
            warn(f"allowed_cmd_path: {directory}: {exception.strerror}")
            continue
        policy["allowed"] += [
            item for item in items if os.access(os.path.join(directory, item), os.X_OK)
        ]

    # The lists are complete, except for the commands that WinSCP needs.
    builtincmd.remove_disabled_builtins(policy)
