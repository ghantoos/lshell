![PyPI - Version](https://img.shields.io/pypi/v/limited-shell?link=https%3A%2F%2Fpypi.org%2Fproject%2Flimited-shell%2F)
![PyPI - Downloads](https://img.shields.io/pypi/dm/limited-shell)
![GitHub Actions Workflow Status](https://img.shields.io/github/actions/workflow/status/ghantoos/lshell/lshell-tests.yml?label=tests&link=https%3A%2F%2Fgithub.com%2Fghantoos%2Flshell%2Factions%2Fworkflows%2Flshell-tests.yml)

# lshell

`lshell` is a Python-based restricted shell that limits users to a defined set of commands, enforces path and SSH transfer controls (`scp`, `sftp`, `rsync`, ...), logs user activity, supports session/time restrictions, and more.

PyPI project page: https://pypi.org/project/limited-shell/

## Installation

Supported Python versions: `3.10`, `3.11`, `3.12`, `3.13`, `3.14` (minimum `3.10`).

Install from PyPI:

```bash
pip install limited-shell
```

`lshell --help` shows which configuration file lshell reads. If this file does not exist, copy the one that `pip` installed, usually `/usr/local/etc/lshell.conf`.

Upgrading with `pip` replaces the `lshell.conf` that it installed, usually `/usr/local/etc/lshell.conf`, including your changes. `lshell --help` shows which file lshell reads: if it is this one, make a copy before you upgrade.

Upgrading from 0.11 changes how commands run: read "Breaking changes" and "Before upgrading" in [CHANGELOG.md](CHANGELOG.md) first. `lshell policy-show` checks a configuration without starting a session.

Prepare system resources (run as root once per host):

```bash
lshell setup-system --group lshell --log-dir /var/log/lshell --owner root --mode 3770
```

Build/install from source:

```bash
python3 -m pip install build --user
python3 -m build
pip install . --break-system-packages
```

Uninstall:

```bash
pip uninstall limited-shell
```

## Branch and release workflow

- `main`: stable release branch. Every final version is released from this branch (for example `1.2.3`).
- `pre-release`: integration branch for tested features before release. A release candidate (for example `1.2.4rc1`) is published when the version changes on this branch.
- After each release, merge `main` back into `pre-release`.
- PyPI publishing uses one project ([limited-shell](https://pypi.org/project/limited-shell/)) and accepts both stable and `rc` versions.
- CI (`lshell-tests`) runs on pushes and PRs targeting both `main` and `pre-release`.

To release a version, run one of these commands on `main`. The number is counted from the last release:

```mermaid
flowchart LR
  L(["Last release<br/>0.11.1"])
  L -->|"just release-minor"| A["0.11.2<br/>fixes only"]
  L -->|"just release"| N["0.12.0<br/>new features"]
  L -->|"just release-major"| C["1.0.0<br/>a major change"]
  classDef main fill:#0b5d4d,stroke:#0b5d4d,color:#ffffff
  class A,N,C main
```

Each step is described in [RELEASING.md](https://github.com/ghantoos/lshell/blob/main/RELEASING.md).

## Quick start

Run `lshell` with an explicit config:

```bash
lshell --config /path/to/lshell.conf
```

Default config location:

- Linux: `/etc/lshell.conf`
- *BSD: `/usr/{pkg,local}/etc/lshell.conf`

Set `lshell` as login shell:

```bash
chsh -s /usr/bin/lshell user_name
```

For automated setup (including `/etc/shells` registration + user shell assignment):

```bash
lshell setup-system --set-shell-user user_name --add-group-user user_name
```

Generate a hardened scoped include file for a specific group and user directly from CLI flags:

```bash
lshell harden-init \
  --profile sftp-only \
  --group sftpusers \
  --user alice \
  --output /etc/lshell.d/sftp-only.conf
```

If `--output` is omitted, `harden-init` writes to `/etc/lshell.d/<profile>.conf`.

## Policy diagnostics

Explain the effective policy and decision for a command:

```bash
lshell policy-show \
  --config /path/to/lshell.conf \
  --user deploy \
  --group ops \
  --group release \
  --command "sudo systemctl restart nginx"
```

Inside an interactive session:

- `help [<command>]` lists the allowed commands and the built-in ones, or describes a built-in command.
- `lshow [<command...>]` shows the allowed commands, the paths and the limits of the session, or whether a command is allowed.

## Hardened profile generator

`harden-init` ships secure-by-default templates to bootstrap restricted accounts quickly:

- `sftp-only`
- `rsync-backup`
- `deploy-minimal`
- `readonly-support`

Examples:

```bash
# Show available templates
lshell harden-init --list-templates

# Print generated profile to stdout
lshell harden-init --profile readonly-support --stdout

# Validate rendering and sanity checks without writing files
lshell harden-init --profile rsync-backup --dry-run

# Show rationale for security controls
lshell harden-init --profile deploy-minimal --stdout --explain

# Generate scoped sections (no [default] section)
lshell harden-init --profile sftp-only --group sftpusers --user alice --stdout
```

## Configuration

Primary template: [`etc/lshell.conf`](etc/lshell.conf)

Key settings to review:

- `allowed` / `forbidden`, `disabled_builtins`
- `runtime_executor`: how commands run. `shellless`, the default, starts programs directly. `bash_compat` uses bash, for users who need redirections (`>`, `<`) or `$(...)`, and is less strict.
- `path`
- `sudo_commands`
- `overssh`, `scp`, `sftp`, `scp_upload`, `scp_download`
- `allowed_shell_escape`
- `allowed_file_extensions`
- `messages`
- `warning_counter`, `strict`
- `umask`
- runtime containment: `max_sessions_per_user`, `max_background_jobs`, `command_timeout`, `max_processes`

CLI overrides are supported, for example:

```bash
lshell --config /path/to/lshell.conf --log /var/log/lshell --umask 0077
```

### Runtime containment limits

Runtime limits are optional and disabled by default when set to `0`.

```ini
max_sessions_per_user : 2
max_background_jobs   : 4
command_timeout       : 30
max_processes         : 64
```

Operational notes:

- `max_sessions_per_user` is tracked with lock-protected session records; stale entries are cleaned automatically.
- `max_background_jobs` denies new `&` jobs, and ignores Ctrl+Z, once the configured active count is reached.
- `command_timeout` enforces a per-command wall-clock timeout (foreground, background and stopped commands).
- `max_processes` is applied via POSIX `RLIMIT_NPROC` on spawned command processes.
- Best practice: keep `command_timeout` enabled whenever `max_processes` is strict (especially `1`).

### Best practices

- Prefer an explicit `allowed` allow-list instead of `'all'`.
- `path` checks the paths given to a command, not the files a command opens by itself. Avoid commands that take file names from a script or a list (`sed`, `awk`, `xargs`) or follow links recursively (`grep -R`) for path-restricted users, and rely on file permissions for sensitive files.
- Keep `sudo_commands` short too. `sudo` removes the noexec library, so a pager or an editor listed there can run any program as root. Use the `NOEXEC:` tag in sudoers for such commands.
- Keep `allowed_shell_escape` short and audit every entry. Never add tools that execute arbitrary commands (for example `find`, `vim`, `xargs`).
- Use `allowed_file_extensions` when users are expected to work with a known set of file types.
- Keep `warning_counter` enabled (avoid `-1` unless you intentionally want warning-only behavior).
- Use `policy-show` during reviews to validate effective policy before assigning it to users.
- `lshell` trusts the environment that the login gives it. If `/etc/pam.d/sshd` has `user_readenv=1`, which is the default on Ubuntu 24.04, users choose variables in `~/.pam_environment` before `lshell` starts. Remove this option, and do not use `PermitUserEnvironment` in `sshd_config`.
- For pip installs, do not rely on installation side effects for system setup. Use `lshell setup-system` (or distro package post-install hooks) to create groups, `/var/log/lshell`, and login-shell registration.

### Section model and precedence

Supported section types:

- `[global]` for global lshell settings
- `[default]` for all users
- `[username]` or `[user:username]` for a specific user
- `[grp:groupname]` for a UNIX group

Precedence order:

1. User section
2. Group section
3. Default section

When several group sections apply to a user, the primary group has the highest
priority, then the group with the lowest number.

### Example configuration

For users `foo` and `bar` in UNIX group `users`:

```ini
# CONFIGURATION START
[global]
logpath         : /var/log/lshell/
loglevel        : 2

[default]
allowed         : ['ls','pwd']
forbidden       : [';', '&', '|']
warning_counter : 2
timer           : 0
path            : ['/etc', '/usr']
env_path        : '/sbin:/usr/foo'
scp             : 1
sftp            : 1
overssh         : ['rsync','ls']
aliases         : {'ls':'ls --color=auto','ll':'ls -l'}

[grp:users]
warning_counter : 5
overssh         : - ['ls']

[foo]
allowed         : 'all' - ['su']
path            : ['/var', '/usr'] - ['/usr/local']
home_path       : '/home/users'

[bar]
allowed         : + ['ping'] - ['pwd']
path            : - ['/usr/local']
strict          : 1
scpforce        : '/home/bar/uploads/'
# CONFIGURATION END
```

For full option details, use:

- `man lshell`
- `man ./man/lshell.1`

## Testing

Run test services directly:

```bash
docker compose up ubuntu_tests debian_tests fedora_tests
```

Run full validation:

```bash
just test-all
```

Run only SSH end-to-end checks:

```bash
just test-ssh-e2e
```

They use real `ssh`, `scp`, `sftp`, `rsync` and `git` clients, and type in real terminals. The scenarios are in `test/e2e/`: hundreds of ordinary command lines that must give the same result as in bash, the keyboard (completion, history, Ctrl+C, jobs), programs such as `vim`, `less`, `top` and `sudo`, remote commands, transfers, git, the options of `lshell.conf`, and whole accounts.

Run them on several systems, with the long tests (they also run every week):

```bash
just test-ssh-e2e-long
just test-ssh-e2e-long debian:12
```

### Justfile usage

List commands:

```bash
just --list
```

Run distro-specific tests:

```bash
just test-debian
just test-ubuntu
just test-fedora
```

Build and test the Debian and RPM packages:

```bash
just pkg-deb-build
just pkg-deb-upgrade-test
just pkg-rpm-build
just pkg-rpm-upgrade-test
```

Run sample configs interactively:

```bash
just sample-list
just sample-ubuntu 01_baseline_allowlist.conf
```

### Fuzzing parser/policy checks

Run Atheris fuzzing in Debian Docker (dependencies installed in-container):

```bash
just test-fuzz-security-parser 20000
```

Optional local run (if you want to fuzz outside Docker):

```bash
python3 --version  # should be >= 3.10
pip install -r requirements-fuzz.txt
python3 fuzz/fuzz_parser_policy.py -runs=20000
```

## Contributing

Open an issue or pull request: https://github.com/ghantoos/lshell/issues
