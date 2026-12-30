"""Canonical policy authorizer shared by runtime and diagnostics."""

import os
import re
from typing import NamedTuple

from lshell import sec
from lshell import utils
from lshell import variables
from lshell import word_expansion
from lshell.config import schema
from lshell.engine import normalizer
from lshell.engine import parser as engine_parser
from lshell.engine import reasons


class AuthorizationDecision(NamedTuple):
    """Authorization result for one canonical AST."""

    allowed: bool
    reason: reasons.Reason
    ast: object


def _deny(code, ast, **details):
    return AuthorizationDecision(False, reasons.make_reason(code, **details), ast)


def _allow(ast, reason_text="allowed by final policy"):
    return AuthorizationDecision(
        True, reasons.make_reason(reasons.ALLOWED, reason=reason_text), ast
    )


def _allowed_commands(policy, ssh=False):
    if ssh:
        return set(policy.get("overssh", []))
    return set(policy.get("allowed", []))


def _is_path_allowed(policy, candidate):
    path_acl = policy.get("path", ["", ""])
    allow = path_acl[0] if len(path_acl) > 0 else ""
    deny = path_acl[1] if len(path_acl) > 1 else ""
    allowed_roots = sec._split_path_acl_entries(allow)
    denied_roots = sec._split_path_acl_entries(deny)
    return sec._is_path_allowed(candidate, allowed_roots, denied_roots)


def _first_path_violation(line, policy, check_current_dir=False, lone_path=True):
    path_tokens = sec._path_tokens_from_line(line, lone_path)

    for item in path_tokens:
        candidates = sec.expand_shell_wildcards(item)
        if not candidates:
            return item

        for candidate in candidates:
            if not _is_path_allowed(policy, candidate):
                return sec._format_path_for_message(candidate)

    if check_current_dir:
        current_dir = os.path.realpath(os.getcwd())
        if not _is_path_allowed(policy, current_dir):
            return sec._format_path_for_message(current_dir)

    return None


def _forbidden_char_violation(line, policy):
    for item in policy.get("forbidden", []):
        if item in ["&", "|"]:
            escaped_item = re.escape(item)
            if re.search(rf"(?<!{escaped_item}){escaped_item}(?!{escaped_item})", line):
                return item
        elif item in line:
            return item
    return None


def forbidden_chars_decision(line, policy, ast=None):
    """Return a denial decision if forbidden-char policy is violated."""
    token = _forbidden_char_violation(line, policy)
    if token is None:
        return None
    return AuthorizationDecision(
        False,
        reasons.make_reason(reasons.FORBIDDEN_CHARACTER, token=token, line=line),
        ast,
    )


def _authorize_nested(inner_line, policy, mode, ssh, depth):
    return authorize_line(
        inner_line,
        policy,
        mode=mode,
        ssh=ssh,
        check_current_dir=False,
        depth=depth + 1,
    )


def _quoted_literals_without_assignment(line):
    """Mirror sec.check_secure quoted-literal parsing to avoid policy drift."""
    return sec._quoted_literals_without_assignment(line)


def authorize(
    canonical_ast, policy, mode="runtime", ssh=False, check_current_dir=None, depth=0
):
    """Authorize a canonical AST using one unified rule path."""
    if check_current_dir is None:
        check_current_dir = mode == "runtime"

    if depth > sec.MAX_EXPANSION_RECURSION:
        return _deny(
            reasons.UNKNOWN_SYNTAX,
            canonical_ast,
            command=canonical_ast.line,
            line=canonical_ast.line,
        )

    if canonical_ast.parse_error:
        return _deny(
            reasons.UNKNOWN_SYNTAX,
            canonical_ast,
            command=canonical_ast.line,
            line=canonical_ast.line,
        )

    oline = canonical_ast.line
    line = oline.strip()

    for item in _quoted_literals_without_assignment(line):
        if os.path.exists(item):
            violation = _first_path_violation(item, policy, check_current_dir=False)
            if violation:
                return _deny(
                    reasons.FORBIDDEN_PATH,
                    canonical_ast,
                    path=violation,
                    line=oline,
                )

    if re.findall(r"[\x00-\x1F\x7F]", oline):
        return _deny(
            reasons.FORBIDDEN_CONTROL_CHAR,
            canonical_ast,
            line=oline,
        )

    forbidden_item = _forbidden_char_violation(line, policy)
    if forbidden_item is not None:
        return _deny(
            reasons.FORBIDDEN_CHARACTER,
            canonical_ast,
            token=forbidden_item,
            line=oline,
        )

    expansion_inspection = sec.inspect_shell_expansions(line)
    if expansion_inspection.malformed:
        rejected = sec.rejected_syntax_reason(line)
        return _deny(
            reasons.UNKNOWN_SYNTAX,
            canonical_ast,
            command=f"unsupported shell syntax: {rejected}" if rejected else oline,
            line=oline,
        )

    for variable_text in expansion_inspection.parameter_path_probes:
        violation = _first_path_violation(
            variable_text, policy, check_current_dir=False
        )
        if violation:
            return _deny(
                reasons.FORBIDDEN_PATH,
                canonical_ast,
                path=violation,
                line=oline,
            )

    for expansion in expansion_inspection.executable_expansions:
        inner = expansion.body
        if expansion.kind in {"command_substitution", "process_substitution"}:
            violation = _first_path_violation(inner, policy, lone_path=False)
            if violation:
                return _deny(
                    reasons.FORBIDDEN_PATH,
                    canonical_ast,
                    path=violation,
                    line=oline,
                )

        nested_decision = _authorize_nested(inner, policy, mode, ssh, depth)
        if not nested_decision.allowed:
            return nested_decision

    allowed_commands = _allowed_commands(policy, ssh=ssh)

    for command_node in canonical_ast.commands:
        command = command_node.executable
        command_args_list = list(command_node.args)
        full_command = command_node.full_command

        if command == "sudo" and command_args_list:
            if command_args_list[0] == "-u":
                if len(command_args_list) < 3:
                    return _deny(
                        reasons.FORBIDDEN_SUDO_COMMAND,
                        canonical_ast,
                        command="",
                        line=oline,
                        missing_target=True,
                    )
                sudocmd = command_args_list[2]
            else:
                sudocmd = command_args_list[0]

            if not utils.is_command_name_listed(
                sudocmd, policy.get("sudo_commands", [])
            ):
                return _deny(
                    reasons.FORBIDDEN_SUDO_COMMAND,
                    canonical_ast,
                    command=sudocmd,
                    line=oline,
                    missing_target=False,
                )

        if not command and full_command:
            # Only a redirection: no allowed command would read or write the file.
            return _deny(
                reasons.UNKNOWN_SYNTAX, canonical_ast, command=full_command, line=oline
            )

        if command and not utils._is_allowed_command(
            command, full_command, {"allowed": allowed_commands}
        ):
            # The command itself can be allowed, but only with other arguments.
            other_arguments = any(
                str(entry).startswith(f"{command} ") for entry in allowed_commands
            )
            not_allowed = full_command if other_arguments else command
            if policy.get("strict"):
                return _deny(
                    reasons.FORBIDDEN_COMMAND,
                    canonical_ast,
                    command=command,
                    line=oline,
                    not_allowed=not_allowed,
                )
            return _deny(
                reasons.UNKNOWN_SYNTAX,
                canonical_ast,
                command=full_command,
                line=oline,
                not_allowed=not_allowed,
            )

        allowed_extensions = policy.get("allowed_file_extensions")
        if allowed_extensions and sec.should_enforce_file_extensions(command):
            check_extensions, disallowed_extensions = sec.check_allowed_file_extensions(
                full_command, allowed_extensions
            )
            if check_extensions is False:
                return _deny(
                    reasons.FORBIDDEN_FILE_EXTENSION,
                    canonical_ast,
                    disallowed_extensions=disallowed_extensions,
                    full_command=full_command,
                    line=oline,
                )

    violation = _first_path_violation(
        oline,
        policy,
        check_current_dir=bool(check_current_dir),
        lone_path=False,
    )
    if violation:
        return _deny(
            reasons.FORBIDDEN_PATH,
            canonical_ast,
            path=violation,
            line=oline,
        )

    return _allow(canonical_ast)


def authorize_line(
    line,
    policy,
    mode="runtime",
    ssh=False,
    check_current_dir=None,
    depth=0,
):
    """Convenience helper: parse -> normalize -> authorize."""
    parsed = engine_parser.parse(line)
    canonical = normalizer.normalize(parsed)
    return authorize(
        canonical,
        policy,
        mode=mode,
        ssh=ssh,
        check_current_dir=check_current_dir,
        depth=depth,
    )


def _forbidden_assignment(line):
    """Return a variable that line sets and users cannot, also inside substitutions."""
    for part in utils.split_commands(line):
        executable, _argument, words, assignments = utils._parse_command(part)
        names = [name for name, _value in assignments or []]
        if executable == "export":
            names += [word.split("=", 1)[0] for word in words if "=" in word]
        for name in names:
            if variables.is_forbidden_environment_variable(name):
                return name
    for expansion in sec.inspect_shell_expansions(line).executable_expansions:
        name = _forbidden_assignment(expansion.body)
        if name:
            return name
    return None


def _pipelines(sequence):
    """Group the stages of each pipeline."""
    pipelines = [[]]
    for item in sequence:
        if item in ("&&", "||", ";", "&"):
            pipelines.append([])
        elif item != "|":
            pipelines[-1].append(item)
    return [pipeline for pipeline in pipelines if pipeline]


def _stage_denial(stage, policy, shellless, ast):
    """Return why the executor would refuse one pipeline stage, or None."""
    if shellless:
        unsupported = utils.unsupported_parameter_reason(
            stage
        ) or utils.unsupported_runtime_syntax_reason(stage)
        if unsupported:
            return _deny(
                reasons.UNKNOWN_SYNTAX,
                ast,
                command=f"unsupported shell syntax: {unsupported}",
                line=ast.line,
            )
    try:
        expanded = word_expansion.expand_stage(stage)
    except sec.BraceExpansionLimit as exception:
        return _deny(reasons.UNKNOWN_SYNTAX, ast, explanation=str(exception))
    if shellless and expanded:
        violation = word_expansion.policy_violation(expanded, policy)
        if violation:
            kind, _item = violation
            return _deny(reasons.UNKNOWN_SYNTAX, ast, explanation=f"forbidden {kind}")
    return None


def execution_denial(canonical_ast, policy):
    """Return why the executor would refuse an authorized command line, or None.

    For diagnostics: it runs nothing, and sessions make these checks while they run.
    """
    variable = _forbidden_assignment(canonical_ast.line)
    if variable:
        return _deny(
            reasons.FORBIDDEN_ENV_ASSIGNMENT,
            canonical_ast,
            variable=variable,
            line=canonical_ast.line,
        )

    bash_compat = policy.get("runtime_executor") == schema.RUNTIME_EXECUTOR_BASH_COMPAT
    for pipeline in _pipelines(canonical_ast.sequence):
        # sudo and su always follow the shellless rules.
        shellless = not bash_compat or utils._runs_sudo(" | ".join(pipeline))
        for stage in pipeline:
            denial = _stage_denial(stage, policy, shellless, canonical_ast)
            if denial:
                return denial
    return None


__all__ = [
    "AuthorizationDecision",
    "authorize",
    "authorize_line",
    "execution_denial",
    "forbidden_chars_decision",
]
