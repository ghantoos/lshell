"""This file contains all the variables used in lshell"""

import sys
import os

__version__ = "0.11.4"

# Required config variable list per user
required_config = ["allowed", "forbidden", "warning_counter"]

# set configuration file path depending on sys.exec_prefix
# on *Linux sys.exec_prefix = '/usr' and default path must be in '/etc'
# on *BSD sys.exec_prefix = '/usr/{pkg,local}/' and default path
# is '/usr/{pkg,local}/etc'
lshell_path = os.path.abspath(__file__).split("/lib/")[0]
if sys.exec_prefix != "/usr":
    # for *BSD
    CONF_PREFIX = sys.exec_prefix
elif lshell_path == "/home/ghantoos/.local":
    # for *Linux user install
    CONF_PREFIX = lshell_path
else:
    # for *Linux system-wide install
    CONF_PREFIX = ""
configfile = CONF_PREFIX + "/etc/lshell.conf"

# history file
HISTORY_FILE = ".lhistory"

# help text
USAGE = f"""Usage: lshell [OPTIONS]
  --config <file>   : Config file location (default {configfile})
  --<param> <value> : where <param> is *any* config file parameter
  --security_audit_json=<0|1> : Emit structured JSON/ECS security audit events
  -h, --help        : Show this help message
  --version         : Show version

Usage: lshell policy-show [OPTIONS] --command <CMD>
  --config <file>   : Config file location (default {configfile})
  --user <name>     : Target username
  --group <name>    : Target group (repeat for multiple groups)
  --json            : Print JSON diagnostics output

Usage: lshell setup-system [OPTIONS]
  --group <name>            : Group for log directory (default lshell)
  --log-dir <path>          : Log directory path (default /var/log/lshell)
  --owner <user>            : Log directory owner (default root)
  --mode <octal>            : Log directory mode (default 3770)
  --set-shell-user <name>   : Assign lshell as login shell (repeatable)
  --add-group-user <name>   : Add user to log-writer group (repeatable)

Usage: lshell harden-init [OPTIONS]
  --list-templates          : List available hardened templates
  --profile <name>          : Template name (sftp-only, rsync-backup, deploy-minimal, readonly-support)
  --group <name>            : Add scoped [grp:<name>] section (repeatable)
  --user <name>             : Add scoped [user:<name>] section (repeatable)
  --output <path>           : Write rendered config file to path (default /etc/lshell.d/<profile>.conf)
  --stdout                  : Print rendered config to stdout
  --dry-run                 : Render and run sanity checks without writing
  --explain                 : Print profile hardening rationale
"""

# Intro Text
INTRO = """You are in a limited shell.
Type '?' or 'help' to get the list of allowed commands"""

# configuration parameters
configparams = [
    "config=",
    "help",
    "version",
    "quiet=",
    "log=",
    "logpath=",
    "loglevel=",
    "logfilename=",
    "syslogname=",
    "allowed=",
    "allowed_file_extensions=",
    "forbidden=",
    "sudo_commands=",
    "warning_counter=",
    "aliases=",
    "messages=",
    "intro=",
    "prompt=",
    "prompt_short=",
    "timer=",
    "path=",
    "home_path=",
    "env_path=",
    "allowed_cmd_path=",
    "env_vars=",
    "env_vars_files=",
    "scp=",
    "scp_upload=",
    "scp_download=",
    "sftp=",
    "overssh=",
    "strict=",
    "scpforce=",
    "history_size=",
    "history_file=",
    "path_noexec=",
    "umask=",
    "allowed_shell_escape=",
    "winscp=",
    "disable_exit=",
    "policy_commands=",
    "include_dir=",
    "security_audit_json=",
    "max_sessions_per_user=",
    "max_background_jobs=",
    "command_timeout=",
    "max_processes=",
]

# Users cannot set the variables that sudo removes, nor others that make allowed programs
# load code or open files that the policy does not see.
FORBIDDEN_ENVIRON = (
    "LD_AOUT_LIBRARY_PATH",
    "LD_AOUT_PRELOAD",
    "LD_AUDIT",
    "LD_DEBUG",
    "LD_DEBUG_OUTPUT",
    "LD_DYNAMIC_WEAK",
    "LD_LIBRARY_PATH",
    "LD_ORIGIN_PATH",
    "LD_PRELOAD",
    "LD_PROFILE",
    "LD_SHOW_AUXV",
    "LD_USE_LOAD_BIAS",
    "GCONV_PATH",
    "GETCONF_DIR",
    "HOSTALIASES",
    "LIBPATH",
    "LOCALDOMAIN",
    "LOCPATH",
    "MALLOC_TRACE",
    "NIS_PATH",
    "NLSPATH",
    "PATH",
    "PATH_LOCALE",
    "RESOLV_HOST_CONF",
    "RES_OPTIONS",
    "SHLIB_PATH",
    "TERMCAP",
    "TERMINFO",
    "TERMINFO_DIRS",
    "TERMPATH",
    "TMPDIR",
    "TZDIR",
    # Shell startup and parsing
    "BASHOPTS",
    "BASH_ENV",
    "BASH_LOADABLES_PATH",
    "CDPATH",
    "ENV",
    "FPATH",
    "GLOBIGNORE",
    "IFS",
    "NULLCMD",
    "PROMPT_COMMAND",
    "PS4",
    "READNULLCMD",
    "SHELL",
    "SHELLOPTS",
    "TMPPREFIX",
    "ZDOTDIR",
    # Libraries and modules that allowed programs load
    "AWKLIBPATH",
    "AWKPATH",
    "CLASSPATH",
    "GIO_EXTRA_MODULES",
    "GIO_MODULE_DIR",
    "GTK_MODULES",
    "GTK_PATH",
    "GUILE_LOAD_COMPILED_PATH",
    "GUILE_LOAD_PATH",
    "JAVA_TOOL_OPTIONS",
    "JDK_JAVA_OPTIONS",
    "KRB5_CONFIG",
    "KRB5_KTNAME",
    "MAGICK_CODER_MODULE_PATH",
    "MAGICK_CONFIGURE_PATH",
    "NODE_OPTIONS",
    "NODE_PATH",
    "PERLLIB",
    "PERL_MB_OPT",
    "PERL_MM_OPT",
    "PHPRC",
    "PHP_INI_SCAN_DIR",
    "QT_PLUGIN_PATH",
    "SASL_CONF_PATH",
    "SASL_PATH",
    "SSLKEYLOGFILE",
    "TAR_OPTIONS",
    "TCLLIBPATH",
    "_JAVA_OPTIONS",
    # Identity and session: a child lshell reads these to select its policy
    "HOME",
    "LNAME",
    "LOGNAME",
    "LSHELL_ARGS",
    "LSHELL_SESSION_DIR",
    "LSHELL_SESSION_ID",
    "SSH_CLIENT",
    "SSH_CONNECTION",
    "SSH_ORIGINAL_COMMAND",
    "SSH_TTY",
    "USER",
    "USERNAME",
)

# The dynamic linker, bash, git, and the interpreters that programs are written in or
# embed.
FORBIDDEN_ENVIRON_PREFIXES = (
    "BASH_FUNC_",
    "DYLD_",
    "GIT_",
    "LDR_",
    "LD_",
    "LUA_",
    "OPENSSL_",
    "PERL5",
    "PERLIO",
    "PYTHON",
    "RUBY",
    "_RLD",
)


def is_forbidden_environment_variable(name):
    """Return True when users must not be able to set this variable."""
    return name in FORBIDDEN_ENVIRON or name.startswith(FORBIDDEN_ENVIRON_PREFIXES)


# Single source of truth for trusted SFTP protocol executables.
TRUSTED_SFTP_PROTOCOL_BINARIES = (
    "sftp-server",
    "/usr/libexec/sftp-server",
    "/usr/lib/ssh/sftp-server",
    "/usr/lib/openssh/sftp-server",
    "/usr/libexec/openssh/sftp-server",
)

# Standard locations of the sudo_noexec.so library.
NOEXEC_LIBRARIES = (
    "/lib/sudo_noexec.so",
    "/usr/lib/sudo_noexec.so",
    "/usr/lib/sudo/sudo_noexec.so",
    "/usr/libexec/sudo_noexec.so",
    "/usr/libexec/sudo/sudo_noexec.so",
    "/usr/local/lib/sudo_noexec.so",
    "/usr/local/lib/sudo/sudo_noexec.so",
    "/usr/local/libexec/sudo_noexec.so",
    "/usr/local/libexec/sudo/sudo_noexec.so",
    "/usr/pkg/libexec/sudo_noexec.so",
    "/lib64/sudo_noexec.so",
    "/usr/lib64/sudo/sudo_noexec.so",
)
