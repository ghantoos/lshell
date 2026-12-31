""" Utils for lshell """
# pylint: disable=too-many-lines

import re
import subprocess
import os
import sys
import random
import string
import shlex
import shutil
import threading
from getpass import getuser
from time import strftime, gmtime
import signal

# import lshell specifics
from lshell import variables
from lshell import builtincmd
from lshell import sec
from lshell import messages
from lshell import audit
from lshell import bashwords
from lshell import containment
from lshell import jobcontrol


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


def mask_quoted(line):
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
    for match in re.finditer(pattern, mask_quoted(line)):
        result += [line[end : match.start()], replace(match)]
        end = match.end()
    return "".join(result) + line[end:]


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
    redirection = None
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

        if cmd_subst_depth > 0 and not in_single and not in_backtick and char == ")":
            cmd_subst_depth -= 1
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
                if redirection != i - 1:  # not as in 2>&1
                    op = "&"
            elif char in "<>":
                redirection = i

            if op:
                flush_current()
                tokens.append(op)
                i += len(op)
                continue

        current.append(char)
        i += 1

    if in_single or in_double or in_backtick or cmd_subst_depth or var_brace_depth:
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


def continuation(line):
    """Return "quote" or "backslash" when a line goes on, or None when it is complete."""
    quote = None
    escaped = False
    previous = " "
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
        elif char == "#" and previous in " \t;&|":
            return None  # a comment
        previous = char
    if escaped:
        return "backslash"
    return "quote" if quote else None


def replace_exit_code(line, retcode):
    """Replace every $? that lshell has to expand with the exit code.

    The ones in single quotes are plain text, and bash expands those of a substitution,
    which has commands of its own.
    """
    result = []
    quote = ""
    substitution = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\" and quote != "'":
            result.append(line[index : index + 2])
            index += 2
            continue
        if quote != "'" and (char == "`" or line.startswith("$(", index)):
            substitution = True
        if char in "'\"" and quote in ("", char):
            quote = "" if quote else char
        if quote != "'" and not substitution and line.startswith("$?", index):
            result.append(str(retcode))
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


_ENV_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_BRACED_NAME_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SHELL_BUILTINS = {
    ".",
    ":",
    "alias",
    "bg",
    "bind",
    "break",
    "builtin",
    "caller",
    "cd",
    "command",
    "compgen",
    "complete",
    "compopt",
    "continue",
    "dirs",
    "disown",
    "echo",
    "enable",
    "eval",
    "exec",
    "exit",
    "export",
    "false",
    "fc",
    "fg",
    "getopts",
    "hash",
    "help",
    "history",
    "jobs",
    "kill",
    "logout",
    "mapfile",
    "popd",
    "pushd",
    "pwd",
    "read",
    "readonly",
    "return",
    "set",
    "shift",
    "shopt",
    "source",
    "suspend",
    "times",
    "trap",
    "true",
    "type",
    "ulimit",
    "umask",
    "unalias",
    "unset",
    "wait",
}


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
    """Escape what bash would not interpret in the value of a variable.

    Without quotes, spaces still separate words, and wildcards still match files.
    """
    special = r'["\\$`]'
    if not in_double_quotes:
        special = r"""[|&;<>()$`"'\\#]"""
        # They separate words too, and only a space can be written without quotes.
        value = re.sub(r"[\t\n]", " ", value)
    return re.sub(special, r"\\\g<0>", value)


def expand_vars_quoted(line, support_advanced_braced=True, literal=False):
    """Expand environment variables while preserving single-quoted literals.

    With literal, the values stay data when bash reads the result: they cannot name
    another variable, open a quote, or start a command.
    """
    if not line:
        return line

    expanded = []
    in_single = False
    in_double = False
    escaped = False
    # The start of the word, and the name of the command, once it is known
    start = None
    command = None
    i = 0

    while i < len(line):
        char = line[i]

        if char in " \t\n" and not (escaped or in_single or in_double):
            if start is not None and command is None:
                word = line[start:i]
                command = None if _is_assignment_word(word) else word
            start = None
        elif start is None:
            start = i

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
            # As in a shell, B=$A and B=${A} copy the whole value.
            sets_variable = (
                literal
                and command in (None, "export")
                and _is_assignment_word(line[start:i])
            )
            braced = _BRACED_NAME_RE.match(line, i) if sets_variable else None
            if braced:
                replacement = os.environ.get(braced.group(1), "")
                consumed = len(braced.group(0))
            else:
                replacement, consumed = _consume_env_var(
                    line, i, support_advanced_braced=support_advanced_braced
                )
            if replacement is not None:
                if sets_variable and not in_double:
                    replacement = f'"{_escape_value(replacement, True)}"'
                elif literal:
                    replacement = _escape_value(replacement, in_double)
                expanded.append(replacement)
                i += consumed
                continue

        expanded.append(char)
        i += 1

    return "".join(expanded)


def _is_assignment_word(word):
    return bool(re.match(r"[A-Za-z_][A-Za-z0-9_]*=", word))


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


# lshell always allows these names and runs them itself. In a pipeline, in the background
# or in a substitution, bash would run its own version: "source" and "jobs -x" can run
# any command.
_LSHELL_ONLY_BUILTINS = ("bg", "fg", "help", "history", "jobs", "source")

# Builtins of bash that evaluate their arguments. The programs with the same name do not.
_DISABLED_BUILTINS = ("[", "declare", "let", "local", "printf", "test", "typeset")

# lshell reads the text as UTF-8 (see launcher/lshell). With some other encodings, bash
# reads one of these ASCII characters as a part of the character before it.
_NEEDS_UTF8 = re.compile(r"[^\x00-\x7f][@\[\\\]^`{|}~]")


def _bash_script(stages, conf):
    """Return what bash has to run for the stages of a pipeline.

    The noexec library is loaded by the commands, not by bash, which must start them.
    The commands of allowed_shell_escape run without it.
    """
    library = (conf or {}).get("path_noexec")
    escapes = set((conf or {}).get("allowed_shell_escape", []))
    protected = [
        bool(library) and _parse_command(stage)[0] not in escapes for stage in stages
    ]
    load = f"export LD_PRELOAD={shlex.quote(library)}" if library else ""

    # Without the backslash, "time" is a keyword of bash, which starts any program.
    stages = [re.sub(r"^([ \t]*)time\b", r"\1\\time", stage) for stage in stages]

    names = [name for name in variables.FORBIDDEN_ENVIRON if name != "LD_PRELOAD"]
    # The administrator can set others, which match a prefix.
    names += [
        name
        for name in sorted(os.environ)
        if name.startswith(variables.FORBIDDEN_ENVIRON_PREFIXES)
        and re.fullmatch(r"\w+", name, re.ASCII)
        and name not in variables.FORBIDDEN_ENVIRON
    ]
    setup = [
        f"{name}() {{ echo 'lshell: {name}: not available here' >&2; return 126; }}"
        for name in _LSHELL_ONLY_BUILTINS
    ]
    setup.append(f"readonly -f {' '.join(_LSHELL_ONLY_BUILTINS)}")
    if any(map(_NEEDS_UTF8.search, stages)):
        names.append("LC_ALL")  # exec_cmd() sets it
    setup.append(f"readonly {' '.join(names)}")
    setup.append(f"enable -n {' '.join(_DISABLED_BUILTINS)}")
    if all(protected) and library:
        setup.append(load)
    if all(protected) or not any(protected):
        setup.append("readonly LD_PRELOAD")
        body = " | ".join(stages)
    else:
        body = " | ".join(
            "{ " + (f"{load}; " if stage_protected else "") + f"readonly LD_PRELOAD\n{stage}\n}}"
            for stage, stage_protected in zip(stages, protected)
        )
    # On one line, so that bash gives the same line number in every message.
    return "; ".join(setup) + "\n" + body


def is_command_name_listed(name, entries):
    """Tell whether entries allow the command with this name, whatever its arguments.

    The entry 'cat a.txt' is a command with an argument, not a program named "cat a.txt".
    An entry for such a program is quoted as in a command line: 'cat\\ a.txt'.
    """
    if not re.search(r"\s", name):
        return name in entries
    for entry in entries:
        try:
            if shlex.split(entry) == [name]:
                return True
        except ValueError:
            continue
    return False


def _is_allowed_command(executable, command, conf):
    """Check command authorization from lshell config."""
    allowed = conf["allowed"]
    return is_command_name_listed(executable, allowed) or command in allowed


def _command_exists(executable):
    """Return True when command token resolves to a runnable command."""
    if not executable:
        return False

    if executable in _SHELL_BUILTINS:
        return True

    if "/" in executable:
        path = os.path.expanduser(executable)
        return os.path.isfile(path) and os.access(path, os.X_OK)

    return shutil.which(executable) is not None


def handle_builtin_command(full_command, executable, argument, shell_context):
    """
    Handle built-in commands like cd, lpath, lsudo, etc.
    Returns tuple of (retcode, conf)
    """

    retcode = 0
    conf = shell_context.conf

    if executable == "help":
        shell_context.do_help(executable)
    elif executable == "policy-show":
        shell_context.do_policy_show(argument)
    elif executable == "exit":
        shell_context.do_exit(full_command)
    elif executable == "clear":
        retcode = builtincmd.cmd_clear()
    elif executable == "history":
        retcode = builtincmd.cmd_history(shell_context.conf, shell_context.log)
    elif executable == "cd":
        retcode, shell_context.conf = builtincmd.cmd_cd(argument, shell_context.conf)
    elif executable == "ls":
        retcode = exec_cmd(full_command, conf=shell_context.conf, log=shell_context.log)
    elif executable in ["lpath", "policy-path"]:
        retcode = builtincmd.cmd_lpath(conf)
    elif executable in ["lsudo", "policy-sudo"]:
        retcode = builtincmd.cmd_lsudo(conf)
    elif executable == "export":
        retcode, var = builtincmd.cmd_export(full_command)
        if var:
            shell_context.log.critical(
                f"lshell: forbidden environment variable: {var}"
            )
    elif executable == "source":
        # cmd_source expands the name once more: check the file that it opens.
        path = os.path.expandvars(argument.strip().strip("'").strip('"'))
        path = os.path.realpath(os.path.expanduser(path))
        if sec.path_allowed(path, conf):
            retcode = builtincmd.cmd_source(argument)
        else:
            _, shell_context.conf = sec.warn_count("path", path, conf)
            retcode = 126
    elif executable == "fg":
        retcode = builtincmd.cmd_bg_fg(executable, argument)
    elif executable == "bg":
        retcode = builtincmd.cmd_bg_fg(executable, argument)
    elif executable == "jobs":
        retcode = builtincmd.cmd_jobs()

    return retcode, conf


def cmd_parse_execute(command_line, shell_context=None, trusted_protocol=False):
    """Parse and execute a shell command line.

    trusted_protocol is only for protocol commands (scp/sftp-server)
    that were already validated in run_overssh.
    """
    def _handle_unknown_syntax(unknown_command):
        ret, shell_context.conf = sec.warn_unknown_syntax(
            unknown_command,
            shell_context.conf,
            strict=shell_context.conf["strict"],
        )
        audit.log_command_event(
            shell_context.conf,
            unknown_command,
            allowed=False,
            reason=audit.pop_decision_reason(shell_context.conf, "unknown syntax"),
            level="warning",
        )
        if ret == 1 and shell_context.conf["strict"]:
            # Keep strict-mode behavior aligned with forbidden actions.
            return 126
        return 1

    def _refuse_words(line, messagetype, item):
        if messagetype == "unknown syntax":
            return _handle_unknown_syntax(line)
        _ret, shell_context.conf = sec.warn_count(messagetype, item, shell_context.conf)
        audit.log_command_event(
            shell_context.conf,
            line,
            allowed=False,
            reason=audit.pop_decision_reason(shell_context.conf, f"forbidden {messagetype}"),
        )
        return 126

    command_sequence = split_command_sequence(command_line)
    if command_sequence is None:
        return _handle_unknown_syntax(command_line)

    # Initialize return code
    retcode = 0

    # Check forbidden characters on an expanded view of the line so
    # `${VAR}` references are treated consistently with prior behavior.
    forbidden_check_line = expand_vars_quoted(
        command_line, support_advanced_braced=False
    )
    ret_forbidden_chars, shell_context.conf = sec.check_forbidden_chars(
        forbidden_check_line, shell_context.conf, strict=shell_context.conf["strict"]
    )
    if ret_forbidden_chars == 1:
        audit.log_command_event(
            shell_context.conf,
            command_line,
            allowed=False,
            reason=audit.pop_decision_reason(
                shell_context.conf, "forbidden character in command"
            ),
        )
        # see http://tldp.org/LDP/abs/html/exitcodes.html
        retcode = 126
        return retcode

    # Protocol commands (handled/gated by run_overssh) can bypass generic
    # policy/path checks while still using the same execution surface.
    skip_policy_checks = bool(trusted_protocol)
    trusted_protocol_binaries = set(variables.TRUSTED_SFTP_PROTOCOL_BINARIES)

    if skip_policy_checks:
        # Trusted protocol mode may use chaining if config permits it,
        # but every command segment must be a known protocol command.
        protocol_operators = {"&&", "||", "|", ";", "&"}
        for item in command_sequence:
            if isinstance(item, str) and item in protocol_operators:
                continue
            executable, _argument, _split, assignments = _parse_command(item)
            if executable is None:
                return _handle_unknown_syntax(item)
            if assignments:
                audit.log_command_event(
                    shell_context.conf,
                    item,
                    allowed=False,
                    reason="forbidden trusted SSH protocol command: env assignment",
                )
                shell_context.log.critical(
                    f'lshell: forbidden trusted SSH protocol command: "{item}"'
                )
                sys.stderr.write("lshell: forbidden trusted SSH protocol command\n")
                return 126
            if executable not in trusted_protocol_binaries:
                audit.log_command_event(
                    shell_context.conf,
                    item,
                    allowed=False,
                    reason=f"forbidden trusted SSH protocol command: {executable}",
                )
                shell_context.log.critical(
                    f'lshell: forbidden trusted SSH protocol command: "{item}"'
                )
                sys.stderr.write("lshell: forbidden trusted SSH protocol command\n")
                return 126

    # Iterate through the command sequence
    i = 0
    while i < len(command_sequence):
        current_item = command_sequence[i]

        # Skip if it's an operator
        if isinstance(current_item, str) and current_item in [
            "&&",
            "||",
            "|",
            "&",
            ";",
        ]:
            i += 1
            continue

        # Get the previous operator (if any)
        prev_operator = (
            command_sequence[i - 1]
            if i > 0 and isinstance(command_sequence[i - 1], str)
            else None
        )

        # Skip empty commands
        if not current_item:
            i += 1
            continue

        # Handle logical operators
        if prev_operator == "&&" and retcode != 0:
            # Previous command failed, skip this branch (including pipeline/background).
            j = i
            while (
                j + 2 < len(command_sequence)
                and command_sequence[j + 1] == "|"
                and command_sequence[j + 2]
                not in ["&&", "||", "|", "&", ";"]
            ):
                j += 2
            i = j + (2 if j + 1 < len(command_sequence) and command_sequence[j + 1] == "&" else 1)
            continue
        elif prev_operator == "||" and retcode == 0:
            # Previous command succeeded, skip this branch (including pipeline/background).
            j = i
            while (
                j + 2 < len(command_sequence)
                and command_sequence[j + 1] == "|"
                and command_sequence[j + 2]
                not in ["&&", "||", "|", "&", ";"]
            ):
                j += 2
            i = j + (2 if j + 1 < len(command_sequence) and command_sequence[j + 1] == "&" else 1)
            continue

        # Build a pipeline command sequence at top-level (`cmd1 | cmd2 | ...`).
        pipeline_parts = [current_item]
        j = i
        while (
            j + 2 < len(command_sequence)
            and command_sequence[j + 1] == "|"
            and command_sequence[j + 2]
            not in ["&&", "||", "|", "&", ";"]
        ):
            pipeline_parts.append(command_sequence[j + 2])
            j += 2

        # Expand `$?` for each command segment so sequences like
        # `cmd1; echo $?` reflect the exit code from `cmd1`. The first one gets the
        # exit code of the previous line.
        last_status = retcode if i > 0 else getattr(shell_context, "retcode", 0)
        pipeline_parts = [replace_exit_code(part, last_status) for part in pipeline_parts]
        # Expand variables at execution time for each segment so assignment-only
        # commands earlier in a chain affect later commands (e.g. `A=1 && echo $A`).
        pipeline_parts = [
            expand_vars_quoted(part, support_advanced_braced=False, literal=True)
            for part in pipeline_parts
        ]
        full_command = " | ".join(pipeline_parts)
        background = bool(j + 1 < len(command_sequence) and command_sequence[j + 1] == "&")

        if background:
            limits = containment.get_runtime_limits(shell_context.conf)
            if limits.max_background_jobs > 0:
                active_jobs = len(builtincmd.jobs())
                if active_jobs >= limits.max_background_jobs:
                    reason = containment.reason_with_details(
                        "runtime_limit.max_background_jobs_exceeded",
                        active=active_jobs,
                        limit=limits.max_background_jobs,
                    )
                    shell_context.log.critical(
                        "lshell: runtime containment denied background command: "
                        f"active_jobs={active_jobs}, limit={limits.max_background_jobs}, "
                        f'command="{full_command}"'
                    )
                    sys.stderr.write(
                        "lshell: background job denied: "
                        f"max_background_jobs={limits.max_background_jobs} reached\n"
                    )
                    audit.log_command_event(
                        shell_context.conf,
                        full_command,
                        allowed=False,
                        reason=reason,
                    )
                    return 126

        parsed_parts = [_parse_command(part) for part in pipeline_parts]
        if any(part[0] is None for part in parsed_parts):
            return _handle_unknown_syntax(full_command)

        # Reject forbidden env-var assignments in command prefixes (e.g. PATH=... cmd).
        # This keeps assignment-prefix behavior aligned with `export` restrictions.
        for _executable_name, _argument, _split, assignments in parsed_parts:
            for var_name, _var_value in assignments:
                if variables.is_forbidden_environment_variable(var_name):
                    reason = f"forbidden environment variable assignment: {var_name}"
                    audit.set_decision_reason(shell_context.conf, reason)
                    audit.log_command_event(
                        shell_context.conf,
                        full_command,
                        allowed=False,
                        reason=reason,
                    )
                    shell_context.log.critical(
                        f"lshell: forbidden environment variable: {var_name}"
                    )
                    sys.stderr.write(
                        f"lshell: forbidden environment variable: {var_name}\n"
                    )
                    return 126

        executable, argument, _, assignments = parsed_parts[0]
        if executable is None:
            return _handle_unknown_syntax(current_item)

        # Assignment-only command: persist in current shell environment.
        if not executable and assignments:
            # The names are the ones that were checked above.
            words = bashwords.literal_words(pipeline_parts[0])
            for (var_name, _var_value), word in zip(assignments, words):
                os.environ[var_name] = word.partition("=")[2]
            audit.log_command_event(
                shell_context.conf,
                full_command,
                allowed=True,
                reason="assignment-only command accepted",
            )
            retcode = 0
            i = j + (2 if background else 1)
            continue

        # lshell runs its own commands itself, except for ls.
        run_by_lshell = (
            len(pipeline_parts) == 1
            and executable in builtincmd.builtins_list
            and executable != "ls"
            and not background
        )
        refused = None
        if not run_by_lshell:
            refused = sec.refused_words(full_command, shell_context.conf)
            # The value of a variable cannot add commands to the line.
            if any(len(split_command_sequence(part) or "") != 1 for part in pipeline_parts):
                refused = "unknown syntax", full_command
            # sudo is started without bash, and gets all the words of the line.
            words = shlex.split(full_command)
            if sec.refused_sudo_command(words, shell_context.conf["sudo_commands"]) is not None:
                refused = "sudo command", full_command

        if skip_policy_checks:
            if refused:
                return _refuse_words(full_command, *refused)
        else:
            # check that commands/chars present in line are allowed/secure
            ret_check_secure, shell_context.conf = sec.check_secure(
                full_command, shell_context.conf, strict=shell_context.conf["strict"]
            )
            if ret_check_secure == 1:
                audit.log_command_event(
                    shell_context.conf,
                    full_command,
                    allowed=False,
                    reason=audit.pop_decision_reason(
                        shell_context.conf, "forbidden command by security policy"
                    ),
                )
                # see http://tldp.org/LDP/abs/html/exitcodes.html
                retcode = 126
                return retcode

            # check that bash finds the same commands and arguments in the line
            if refused:
                return _refuse_words(full_command, *refused)

            # check that path present in line are allowed/secure
            ret_check_path, shell_context.conf = sec.check_path(
                full_command,
                shell_context.conf,
                strict=shell_context.conf["strict"],
                lone_path=False,
            )
            if ret_check_path == 1:
                audit.log_command_event(
                    shell_context.conf,
                    full_command,
                    allowed=False,
                    reason=audit.pop_decision_reason(
                        shell_context.conf, "forbidden path by security policy"
                    ),
                )
                # see http://tldp.org/LDP/abs/html/exitcodes.html
                retcode = 126
                # in case request was sent by WinSCP, return error code has to be
                # sent via a specific echo command
                if shell_context.conf["winscp"] and re.search(
                    "WinSCP: this is end-of-file", command_line
                ):
                    exec_cmd(f'echo "WinSCP: this is end-of-file: {retcode}"')
                return retcode

        # Execute command
        if len(pipeline_parts) == 1 and executable in builtincmd.builtins_list and not background:
            audit.log_command_event(
                shell_context.conf,
                full_command,
                allowed=True,
                reason="allowed builtin command",
            )
            retcode, shell_context.conf = handle_builtin_command(
                full_command, executable, argument, shell_context
            )
        elif skip_policy_checks or all(
            executable_name
            and _is_allowed_command(executable_name, part, shell_context.conf)
            for (executable_name, _, _, _), part in zip(parsed_parts, pipeline_parts)
        ):
            if not skip_policy_checks:
                missing_executable = next(
                    (
                        executable_name
                        for executable_name, _, _, _ in parsed_parts
                        if executable_name
                        and executable_name not in builtincmd.builtins_list
                        and not _command_exists(executable_name)
                    ),
                    None,
                )
                if missing_executable:
                    command_not_found_message = messages.get_message(
                        shell_context.conf,
                        "command_not_found",
                        command=missing_executable,
                    )
                    audit.log_command_event(
                        shell_context.conf,
                        full_command,
                        allowed=False,
                        reason=f"command not found: {missing_executable}",
                    )
                    shell_context.log.critical(command_not_found_message)
                    return 127

            audit.log_command_event(
                shell_context.conf,
                full_command,
                allowed=True,
                reason="allowed by command and path policy",
            )
            if executable == "unset" and len(pipeline_parts) == 1 and not background:
                # bash would only change its own variables.
                retcode = builtincmd.cmd_unset(argument)
            else:
                retcode = exec_cmd(
                    full_command,
                    background=background,
                    stages=pipeline_parts,
                    conf=shell_context.conf,
                    log=shell_context.log,
                )
        else:
            retcode = _handle_unknown_syntax(full_command)
            return retcode

        i = j + (2 if background else 1)

    return retcode


def _start_processes(programs, popen_kwargs, processes):
    """Start one program, or two that are connected with a pipe."""
    if len(programs) == 1:
        processes.append(subprocess.Popen(programs[0], **popen_kwargs))
        return
    first, second = programs
    writer = subprocess.Popen(first, **{**popen_kwargs, "stdout": subprocess.PIPE})
    processes.append(writer)
    # Only the second program reads the pipe, so that the first one ends with it.
    with writer.stdout:
        try:
            processes.append(
                subprocess.Popen(second, **{**popen_kwargs, "stdin": writer.stdout})
            )
        except BaseException:
            writer.kill()
            writer.wait()
            raise


def exec_cmd(cmd, background=False, stages=None, conf=None, log=None):
    """Execute a command exactly as entered, with support for backgrounding via Ctrl+Z.

    stages are the commands of the pipeline, when cmd has several.
    """
    proc = None
    processes = []
    stages = stages or [cmd]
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
    # Prevent non-interactive shell startup file injection.
    for name in list(exec_env):
        if name in ("BASHOPTS", "BASH_ENV", "ENV", "SHELLOPTS") or name.startswith(
            "BASH_FUNC_"
        ):
            del exec_env[name]

    class CtrlZException(Exception):
        """Custom exception to handle Ctrl+Z (SIGTSTP)."""

        pass

    def handle_sigtstp(signum, frame):
        """Handle SIGTSTP (Ctrl+Z) by sending the process to the background."""
        if proc and builtincmd.signal_job(proc, signal.SIGSTOP):
            raise CtrlZException()  # Raise custom exception for SIGTSTP handling

    def handle_sigcont(signum, frame):
        """Handle SIGCONT to resume a stopped job in the foreground."""
        if proc:
            builtincmd.signal_job(proc, signal.SIGCONT)

    def _wait():
        """Wait for the command, and return True when it was stopped."""
        if job_control:
            return jobcontrol.wait_through_interrupts(proc, command_timeout or None)
        if command_timeout > 0:
            proc.communicate(timeout=command_timeout)
        else:
            proc.communicate()
        for member in processes[:-1]:
            member.wait()
        return False

    def _timeout_reason():
        return containment.reason_with_details(
            "runtime_limit.command_timeout_exceeded",
            timeout=command_timeout,
        )

    def _emit_timeout_event():
        if conf:
            audit.log_command_event(
                conf,
                cmd,
                allowed=False,
                reason=_timeout_reason(),
                level="warning",
            )
        if log:
            log.warning(
                "lshell: runtime containment timed out command: "
                f'timeout={command_timeout}s, command="{cmd}"'
            )
        sys.stderr.write(
            f"lshell: command timed out after {command_timeout}s: {cmd}\n"
        )

    previous_sigtstp_handler = signal.getsignal(signal.SIGTSTP)
    previous_sigcont_handler = signal.getsignal(signal.SIGCONT)

    try:
        # Register SIGTSTP (Ctrl+Z) and SIGCONT (resume) signal handlers
        signal.signal(signal.SIGTSTP, handle_sigtstp)
        signal.signal(signal.SIGCONT, handle_sigcont)
        if any(map(_NEEDS_UTF8.search, stages)):
            exec_env["LC_ALL"] = "C.UTF-8"
        try:
            first = shlex.split(stages[0], posix=True)
        except ValueError:
            first = []
        # They need the terminal to ask for a password.
        asks_password = any(
            _parse_command(stage)[0] in ("sudo", "su") for stage in stages
        )
        # sudo and su start without bash. It runs the rest of the pipeline.
        programs = []
        if first and first[0] in ("sudo", "su"):
            programs.append(first)
            stages = stages[1:]
            if not background:
                detached_session = False
        if stages:
            programs.append(["bash", "-c", _bash_script(stages, conf)])

        def _enter_group():
            leader = processes[0].pid if processes else None
            jobcontrol.enter_process_group(leader, foreground=not background)

        preexec_fn = None
        needs_resource_limits = runtime_limits.max_processes > 0
        if job_control and not background:
            terminal = jobcontrol.ForegroundTerminal()
        if os.name == "posix" and (
            job_control or detached_session or needs_resource_limits
        ):
            preexec_fn = containment.build_preexec_fn(
                detached_session, runtime_limits, _enter_group if job_control else None
            )

        def _describe_job():
            """Tell what the functions that manage jobs need to know."""
            job = processes[-1]
            job.lshell_cmd = cmd
            job.lshell_pipeline = tuple(processes)
            job.lshell_asks_password = asks_password
            job.lshell_detached = detached_session and not job_control
            job.lshell_process_group = processes[0].pid if job_control else None
            return job

        if background:
            with open(os.devnull, "r") as devnull_in:
                popen_kwargs = {
                    "stdin": devnull_in,
                    "stdout": sys.stdout,
                    "stderr": sys.stderr,
                    "env": exec_env,
                }
                if preexec_fn is not None:
                    popen_kwargs["preexec_fn"] = preexec_fn
                _start_processes(programs, popen_kwargs, processes)
            proc = _describe_job()
            proc.lshell_timeout_timer = None
            if command_timeout > 0:

                def _background_timeout():
                    if proc and builtincmd.job_is_running(proc):
                        proc.lshell_timeout_triggered = True
                        builtincmd.signal_job(proc, signal.SIGKILL)
                        _emit_timeout_event()

                timeout_timer = threading.Timer(command_timeout, _background_timeout)
                timeout_timer.daemon = True
                timeout_timer.start()
                proc.lshell_timeout_timer = timeout_timer
            # add to background jobs and return
            builtincmd.BACKGROUND_JOBS.append(proc)
            job_id = len(builtincmd.BACKGROUND_JOBS)
            print(f"[{job_id}] {cmd} (pid: {proc.pid})")
            retcode = 0
        else:
            popen_kwargs = {"env": exec_env}
            if preexec_fn is not None:
                popen_kwargs["preexec_fn"] = preexec_fn
            _start_processes(programs, popen_kwargs, processes)
            proc = _describe_job()
            if _wait():
                raise CtrlZException()
            retcode = proc.returncode if proc.returncode is not None else 0

    except FileNotFoundError:
        sys.stderr.write(
            "Command execution failed: required shell interpreter not found.\n"
        )
        retcode = 127
    except subprocess.TimeoutExpired:
        builtincmd.signal_job(proc, signal.SIGKILL)
        for member in processes:
            member.wait()
        _emit_timeout_event()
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
                "lshell: runtime containment denied command execution: "
                f"{reason}"
            )
        sys.stderr.write(
            "lshell: command denied: unable to apply runtime containment limits\n"
        )
        retcode = 126
    except CtrlZException:  # Handle Ctrl+Z
        stopped = True
        retcode = 0
    except KeyboardInterrupt:  # Handle Ctrl+C
        if proc:
            builtincmd.signal_job(proc, signal.SIGINT)
        retcode = 130
    finally:
        if terminal:
            terminal.take_back(proc, stopped)
        if stopped:
            builtincmd.suspend_job(proc)
        if (
            proc is not None
            and getattr(proc, "lshell_timeout_timer", None) is not None
            and proc.poll() is not None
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
    cwd = shown_directory()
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


def directory_was_removed():
    """Return True when the current directory no longer exists."""
    try:
        os.getcwd()
    except FileNotFoundError:
        return True
    return False


def shown_directory():
    """Return the current directory, or its last name when it was removed.

    Only to show it: a path cannot be checked in a directory that no longer exists.
    """
    try:
        return os.getcwd()
    except FileNotFoundError:
        return os.environ.get("PWD", "?")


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
