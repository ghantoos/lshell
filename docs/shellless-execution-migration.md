# Shellless Execution Migration

This change removes implicit runtime `shell -c` execution and introduces an explicit
runtime executor mode switch:

- `runtime_executor=shellless` (default, hardened/fail-closed)
- `runtime_executor=bash_compat` (explicit compatibility opt-in)

## Compatibility Matrix

| Feature | Policy/Parser Handling | `shellless` Runtime | `bash_compat` Runtime | Notes |
| --- | --- | --- | --- | --- |
| Quoting (`'...'`, `"..."`, escapes) | Parsed by `shlex` and engine splitters | Supported | Supported | Quoting is parsed by lshell in shellless; delegated to bash in compat mode. |
| Variable expansion (`$VAR`, `${...}` subset) | Authorized through expansion inspector checks | Supported for lshell-supported forms | Supported; bash expands the forms lshell does not | Unsupported/unsafe forms remain fail-closed in policy path. |
| Globbing (`*`, `?`, `[]`), `{a,b}` lists and `{1..3}` ranges | Path ACL checks expand wildcard/brace forms for authorization | Supported in arguments when unquoted; matches are re-checked against path and file-extension policy | Same as `shellless` | At most 256 words per argument. Not expanded: the command word, `sudo`/`su` arguments, and `[[:class:]]` patterns other than `alnum`, `alpha`, `digit`, `lower`, `upper` and `xdigit` (ASCII only). |
| Tilde (`~`, `~user`) | Expanded for path ACL checks | Supported at the start of an unquoted argument, and in the value of `NAME=value` words | Same as `shellless` | Not expanded: `sudo`/`su` arguments, `~+` and `~-`. |
| Scripts without a `#!` line | Allowed command check applies | Rejected with exit code 126 | Run by bash | Add an interpreter line to the script. |
| Pipelines (`|`) | Parsed by canonical engine | Supported via explicit `Popen` pipe wiring | Supported via bash parser/executor | Runtime containment still applies per execution mode constraints. |
| `&&`, `||`, `;`, `&` | Canonical engine sequencing/branching logic | Supported | Supported |  |
| Command substitution (`$(...)`, `` `...` ``) | Nested commands still recursively authorized (allowlist/path) | Unsupported at runtime (fail-closed) | Allowed (historic behavior) | |
| Process substitution (`<(...)`, `>(...)`) | Nested commands still recursively authorized (allowlist/path) | Unsupported at runtime (fail-closed) | Allowed (historic behavior) | |
| Redirections (`>`, `<`, `>>`, `2>&1`) | Existing checks continue to classify malformed forms | Unsupported at runtime (fail-closed) | Supported by bash; targets are checked against the path policy, except `/dev/null`, `/dev/stdout` and `/dev/stderr` | Here-documents (`<<`) and here-strings (`<<<`) are always refused. Forbidden-character config can still block metacharacters. |

### Runtime Executor Matrix

| `runtime_executor` | Effective behavior |
| --- | --- |
| `shellless` | Hardened mode: command/process substitution denied at runtime. |
| `bash_compat` | Compatibility mode: command/process substitution allowed (historic behavior). |

### How `bash_compat` checks expanded words

Every word is expanded before the command starts, and the result is checked against
the path and file-extension policies. Bash then only receives literal words, so it
cannot turn an accepted word into another path or another command. As a consequence:

- Substitutions used as arguments run before the command that uses them, even in a
  pipeline or in a background job. After the first `|`, they cannot read the output
  of the previous command.
- Inside a substitution, a nested substitution is rejected after `;`, `&`, `&&` or `||`,
  because bash might not run it. `cd`, `export`, `jobs`, `source` and `unset` are
  rejected too.
- Variables that users cannot set, such as `PATH`, cannot be set in a substitution or a
  pipeline either.
- `$[...]` is rejected. Use `$((...))`.
- `$((...))` accepts numbers, variable names and operators, but no array subscripts. An
  assignment inside it, such as `$((N++))`, does not change the variable.

### Shell builtins

Commands that only exist inside bash are no longer available, in both modes, even
when listed in `allowed`: for example `eval`, `exec`, `set` and `wait`. lshell provides
`umask` (display only), `unset` and `unalias` itself when they are allowed.
In `bash_compat`, an allowed name runs the program with that name, not the builtin.

`help`, `history`, `jobs` and `lshow` can start a pipeline, as in `history | grep ssh`.

### Login scripts

`login_script` follows the rules of a typed command, in both modes. The script must be
listed in `allowed`. If it starts other programs, which used to work, list it in
`allowed_shell_escape` instead. Otherwise these programs give "Permission denied".

## Security Outcome

- Default mode (`shellless`) keeps fail-closed behavior with no external shell parser.
- `bash_compat` uses only trusted absolute bash candidates (`/bin/bash`, `/usr/bin/bash`, etc.); no PATH-based interpreter lookup is used.
- Nested allowlist/path checks for commands inside substitutions remain enforced before execution.
- Environment hardening remains in place for both modes: `BASH_ENV`, `ENV`, and `BASH_FUNC_*` are stripped from child envs.
- `sudo_noexec` probe remains shellless and uses a trusted absolute `true` binary.

## Known Compatibility Tradeoffs

1. `bash_compat` is a compatibility mode and broadens runtime shell semantics versus `shellless`.
2. In `shellless`, shell-only forms (substitution/redirection) are denied explicitly, and scripts need a `#!` line.
3. A command line has at most 32,768 characters in both executors. Longer ones are refused.
4. In `bash_compat`, runtime containment limits such as pipeline-stage counting apply to the outer bash process, not each shell-internal stage.
5. Commands that use `sudo` or `su`, including in pipelines and substitutions, always follow the `shellless` rules, even in `bash_compat`.
