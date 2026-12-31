""" This module is used to check the security of the commands entered by the
user. It checks if the command is allowed, if the path is allowed, if the
command contains forbidden characters, etc.
"""

import sys
import re
import os
import shlex
import glob

# import lshell specifics
from lshell import messages
from lshell import utils
from lshell import audit
from lshell import bashwords
from lshell import transfer
from lshell import variables

EXTENSION_RESTRICTION_EXEMPT_COMMANDS = {"cd", "clear", "fg", "bg", "ls"}
MAX_WILDCARD_MATCHES = 4096
MAX_SUBSTITUTION_DEPTH = 10
# Builtins of bash that evaluate what is between brackets in the name of a variable.
EVALUATING_BUILTINS = {
    "getopts",
    "mapfile",
    "read",
    "readarray",
    "readonly",
    "unset",
    "wait",
}


def _is_assignment_word(word):
    return bool(re.match(r"[A-Za-z_][A-Za-z0-9_]*=", word))


def should_enforce_file_extensions(command):
    """Return True when extension restrictions should apply to this command."""
    return command not in EXTENSION_RESTRICTION_EXEMPT_COMMANDS


def _split_command_for_auth(command_line):
    """Return (command, args, full_command) for auth checks, skipping VAR=VALUE prefixes."""
    try:
        tokens = shlex.split(command_line, posix=True)
    except ValueError:
        return "", [], ""

    index = 0
    while index < len(tokens) and _is_assignment_word(tokens[index]):
        index += 1

    if index >= len(tokens):
        return "", [], ""

    command = tokens[index]
    args = tokens[index + 1 :]
    # A name with a space is not the name of a command followed by its argument.
    name = shlex.quote(command) if re.search(r"\s", command) else command
    full_command = " ".join([name] + args).strip()
    return command, args, full_command


def refused_sudo_command(argv, sudo_commands):
    """Return the word that sudo must not run, or None when argv is accepted.

    The forms are "sudo command" and "sudo -u user command". The word is empty when the
    command is missing.
    """
    if argv[:1] != ["sudo"] or len(argv) == 1:
        return None
    position = 3 if argv[1] == "-u" else 1
    command = argv[position] if position < len(argv) else ""
    return None if utils.is_command_name_listed(command, sudo_commands) else command


def _refused_segment(segment, conf, depth):
    """Check one command for refused_words()."""
    executable, _argument, split, assignments = utils._parse_command(segment)
    names = []
    argv = []
    substituted = False
    for word in bashwords.split_words(segment, strict=True):
        for line in word.substitutions:
            refused = refused_words(line, conf, depth + 1)
            if refused:
                return refused
        if word.redirection:
            continue
        name = None if argv else word.assigned_name()
        if name:
            names.append(name)
        elif not argv:
            if word.opaque:
                raise bashwords.UnexpectedSyntax(segment)
            argv.append(word.text())
        elif word.opaque:
            substituted = True
        else:
            arguments = bashwords.expand(word)
            # Unless it is just "", bash can remove an empty word.
            substituted = substituted or ("" in arguments and bool(word.chars))
            argv += arguments

    if executable is None or names != [name for name, _value in assignments]:
        raise bashwords.UnexpectedSyntax(segment)
    if (argv[0] if argv else "") != executable:
        raise bashwords.UnexpectedSyntax(segment)
    if depth:
        # cmd_parse_execute() does this for the line itself.
        for name in names:
            if variables.is_forbidden_environment_variable(name):
                return "environment variable", name
        if not executable or executable == "time":  # a keyword of bash
            raise bashwords.UnexpectedSyntax(segment)

    if executable == "sudo":
        # Alone, sudo gets the words of the line. In a pipeline, bash expands them.
        for words in (argv, split[len(assignments) :]):
            if substituted or refused_sudo_command(words, conf["sudo_commands"]) is not None:
                return "sudo command", segment
    if executable == "export":
        # lshell runs this command itself, except in a pipeline or a substitution.
        if substituted:
            return "argument", segment
        for argument in argv[1:]:
            name = argument.partition("=")[0]
            if variables.is_forbidden_environment_variable(name.rstrip("+")):
                return "environment variable", name
    if executable in EVALUATING_BUILTINS:
        if substituted or any("[" in argument for argument in argv[1:]):
            return "argument", segment
    return None


def refused_words(line, conf, depth=0):
    """Return (message type, item) when bash would run more than what was checked.

    The other checks read the words of the line in their own way. This one makes sure
    that bash finds the same commands in the line that it receives, with arguments that
    follow the rules of sudo. Return None when it does.
    """
    segments = utils.split_command_sequence(line)
    if segments is None or depth > MAX_SUBSTITUTION_DEPTH:
        return "unknown syntax", line
    for segment in utils.split_commands(line):
        try:
            refused = _refused_segment(segment, conf, depth)
        except bashwords.UnexpectedSyntax:
            return "unknown syntax", segment
        except (bashwords.UnpredictableWord, OSError, ValueError) as exception:
            return "path", str(exception)
        if refused:
            return refused
    return None


def warn_count(messagetype, command, conf, strict=None, ssh=None):
    """Update the warning_counter, log and display a warning to the user"""

    log = conf["logpath"]
    if messagetype == "unknown syntax":
        primary_message = messages.get_message(
            conf, "unknown_syntax", command=command
        )
    else:
        primary_message = messages.get_forbidden_message(conf, messagetype, command)
    audit.set_decision_reason(
        conf, f"forbidden {messagetype}: {str(command).strip()}"
    )

    if ssh:
        return 1, conf

    log.critical(primary_message)
    if conf["warning_counter"] < 0:
        log.error("lshell: user warned, counter disabled")
        return 1, conf

    conf["warning_counter"] -= 1
    remaining = conf["warning_counter"]
    if remaining < 0:
        log.critical(messages.get_message(conf, "session_terminated"))
        sys.exit(1)

    violation_label = "violation" if remaining == 1 else "violations"
    sys.stderr.write(
        messages.get_message(
            conf,
            "warning_remaining",
            remaining=remaining,
            violation_label=violation_label,
        )
        + "\n"
    )
    log.error(f"lshell: user warned, counter: {remaining}")

    # Return 1 to indicate a warning was triggered.
    return 1, conf


def warn_unknown_syntax(command, conf, strict=None, ssh=None):
    """Warn on unknown syntax, honoring strict-mode warning counting."""
    if strict:
        return warn_count("unknown syntax", command, conf, strict=strict, ssh=ssh)

    log = conf["logpath"]
    log.warning(f'INFO: unknown syntax -> "{command}"')
    audit.set_decision_reason(conf, f"unknown syntax: {command}")
    # Keep legacy UX: unknown syntax is always printed to stderr.
    sys.stderr.write(messages.get_message(conf, "unknown_syntax", command=command) + "\n")
    return 1, conf


def tokenize_command(command):
    """Tokenize the command line into separate commands based on the operators"""

    try:
        lexer = shlex.shlex(command, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        # Handle the exception and return an appropriate message or handle as needed
        return []
    return tokens


def _safe_realpath(path):
    """Resolve canonical path and ignore malformed/unresolvable inputs."""
    try:
        return os.path.realpath(path)
    except (OSError, TypeError, ValueError):
        return None


def _safe_expand_path(path):
    """Expand user/env path fragments and reject malformed values."""
    try:
        expanded = os.path.expanduser(path)
        return os.path.expandvars(expanded)
    except (TypeError, ValueError):
        return None


def expand_shell_wildcards(item):
    """Expand shell wildcards and return all candidate filesystem paths."""

    # Expand shell variables like $HOME first.
    expanded_item = _safe_expand_path(item)
    if expanded_item is None:
        return []

    # Expand wildcard patterns against the filesystem and validate all matches.
    # Fail closed if expansion fans out too much to avoid memory abuse.
    try:
        expanded_items = []
        for match in glob.iglob(expanded_item, recursive=True):
            resolved = _safe_realpath(match)
            if resolved:
                expanded_items.append(resolved)
            if len(expanded_items) > MAX_WILDCARD_MATCHES:
                return []
    except (OSError, RuntimeError, ValueError, re.error):
        return []

    if expanded_items:
        return expanded_items

    # If no glob match exists, still validate the canonical target path.
    resolved_item = _safe_realpath(expanded_item)
    return [resolved_item] if resolved_item else []


def _split_path_acl_entries(path_acl):
    """Convert legacy path ACL string format to canonical path entries.

    The entries have no links since the configuration was read. Following them again
    would let a user replace one of them.
    """
    return [
        os.path.normpath(entry.replace("//", "/"))
        for entry in str(path_acl or "").split("|")
        if entry
    ]


def _is_path_within_base(path, base):
    """Return True when path is equal to or nested under base."""
    try:
        return os.path.commonpath([path, base]) == base
    except ValueError:
        # Different mount/drive semantics: treat as not matching.
        return False


def _is_path_allowed(candidate, allowed_roots, denied_roots):
    """Return True when candidate path passes allow/deny ACL precedence.

    Specificity rule:
    - most specific matching prefix wins;
    - ties favor deny.
    This preserves historical expectation that:
      ['/'] - ['/var'] + ['/var/log']
    allows /var/log while still denying /var.
    """

    def _specificity(path):
        normalized = os.path.normpath(path)
        if normalized == os.sep:
            return 0
        return len([segment for segment in normalized.split(os.sep) if segment])

    matching_allows = [root for root in allowed_roots if _is_path_within_base(candidate, root)]
    matching_denies = [root for root in denied_roots if _is_path_within_base(candidate, root)]

    # Legacy behavior: empty allow-list means unrestricted unless denied.
    if not allowed_roots:
        return not bool(matching_denies)

    if not matching_allows:
        return False

    best_allow = max(_specificity(root) for root in matching_allows)
    best_deny = max(_specificity(root) for root in matching_denies) if matching_denies else -1

    return best_allow > best_deny


def path_allowed(path, conf):
    """Return True when the path policy allows a resolved path."""
    return _is_path_allowed(
        path,
        _split_path_acl_entries(conf["path"][0]),
        _split_path_acl_entries(conf["path"][1]),
    )


def path_roots(conf):
    """Return the only directories that the user may reach, or [] without a limit."""
    roots = _split_path_acl_entries(conf["path"][0])
    return [] if os.sep in roots else roots


def _format_path_for_message(path):
    """Format path in user-facing messages with historical trailing-slash behavior."""
    if os.path.isdir(path) and not path.endswith("/"):
        return f"{path}/"
    return path


def _looks_like_path_token(token):
    """Heuristic: return True if a token appears to reference a filesystem path."""
    if not token:
        return False
    if token.startswith(("/", ".", "~")):
        return True
    if "/" in token or "\\" in token:
        return True
    if any(char in token for char in ["*", "?", "[", "]"]):
        return True
    return False


def _grouped_option_values(argument):
    """Return the paths that may follow grouped short options, as in -xzfNAME.

    lshell does not know which letters take a value, so only text that can name a
    file is returned: `sed -es/a/b/` contains no path.
    """
    if not argument.startswith("-") or argument.startswith("--"):
        return []
    values = []
    for index in range(3, len(argument)):
        if not argument[index - 1].isalnum():
            break
        value = argument[index:]
        if not value.strip("/"):
            continue
        parent = os.path.dirname(value)
        may_be_created = (
            value.startswith(("/", "."))
            and not value.endswith("/")
            and parent.strip("/")
            and os.path.isdir(parent)
        )
        if may_be_created or os.path.lexists(value):
            values.append(value)
    return values


def _argument_path_tokens(argument):
    """Return the parts of a command argument that must pass the path policy.

    Besides path-looking text, any name that exists on disk is checked: a bare name
    can be a symlink, or a denied subdirectory.
    """
    values = []
    if "=" in argument:  # --file=NAME, if=NAME
        values.append(argument.split("=", 1)[1])
    if argument.startswith("-") and not argument.startswith("--"):  # -fNAME
        values.append(argument[2:])
    # A lone "/" attached to an option is a delimiter, as in `cut -d/`.
    values = [value for value in values if value != "/"]

    tokens = [argument] if _looks_like_path_token(argument) else []
    values += _grouped_option_values(argument)
    if not argument.startswith("-"):
        values.append(argument)
    return tokens + [
        value
        for value in values
        if value not in tokens
        and (_looks_like_path_token(value) or os.path.lexists(value))
    ]


def _paths_received_by_commands(line):
    """Return the paths that the commands of a line get from bash.

    Raise bashwords.UnpredictableWord when bash could make something else of a word.
    """
    line = utils.expand_vars_quoted(line, support_advanced_braced=False, literal=True)
    paths = []
    for segment in utils.split_commands(line):
        command = None
        received = []
        for word in bashwords.split_words(segment):
            if not word.redirection and command is None:
                if not _is_assignment_word(word.text()):
                    command = word.text()
                continue
            # The value given to export is not a path that lshell or bash opens.
            if word.opaque or (command == "export" and not word.redirection):
                continue
            for argument in bashwords.expand(word):
                if word.redirection and argument == os.devnull:
                    continue
                if not word.redirection:
                    received.append(argument)
                values = [argument] if word.redirection else _argument_path_tokens(argument)
                paths += [_safe_realpath(value) or "/" for value in values if value]
        if transfer.hides_rsync_arguments([command or "", *received]):
            raise bashwords.UnpredictableWord("rsync arguments read from its input")
    return paths


def _path_tokens_from_line(line, lone_path=True):
    """Extract path-like tokens from command segments, excluding bare command names.

    lone_path tells what a word without arguments is: a path to check, or a command
    such as /usr/bin/id, which only the allow-list has to accept.
    """
    segments = utils.split_commands(line)
    if not segments:
        return []

    path_tokens = []
    for segment in segments:
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            tokens = tokenize_command(segment)
        if not tokens:
            continue

        index = 0
        while index < len(tokens) and _is_assignment_word(tokens[index]):
            index += 1
        if index >= len(tokens):
            continue

        command = tokens[index]
        args = tokens[index + 1 :]

        if command == "cd" and args:
            # `cd var` style operands are path targets even without slashes.
            path_tokens.append(args[0])
            continue

        if args:
            path_tokens.extend(token for token in args if _looks_like_path_token(token))
            continue

        # Single token mode (used by completion/policy path checks):
        # only treat it as a path when it looks path-like.
        if lone_path and _looks_like_path_token(command):
            path_tokens.append(command)

    return path_tokens


def check_path(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    line, conf, completion=None, ssh=None, strict=None, lone_path=True
):
    """Check if a path is entered in the line. If so, it checks if user
    are allowed to see this path. If user is not allowed, it calls
    warn_count. In case of completion, it only returns 0 or 1.
    See _path_tokens_from_line() for lone_path.
    """
    allowed_roots = _split_path_acl_entries(conf["path"][0])
    denied_roots = _split_path_acl_entries(conf["path"][1])

    path_tokens = _path_tokens_from_line(line, lone_path)

    for item in path_tokens:
        candidates = expand_shell_wildcards(item)
        if not candidates:
            if not completion:
                ret, conf = warn_count("path", item, conf, strict=strict, ssh=ssh)
            return 1, conf

        for candidate in candidates:
            if not _is_path_allowed(candidate, allowed_roots, denied_roots):
                if not completion:
                    message_path = _format_path_for_message(candidate)
                    ret, conf = warn_count(
                        "path", message_path, conf, strict=strict, ssh=ssh
                    )
                return 1, conf

    try:
        refused = [
            _format_path_for_message(path)
            for path in _paths_received_by_commands(line)
            if not _is_path_allowed(path, allowed_roots, denied_roots)
        ]
    except (bashwords.UnpredictableWord, OSError, ValueError) as exception:
        refused = [str(exception)]
    if refused:
        if not completion:
            ret, conf = warn_count("path", refused[0], conf, strict=strict, ssh=ssh)
        return 1, conf

    if not completion:
        current_dir = os.path.realpath(os.getcwd())
        if not _is_path_allowed(current_dir, allowed_roots, denied_roots):
            ret, conf = warn_count(
                "path",
                _format_path_for_message(current_dir),
                conf,
                strict=strict,
                ssh=ssh,
            )
            os.chdir(conf["home_path"])
            conf["promptprint"] = utils.updateprompt(os.getcwd(), conf)
            return 1, conf
    return 0, conf


def check_forbidden_chars(line, conf, strict=None, ssh=None):
    """Check if the line contains any forbidden
    characters. If so, it calls warn_count.
    """
    for item in conf["forbidden"]:
        # keep compatibility with historical behavior from check_secure:
        # allow "&&" and "||" even when single "&" or "|" are forbidden.
        if item in ["&", "|"]:
            escaped_item = re.escape(item)
            if re.search(rf"(?<!{escaped_item}){escaped_item}(?!{escaped_item})", line):
                ret, conf = warn_count("character", item, conf, strict=strict, ssh=ssh)
                return ret, conf
        elif item in line:
            ret, conf = warn_count("character", item, conf, strict=strict, ssh=ssh)
            return ret, conf
    return 0, conf


def check_secure(line, conf, strict=None, ssh=None):
    """This method is used to check the content on the typed command.
    Its purpose is to forbid the user to user to override the lshell
    command restrictions.
    The forbidden characters are placed in the 'forbidden' variable.
    Feel free to update the list. Emptying it would be quite useless..: )

    A warning counter has been added, to kick out of lshell a user if he
    is warned more than X time (X being the 'warning_counter' variable).
    """

    # store original string
    oline = line

    # strip all spaces/tabs
    line = line.strip()

    # init return code
    returncode = 0

    # This logic is kept crudely simple on purpose.
    # At most we might match the same stanza twice
    # (for e.g. "'a'", 'a') but the converse would
    # require detecting single quotation stanzas
    # nested within double quotes and vice versa
    relist = re.findall(r"[^=]\"(.+)\"", line, re.DOTALL)
    relist2 = re.findall(r"[^=]\'(.+)\'", line, re.DOTALL)
    relist = relist + relist2
    for item in relist:
        if os.path.exists(item):
            # The name of a file, which can have quotes and spaces of its own.
            ret_check_path, conf = check_path(shlex.quote(item), conf, strict=strict)
            returncode += ret_check_path

    # parse command line for control characters, and warn user
    if bashwords.has_unquoted_control(oline):
        ret, conf = warn_count("control char", oline, conf, strict=strict, ssh=ssh)
        return ret, conf

    for item in conf["forbidden"]:
        # allow '&&' and '||' even if singles are forbidden
        if item in ["&", "|"]:
            if re.findall(rf"[^\{item}]\{item}[^\{item}]", line):
                ret, conf = warn_count("character", item, conf, strict=strict, ssh=ssh)
                return ret, conf
        else:
            if item in line:
                ret, conf = warn_count("character", item, conf, strict=strict, ssh=ssh)
                return ret, conf

    # check the commands of $(foo), `foo`, <(foo) and >(foo)
    try:
        executions = bashwords.substitutions(line)
    except bashwords.UnexpectedSyntax:
        return warn_unknown_syntax(oline, conf, strict=strict, ssh=ssh)
    for item in executions:
        # recurse on check_path
        ret_check_path, conf = check_path(item.strip(), conf, strict=strict)
        returncode += ret_check_path

        # recurse on check_secure
        ret_check_secure, conf = check_secure(item.strip(), conf, strict=strict)
        returncode += ret_check_secure

    # check if the line contains ${foo=bar}, and check them
    curly = re.findall(r"\$\{[^}]+[}]", line)
    for item in curly:
        # split to get variable only, and remove last character "}"
        if re.findall(r"=|\+|\?|\-", item):
            variable = re.split(r"=|\+|\?|\-", item, maxsplit=1)
        else:
            variable = item
        ret_check_path, conf = check_path(variable[1][:-1], conf, strict=strict)
        returncode += ret_check_path

    # if unknown commands where found, return 1 and don't execute the line
    if returncode > 0:
        return 1, conf

    lines = utils.split_commands(line)

    for separate_line in lines:
        command, command_args_list, full_command = _split_command_for_auth(
            separate_line
        )

        # in case of a sudo command, check in sudo_commands list if allowed
        if command == "sudo" and command_args_list:
            sudocmd = refused_sudo_command(
                [command, *command_args_list], conf["sudo_commands"]
            )
            if sudocmd is not None:
                ret, conf = warn_count(
                    "sudo command", oline, conf, strict=strict, ssh=ssh
                )
                return ret, conf

        # if over SSH, replaced allowed list with the one of overssh
        if ssh:
            conf["allowed"] = conf["overssh"]

        # # for all other commands check in allowed list
        # if command not in conf["allowed"] and command:
        #     ret, conf = warn_count("command", command, conf, strict=strict, ssh=ssh)
        #     return ret, conf

        # Check if the full command (with arguments) or just the command is allowed
        if (
            full_command not in conf["allowed"]
            and not utils.is_command_name_listed(command, conf["allowed"])
            and command
        ):
            if strict:
                ret, conf = warn_count("command", command, conf, strict=strict, ssh=ssh)
            else:
                ret, conf = warn_unknown_syntax(full_command, conf, strict=strict, ssh=ssh)
            return ret, conf

        # Check if the command contains any forbidden extensions
        if conf.get("allowed_file_extensions") and should_enforce_file_extensions(
            command
        ):
            allowed_extensions = conf["allowed_file_extensions"]
            check_extensions, disallowed_extensions = check_allowed_file_extensions(
                full_command, allowed_extensions
            )
            if check_extensions is False:
                ret, conf = warn_count(
                    f"file extension {disallowed_extensions}",
                    full_command,
                    conf,
                    strict=strict,
                    ssh=ssh,
                )
                return ret, conf

    return 0, conf


def check_allowed_file_extensions(command_line, allowed_extensions):
    """Checks if file arguments in the command line use allowed extensions."""
    # Split the command using shlex to handle quotes and escape characters
    try:
        tokens = shlex.split(command_line)
    except ValueError as exception:
        # Log error or provide user feedback on the invalid input
        print(f"lshell: error parsing command line: {exception}")
        return True, []

    if not tokens:
        return True, None

    candidates = []
    for token in tokens[1:]:
        if _is_assignment_word(token):
            continue

        # Parse option values such as `--include=*.log` as potential file globs.
        if token.startswith("-"):
            if "=" not in token:
                continue
            _, value = token.split("=", 1)
            values_to_check = [value] if value else []
        else:
            values_to_check = [token]

        for value in values_to_check:
            candidate = value.rstrip("/")
            basename = os.path.basename(candidate)

            if not basename or basename in [".", ".."]:
                continue

            extension = os.path.splitext(basename)[1]
            # Existing directories are valid SCP/SFTP targets and do not
            # represent file-extension risk on their own.
            expanded_value = _safe_expand_path(value)
            resolved_value = (
                _safe_realpath(expanded_value) if expanded_value is not None else None
            )
            is_existing_dir = bool(resolved_value and os.path.isdir(resolved_value))
            has_path_markers = any(
                char in value for char in ["/", "\\", "*", "?", "[", "]"]
            ) or value.startswith(("~", "."))
            is_simple_bareword = bool(re.fullmatch(r"[A-Za-z0-9_-]+", basename))

            candidates.append(
                {
                    "extension": extension if extension else "<none>",
                    "explicit_path_like": bool(extension) or has_path_markers,
                    "simple_bareword": is_simple_bareword and not has_path_markers,
                    "is_existing_dir": is_existing_dir,
                }
            )

    has_explicit_path_like = any(item["explicit_path_like"] for item in candidates)
    disallowed_extensions = []
    for item in candidates:
        # If explicit path-like operands are present, treat lone bare words as
        # likely literals/patterns rather than filenames.
        if has_explicit_path_like and item["simple_bareword"]:
            continue
        if item["is_existing_dir"]:
            continue
        extension = item["extension"]
        if extension not in allowed_extensions and extension not in disallowed_extensions:
            disallowed_extensions.append(extension)

    if disallowed_extensions:
        return False, disallowed_extensions
    return True, None
