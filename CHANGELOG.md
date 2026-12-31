# LSHELL - Limited Shell - CHANGELOG

Contact: [ghantoos@ghantoos.org](mailto:ghantoos@ghantoos.org)  
[https://github.com/ghantoos/lshell](https://github.com/ghantoos/lshell)

### v1.0.0 (UNRELEASED)
`lshell` no longer needs bash to run commands: it starts the programs itself, so what it checks is what runs. This version includes 0.11.4.

- **Commands:** they run without bash by default. `runtime_executor : bash_compat` brings bash back, but is less strict.
- **`lshow`:** users can see their policy, and check whether a command is allowed. It replaces `policy-show`, `policy-path`, `policy-sudo`, `lpath` and `lsudo` in sessions.
- **Built-in commands:** `disabled_builtins` turns off the ones you do not want, and `help COMMAND` describes them.
- **Configuration:** each mistake gives one clear line, and unknown options are reported. `policy-show` also warns when the noexec library is missing.
- **Scripts:** `.lsh` scripts accept arguments, and commands on several lines.
- **Limits:** `command_timeout` and `max_background_jobs` also apply to commands stopped with Ctrl+Z. With `max_sessions_per_user`, a user can no longer keep another from logging in.
- **WinSCP:** `winscp : 1` works with the WinSCP client in SCP mode.
- **Git over SSH:** `git-upload-pack` and `git-receive-pack` only accept the path of a repository, which is what git clients send. `path` also applies when it starts with `~`.
- **`harden-init`:** `--user` and `--group` warn about options of `[default]` that still apply.

**Breaking changes**

- **Commands:** `>`, `<`, `$(...)` and backquotes are refused by default, even if `forbidden` does not list them. If your users need them, set `runtime_executor : bash_compat`.
- **Bash syntax:** commands such as `eval` and `exec`, and forms such as `${NAME%...}`, are always refused.
- **Scripts:** they need a first line such as `#!/bin/sh`.
- **Exit status:** sessions return the status of their last command instead of 0.
- **`policy_commands`:** removed. Delete it from command lines, or `lshell` does not start. To hide `lshow` from users, set `disabled_builtins : ['lshow']`.
- **Groups:** when several groups apply, the primary group wins.
- **User name and home:** they come from the system account, not from `LOGNAME` and `HOME`. To use another home, set `home_path`.
- **`include_dir`:** only the files that match its pattern are loaded. Users must be able to read them, or their session does not start.
- **Lists:** a comment before `+ [...]` or `- [...]` is refused, because the list after it applied anyway.
- **`allowed_file_extensions`:** it also applies to words such as `if=FILE`.
- **Names with a space:** in `allowed`, write `'"/opt/my tool"'`.
- **Line editing:** the settings come from `/etc/inputrc`. The `~/.inputrc` of users is no longer read.
- **Output:** `help` and `policy-show --json` have a new format.
- **Python:** 3.10 or newer is required.

**Before upgrading**

- Check your accounts with `lshell policy-show --user NAME`. If you skipped 0.11.2, 0.11.3 or 0.11.4, read their sections too.
- With `pip`, save a copy of your `lshell.conf`: upgrading replaces the one that `pip` installed.
- With the RPM, the configuration is now in `/etc`. Copy your changes from `/usr/etc/lshell.conf.rpmsave`.

### v0.11.4 31/12/2026
- **Terminal:** `ssh` and other programs can ask for a password, and Ctrl+C and Ctrl+Z work in programs such as `less`, `vim` and `python3`. Commands end when the connection is lost, and pipes after `sudo` work.
- **Command line:** `echo "it's"` no longer waits for another line, and `!ls` no longer ends the session. `$?` and `$PWD` have the right value, and Tab quotes names that have spaces. Text in quotes can have several lines, for example in `git commit -m`, and variables can contain spaces and quotes.
- **Sessions:** the history is kept when the connection is lost, `logout` and `clear` work, `exit` does not stop what `nohup` started, and removing the current directory no longer ends the session. Thank you @yaserdashti for reporting the last one (#287).
- **Configuration:** a mistake in the file no longer ends open sessions, which keep their policy meanwhile. `warning_counter : -1` only warns, as documented.
- **`[user:NAME]` sections:** sessions ignored them, although `harden-init --user` writes them. They now apply.
- **`harden-init`:** the `deploy-minimal` profile accepts names without an extension, such as directories. Existing configurations are not modified: add `'<none>'` to `allowed_file_extensions`.

**Before upgrading**

- If your configuration has `[user:NAME]` sections, check these accounts with `lshell policy-show --user NAME`.

### v0.11.3 30/12/2026
A security release, recommended for everyone.

- **Commands:** the policy is checked on the commands and arguments that bash really runs, including inside `$(...)` and after `sudo`.
- **Environment:** users can no longer set variables that make programs load other code or files, such as those of git, Perl and OpenSSL.
- **`path`:** wildcards leave out the symbolic links that do not belong to root.
- **Logs and sessions:** each user has a private log file and private session records.
- **Python:** `lshell` ignores the Python files and settings of the user, and always reads commands as UTF-8.
- **`harden-init`:** the `deploy-minimal` profile no longer allows `git`. Existing configurations are not modified.

**Before upgrading**

- If your users need one of the refused variables, set it with `env_vars`.
- If you need a directory behind one of these links, add it to `path` by name.
- If you created the log directory yourself, run `chmod 3770 /var/log/lshell`.
- Some rare bash syntax, such as `(ls)` or `declare`, is now refused.

### v0.11.2 29/12/2026
- Security: The `sudo_noexec.so` protection was always disabled in 0.11.0 and 0.11.1, so allowed commands such as `vim` could run any program. It works again. Thank you Dickson Wu (@DicksonWu654, SEAL & CertiK) for your help on this issue.
- Breaking: As before 0.11.0, allowed commands that run other programs (git over SSH, `tar czf`, `xargs`, `env`, scripts) fail with "Permission denied" unless they are listed in `allowed_shell_escape`. For git over SSH, list `git-upload-pack` and `git-receive-pack`.
- Security: Users allowed to run `scp` or `rsync` could use their options to run other programs as their own account, bypassing lshell's restrictions. Over SSH, only the commands sent by transfer clients are now accepted (`scp -t`, `scp -f`, `rsync --server`), with or without a terminal. Thank you Dickson Wu for reporting this.
- Security: Over SSH, `rsync` only accepts the options that its clients send. `-s` (`--secluded-args`, `--protect-args`) is refused, because it hides the other arguments from `lshell`: users could read and write files outside `path`, or run other programs. Thank you Dickson Wu for reporting this.
- Security: When `path` limits a user, `rsync` can no longer reach other files through links. It is started with `--confine-root`, and `-L`, `-K`, `-k`, `--copy-unsafe-links` and `--temp-dir` are refused. Thank you Dickson Wu for reporting this.
- Security: When `path` limits a user and the `rsync` of the server does not have `--confine-root`, its verbose messages are turned off, because they could show the content of files outside `path`. An `rsync` filter can still show part of such a file, usually its first line: use an `rsync` that has `--confine-root`. Thank you Dickson Wu for reporting this.
- Security: `sudo scp` and `sudo rsync` over SSH follow the same rules as `scp` and `rsync`.
- Security: `scp_upload`, `scp_download` and `scpforce` now apply however the `scp` flags are written. Thank you Mahdi Amirimatin (@amirimatin) for reporting this and proposing a fix (#286).
- Security: The path policy is applied to the arguments that commands really receive, once quotes, variables, `{a,b}` lists, `~` and wildcards are expanded. Files outside `path` could be read or written, even with the default configuration. Words that cannot be predicted, such as `$'...'`, are refused.
- Security: The path policy also covers names of links and directories without a `/`, values of options (`--file=NAME`, `-xzfNAME`) and the files of redirections. Thank you Mahdi Amirimatin for reporting the first one and proposing a fix (#286).
- Security: `LSHELL_ARGS` is no longer read, so users cannot replace the policy of an `lshell` started from their session. Thank you Mahdi Amirimatin for reporting this and proposing a fix (#286).
- Security: Users can no longer set variables that change how `lshell` behaves or runs code, including `HOME`, `USER`, `LOGNAME`, `SHELL`, `SSH_CLIENT` and `PYTHON*`. This applies to assignments, `export`, `source` and `env_vars_files`. Thank you Mahdi Amirimatin for reporting this and proposing a fix (#286).
- Security: In a pipeline, in the background or in a substitution, `jobs`, `source` and the other builtins of `lshell` no longer run the bash builtin with the same name, which could run any command.
- Security: `allowed_shell_escape` only lifts the noexec restriction for the commands it lists, not for the other commands of the same pipeline.
- Security: The history file and the files of `env_vars_files` are ignored when a user replaces them, or a directory above them, by a link that leaves the allowed paths. Links that belong to root still work.
- Security: The sample configuration no longer allows `sudo more`, because `sudo` removes the noexec library and `more` can run other programs. Existing configurations are not modified: remove it from `sudo_commands`, or use the `NOEXEC:` tag in sudoers.
- Security: Control characters are escaped in the text log, so a command can no longer add lines to it.
- Breaking: `$SHELL -c` escapes only work with the default configuration file. Sessions started with another `--config` get `SHELL=/usr/bin/false`.
- Breaking: Other `rsync` commands over SSH, such as `ssh host rsync --version`, must be listed in full in `overssh`.
- Breaking: If your `rsync` client sends `-s`, add `--no-s`.
- Breaking: When `path` limits a user and the `rsync` of the server does not have `--confine-root` (added in 3.5.0), `--files-from`, `--backup-dir`, `--link-dest`, `--copy-dest`, `--compare-dest`, `--no-implied-dirs` and `--no-relative` are refused.
- Hardening: The `rsync-backup` and `deploy-minimal` profiles no longer allow `scp`/`rsync` in login sessions; transfers over SSH are unchanged. Existing configurations are not modified: remove `scp` and `rsync` from `allowed` if login sessions do not need them.
- Hardening: `harden-init` warns when `sudo_noexec.so` is not found.

### v0.11.1 21/03/2026
- Feature: Added `lshell setup-system` to provision logging paths/permissions and user/group wiring for deployments.
- Feature: Added `lshell harden-init` with hardened templates (`sftp-only`, `rsync-backup`, `deploy-minimal`, `readonly-support`) plus `--dry-run`, scoped `[grp:*]`/`[user:*]`, and validation checks.
- Feature: Added configurable handling for `command not found` messages.
- Feature: Hardened CLI env argument parsing for `LSHELL_ARGS`.
- Feature: Added ECS-compatible JSON security audit events via `security_audit_json`.
- Feature: Added runtime containment controls: `max_sessions_per_user`, `max_background_jobs`, `command_timeout`, and `max_processes` (`RLIMIT_NPROC`), and surfaced them in policy diagnostics.
- Feature: Improved shell signal behavior for `Ctrl+C`/interrupt flows and `Ctrl+D` handling when stopped/background jobs exist.
- Package: Added packaged Bash completion support (`etc/bash_completion.d/lshell`).
- Package: Updated DEB/RPM packaging and smoke-test scripts for more stable build/install validation.
- Package: Migrated packaging/build metadata to `pyproject.toml` (PEP 517) and removed `setup.py`.
- Tests: Expanded audit test coverage for structured security events.
- Tests: Added parser fuzzing support (`Atheris`) and expanded security/property-based tests.

### v0.11.0 10/03/2026
- Reworked command parsing with a new `pyparsing`-based parser for more reliable command handling.
- Added policy diagnostics and built-ins: `policy-show`, `policy-path`, and `policy-sudo`.
- Added customizable user-facing messages via the `messages` configuration section.
- Added session `umask` configuration support from `lshell.conf` and CLI overrides.
- Improved `sudo` behavior and command execution handling.
- Improved variable expansion and `source`/`export` handling.
- Improved path ACL and configuration merge behavior (including include-dir/user/group precedence).
- Strengthened `allowed_file_extensions` enforcement.
- Hardened SCP/SFTP behavior and expanded SSH end-to-end test coverage (Docker + Ansible).
- Added extensive new unit, functional, and end-to-end test coverage across parser, policy, security, and SSH/SCP/SFTP flows.

### v0.10.10 25/11/2024
- Added path-only completion with completion from allowed paths.
- Added prompt color support using ANSI codes.

### v0.10.9 19/11/2024
- Fixed SFTP bug that caused connection failure.

### v0.10.8 16/11/2024
- Added background job management with `fg` and `jobs` commands, including support for background execution using `&`.
- Added Docker tests for Debian, Ubuntu, Fedora, and Alpine.

### v0.10.7 06/11/2024
- Added source command
- Added support for `LPS1` and `PS2` similar to bash `PS1` and `PS2`
- Minor test updates and bug fixes

### v0.10.6 30/10/2024
- Updated lexer/parser for handling complex regex and quoted strings.
- Added the ability to restrict file extensions by providing a list of `allowed_file_extensions`.
- Fixed configuration interpretation when using `'all' - ['command']` or similar configuration structures.
- Added more tests.

### v0.10.5 26/10/2024
- Fixed parsing and testing of the over SSH commands. Corrected return codes over SSH.

### v0.10.4 26/10/2024
- Feature: Allow commands with specific parameters, e.g., `telnet localhost`. Adding `telnet localhost` to the `allowed` configuration will not permit the `telnet` command by itself but will only allow the exact match `telnet localhost`.

### v0.10.2 24/10/2024
- Make env_path have precedence over the OS path ($env_path:$PATH)
- Test auto-release via Pypi

### v0.10.1 24/10/2024
- Add the ability to write and execute a lshell script (`#!/usr/bin/lshell`)
- Added Pypi package
- Code cleanup and testing

### v0.10 17/10/2024
- Fixed security issues CVE-2016-6902, CVE-2016-6903
  - [CVE-2016-6902](https://nvd.nist.gov/vuln/detail/CVE-2016-6902)
  - [CVE-2016-6903](https://nvd.nist.gov/vuln/detail/CVE-2016-6903)
- Fixed parser to better support operators like `||` and `&&`
- Added support for `ctrl-z`: lshell no longer runs in the background when `ctrl-z` is used
- Added `env_vars_files` feature: enables adding environment variables in a file and loading it at login
- Improved Python3 compatibility & general code refresh
- Removed the `help_help()` function

### v0.9.18 24/02/2016
- Corrected exit codes of built-in commands
- Added default support for `sudo_noexec.so` in `LD_PRELOAD`. This feature comes with a new variable `allowed_shell_escape` to allow admins to escape the new default behavior. Thank you Luca Berra for this contribution!
- Added Python3 compatibility. Thank you Tristan Cacqueray for your help!
- Added restricted environment variables that cannot be updated by user. Thank you Tristan Cacqueray for this contribution!
- Added `export` command in built-ins
- Added WinSCP support. Thank you @faberge-eggs for this contribution!
- Added tox testing. Thank you Tristan Cacqueray for your contribution!
- Correct logrotate configuration. Thank you Rune Schjellerup Philosof for your patch suggestion.
- Code cleanup (More information in the git commit log)

### v0.9.17 14/08/2015
- Added `include_dir` directive to include split configuration files from a directory.
- Added possibility of using 'all' for sudo commands
- Replaced `os.system` by `subprocess` (python)
- Added support for `sudo -u`
- Corrected shell variable expansion
- Corrected bugs in aliases support
- Fixed timer (idle session)
- Added exit code support
- Fixed wrong group reference for logging
- Replaced Python `os.system` with `subprocess`

### v0.9.16 14/08/2013
- Added support to login script. Thank you Laurent Debacker for the patch.
- Fixed auto-complete failing with "-"
- Fixed bug where forbidden commands still execute if `strict=1`
- Fixed auto-completion complete of forbidden paths 
- Fixed wrong parsing `&`, `|` or `;` characters
- Added `urandom` function definition for python 2.3 compat
- Corrected env variable expansion
- Add support for `cd` command in aliases
- Split `lshellmodule` in multiple files under the `lshell` directory
- Fixed `check_secure` function to ignore quoted text 
- Fixed multiple spaces escaping forbidden filtering
- Fixed log file permissions `644 -> 600`
- Added possibility to override config file option via command-line
- Enabled job control when executing command
- Code cleanup

### v0.9.15.2 08/05/2012
- Corrected mismatch in `aliaskey` variable.

### v0.9.15.1 15/03/2012
- Corrected security bug allowing user to get out of the restricted shell. Thank you bui from NBS System for reporting this grave issue!

### v0.9.15 13/03/2012
- Set the hostname to the "short hostname" in the prompt.
- Corrected traceback when "sudo" command was entered alone. Thank you Kiran Reddy for reporting this.
- Added support for python2.3 as `subprocess` is not included by default.
- Corrected the `strict` behavior when entering a forbidden path.
- Added short path prompt support using the `prompt_short` variable.
- Corrected stacktrace when group did not exist.
- Add support for empty prompt.
- Fixed bugs when using `$()` and ``.
- Corrected strict behavior to apply to forbidden path.
- Added support for wildcard `*` when using `cd`.
- Added support for `cd -` to return to previous directory.
- Updated security issue with non-printable characters permitting user to get out of the limited shell.
- Now lshell automatically reloads its configuration if the configuration file is modified.
- Added possibility to have no "intro" when user logs in (by setting the intro configuration field to "").
- Corrected multiple commands over ssh, and aliases interpretation.
- Added possibility to use wildcards in path definitions.
- Finally corrected the alias replacement loop.

### v0.9.14 27/10/2010
- Corrected `get_aliases` function, as it was looping when aliases were "recursive" (e.g. `ls:ls --color=auto`)
- Added `lsudo` built-in command to list allowed sudo commands.
- Corrected completion function when 2 strings collided (e.g. `ls` and `lsudo`)
- Corrected the README's installation part (adding `--prefix`).
- Added possibility to log via syslog.
- Corrected warning counter (was counting minus 1).
- Added the possibility to disable the counter, and just warn the user (without kicking him).
- Added possibility to configure prompt. Thank you bapt for the patch.
- Added possibility to set environment variables to users. Thank you bapt for the patch.
- Added the `history` built-in function.

### v0.9.13 02/09/2010
- Switched from deprecated `popen2` to `subprocess` to be python2.6 compatible. Thank you Greg Orlowski for the patch.
- Added missing built-in commands when `allowed` list was set to `all`. For example, the `cd` command was then missing.
- Added the `export` built-in function to export shell variables. Thank you Chris for reporting this issue.

### v0.9.12 04/05/2010
- A minor bug was inserted in version 0.9.11 with the sudo command. It has been corrected in this version.

### v0.9.11 27/04/2010
- Corrects traceback when executing a command that had a python homonym (e.g. `print foo` or `set`). (Closes: SF#2969631)
- Corrected completion error when using `~/`. Thanks to Piotr Minkina for reporting this.
- Corrected the `get_aliases` function.
- Corrected interpretation of `~user`. Thank you Adrien Urban for reporting this.
- The `home_path` variable is being deprecated from this version and on. Please use your system's tools to set a user's home directory. It will be completely removed in the next version of lshell.
- Corrected shell variable and wildcards expansions when checking a command. Thank you Adrien Urban for reporting this.
- Added possibility to allow/forbid scp upload/download using `scp_upload` and `scp_download` variables.
- Corrected bug when using the `command=` in openSSH's `authorized_keys`. lshell now takes into account the `SSH_ORIGINAL_COMMAND` environment variable. Thank you Jason Heiss for reporting this.
- Corrected traceback when aliases is not defined in configuration, and command is sent over SSH. Thank you Jason Heiss for reporting this.

### v0.9.10 08/03/2010
- Corrected minor bug in the aliases function that appeared in the previous version. Thank you Piotr Minkina for reporting this.

### v0.9.9 07/03/2010
- Added the possibility to configure introduction prompt.
- Replaced "joker" by "warnings" (more elegant)
- Possibility of limiting the history file size.
- Added `lpath` built-in command to list allowed and denied path. Thanks to Adrien Urban.
- Corrected bug when using `~` was not parsed as "home directory" when used in a command other than `cd`. Thank you Adrien Urban for finding this.
- Corrected minor typo when warning for a forbidden path.
- If `$(foo)` is present in the line, check if `foo` is allowed before executing the line. Thank you Adrien Urban for pointing this out!
- Added the possibility to list commands allowed to be executed using sudo. The new configuration field is `sudo_commands`.
- Added the `clear(1)` command as a built-in command.
- Added `$(` and `${` in the forbidden list by default in the configuration file.
- Now check the content of curly braces with variables `${}`. Thank you Adrien Urban for reporting this.
- Added possibility to set history file name using `history_file` in the configuration file.
- Corrected the bug when using `|`, `&` or `;` over ssh. Over ssh forbidden characters refer now to the list provided in the `forbidden` field. Thank you Jools Wills for reporting this!
- It now possible to use `&&` and `||` even if `&` and/or `|` are in the forbidden list. In order to forbid them too, you must add them explicitly in the forbidden list. Thank you Adrien Urban for this suggestion.
- Fixed aliases bug that replaced part of commands rendering them unusable. e.g. alias `vi:vim` replaced the `view` command by `vimew`.
- Added a logrotate file for lshell log files.
- Corrected parsing of commands over ssh to be checked by the same function used by the lshell CLI.

  Thank you Adrien Urban for your security audit and excellent ideas!

### v0.9.8 30/11/2009
- Major bug fix. lshell did not launch on python 2.4 and 2.5 ([sourceforge](https://sourceforge.net/projects/lshell/forums/forum/778301/topic/3474668))
- Added aliases for commands over SSH.

### v0.9.7 25/11/2009
- Cleaned up the Python code
- Corrected crash when directory permission denied ([sourceforge](https://sourceforge.net/tracker/?func=detail&aid=2875374&group_id=215792&atid=1035093))
- Added possibility to set the `home_path` option using the `%u` flag (e.g. `/var/chroot/%u` where `%u` will be replaced by the user's username)
- Now replaces `~` by user's home directory.

### v0.9.6 9/09/2009
- Major security fix. User had access to all files located in forbidden directories ([sourceforge](https://sourceforge.net/tracker/?func=detail&aid=2838542&group_id=215792&atid=1035093))
- Corrects RPM generation bug ([sourceforge](https://sourceforge.net/tracker/index.php?func=detail&aid=2838283&group_id=215792&atid=1035093))
- lshell exits gracefully when user home directory doesn't exist

### v0.9.5 28/07/2009
- Minor release
- Changed lshell's group from `lshellg` to `lshell` (this should not have an impact on older installations)
- Minor typo correction in the `lshell.py` code

### v0.9.4 09/06/2009
- Log file name is now configurable using `logfilename` variable inside the configuration file
- Corrected aliases in `lshell.conf` to work with *BSD

### v0.9.3 13/04/2009
- Corrected major bug (alias related)

### v0.9.2 05/04/2009
- Added Force SCP directory feature
- Added command alias feature

### v0.9.1 24/03/2009
- `loglevel` can now be defined on global, group or user level 
- Corrected sftp support (broken since in 0.9.0)

### v0.9.0 20/03/2009
- As lshell has reached the point where it can be considered as a nearly stable software. I decided to make a version jump to 0.9.0
- Corrected bug in case `PATH` does not exist and `allowed` set to `all`
- Added support for UNIX groups in configuration file
- Cleaned up code
- Corrected major security bug
- Corrected path completion, to complete only allowed path simplified the `check_secure` and `check_path` functions
- Added escape code handling (tested with ftp, gdb, vi)
- Added flexible +/- possibilities in configuration file
- Now supports completion after `|`, `;` and `&`
- Command tests are also done after `|`, `;` and `&`
- Doesn't list hidden directories by default
- There are now 4 logging levels (4: logs absolutely everything user types)
- Added `strict` behavior. If set to 1, any unknown command is considered as forbidden, as warning counter is decreased.

### v0.2.6 02/03/2009
- Added `all` to allow all commands to a user
- Added backticks in `lshell.conf`
- Changes made to `setup.py` in version 0.2.5 were undone + added classifiers

### v0.2.5 15/02/2009
- Corrected import readline [bug]
- Added log directory instead of a logfile
- Created log levels (0 to 3)
- `setup.py` is now BSD compatible (using `--install-data` flag)

### v0.2.4 27/01/2009
- NEW: `overssh` in config file. Allows to set commands allowed to execute over ssh (e.g. rsync)
- Fixed timer
- Added python logging method
- Cleaned code
- Cleaner "over ssh commands" support (e.g. scp, sftp, rsync, etc.)

### v0.2.3 03/12/2008
- Corrected completion
- Added `[global]` section in configuration file

### v0.2.2 29/10/2008
- Corrected SCP functionality
- Added SFTP support
- `passwd` is not mandatory in configuration file (deprecated)
- lshell is now added to `/etc/shells` using `add-shell`

### v0.2.1 20/10/2008
- Corrected rpm & deb builds
- Added a manpage

### v0.2 18/10/2008
- Initial debian packaging

### v0.2 17/10/2008
- Added config and log option on command line (`-c|--config` and `-l|--log`)
- Initial source packaging using distutils
- Initial rpm packaging using distutils

### v0.2 07/10/2008
- Added file completion
- Added a history file per user
- Added a logging for warnings and log in/out
- Added prompt update when user changes directory (bash like)
- Corrected the `check_path` function
- Changed user setting from global variable to dict
- Added a default profile used when a parameter is not set for a user

### 06/05/2008
- Added a shell script useful to install and manage lshell users

### 08/04/2008
- Added environment path (`env_path`) update support
- Added home path (`home_path`) variable

### 29/03/2008
- Corrected class declaration bug and configuration file location
- Updated the README file with another usage of lshell

### 05/02/2008
- Added a path variable to restrict the user's geographic actions
- MAJOR: added SCP support (also configurable through the config file)

### 31/01/2008
- MAJOR: Added the `help` method
- Did some code cleanup

### 28/01/2008
- Initial release of lshell
