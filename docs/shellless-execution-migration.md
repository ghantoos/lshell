# Shellless Execution Migration

This change removes implicit runtime `shell -c` execution and introduces an explicit
runtime executor mode switch:

- `runtime_executor=shellless` (default, hardened/fail-closed)
- `runtime_executor=bash_compat` (explicit compatibility opt-in)

## Compatibility Matrix

| Feature | Policy/Parser Handling | `shellless` Runtime | `bash_compat` Runtime | Notes |
| --- | --- | --- | --- | --- |
| Quoting (`'...'`, `"..."`, escapes) | Parsed by `shlex` and engine splitters | Supported | Supported | Quoting is parsed by lshell in shellless; delegated to bash in compat mode. |
| Variable expansion (`$VAR`, `${...}` subset) | Authorized through expansion inspector checks | Supported for lshell-supported forms via `expand_vars_quoted` | Supported by bash | Unsupported/unsafe forms remain fail-closed in policy path. |
| Globbing (`*`, `?`, `[]`), `{a,b}` lists and `{1..3}` ranges | Path ACL checks expand wildcard/brace forms for authorization | Supported in arguments when unquoted; matches are re-checked against path and file-extension policy | Bash globbing semantics | Not expanded in `shellless`: the command word, `sudo`/`su` arguments, and `[[:class:]]` patterns other than `alnum`, `alpha`, `digit`, `lower`, `upper` and `xdigit` (ASCII only). |
| Tilde (`~`, `~user`) | Expanded for path ACL checks | Supported at the start of an unquoted argument, and in the value of `NAME=value` words | Supported by bash | Not expanded for `sudo`/`su` arguments in `shellless`. |
| Scripts without a `#!` line | Allowed command check applies | Rejected with exit code 126 | Run by bash | Add an interpreter line to the script. |
| Pipelines (`|`) | Parsed by canonical engine | Supported via explicit `Popen` pipe wiring | Supported via bash parser/executor | Runtime containment still applies per execution mode constraints. |
| `&&`, `||`, `;`, `&` | Canonical engine sequencing/branching logic | Supported | Supported |  |
| Command substitution (`$(...)`, `` `...` ``) | Nested commands still recursively authorized (allowlist/path) | Unsupported at runtime (fail-closed) | Allowed (historic behavior) | |
| Process substitution (`<(...)`, `>(...)`) | Nested commands still recursively authorized (allowlist/path) | Unsupported at runtime (fail-closed) | Allowed (historic behavior) | |
| Redirections (`>`, `<`, `>>`, `2>&1`, here-doc/here-string forms) | Existing checks continue to classify malformed forms | Unsupported at runtime (fail-closed) | Supported by bash syntax, still subject to policy checks | Forbidden-character config can still block metacharacters. |

### Runtime Executor Matrix

| `runtime_executor` | Effective behavior |
| --- | --- |
| `shellless` | Hardened mode: command/process substitution denied at runtime. |
| `bash_compat` | Compatibility mode: command/process substitution allowed (historic behavior). |

### Shell builtins

Commands that only exist inside bash are no longer available, in both modes, even
when listed in `allowed`: for example `eval`, `exec`, `set` and `wait`. lshell provides
`umask` (display only), `unset` and `unalias` itself when they are allowed.

`help`, `history`, `jobs` and `lshow` can start a pipeline, as in `history | grep ssh`.

## Security Outcome

- Default mode (`shellless`) keeps fail-closed behavior with no external shell parser.
- `bash_compat` uses only trusted absolute bash candidates (`/bin/bash`, `/usr/bin/bash`, etc.); no PATH-based interpreter lookup is used.
- Nested allowlist/path checks for commands inside substitutions remain enforced before execution.
- Environment hardening remains in place for both modes: `BASH_ENV`, `ENV`, and `BASH_FUNC_*` are stripped from child envs.
- `sudo_noexec` probe remains shellless and uses a trusted absolute `true` binary.

## Known Compatibility Tradeoffs

1. `bash_compat` is a compatibility mode and broadens runtime shell semantics versus `shellless`.
2. In `shellless`, shell-only forms (substitution/redirection) are denied explicitly, and scripts need a `#!` line.
3. In `bash_compat`, runtime containment limits such as pipeline-stage counting apply to the outer bash process, not each shell-internal stage.
4. Commands that use `sudo` or `su`, including in pipelines and substitutions, always follow the `shellless` rules, even in `bash_compat`.
