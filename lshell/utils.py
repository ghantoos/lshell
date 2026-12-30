"""Utils for lshell"""

# pylint: disable=too-many-lines

import contextlib
import errno
import re
import subprocess
import os
import sys
import random
import string
import shlex
import shutil
import tempfile
import threading
from getpass import getuser
from time import strftime, gmtime, monotonic
import signal

# import lshell specifics
from lshell import variables
from lshell import builtincmd
from lshell import audit
from lshell import bash_compat
from lshell import containment
from lshell import expansion_inspector
from lshell import jobcontrol
from lshell import sec
from lshell import word_expansion
from lshell.config import schema
from lshell.engine import executor as engine_executor


def usage(exitcode=1):
    """Prints the usage"""
    sys.stderr.write(variables.USAGE)
    sys.exit(exitcode)


def version():
    """Prints the version"""
    sys.stderr.write(f"lshell-{variables.__version__} - Limited Shell\n")
    sys.exit(0)


def random_string(length):
    """generate a random string"""
    randstring = ""
    for char in range(length):
        char = random.choice(string.ascii_letters + string.digits)
        randstring += char

    return randstring


def _mask_quoted(line):
    """Return the line with every quoted or escaped character replaced.

    The result has the same length, so that positions are valid in both.
    """
    masked = []
    quote = ""
    escaped = False
    for char in line:
        plain = False
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        else:
            plain = True
        masked.append(char if plain else "\0")
    return "".join(masked)


def _replace_unquoted(pattern, replace, line):
    """Replace the matches of a pattern that contain no quoted character.

    replace is a function that returns the new text for a match.
    """
    result = []
    end = 0
    for match in re.finditer(pattern, _mask_quoted(line)):
        result += [line[end : match.start()], replace(match)]
        end = match.end()
    return "".join(result) + line[end:]


def _collapse_spaces(line):
    """Replace every run of unquoted spaces by one space."""
    return _replace_unquoted(" +", lambda _match: " ", line)


# What comes before a command name. The "&" of "2>&1" and "&>" is not a separator.
_COMMAND_START = r"^|;|&&|\|\||\||(?<![<>&])&(?![>&])"


def get_aliases(line, aliases):
    """Replace the aliases that are used as command names in the line."""
    for name, value in aliases.items():
        pattern = rf"({_COMMAND_START})\s*{re.escape(name)}(?=[ ;&|]|$)"
        line = _replace_unquoted(pattern, lambda match, v=value: f"{match[1]} {v}", line)

    # Two separators in a row count as one.
    return _replace_unquoted(";;", lambda _match: ";", line)


def split_commands(line):
    """Split command line at top-level operators, preserving quoting/substitutions."""
    tokenized = split_command_sequence(line)
    if tokenized is None:
        return [line]

    operators = {"&&", "||", "|", ";", "&"}
    return [item for item in tokenized if item not in operators and item.strip()]


def split_command_sequence(line):
    """Return a tokenized top-level command sequence [cmd, op, cmd, ...]."""
    if not line or not line.strip():
        return []

    tokens = []
    current = []
    in_single = False
    in_double = False
    in_backtick = False
    escaped = False
    cmd_subst_depth = 0
    var_brace_depth = 0
    proc_subst_depth = 0
    i = 0

    def flush_current():
        command = "".join(current).strip()
        if command:
            tokens.append(command)
        current.clear()

    while i < len(line):
        char = line[i]
        next_char = line[i + 1] if i + 1 < len(line) else ""

        if escaped:
            current.append(char)
            escaped = False
            i += 1
            continue

        if char == "\\" and not in_single:
            current.append(char)
            escaped = True
            i += 1
            continue

        if not in_double and not in_backtick and char == "'":
            in_single = not in_single
            current.append(char)
            i += 1
            continue

        if not in_single and not in_backtick and char == '"':
            in_double = not in_double
            current.append(char)
            i += 1
            continue

        if not in_single and char == "`":
            in_backtick = not in_backtick
            current.append(char)
            i += 1
            continue

        if not in_single and not in_backtick and char == "$" and next_char == "(":
            cmd_subst_depth += 1
            current.append(char)
            current.append(next_char)
            i += 2
            continue

        if not in_single and not in_backtick and char == "$" and next_char == "{":
            var_brace_depth += 1
            current.append(char)
            current.append(next_char)
            i += 2
            continue

        if (
            not in_single
            and not in_double
            and not in_backtick
            and char in {"<", ">"}
            and next_char == "("
        ):
            proc_subst_depth += 1
            current.append(char)
            current.append(next_char)
            i += 2
            continue

        if cmd_subst_depth > 0 and not in_single and not in_backtick and char == ")":
            cmd_subst_depth -= 1
            current.append(char)
            i += 1
            continue

        if proc_subst_depth > 0 and not in_single and not in_backtick and char == ")":
            proc_subst_depth -= 1
            current.append(char)
            i += 1
            continue

        if var_brace_depth > 0 and not in_single and not in_backtick and char == "}":
            var_brace_depth -= 1
            current.append(char)
            i += 1
            continue

        is_top_level = (
            not in_single
            and not in_double
            and not in_backtick
            and cmd_subst_depth == 0
            and var_brace_depth == 0
            and proc_subst_depth == 0
        )

        if is_top_level:
            op = None
            if char == "&" and next_char == "&":
                op = "&&"
            elif char == "|" and next_char == "|":
                op = "||"
            elif char == ";":
                op = ";"
            elif char == "|":
                op = "|"
            elif char == "&":
                prev_non_space = "".join(current).rstrip()
                prev_char = prev_non_space[-1] if prev_non_space else ""
                if prev_char not in [">", "<"]:
                    op = "&"

            if op:
                flush_current()
                tokens.append(op)
                i += len(op)
                continue

        current.append(char)
        i += 1

    if (
        in_single
        or in_double
        or in_backtick
        or cmd_subst_depth
        or var_brace_depth
        or proc_subst_depth
    ):
        return None

    flush_current()

    if not tokens:
        return []
    operators = {"&&", "||", "|", ";", "&"}
    for idx in range(1, len(tokens)):
        if tokens[idx - 1] in operators and tokens[idx] in operators:
            return None
    if tokens[0] in {"&&", "||", "|", ";", "&"}:
        return None
    if tokens[-1] in {"&&", "||", "|"}:
        return None

    return tokens


def split_command_args(line):
    """Split the command line into cmd and args"""
    # Use shlex to split the command into parts
    tokens = shlex.split(line)

    if tokens:
        # The first token is the command
        cmd = tokens[0]
        # The rest are the arguments
        args = " ".join(tokens[1:])
    else:
        # If there are no tokens, return None for both
        cmd, args = "", ""

    return cmd, args


def replace_exit_code(line, retcode):
    """Replace $? with the last exit code and $$ with the lshell process id."""
    values = {"$?": str(retcode), "$$": str(os.getpid())}
    result = []
    position = 0
    for index, _char, _in_double in expansion_inspector.active_characters(line):
        value = values.get(line[index : index + 2])
        if value is not None and index >= position:
            result += [line[position:index], value]
            position = index + 2
    return "".join(result) + line[position:]


def strip_comment(line):
    """Remove an unquoted # comment, which must start a word."""
    previous = -1
    for index, char, in_double in expansion_inspector.active_characters(line):
        if char == "#" and not in_double:
            if index == 0 or (previous == index - 1 and line[previous] in " \t;|&()<>"):
                return line[:index]
        previous = index
    return line


def continuation(line):
    """Return "quote" or "backslash" when a line goes on, or None when it is complete."""
    line = strip_comment(line)
    quote = None
    escaped = False
    for char in line:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote is not None:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
    if escaped:
        return "backslash"
    return "quote" if quote else None


_ENV_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TRUSTED_BASH_CANDIDATES = (
    "/usr/bin/bash",
    "/bin/bash",
    "/usr/local/bin/bash",
    "/opt/homebrew/bin/bash",
)


def _is_bash_function_env_name(name):
    """Return True for env vars used by Bash function import."""
    return name.startswith("BASH_FUNC_")


def resolve_trusted_bash_path(candidates=None):
    """Resolve a trusted absolute bash path without PATH lookup."""
    if candidates is None:
        candidates = _TRUSTED_BASH_CANDIDATES

    for candidate in candidates:
        if not os.path.isabs(candidate):
            continue
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _expand_braced_parameter(expr, support_advanced=True):
    """Expand ${...} expressions for the supported shell parameter forms."""
    if not expr:
        return None

    if not support_advanced:
        # Runtime parser mode: keep ${...} literal so policy checks can gate it.
        return None

    if expr.startswith("#"):
        name = expr[1:]
        if _ENV_VAR_NAME_RE.fullmatch(name):
            return str(len(os.environ.get(name, "")))
        return None

    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)(:?[-+])(.*)", expr, re.DOTALL)
    if match:
        name, operator, operand = match.groups()
        value = os.environ.get(name)
        is_set = value is not None
        is_non_null = bool(value)

        if operator == ":-":
            return value if is_non_null else operand
        if operator == "-":
            return value if is_set else operand
        if operator == ":+":  # `${VAR:+word}` => word iff VAR is set and non-empty.
            return operand if is_non_null else ""
        if operator == "+":
            return operand if is_set else ""

    if _ENV_VAR_NAME_RE.fullmatch(expr):
        return os.environ.get(expr, "")

    return None


def _consume_env_var(text, start, support_advanced_braced=True):
    """Parse a variable reference at text[start] where text[start] == '$'."""
    length = len(text)
    if start + 1 >= length:
        return None, 1

    next_char = text[start + 1]
    if next_char == "{":
        closing = text.find("}", start + 2)
        if closing == -1:
            return None, 1
        expression = text[start + 2 : closing]
        expanded = _expand_braced_parameter(
            expression, support_advanced=support_advanced_braced
        )
        if expanded is not None:
            return expanded, (closing - start + 1)
        return None, 1

    match = _ENV_VAR_NAME_RE.match(text, start + 1)
    if match:
        name = match.group(0)
        return os.environ.get(name, ""), (match.end() - start)

    return None, 1


def _escape_value(value, in_double_quotes):
    """Escape what a shell would not interpret in the value of a variable.

    Unquoted whitespace still separates words, and wildcards still match files.
    """
    special = r'["\\$`]' if in_double_quotes else r"""[|&;<>()$`"'\\#]"""
    return re.sub(special, r"\\\g<0>", value)


def expand_vars_quoted(line, support_advanced_braced=True, escape_values=False):
    """Expand environment variables while preserving single-quoted literals.

    Use escape_values when the result is parsed again, so that values stay data.
    """
    if not line:
        return line

    expanded = []
    in_single = False
    in_double = False
    escaped = False
    i = 0

    while i < len(line):
        char = line[i]

        if escaped:
            expanded.append(char)
            escaped = False
            i += 1
            continue

        if char == "\\" and not in_single:
            expanded.append(char)
            escaped = True
            i += 1
            continue

        if char == "'" and not in_double:
            in_single = not in_single
            expanded.append(char)
            i += 1
            continue

        if char == '"' and not in_single:
            in_double = not in_double
            expanded.append(char)
            i += 1
            continue

        if char == "$" and not in_single:
            replacement, consumed = _consume_env_var(
                line, i, support_advanced_braced=support_advanced_braced
            )
            if replacement is not None:
                if escape_values:
                    replacement = _escape_value(replacement, in_double)
                expanded.append(replacement)
                i += consumed
                continue

        expanded.append(char)
        i += 1

    return "".join(expanded)


def _is_assignment_word(word):
    return bool(re.match(r"^[A-Za-z_][A-Za-z0-9_]*=.*$", word))


def _parse_command(command):
    """Parse a command into executable/argument while honoring shell quoting."""
    try:
        split = shlex.split(command, posix=True)
    except ValueError:
        return None, None, None, None

    if not split:
        return "", "", [], []

    assignments = []
    position = 0
    while position < len(split) and _is_assignment_word(split[position]):
        name, value = split[position].split("=", 1)
        assignments.append((name, value))
        position += 1

    if position >= len(split):
        return "", "", split, assignments

    executable = split[position]
    args = split[position + 1 :]
    argument = " ".join(args)
    return executable, argument, split, assignments


def join_words(words):
    """Return words as one command, where every unquoted space separates two words."""
    return " ".join(
        shlex.quote(word) if not word or re.search(r"[\s'\"\\]", word) else word
        for word in words
    )


def is_command_name_listed(name, entries):
    """Tell whether entries allow the command with this name, whatever its arguments.

    The entry 'cat a.txt' is a command with an argument, not a program named "cat a.txt".
    An entry for such a program is quoted as in a command line: 'cat\\ a.txt'.
    """
    if not re.search(r"\s", name):
        return name in entries
    for entry in entries:
        with contextlib.suppress(ValueError):
            if shlex.split(entry) == [name]:
                return True
    return False


def _is_allowed_command(executable, command, conf):
    """Check command authorization from lshell config.

    allowed has names of commands, and whole commands with their arguments. The spaces
    between the words of the latter do not matter.
    """
    allowed = conf["allowed"]
    if is_command_name_listed(executable, allowed) or command in allowed:
        return True
    command = _collapse_spaces(command)
    return any(" " in entry and _collapse_spaces(entry) == command for entry in allowed)


def _command_exists(executable):
    """Return True when command token resolves to a runnable command."""
    if not executable:
        return False

    if "/" in executable:
        return os.path.isfile(executable) and os.access(executable, os.X_OK)

    return shutil.which(executable) is not None


def handle_builtin_command(full_command, executable, argument, shell_context):
    """
    Handle built-in commands like cd and lshow.
    Returns tuple of (retcode, conf)
    """

    retcode = 0
    conf = shell_context.conf

    if executable == "help":
        retcode = shell_context.do_help(argument) or 0
    elif executable == "lshow":
        retcode = shell_context.do_lshow(argument)
    elif executable == "exit":
        retcode = shell_context.do_exit(argument)
    elif executable == "history":
        retcode = builtincmd.cmd_history(shell_context.conf, shell_context.log)
    elif executable == "clear":
        retcode = builtincmd.cmd_clear()
    elif executable == "cd":
        retcode, shell_context.conf = builtincmd.cmd_cd(argument, shell_context.conf)
    elif executable == "ls":
        retcode = exec_cmd(full_command, conf=shell_context.conf, log=shell_context.log)
    elif executable == "export":
        retcode, var = builtincmd.cmd_export(
            word_expansion.expand_assignment_words(full_command)
        )
        if var:
            shell_context.log.critical(f"lshell: forbidden environment variable: {var}")
    elif executable == "unset":
        retcode = builtincmd.cmd_unset(argument)
    elif executable == "umask":
        retcode = builtincmd.cmd_umask(argument)
    elif executable == "source":
        retcode = builtincmd.cmd_source(argument, conf)
    elif executable == "fg":
        retcode = builtincmd.cmd_bg_fg(executable, argument)
    elif executable == "bg":
        retcode = builtincmd.cmd_bg_fg(executable, argument)
    elif executable == "jobs":
        retcode = builtincmd.cmd_jobs()

    # The next command writes to the same output, without this buffer.
    sys.stdout.flush()
    return retcode, conf


def capture_builtin_output(full_command, executable, argument, shell_context):
    """Run a built-in command and return its output as an open file."""
    # The caller passes it to a process, which needs a real file.
    output = tempfile.TemporaryFile(  # pylint: disable=consider-using-with
        "w+", encoding="utf-8", errors="surrogateescape"
    )
    session_stdout = shell_context.stdout
    shell_context.stdout = output
    try:
        with contextlib.redirect_stdout(output):
            handle_builtin_command(full_command, executable, argument, shell_context)
    finally:
        shell_context.stdout = session_stdout
    output.seek(0)
    return output


def sync_working_directory():
    """Keep $PWD on the current directory, as commands rely on it."""
    with contextlib.suppress(OSError):
        os.environ["PWD"] = os.getcwd()


def cmd_parse_execute(command_line, shell_context=None, trusted_protocol=False):
    """Parse and execute a shell command line.

    trusted_protocol is only for protocol commands (scp/sftp-server)
    that were already validated in run_overssh.
    """
    return engine_executor.execute_for_shell(
        command_line,
        shell_context=shell_context,
        trusted_protocol=trusted_protocol,
    )


def _contains_unquoted_redirection(command):
    """Return True when unquoted shell redirection markers are present."""
    in_single = False
    in_double = False
    in_backtick = False
    escaped = False

    for char in command:
        if escaped:
            escaped = False
            continue

        if char == "\\" and not in_single:
            escaped = True
            continue

        if char == "'" and not in_double and not in_backtick:
            in_single = not in_single
            continue

        if char == '"' and not in_single and not in_backtick:
            in_double = not in_double
            continue

        if char == "`" and not in_single:
            in_backtick = not in_backtick
            continue

        if in_single or in_double or in_backtick:
            continue

        if char in {"<", ">"}:
            return True

    return False


def _runtime_executor_from_conf(conf):
    """Return normalized runtime executor mode from config."""
    if not conf:
        return schema.RUNTIME_EXECUTOR_SHELLLESS
    mode = conf.get("runtime_executor", schema.RUNTIME_EXECUTOR_SHELLLESS)
    if mode in schema.RUNTIME_EXECUTOR_VALUES:
        return mode
    return schema.RUNTIME_EXECUTOR_SHELLLESS


def unsupported_runtime_syntax_reason(command):
    """Return user-facing reason when command relies on unsupported shell syntax."""
    expansion_info = expansion_inspector.inspect_shell_expansions(command)
    if expansion_info.malformed:
        return (
            expansion_inspector.rejected_syntax_reason(command)
            or "unsupported shell expansion syntax"
        )

    for expansion in expansion_info.executable_expansions:
        if expansion.kind == "command_substitution":
            return "command substitution ($(...))"
        if expansion.kind == "backtick":
            return "backtick command substitution (`...`)"
        if expansion.kind == "process_substitution":
            return "process substitution (<(...) or >(...))"

    if _contains_unquoted_redirection(command):
        return "redirection operators (<, >, <<, >>, <<<, 2>&1, ...)"

    return None


def unsupported_parameter_reason(command):
    """Return user-facing reason for parameters only a shell could expand.

    Must be given the text typed by the user: variable values may contain "$".
    """
    for index, char, _in_double in expansion_inspector.active_characters(command):
        if char != "$":
            continue
        if command.startswith("$((", index):
            return "arithmetic expansion ($((...)))"
        if re.match(r"\$[0-9@*#!-]", command[index:]):
            return (
                f"special parameter {command[index : index + 2]} "
                "(use single quotes for a literal $)"
            )
        if re.match(r"\$\{\w+:?[=?]", command[index:]):
            return "parameter expansion ${NAME:=...} and ${NAME:?...}"
    return None


def command_names(command):
    """Return the commands run by all stages and nested substitutions."""
    names = {_parse_command(part)[0] for part in split_commands(command)}
    for expansion in expansion_inspector.inspect_shell_expansions(
        command
    ).executable_expansions:
        names |= command_names(expansion.body)
    return names


def _runs_sudo(command):
    """Return True when sudo/su runs in any stage or nested substitution."""
    return not command_names(command).isdisjoint(("sudo", "su"))


def _split_pipeline_for_execution(command):
    """Split one execution line into shellless pipeline stages."""
    sequence = split_command_sequence(command)
    if sequence is None:
        return None
    if not sequence:
        return []

    operators = {"&&", "||", ";", "&", "|"}
    stages = []
    expect_command = True

    for token in sequence:
        if expect_command:
            if token in operators:
                return None
            stages.append(token)
            expect_command = False
            continue

        if token != "|":
            return None
        expect_command = True

    if expect_command:
        return None

    return stages


def _deny_expanded_command(cmd, violation_type, violation_item, conf):
    """Refuse a command because of what its words expand to."""
    sec.warn_count(violation_type, violation_item, conf)
    audit.log_command_event(
        conf,
        cmd,
        allowed=False,
        reason=audit.pop_decision_reason(
            conf, f"forbidden {violation_type}: {violation_item}"
        ),
        level="warning",
    )
    return 126


def _report_timeout(cmd, command_timeout, conf, log):
    """Tell the user and the logs that a command ran for too long."""
    if conf:
        audit.log_command_event(
            conf,
            cmd,
            allowed=False,
            reason=containment.reason_with_details(
                "runtime_limit.command_timeout_exceeded", timeout=command_timeout
            ),
            level="warning",
        )
    if log:
        log.warning(
            "lshell: runtime containment timed out command: "
            f'timeout={command_timeout}s, command="{cmd}"'
        )
    sys.stderr.write(f"lshell: command timed out after {command_timeout}s: {cmd}\n")


def exec_cmd(
    cmd,
    background=False,
    extra_env=None,
    conf=None,
    log=None,
    stdin=None,
    trusted_protocol=False,
):
    """Execute command(s) with shell=False, including manual pipeline wiring.

    The arguments of a trusted protocol command come from the SSH server, so the path
    and file-extension policies do not apply to them.
    """
    proc = None
    pipeline_processes = []
    detached_session = True
    job_control = jobcontrol.controls_terminal()
    terminal = None
    stopped = False
    exec_env = dict(os.environ)
    runtime_limits = containment.get_runtime_limits(conf or {})
    command_timeout = runtime_limits.command_timeout
    unsupported_limits = containment.unsupported_rlimits(runtime_limits)
    if conf is not None and log and unsupported_limits:
        logged_key = "_runtime_unsupported_limits_logged"
        already_logged = set(conf.get(logged_key, []))
        pending = [item for item in unsupported_limits if item not in already_logged]
        if pending:
            log.warning(
                "lshell: runtime containment limits unsupported on this platform: "
                + ", ".join(sorted(pending))
            )
            conf[logged_key] = sorted(already_logged.union(pending))
    if extra_env:
        exec_env.update(extra_env)
    # Prevent non-interactive shell startup file injection.
    exec_env.pop("BASH_ENV", None)
    exec_env.pop("ENV", None)
    # Prevent function import from environment (e.g. BASH_FUNC_* poisoning).
    for key in list(exec_env):
        if _is_bash_function_env_name(key):
            exec_env.pop(key, None)

    runtime_executor = _runtime_executor_from_conf(conf)
    # Bash could expand sudo arguments into a different, unauthorized command.
    if runtime_executor == schema.RUNTIME_EXECUTOR_BASH_COMPAT and not _runs_sudo(cmd):
        bash_path = resolve_trusted_bash_path()
        if not bash_path:
            sys.stderr.write(
                "lshell: runtime_executor=bash_compat requires a trusted absolute bash path\n"
            )
            return 126
        bash_env = dict(exec_env)
        # Bash itself must be able to start the authorized commands, so only
        # preload the noexec library in the programs it runs.
        noexec_library = bash_env.pop("LD_PRELOAD", None)
        try:
            script = bash_compat.build_script(
                cmd,
                conf,
                bash_path,
                bash_env,
                noexec_library=noexec_library,
                stdin=stdin is None and not background,
                check_arguments=not trusted_protocol,
            )
        except bash_compat.PolicyViolation as violation:
            return _deny_expanded_command(cmd, violation.kind, violation.item, conf)
        except bash_compat.UnsupportedSyntax as exception:
            sys.stderr.write(
                f"lshell: unsupported shell syntax in command execution: {exception}\n"
            )
            return 126
        except sec.BraceExpansionLimit as exception:
            sys.stderr.write(f"lshell: {exception}\n")
            return 1
        except bash_compat.ExpansionFailed as exception:
            return exception.returncode
        except subprocess.TimeoutExpired:
            _report_timeout(cmd, command_timeout, conf, log)
            return 124
        except KeyboardInterrupt:
            return 130
        stage_specs = [{"argv": [bash_path, "-c", script], "env": bash_env}]
    else:
        stage_texts = _split_pipeline_for_execution(cmd)
        if stage_texts is None or not stage_texts:
            sys.stderr.write(f"lshell: unknown syntax: {cmd}\n")
            return 1

        stage_specs = []
        for stage_text in stage_texts:
            unsupported_reason = unsupported_runtime_syntax_reason(stage_text)
            if unsupported_reason:
                sys.stderr.write(
                    "lshell: unsupported shell syntax in command execution: "
                    f"{unsupported_reason}\n"
                )
                return 126

            try:
                stage = word_expansion.expand_stage(stage_text)
            except sec.BraceExpansionLimit as exception:
                sys.stderr.write(f"lshell: {exception}\n")
                return 1
            if stage is None:
                sys.stderr.write(f"lshell: unknown syntax: {stage_text}\n")
                return 1

            violation = word_expansion.policy_violation(stage, conf)
            if violation and not trusted_protocol:
                return _deny_expanded_command(cmd, *violation, conf)

            stage_env = dict(exec_env)
            stage_env.update(stage.assignments)
            if stage.argv[0] in (conf or {}).get("allowed_shell_escape", []):
                stage_env.pop("LD_PRELOAD", None)
            stage_specs.append({"argv": stage.argv, "env": stage_env})

        # sudo and su need the terminal to ask for a password, in any stage.
        if not background and any(
            stage["argv"][0] in ("sudo", "su") for stage in stage_specs
        ):
            detached_session = False

    class CtrlZException(Exception):
        """Custom exception to handle Ctrl+Z (SIGTSTP)."""

        pass

    def _pipeline_members(target):
        return builtincmd._job_members(target) if target else []

    def _running_pipeline_members(target):
        return [member for member in _pipeline_members(target) if member.poll() is None]

    def _may_stop():
        """Return False, and tell why, when the command cannot become a job."""
        maximum = runtime_limits.max_background_jobs
        if (
            maximum <= 0
            or proc in builtincmd.BACKGROUND_JOBS
            or len(builtincmd.jobs()) < maximum
        ):
            return True
        sys.stderr.write(
            "\nlshell: cannot stop this command: "
            f"max_background_jobs={maximum} reached\n"
        )
        return False

    def handle_sigtstp(signum, frame):
        """Handle SIGTSTP (Ctrl+Z) by sending the process to the background."""
        if proc and _running_pipeline_members(proc):  # Ensure process is running
            if not _may_stop():
                # A command that shares the terminal session got the signal too.
                builtincmd._signal_job(proc, signal.SIGCONT)
                return
            builtincmd._signal_job(proc, signal.SIGSTOP)
            raise CtrlZException()  # Raise custom exception for SIGTSTP handling

    def handle_sigcont(signum, frame):
        """Handle SIGCONT to resume a stopped job in the foreground."""
        if proc and _running_pipeline_members(proc):
            builtincmd._signal_job(proc, signal.SIGCONT)

    def _kill_process_group(target):
        if target:
            builtincmd._signal_job(target, signal.SIGKILL)

    def _start_timeout_timer(remaining):
        """Enforce command_timeout on a job that nothing waits for."""

        def _expire():
            if _running_pipeline_members(proc):
                proc.lshell_timeout_triggered = True
                _kill_process_group(proc)
                _report_timeout(cmd, command_timeout, conf, log)

        proc.lshell_timeout_timer = threading.Timer(max(remaining, 0), _expire)
        proc.lshell_timeout_timer.daemon = True
        proc.lshell_timeout_timer.start()

    def _wait_process(target, timeout=None):
        """Wait for a subprocess using wait(), with communicate() compatibility fallback."""
        wait_method = getattr(target, "wait", None)
        if callable(wait_method):
            if timeout is None:
                return wait_method()
            return wait_method(timeout=timeout)

        communicate_method = getattr(target, "communicate", None)
        if callable(communicate_method):
            if timeout is None:
                communicate_method()
            else:
                try:
                    communicate_method(timeout=timeout)
                except TypeError:
                    communicate_method()
            return target.returncode

        raise AttributeError("process object has no wait() or communicate() method")

    def _wait_pipeline():
        """Wait for all stages, and return True when the command was stopped."""
        if job_control:
            while True:
                remaining = None if deadline is None else max(deadline - monotonic(), 0)
                if not jobcontrol.wait(proc, timeout=remaining):
                    return False
                if _may_stop():
                    return True
                builtincmd._signal_job(proc, signal.SIGCONT)

        for member in (proc, *pipeline_processes[:-1]):
            if deadline is None:
                _wait_process(member)
                continue
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(member.args, command_timeout)
            _wait_process(member, timeout=remaining)
        return False

    def _terminate_pipeline_members(members):
        """Force-stop and reap any already-started pipeline members."""
        for member in members:
            if member.poll() is not None:
                continue
            try:
                if os.name == "posix" and (detached_session or job_control):
                    os.killpg(os.getpgid(member.pid), signal.SIGKILL)
                else:
                    os.kill(member.pid, signal.SIGKILL)
            except OSError:
                try:
                    os.kill(member.pid, signal.SIGKILL)
                except OSError:
                    continue

        for member in members:
            try:
                _wait_process(member, timeout=1)
            except (subprocess.TimeoutExpired, OSError, AttributeError):
                continue

    previous_sigtstp_handler = signal.getsignal(signal.SIGTSTP)
    previous_sigcont_handler = signal.getsignal(signal.SIGCONT)

    try:
        # Register SIGTSTP (Ctrl+Z) and SIGCONT (resume) signal handlers
        signal.signal(signal.SIGTSTP, handle_sigtstp)
        signal.signal(signal.SIGCONT, handle_sigcont)

        if runtime_limits.max_processes > 0 and len(stage_specs) > runtime_limits.max_processes:
            reason = containment.reason_with_details(
                "runtime_limit.max_processes_exceeded",
                requested=len(stage_specs),
                limit=runtime_limits.max_processes,
            )
            if conf:
                audit.log_command_event(
                    conf,
                    cmd,
                    allowed=False,
                    reason=reason,
                    level="warning",
                )
            if log:
                log.critical(
                    "lshell: runtime containment denied command execution: "
                    f"requested_processes={len(stage_specs)}, "
                    f"limit={runtime_limits.max_processes}, command=\"{cmd}\""
                )
            sys.stderr.write(
                "lshell: command denied: "
                f"max_processes={runtime_limits.max_processes} "
                "is lower than required pipeline stages\n"
            )
            return 126

        needs_resource_limits = runtime_limits.max_processes > 0
        preexec_fn = None

        def _enter_group():
            leader = pipeline_processes[0].pid if pipeline_processes else None
            jobcontrol.enter_process_group(leader, foreground=not background)

        if job_control and not background:
            terminal = jobcontrol.ForegroundTerminal()
        if os.name == "posix" and (
            job_control or detached_session or needs_resource_limits
        ):
            # Without job control, each stage leads its own session: a background
            # process group of our own session would be stopped as soon as it uses
            # the terminal.
            preexec_fn = containment.build_preexec_fn(
                detached_session, runtime_limits, _enter_group if job_control else None
            )
        previous_stdout = None
        devnull_in = open(os.devnull, "r", encoding="utf-8") if background else None

        try:
            try:
                for index, stage in enumerate(stage_specs):
                    popen_kwargs = {"env": stage["env"]}
                    if index == 0:
                        if stdin is not None:
                            popen_kwargs["stdin"] = stdin
                        elif background and devnull_in is not None:
                            popen_kwargs["stdin"] = devnull_in
                    else:
                        popen_kwargs["stdin"] = previous_stdout

                    if index < len(stage_specs) - 1:
                        popen_kwargs["stdout"] = subprocess.PIPE
                    elif background:
                        popen_kwargs["stdout"] = sys.stdout
                        popen_kwargs["stderr"] = sys.stderr

                    if preexec_fn is not None:
                        popen_kwargs["preexec_fn"] = preexec_fn

                    stage_proc = subprocess.Popen(stage["argv"], **popen_kwargs)
                    pipeline_processes.append(stage_proc)

                    if previous_stdout is not None:
                        previous_stdout.close()
                    previous_stdout = (
                        stage_proc.stdout if index < len(stage_specs) - 1 else None
                    )
            except BaseException:
                _terminate_pipeline_members(pipeline_processes)
                raise
        finally:
            if previous_stdout is not None:
                previous_stdout.close()
            if devnull_in is not None:
                devnull_in.close()

        deadline = monotonic() + command_timeout if command_timeout > 0 else None
        proc = pipeline_processes[-1]
        proc.lshell_cmd = cmd
        proc.lshell_pipeline = tuple(pipeline_processes)
        proc.lshell_timeout_timer = None
        proc.lshell_detached = detached_session and os.name == "posix"
        proc.lshell_process_group = None
        if job_control:
            proc.lshell_detached = False
            proc.lshell_process_group = pipeline_processes[0].pid

        if background:
            if command_timeout > 0:
                _start_timeout_timer(command_timeout)
            # add to background jobs and return
            builtincmd.BACKGROUND_JOBS.append(proc)
            job_id = len(builtincmd.BACKGROUND_JOBS)
            print(f"[{job_id}] {cmd} (pid: {proc.pid})")
            retcode = 0
        else:
            while True:
                try:
                    if _wait_pipeline():
                        raise CtrlZException()
                    break
                except KeyboardInterrupt:
                    # The program decides what Ctrl+C does: keep waiting for it.
                    if not builtincmd._signal_job(proc, signal.SIGINT):
                        raise
            retcode = proc.returncode if proc.returncode is not None else 0

    except FileNotFoundError as exception:
        missing = (
            str(exception.filename)
            if getattr(exception, "filename", None)
            else (proc.args[0] if proc and getattr(proc, "args", None) else cmd)
        )
        sys.stderr.write(f'lshell: command not found: "{missing}"\n')
        retcode = 127
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        for member in _pipeline_members(proc):
            try:
                _wait_process(member, timeout=1)
            except (subprocess.TimeoutExpired, OSError, AttributeError):
                continue
        _report_timeout(cmd, command_timeout, conf, log)
        retcode = 124
    except subprocess.SubprocessError as exception:
        reason = containment.reason_with_details(
            "runtime_limit.preexec_application_failed",
            error=str(exception),
        )
        if conf:
            audit.log_command_event(
                conf,
                cmd,
                allowed=False,
                reason=reason,
                level="warning",
            )
        if log:
            log.critical(
                "lshell: runtime containment denied command execution: " f"{reason}"
            )
        sys.stderr.write(
            "lshell: command denied: unable to apply runtime containment limits\n"
        )
        retcode = 126
    except OSError as exception:
        # e.g. a script without a "#!" line, or an argument list that is too long
        target = exception.filename or cmd
        sys.stderr.write(f'lshell: cannot execute "{target}": {exception.strerror}\n')
        if exception.errno == errno.ENOEXEC:
            sys.stderr.write("lshell: scripts must start with a '#!' interpreter line\n")
        retcode = 126
    except CtrlZException:  # Handle Ctrl+Z
        if command_timeout > 0:
            # Stopping a command does not extend its time.
            _start_timeout_timer(deadline - monotonic())
        stopped = True
        retcode = 0
    except KeyboardInterrupt:  # Handle Ctrl+C
        retcode = 130
    finally:
        if terminal:
            terminal.take_back(proc, stopped)
        if stopped:
            builtincmd.suspend_job(proc)
        if (
            proc is not None
            and getattr(proc, "lshell_timeout_timer", None) is not None
            and not _running_pipeline_members(proc)
        ):
            proc.lshell_timeout_timer.cancel()
        signal.signal(signal.SIGTSTP, previous_sigtstp_handler)
        signal.signal(signal.SIGCONT, previous_sigcont_handler)

    # Popen reports a process killed by a signal as -N, shells as 128 + N.
    return 128 - retcode if retcode < 0 else retcode


def parse_ps1(ps1):
    """Parse and format $PS1-style prompt with lshell-compatible values"""
    user = getuser()
    host = os.uname()[1]
    cwd = os.getcwd()
    home = os.path.expanduser("~")
    prompt_symbol = "#" if os.geteuid() == 0 else "$"

    # Define LPS1 replacement mappings
    replacements = {
        r"\u": user,
        r"\h": host.split(".")[0],
        r"\H": host,
        r"\w": cwd.replace(home, "~", 1) if cwd.startswith(home) else cwd,
        r"\W": os.path.basename(cwd),
        r"\$": prompt_symbol,
        r"\\": "\\",
        r"\t": strftime("%H:%M:%S", gmtime()),
        r"\T": strftime("%I:%M:%S", gmtime()),
        r"\A": strftime("%H:%M", gmtime()),
        r"\@": strftime("%I:%M:%S%p", gmtime()),
        r"\d": strftime("%a %b %d", gmtime()),
    }
    # Replace each placeholder with its corresponding value
    for placeholder, value in replacements.items():
        ps1 = ps1.replace(placeholder, value)

    return ps1


def getpromptbase(conf):
    """Get the base prompt structure, using $PS1 or defaulting to config-based prompt"""
    ps1_env = os.getenv("LPS1")
    if ps1_env:
        # Use $LPS1 with placeholders if defined
        promptbase = parse_ps1(ps1_env)
    else:
        # Fallback to configured prompt if no $PS1 is defined
        promptbase = conf.get("prompt", "%u")
        promptbase = promptbase.replace("%u", getuser())
        promptbase = promptbase.replace("%h", os.uname()[1].split(".")[0])

    return promptbase


def updateprompt(path, conf):
    """Set the prompt with updated path and user privilege level, supporting $LPS1 format"""
    promptbase = getpromptbase(conf)
    prompt_symbol = "# " if os.geteuid() == 0 else "$ "

    # Determine dynamic path display if $LPS1 is not defined
    if os.getenv("LPS1"):
        prompt = promptbase
    else:
        if path == conf["home_path"]:
            current_path = "~"
        elif conf.get("prompt_short") == 1:
            current_path = os.path.basename(path)
        elif conf.get("prompt_short") == 2:
            current_path = path
        elif path.startswith(conf["home_path"]):
            current_path = f"~{path[len(conf['home_path']):]}"
        else:
            current_path = path
        prompt = f"{promptbase}:{current_path}{prompt_symbol}"

    return prompt
