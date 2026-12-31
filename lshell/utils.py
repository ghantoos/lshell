"""Utils for lshell"""

# pylint: disable=too-many-lines

import contextlib
import errno
import re
import subprocess
import os
import sys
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
from lshell import lexer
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
    tokenized = lexer.split_sequence(line)
    if tokenized is None:
        return [line]
    return [item for item in tokenized if item not in lexer.OPERATORS]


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


class _AssignmentTracker:
    """Tell whether a position is in a NAME=value word that sets a variable.

    These are the first words of a command, and the arguments of export.
    """

    def __init__(self, line):
        self.line = line
        self.start = None
        self.command = None

    def sets_variable(self, piece):
        """Read the next piece of the line."""
        if lexer.is_active(piece) and self.line[piece.start] in lexer.WHITESPACE:
            if self.start is not None and self.command is None:
                word = self.line[self.start : piece.start]
                self.command = None if lexer.assignment_name(word) else word
            self.start = None
        elif self.start is None:
            self.start = piece.start
        return (
            self.start is not None
            and self.command in (None, "export")
            and lexer.assignment_name(self.line[self.start : piece.start]) is not None
        )


def _escape_value(value, in_double_quotes):
    """Escape what a shell would not interpret in the value of a variable.

    Unquoted whitespace still separates words, and wildcards still match files.
    """
    special = r'["\\$`]'
    if not in_double_quotes:
        special = r"""[|&;<>()$`"'\\#]"""
        # They separate words too, and only a space can be written without quotes.
        value = re.sub(r"[\t\n]", " ", value)
    return re.sub(special, r"\\\g<0>", value)


def expand_variables(line, escape_values=False, special=None, quoted=False):
    """Replace $NAME by its value, also inside substitutions.

    ${...} stays as it is: the policy may refuse it, and the runtime executors expand it.
    Use escape_values when the result is parsed again, so that values stay data. special
    has the values of parameters like $?. quoted is for text inside double quotes.
    """
    result = []
    position = 0
    after_value = False
    words = _AssignmentTracker(line)
    for piece in lexer.pieces(line, quoted):
        if piece.start < position:
            continue
        position = piece.end
        text = line[piece.start : piece.end]
        value = None
        sets_variable = words.sets_variable(piece)
        if piece.kind in lexer.EXPANSIONS:
            text = _expand_nested_variables(piece, text, escape_values, special)
        elif piece.kind == lexer.PLAIN and text == "$":
            name = word_expansion.variable_name(line, piece.end)
            if name:
                value = os.environ.get(name, "")
                position += len(name)
            else:
                value = (special or {}).get(line[piece.end : piece.end + 1])
                position += value is not None
        elif after_value and lexer.is_active(piece) and text == "#" and escape_values:
            # In $NAME#text, no comment starts, even when the value is empty.
            text = "\\#"
        after_value = value is not None
        if value is not None and escape_values and sets_variable and not piece.in_double:
            # As in a shell, B=$A copies the whole value.
            text = f'"{_escape_value(value, True)}"'
        elif value is not None:
            text = _escape_value(value, piece.in_double) if escape_values else value
        result.append(text)
    return "".join(result)


def _expand_nested_variables(piece, text, escape_values, special):
    """Replace the variables in the body of one expansion."""
    body = piece.body
    prefix = ""
    quoted = piece.kind == lexer.ARITHMETIC
    if piece.kind == lexer.PARAMETER:
        parameter = expansion_inspector.split_parameter(body)
        if not parameter or not parameter[2]:
            return text
        prefix, body = parameter[0] + parameter[1], parameter[2]
        quoted = piece.in_double
    try:
        body = expand_variables(body, escape_values, special, quoted)
    except lexer.LexError:
        return text  # The body of `...` is not valid: the policy refuses it.
    return lexer.replace_body(piece, text, prefix + body)


def _parse_command(command):
    """Return the command name, arguments, words and variables of one command.

    Redirections are left out. Everything is None when the command cannot be parsed.
    """
    try:
        stage = lexer.parse_stage(command)
        assignments = [lexer.unquote(raw) for raw in stage.assignments]
        words = [lexer.unquote(raw) for raw in stage.words]
    except lexer.LexError:
        return None, None, None, None
    if words and not words[0]:
        return None, None, None, None

    executable = words[0] if words else ""
    argument = " ".join(words[1:])
    pairs = [tuple(assignment.split("=", 1)) for assignment in assignments]
    return executable, argument, assignments + words, pairs


def command_text(command):
    """Return a command as typed, with one space between words and without variables."""
    words = lexer.split_words(command)
    for raw in lexer.parse_stage(command).assignments:
        # "X=1>file" has a redirection too.
        if words[0] != raw:
            break
        del words[0]
    return " ".join(words)


def is_command_name_listed(name, entries):
    """Tell whether entries allow the command with this name, whatever its arguments.

    The entry 'cat a.txt' is a command with an argument, not a program named "cat a.txt".
    An entry for such a program is quoted as in a command line: 'cat\\ a.txt'.
    """
    if not re.search(r"\s", name):
        return name in entries
    for entry in entries:
        with contextlib.suppress(lexer.LexError):
            if [lexer.unquote(raw) for raw in lexer.split_words(entry)] == [name]:
                return True
    return False


def _is_allowed_command(executable, command, conf):
    """Check command authorization from lshell config.

    allowed has names of commands, and whole commands with their arguments, which must be
    typed the same way. The spaces between their words do not matter.
    """
    allowed = conf["allowed"]
    if is_command_name_listed(executable, allowed) or command in allowed:
        return True
    try:
        command = " ".join(lexer.split_words(command))
    except lexer.LexError:
        return False
    for entry in allowed:
        with contextlib.suppress(lexer.LexError):
            words = lexer.split_words(entry)
            if len(words) > 1 and " ".join(words) == command:
                return True
    return False


def _command_exists(executable):
    """Return True when command token resolves to a runnable command."""
    if not executable:
        return False

    if "/" in executable:
        path = os.path.expanduser(executable)
        return os.path.isfile(path) and os.access(path, os.X_OK)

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
    elif executable == "export":
        retcode, var = builtincmd.export_words(
            word_expansion.expand_assignment_words(
                lexer.parse_stage(full_command).words[1:]
            )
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
    return any(
        lexer.is_active(piece) and command[piece.start] in "<>"
        for piece in lexer.pieces(command)
    )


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
    position = 0
    for piece in lexer.pieces(command):
        if piece.kind == lexer.ARITHMETIC:
            return "arithmetic expansion ($((...)))"
        if piece.kind == lexer.PARAMETER:
            _name, operator, _operand = expansion_inspector.split_parameter(
                piece.body
            ) or ("", "", "")
            if operator and operator[-1] in "=?":
                return "parameter expansion ${NAME:=...} and ${NAME:?...}"
        if piece.start < position or piece.kind != lexer.PLAIN or command[piece.start] != "$":
            continue
        parameter = command[piece.start : piece.start + 2]
        if re.fullmatch(r"\$[0-9@*#!-]", parameter):
            return f"special parameter {parameter} (use single quotes for a literal $)"
        position = piece.start + (2 if parameter == "$$" else 1)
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
    sequence = lexer.split_sequence(command)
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


def _log_unsupported_limits(runtime_limits, conf, log):
    """Log once the limits that this platform does not have."""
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


def _command_environment(extra_env):
    """Return the environment of a command."""
    exec_env = dict(os.environ)
    if extra_env:
        exec_env.update(extra_env)
    # Prevent non-interactive shell startup file injection.
    exec_env.pop("BASH_ENV", None)
    exec_env.pop("ENV", None)
    # Prevent function import from environment (e.g. BASH_FUNC_* poisoning).
    for key in list(exec_env):
        if _is_bash_function_env_name(key):
            exec_env.pop(key, None)
    return exec_env


def _bash_stages(cmd, conf, exec_env, stdin, check_arguments, log):
    """Return ([what starts bash], None), or (None, status) when the command cannot run."""
    bash_path = resolve_trusted_bash_path()
    if not bash_path:
        sys.stderr.write(
            "lshell: runtime_executor=bash_compat requires a trusted absolute bash path\n"
        )
        return None, 126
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
            stdin=stdin,
            check_arguments=check_arguments,
        )
    except bash_compat.PolicyViolation as violation:
        return None, _deny_expanded_command(cmd, violation.kind, violation.item, conf)
    except bash_compat.UnsupportedSyntax as exception:
        sys.stderr.write(
            f"lshell: unsupported shell syntax in command execution: {exception}\n"
        )
        return None, 126
    except sec.BraceExpansionLimit as exception:
        sys.stderr.write(f"lshell: {exception}\n")
        return None, 1
    except bash_compat.ExpansionFailed as exception:
        return None, exception.returncode
    except subprocess.TimeoutExpired:
        _report_timeout(
            cmd, containment.get_runtime_limits(conf or {}).command_timeout, conf, log
        )
        return None, 124
    except KeyboardInterrupt:
        return None, 130
    return [{"argv": [bash_path, "-c", script], "env": bash_env}], None


def _program_stages(cmd, conf, exec_env, trusted_protocol):
    """Return ([the programs of the pipeline], None), or (None, status) as _bash_stages()."""
    stage_texts = _split_pipeline_for_execution(cmd)
    if stage_texts is None or not stage_texts:
        sys.stderr.write(f"lshell: unknown syntax: {cmd}\n")
        return None, 1

    stage_specs = []
    for stage_text in stage_texts:
        unsupported_reason = unsupported_runtime_syntax_reason(stage_text)
        if unsupported_reason:
            sys.stderr.write(
                "lshell: unsupported shell syntax in command execution: "
                f"{unsupported_reason}\n"
            )
            return None, 126

        try:
            stage = word_expansion.expand_stage(stage_text)
        except sec.BraceExpansionLimit as exception:
            sys.stderr.write(f"lshell: {exception}\n")
            return None, 1
        if stage is None:
            sys.stderr.write(f"lshell: unknown syntax: {stage_text}\n")
            return None, 1

        violation = word_expansion.policy_violation(stage, conf)
        if violation and not trusted_protocol:
            return None, _deny_expanded_command(cmd, *violation, conf)

        stage_env = dict(exec_env)
        stage_env.update(stage.assignments)
        if stage.argv[0] in (conf or {}).get("allowed_shell_escape", []):
            stage_env.pop("LD_PRELOAD", None)
        # allowed can have ~/NAME: only the start of the program needs the real path.
        argv = [os.path.expanduser(stage.argv[0])] + stage.argv[1:]
        stage_specs.append({"argv": argv, "env": stage_env})
    return stage_specs, None


def _start_pipeline(stage_specs, stdin, background, preexec_fn, started):
    """Start the programs of a pipeline, and add each one to started."""
    previous_stdout = None
    devnull_in = open(os.devnull, "r", encoding="utf-8") if background else None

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
            started.append(stage_proc)

            if previous_stdout is not None:
                previous_stdout.close()
            previous_stdout = stage_proc.stdout if index < len(stage_specs) - 1 else None
    finally:
        if previous_stdout is not None:
            previous_stdout.close()
        if devnull_in is not None:
            devnull_in.close()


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


def _deny_pipeline(cmd, stage_count, runtime_limits, conf, log):
    """Refuse a pipeline that needs more processes than max_processes."""
    reason = containment.reason_with_details(
        "runtime_limit.max_processes_exceeded",
        requested=stage_count,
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
            f"requested_processes={stage_count}, "
            f"limit={runtime_limits.max_processes}, command=\"{cmd}\""
        )
    sys.stderr.write(
        "lshell: command denied: "
        f"max_processes={runtime_limits.max_processes} "
        "is lower than required pipeline stages\n"
    )
    return 126


def _deny_without_limits(cmd, exception, conf, log):
    """Refuse a command that could not start with the limits of the user."""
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
            f"lshell: runtime containment denied command execution: {reason}"
        )
    sys.stderr.write(
        "lshell: command denied: unable to apply runtime containment limits\n"
    )
    return 126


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
    exec_env = _command_environment(extra_env)
    runtime_limits = containment.get_runtime_limits(conf or {})
    command_timeout = runtime_limits.command_timeout
    _log_unsupported_limits(runtime_limits, conf, log)

    runtime_executor = _runtime_executor_from_conf(conf)
    # Bash could expand sudo arguments into a different, unauthorized command.
    if runtime_executor == schema.RUNTIME_EXECUTOR_BASH_COMPAT and not _runs_sudo(cmd):
        stage_specs, status = _bash_stages(
            cmd,
            conf,
            exec_env,
            stdin=stdin is None and not background,
            check_arguments=not trusted_protocol,
            log=log,
        )
    else:
        stage_specs, status = _program_stages(cmd, conf, exec_env, trusted_protocol)
    if status is not None:
        return status

    # sudo and su need the terminal to ask for a password, in any stage. Bash never
    # runs them.
    asks_password = any(stage["argv"][0] in ("sudo", "su") for stage in stage_specs)
    if not background and asks_password:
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
            return _deny_pipeline(cmd, len(stage_specs), runtime_limits, conf, log)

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
        try:
            _start_pipeline(stage_specs, stdin, background, preexec_fn, pipeline_processes)
        except BaseException:
            _terminate_pipeline_members(pipeline_processes)
            raise

        deadline = monotonic() + command_timeout if command_timeout > 0 else None
        proc = pipeline_processes[-1]
        proc.lshell_cmd = cmd
        proc.lshell_asks_password = asks_password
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
        retcode = _deny_without_limits(cmd, exception, conf, log)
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
