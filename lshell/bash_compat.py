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

from lshell import containment
from lshell import expansion_inspector
from lshell import lexer
from lshell import sec
from lshell import utils
from lshell import variables
from lshell import word_expansion

# Words of ${NAME:-word} that lshell expands like bash does.
_PLAIN_OPERAND_RE = re.compile(r"[^$`'\"\\~{}]*")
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


def _is_process_substitution(raw):
    return any(piece.kind == lexer.PROCESS for piece in lexer.pieces(raw))


def _needs_bash(raw):
    """Return True when only bash can tell what a word expands to."""
    for piece in lexer.pieces(raw):
        if piece.kind in (lexer.COMMAND, lexer.BACKTICK, lexer.ARITHMETIC):
            return True
        if piece.kind == lexer.PARAMETER:
            parameter = expansion_inspector.split_parameter(piece.body)
            if not parameter or parameter[1][-1:] in ("=", "?"):
                return True
            if not _PLAIN_OPERAND_RE.fullmatch(parameter[2]):
                return True
        if piece.kind == lexer.PLAIN and re.match(r"\$[\[0-9@*#?$!-]", raw[piece.start :]):
            return True
    return False


def _quote_command(name):
    """Quote a command name, so that bash reads no keyword and no variable in it."""
    return "'" + name.replace("'", "'\"'\"'") + "'"


class _Renderer:
    """Rewrite one command line for bash."""

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def __init__(
        self, conf, bash_path, environment, noexec_library, check_arguments=True
    ):
        self.conf = conf or {}
        self.bash_path = bash_path
        # lshell reads the text as UTF-8 (see launcher/lshell). With another encoding, bash
        # could read a quote or a backslash as a part of the character before it.
        self.environment = {**environment, "LC_ALL": "C.UTF-8"}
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
        tokens = lexer.split_sequence(lexer.strip_comment(text))
        if tokens is None:
            raise UnsupportedSyntax(text)

        rendered = []
        previous = None
        for token in tokens:
            if token in lexer.OPERATORS:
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
        try:
            stage = lexer.parse_stage(text)
        except lexer.LexError as exception:
            raise UnsupportedSyntax(f"{text}: {exception}") from exception
        if not stage.words:
            # Bash would open the file, or calculate the value, without any command.
            raise UnsupportedSyntax(f"{text} without a command")

        assignments = [
            self._assignment(raw, evaluate, inherit_stdin) for raw in stage.assignments
        ]
        # Policy authorized this exact command word: never expand it.
        name = self._command(stage.words[0], text)
        argv = [name]
        operands = []
        for raw in stage.words[1:]:
            if _is_process_substitution(raw):
                operands.append(self._process_substitution(raw, evaluate))
                continue
            words = self._words(raw, evaluate, inherit_stdin)
            argv.extend(words)
            operands.extend(map(shlex.quote, words))
        targets = []
        redirections = [
            self._redirection(redirection, targets, evaluate, inherit_stdin)
            for redirection in stage.redirections
        ]

        self._check_words(argv, targets)
        if self.noexec_library and name not in self.conf.get("allowed_shell_escape", []):
            assignments.append(f"LD_PRELOAD={shlex.quote(self.noexec_library)}")
        # allowed can have ~/NAME: only the start of the program needs the real path.
        program = _quote_command(os.path.expanduser(name))
        return " ".join(assignments + [program] + operands + redirections)

    def _command(self, raw, text):
        """Return the name of the program that bash will start."""
        name = lexer.unquote(raw)
        if not name:
            raise UnsupportedSyntax(f"{text} without a command")
        if name in _REFUSED_BUILTINS:
            raise UnsupportedSyntax(f"{name} in a pipeline or a substitution")
        if name in ("sudo", "su"):
            raise UnsupportedSyntax(f"{name} in a bash command line")
        if (
            self.check_arguments
            and "allowed" in self.conf
            and not utils._is_allowed_command(name, utils.command_text(text), self.conf)
        ):
            raise PolicyViolation("command", name)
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

    def _redirection(self, redirection, targets, evaluate, inherit_stdin):
        operator, raw = redirection
        if lexer.duplicates_descriptor(redirection):
            return operator + raw
        if "<<" in operator:
            raise UnsupportedSyntax("here-documents and here-strings (<<, <<<)")
        if _is_process_substitution(raw):
            return f"{operator} {self._process_substitution(raw, evaluate)}"
        words = self._words(raw, evaluate, inherit_stdin)
        if len(words) != 1 or not words[0]:
            raise UnsupportedSyntax(f"ambiguous redirection to {raw}")
        if words[0] not in sec.HARMLESS_TARGETS:
            targets.append(words[0])
        if operator.endswith(">&") and not re.fullmatch(r"\d+-?|-", words[0]):
            if operator[:-2] and int(operator[:-2]) != 1:
                raise UnsupportedSyntax(f"ambiguous redirection to {raw}")
            # The same for a file, but bash expands the word of ">&" twice.
            operator = "&>"
        return f"{operator} {shlex.quote(words[0])}"

    def _process_substitution(self, raw, evaluate):
        """Rewrite the commands of <(...) and >(...), which bash has to start."""
        parts = list(lexer.pieces(raw))
        if len(parts) != 1:
            raise UnsupportedSyntax("process substitution inside a word")
        return f"{raw[:2]}{self.sequence(parts[0].body, evaluate)})"

    def _bash_text(self, raw, evaluate, inherit_stdin, quoted=False):
        """Rewrite the commands inside a word, and keep its other text."""
        if not evaluate:
            raise UnsupportedSyntax(
                f"{raw} after an operator (;, &, && or ||) inside a substitution"
            )
        result = []
        for piece in lexer.pieces(raw, quoted):
            text = raw[piece.start : piece.end]
            if piece.kind in (lexer.COMMAND, lexer.BACKTICK):
                text = f"$({self.sequence(piece.body, inherit_stdin=inherit_stdin)})"
            elif piece.kind == lexer.ARITHMETIC:
                text = self._arithmetic(piece.body, inherit_stdin)
            elif piece.kind == lexer.PARAMETER:
                text = self._parameter(piece, inherit_stdin)
            elif piece.kind == lexer.PROCESS:
                raise UnsupportedSyntax("process substitution inside a word")
            elif piece.kind == lexer.PLAIN:
                if raw.startswith("$[", piece.start):
                    raise UnsupportedSyntax("$[...], use $((...))")
                if lexer.is_active(piece) and text in "();&|<>":
                    raise UnsupportedSyntax(f"{text} without quotes in {raw}")
            result.append(text)
        return "".join(result)

    def _parameter(self, piece, inherit_stdin):
        """Rewrite the commands inside ${NAME:-word}."""
        parameter = expansion_inspector.split_parameter(piece.body)
        if not parameter:
            raise UnsupportedSyntax(f"${{{piece.body}}}")
        name, operator, operand = parameter
        if operator.endswith("=") and variables.is_forbidden_environment_variable(name):
            raise PolicyViolation("environment variable", name)
        word = self._bash_text(operand, True, inherit_stdin, quoted=piece.in_double)
        return f"${{{name}{operator}{word}}}"

    def _arithmetic(self, body, inherit_stdin):
        """Return the value of $((body)).

        The body becomes plain text first, so that bash evaluates nothing unchecked.
        """
        source = []
        result = []
        position = 0
        for piece in lexer.pieces(body, quoted=True):
            if piece.kind not in lexer.EXPANSIONS:
                continue
            expansion = body[piece.start : piece.end]
            if piece.kind == lexer.PARAMETER and re.search(r"['\\]", expansion):
                raise UnsupportedSyntax(f"$(({body}))")
            source.append(body[position : piece.start])
            result.append(source[-1].replace('"', ""))
            result.append(self._bash_text(expansion, True, inherit_stdin, quoted=True))
            position = piece.end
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
    try:
        return renderer.script(renderer.sequence(command, inherit_stdin=stdin))
    except lexer.LexError as exception:
        raise UnsupportedSyntax(f"{command}: {exception}") from exception
