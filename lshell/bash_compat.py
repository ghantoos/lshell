"""Prepare command lines for the bash_compat runtime executor.

Bash expands words after lshell authorized the command line, so it could turn an
accepted word into a forbidden path. Here every word is expanded first, the result
is checked against the policy, and bash only receives literal words. What it still
does itself is start pipelines and open redirections, whose targets are checked.
"""

import contextlib
import os
import re
import shlex
import signal
import subprocess
from typing import NamedTuple

from lshell import containment
from lshell import expansion_inspector
from lshell import sec
from lshell import utils
from lshell import variables
from lshell import word_expansion

_WHITESPACE = " \t\r\n"
_OPERATORS = ("&&", "||", "|", ";", "&")
_REDIRECTION_RE = re.compile(r">>|>\||>&|<&|<>|<|>")
_FILE_DESCRIPTOR_RE = re.compile(r"\d+-?|-")
# Devices that give access to nothing the command does not already have.
_HARMLESS_TARGETS = ("/dev/null", "/dev/stdout", "/dev/stderr")
# ${NAME:-word} forms that lshell expands like bash does.
_PLAIN_PARAMETER_RE = re.compile(r"#?[A-Za-z_]\w*|[A-Za-z_]\w*:?[-+][^$`'\"\\~{}]*")
_OPERAND_PARAMETER_RE = re.compile(r"([A-Za-z_]\w*:?[-+=?])(.*)", re.DOTALL)
# "cd" and the next ones would change what the following, already checked words mean.
# "jobs -x" runs its arguments, also as the program /usr/bin/jobs of Fedora.
_REFUSED_BUILTINS = {"cd", "export", "source", "unset", "jobs"}
# Text of $((...)) that bash can safely evaluate. It would run a substitution found in an
# array subscript, even one that comes from a variable or from the output of a command.
_ARITHMETIC = r"\w\s+\-*/%<>=!&|^~?:,()#@"
_ARITHMETIC_RE = re.compile(rf"[{_ARITHMETIC}]*", re.ASCII)
# The same before expansion, with variables and double quotes.
_ARITHMETIC_SOURCE_RE = re.compile(rf"(?:[{_ARITHMETIC}\"]|\$[\w?#@*!$-])*", re.ASCII)
_PRINT_WORDS = """print_words() { [[ $# -eq 0 ]] || printf '%s\\0' "$@"; }"""
# Policy allows the program with this name. The builtin could run other commands,
# without the noexec library: 'exec id', 'test -v a[$(id)]'. The other builtins (echo,
# false, kill, pwd, true, ...) only do what the programs do.
_DISABLED_BUILTINS = set(
    """
    . [ alias bind builtin caller command compgen complete compopt declare dirs enable
    eval exec export fc getopts hash history let local mapfile popd printf pushd read
    readarray readonly set shopt source test trap type typeset ulimit unalias unset wait
    """.split()
)
# Keywords that would change how bash reads the words after them.
_KEYWORDS = set(
    """
    case coproc do done elif else esac fi for function if in select then time until
    while
    """.split()
)


class PolicyViolation(Exception):
    """An expanded word is refused by the policy."""

    def __init__(self, kind, item):
        super().__init__(f"{kind}: {item}")
        self.kind = kind
        self.item = item


class UnsupportedSyntax(Exception):
    """The command line cannot be checked, and must not run."""


class ExpansionFailed(Exception):
    """Bash reported an error while it expanded a word."""

    def __init__(self, returncode):
        super().__init__(returncode)
        self.returncode = returncode


class _Redirection(NamedTuple):
    """A redirection operator, with the file descriptor written before it."""

    operator: str


def _expansion_end(text, index, in_double=False):
    """Return the end of the substitution or ${...} at index, or None."""
    pair = text[index : index + 2]
    # pylint: disable=protected-access
    if text[index] == "`":
        end, _body = expansion_inspector._read_backtick_expansion(text, index)
    elif text.startswith("$((", index):
        end, _body = expansion_inspector._read_arithmetic_expansion(text, index)
    elif pair == "$(" or (pair in ("<(", ">(") and not in_double):
        end, _body = expansion_inspector._read_parenthesized_expansion(text, index)
    elif pair == "${":
        end, _body = expansion_inspector._read_parameter_expansion(text, index)
    else:
        return None
    if end is None:
        raise UnsupportedSyntax("unterminated expansion")
    return end


def _split_words(text):
    """Split one pipeline stage into raw words and redirections."""
    items = []
    start = None
    index = 0
    in_double = False

    while index < len(text):
        char = text[index]
        if char in _WHITESPACE and not in_double:
            if start is not None:
                items.append(text[start:index])
                start = None
            index += 1
            continue

        end = _expansion_end(text, index, in_double)
        if end is None and char in "<>" and not in_double:
            operator = _REDIRECTION_RE.match(text, index)[0]
            word = text[start:index] if start is not None else ""
            descriptor = word if word.isdigit() else ""
            if word and not descriptor:
                items.append(word)
            items.append(_Redirection(descriptor + operator))
            start = None
            index += len(operator)
            continue

        if start is None:
            start = index
        if end is not None:
            index = end
        elif char == "\\":
            index += 2
        elif char == "'" and not in_double:
            index = text.find("'", index + 1) + 1
            if index == 0:
                raise UnsupportedSyntax("unterminated quote")
        else:
            if char == '"':
                in_double = not in_double
            index += 1

    if in_double:
        raise UnsupportedSyntax("unterminated quote")
    if start is not None:
        items.append(text[start:])
    return items


def _is_process_substitution(raw):
    return any(
        raw[index : index + 2] in ("<(", ">(") and not in_double
        for index, _char, in_double in expansion_inspector.active_characters(raw)
    )


def _needs_bash(raw):
    """Return True when only bash can tell what a word expands to."""
    for index, char, _in_double in expansion_inspector.active_characters(raw):
        if char == "`" or re.match(r"\$[(\[0-9@*#?$!-]", raw[index:]):
            return True
        if raw.startswith("${", index):
            body = raw[index + 2 : _expansion_end(raw, index) - 1]
            if not _PLAIN_PARAMETER_RE.fullmatch(body):
                return True
    return False


class _Renderer:
    """Rewrite one command line for bash."""

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def __init__(
        self, conf, bash_path, environment, noexec_library, check_arguments=True
    ):
        self.conf = conf or {}
        self.bash_path = bash_path
        self.environment = environment
        self.noexec_library = noexec_library
        self.check_arguments = check_arguments
        self.limits = containment.get_runtime_limits(self.conf)
        self.disabled_builtins = set()

    def script(self, text):
        """Add what must run before the command line."""
        if self.disabled_builtins:
            names = " ".join(sorted(self.disabled_builtins))
            return f"enable -n {names}\n{text}"
        return text

    def sequence(self, text, evaluate=True, inherit_stdin=False):
        """Rewrite a command list, such as the body of a substitution.

        evaluate is False where bash might not run the text at all.
        """
        tokens = utils.split_command_sequence(utils.strip_comment(text))
        if tokens is None:
            raise UnsupportedSyntax(text)

        rendered = []
        previous = None
        for token in tokens:
            if token in _OPERATORS:
                rendered.append(token)
                previous = token
                if token != "|":
                    evaluate = False
                continue
            rendered.append(
                self._stage(token, evaluate, inherit_stdin and previous is None)
            )
        return " ".join(rendered)

    def _stage(self, text, evaluate, inherit_stdin):
        """Rewrite one pipeline stage once all its words passed the policy."""
        items = _split_words(text)
        assignments = []
        argv = []
        operands = []
        redirections = []
        targets = []

        position = 0
        while position < len(items):
            item = items[position]
            position += 1
            if isinstance(item, _Redirection):
                if position >= len(items) or isinstance(items[position], _Redirection):
                    raise UnsupportedSyntax("redirection without a target")
                target = items[position]
                position += 1
                redirections.append(
                    self._redirection(item, target, targets, evaluate, inherit_stdin)
                )
            elif not argv and re.match(r"[A-Za-z_]\w*=", item):
                assignments.append(self._assignment(item, evaluate, inherit_stdin))
            elif not argv:
                # Policy authorized this exact command word: never expand it.
                argv.append(self._command(item))
            elif _is_process_substitution(item):
                operands.append(self._process_substitution(item, evaluate))
            else:
                words = self._words(item, evaluate, inherit_stdin)
                argv.extend(words)
                operands.extend(map(shlex.quote, words))

        self._check_words(argv, targets)
        if (
            argv
            and self.noexec_library
            and argv[0] not in self.conf.get("allowed_shell_escape", [])
        ):
            assignments.append(f"LD_PRELOAD={shlex.quote(self.noexec_library)}")
        command = [shlex.quote(argv[0])] if argv else []
        if argv and argv[0] in _KEYWORDS:
            command = [f"\\{argv[0]}"]
        return " ".join(assignments + command + operands + redirections)

    def _command(self, raw):
        try:
            words = shlex.split(raw)
        except ValueError as exception:
            raise UnsupportedSyntax(raw) from exception
        if len(words) != 1 or not words[0]:
            raise UnsupportedSyntax(raw)
        name = words[0]
        if name in _REFUSED_BUILTINS:
            raise UnsupportedSyntax(f"{name} in a pipeline or a substitution")
        if name in _DISABLED_BUILTINS:
            self.disabled_builtins.add(name)
        return name

    def _assignment(self, raw, evaluate, inherit_stdin):
        name, _separator, value = raw.partition("=")
        if variables.is_forbidden_environment_variable(name):
            raise PolicyViolation("environment variable", name)
        if _needs_bash(value):
            text = self._bash_text(value, evaluate, inherit_stdin)
            script = f"value={text}; printf '%s\\0' \"$value\""
            value = self._evaluate(script, inherit_stdin)[0]
        else:
            # pylint: disable=protected-access
            value = word_expansion._expand_assignment(raw)[1]
        return f"{name}={shlex.quote(value)}"

    def _words(self, raw, evaluate, inherit_stdin):
        """Return the literal words that one raw word stands for."""
        if not _needs_bash(raw):
            # pylint: disable=protected-access
            return word_expansion._expand_argument(raw, fanout=True)
        text = self._bash_text(raw, evaluate, inherit_stdin)
        # A function, as "set" is disabled when the word runs a command of that name.
        script = f"{_PRINT_WORDS}\nprint_words {text}"
        return self._evaluate(script, inherit_stdin)

    def _redirection(self, redirection, raw, targets, evaluate, inherit_stdin):
        operator = redirection.operator
        if operator.endswith("&") and _FILE_DESCRIPTOR_RE.fullmatch(raw):
            return operator + raw
        if _is_process_substitution(raw):
            return f"{operator} {self._process_substitution(raw, evaluate)}"
        words = self._words(raw, evaluate, inherit_stdin)
        if len(words) != 1 or not words[0]:
            raise UnsupportedSyntax(f"ambiguous redirection to {raw}")
        if words[0] not in _HARMLESS_TARGETS:
            targets.append(words[0])
        return f"{operator} {shlex.quote(words[0])}"

    def _process_substitution(self, raw, evaluate):
        """Rewrite the commands of <(...) and >(...), which bash has to start."""
        if raw[:2] not in ("<(", ">(") or _expansion_end(raw, 0) != len(raw):
            raise UnsupportedSyntax("process substitution inside a word")
        return f"{raw[:2]}{self.sequence(raw[2:-1], evaluate)})"

    def _bash_text(self, raw, evaluate, inherit_stdin):
        """Rewrite the commands inside a word, and keep its other text."""
        if not evaluate:
            raise UnsupportedSyntax(
                f"{raw} after an operator (;, &, && or ||) inside a substitution"
            )
        result = []
        position = 0
        for index, char, in_double in expansion_inspector.active_characters(raw):
            if index < position:
                continue
            end = _expansion_end(raw, index, in_double)
            if end is None:
                if raw.startswith("$[", index):
                    raise UnsupportedSyntax("$[...], use $((...))")
                continue
            body = raw[index + 2 : end - 1]
            if char == "`":
                body = re.sub(r"\\([$`\\])", r"\1", raw[index + 1 : end - 1])
                text = f"$({self.sequence(body, inherit_stdin=inherit_stdin)})"
            elif raw.startswith("$((", index):
                text = self._arithmetic(raw[index + 3 : end - 2], inherit_stdin)
            elif char == "$" and raw[index + 1] == "(":
                text = f"$({self.sequence(body, inherit_stdin=inherit_stdin)})"
            elif char == "$":
                operand = _OPERAND_PARAMETER_RE.fullmatch(body)
                if operand:
                    word = self._bash_text(operand[2], True, inherit_stdin)
                    body = operand[1] + word
                text = f"${{{body}}}"
            else:
                raise UnsupportedSyntax("process substitution inside a word")
            result += [raw[position:index], text]
            position = end
        return "".join(result) + raw[position:]

    def _arithmetic(self, body, inherit_stdin):
        """Return the value of $((body)).

        The body becomes plain text first, so that bash evaluates nothing unchecked.
        """
        source = []
        result = []
        position = 0
        for index, _char, _in_double in expansion_inspector.active_characters(body):
            end = _expansion_end(body, index, in_double=True)
            if end is None:
                continue
            expansion = body[index:end]
            if expansion.startswith("${") and re.search(r"['\\]", expansion):
                raise UnsupportedSyntax(f"$(({body}))")
            source.append(body[position:index])
            result.append(source[-1].replace('"', ""))
            result.append(self._bash_text(expansion, True, inherit_stdin))
            position = end
        source.append(body[position:])
        result.append(source[-1].replace('"', ""))
        if not all(map(_ARITHMETIC_SOURCE_RE.fullmatch, source)):
            raise UnsupportedSyntax(f"$(({body}))")

        script = f"printf '%s\\0' \"{''.join(result)}\""
        text = self._evaluate(script, inherit_stdin)[0]
        if not _ARITHMETIC_RE.fullmatch(text):
            raise UnsupportedSyntax(f"$(({text}))")
        # The value of a variable is evaluated too. Only subscripts can run commands.
        environment = {
            name: value for name, value in self.environment.items() if "[" not in value
        }
        script = f"printf '%s\\0' \"$(({text}))\""
        value = self._evaluate(script, False, environment)[0]
        if not re.fullmatch(r"-?\d+", value):
            # A "))" in the text ended the arithmetic too early.
            raise UnsupportedSyntax(f"$(({text}))")
        return value

    def _evaluate(self, script, inherit_stdin, environment=None):
        """Let bash expand one word and return the result."""
        previous_handler = signal.signal(signal.SIGTSTP, signal.SIG_IGN)
        try:
            # pylint: disable=subprocess-popen-preexec-fn
            with subprocess.Popen(
                [self.bash_path, "-c", self.script(script)],
                stdin=None if inherit_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                env=self.environment if environment is None else environment,
                preexec_fn=containment.build_preexec_fn(True, self.limits),
            ) as process:
                try:
                    output, _errors = process.communicate(
                        timeout=self.limits.command_timeout or None
                    )
                except BaseException:
                    # Do not leave the commands of the substitution behind.
                    with contextlib.suppress(OSError):
                        os.killpg(process.pid, signal.SIGKILL)
                    raise
        finally:
            signal.signal(signal.SIGTSTP, previous_handler)
        if process.returncode != 0:
            raise ExpansionFailed(process.returncode)
        return [os.fsdecode(word) for word in output.split(b"\0")[:-1]]

    def _check_words(self, argv, targets):
        # Redirection targets are always checked, as bash opens them itself.
        if not self.check_arguments:
            argv = []
        # pylint: disable=protected-access
        paths = sec._argv_path_tokens(argv) if argv else []
        violation = word_expansion.hidden_arguments_violation(argv)
        if violation is None:
            violation = word_expansion.path_violation(paths + targets, self.conf)
        if violation is None and argv:
            violation = word_expansion.extension_violation(argv + targets, self.conf)
        if violation is not None:
            raise PolicyViolation(*violation)


def build_script(
    command,
    conf,
    bash_path,
    environment,
    noexec_library=None,
    stdin=True,
    check_arguments=True,
):
    """Return the text bash must run for an authorized pipeline.

    Substitutions run now, with the given environment. noexec_library is preloaded in
    every command that is not in allowed_shell_escape. stdin tells whether substitutions
    may read the standard input of the session. check_arguments is False when the policy
    does not apply to the arguments of the commands.
    """
    renderer = _Renderer(conf, bash_path, environment, noexec_library, check_arguments)
    return renderer.script(renderer.sequence(command, inherit_stdin=stdin))
