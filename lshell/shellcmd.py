"""This module contains the main class of lshell, it is the class that is
responsible for the command line interface. It inherits from the cmd.Cmd class
from the Python standard library. It offers the default methods to add
security checks, logging, etc.
"""

import cmd
import sys
import os
import shlex
import signal
import readline

# import lshell specifics
from lshell.checkconfig import CheckConfig, InvalidConfig
from lshell import utils
from lshell import builtincmd
from lshell import jobcontrol
from lshell import messages
from lshell import sec
from lshell import transfer
from lshell import completion
from lshell import configured_files
from lshell import variables
from lshell import policy as policy_mode
from lshell import audit


class ShellCmd(cmd.Cmd, object):
    """Main lshell CLI class"""

    def __init__(
        self,
        userconf,
        args,
        stdin=None,
        stdout=None,
        stderr=None,
    ):
        if stdin is None:
            self.stdin = sys.stdin
        else:
            self.stdin = stdin
        if stdout is None:
            self.stdout = sys.stdout
        else:
            self.stdout = stdout
        if stderr is None:
            self.stderr = sys.stderr
        else:
            self.stderr = stderr

        self.conf = userconf
        self.log = self.conf["logpath"]
        self.kill_jobs_at_exit = False
        self.input_ended = False

        # Set timer
        if self.conf["timer"] > 0:
            self.mytimer(self.conf["timer"])
        self.identchars = self.identchars + "+./-"
        self.log.error("Logged in")
        cmd.Cmd.__init__(self)

        # set prompt
        self.conf["promptprint"] = utils.updateprompt(os.getcwd(), self.conf)

        self.intro = self.conf["intro"]

        # initialize oldpwd variable to home directory
        self.conf["oldpwd"] = self.conf["home_path"]

        os.environ["PWD"] = utils.shown_directory()

        # initialize cli variables
        self.current_command = ""
        self.args = args

        # initialize return code
        self.retcode = 0

        # run overssh, if needed
        self.run_overssh()

    def reload_config(self):
        """Apply the configuration file again when it has changed.

        The session keeps its policy while the file is missing or has a mistake, as
        when it is being edited.
        """
        try:
            mtime = os.path.getmtime(self.conf["configfile"])
        except OSError:
            mtime = None
        if self.conf["config_mtime"] == mtime:
            return

        try:
            conf = CheckConfig(["--config", self.conf["configfile"]], refresh=1).returnconf()
        except InvalidConfig:
            # Try again after the next change only.
            self.conf["config_mtime"] = mtime
            self.log.error("lshell: config: not reloaded, the previous policy applies")
            return

        session_id = self.conf.get("session_id")
        if session_id:
            conf["session_id"] = session_id
        self.conf = conf
        self._update_prompt()
        self.log = self.conf["logpath"]

    def run_line(self, line):
        """Check a command line against the policy, and run it."""

        self.reload_config()

        if self.conf["timer"] > 0:
            self.mytimer(0)

        if isinstance(self.conf["aliases"], dict):
            line = utils.get_aliases(line, self.conf["aliases"])

        self.log.info(f'CMD: "{line}"')

        try:
            self.retcode = utils.cmd_parse_execute(line, shell_context=self)
        except FileNotFoundError:
            if not utils.directory_was_removed():
                raise
            self._report_removed_directory()

        if self.conf["timer"] > 0:
            self.mytimer(self.conf["timer"])

    def _report_removed_directory(self):
        """Refuse a command: nobody can tell which files it would use."""
        self.stderr.write(
            "lshell: the current directory was removed: "
            "type 'cd' to go back to your home directory\n"
        )
        self.retcode = 1

    def _update_prompt(self):
        self.conf["promptprint"] = utils.updateprompt(utils.shown_directory(), self.conf)

    def run_overssh(self):
        """This method checks if the user is trying to SCP a file onto the
        server. If this is the case, it checks if the user is allowed to use
        SCP or not, and    acts as requested. : )
        """
        def _execute_trusted_ssh_protocol(trusted_protocol=False):
            # Protocol commands are still validated in run_overssh, then
            # executed through the regular command path so policy settings
            # (path/sudo/allowed_cmd_path/env/umask) stay consistent.
            return utils.cmd_parse_execute(
                self.conf["ssh"],
                shell_context=self,
                trusted_protocol=trusted_protocol,
            )

        def _validate_ssh_command(check_path=True):
            ret_check_secure, self.conf = sec.check_secure(
                self.conf["ssh"], self.conf, strict=1, ssh=1
            )
            if ret_check_secure:
                self.ssh_warn("char/command over SSH", self.conf["ssh"])

            if check_path:
                ret_check_path, self.conf = sec.check_path(
                    self.conf["ssh"], self.conf, strict=1, ssh=1, lone_path=False
                )
                if ret_check_path == 1:
                    self.ssh_warn("path over SSH", self.conf["ssh"])

        def _with_protocol_in_overssh(protocol_commands):
            overssh = list(self.conf.get("overssh", []))
            changed = False
            for item in protocol_commands:
                if item and item not in overssh:
                    overssh.append(item)
                    changed = True
            if changed:
                self.conf["overssh"] = overssh

        def _aliases_for_ssh_command():
            aliases = self.conf["aliases"]
            if self.conf.get("_auto_ls_alias") and isinstance(aliases, dict):
                aliases = dict(aliases)
                aliases.pop("ls", None)
            return aliases

        def _enforce_transfer_policy(allowlist):
            """Refuse scp/rsync commands that no transfer client would send."""
            command = self.conf["ssh"]
            try:
                requests, self.conf["ssh"] = transfer.check_transfer_commands(
                    command,
                    allowlist,
                    self.conf["sudo_commands"],
                    sec.path_roots(self.conf),
                )
            except transfer.TransferError as exception:
                self.log.error(f"lshell: {exception}")
                self.ssh_warn("transfer command over SSH", command)

            for request in requests:
                if not self.conf[f"scp_{request.direction}"]:
                    self.log.error(f'SCP: {request.direction} forbidden: "{command}"')
                    self.ssh_warn(
                        f"SCP {request.direction}",
                        command,
                        "scp",
                        reason=f"forbidden SCP {request.direction}",
                    )

            uploads = [item for item in requests if item.direction == "upload"]
            if uploads and "scpforce" in self.conf:
                if len(utils.split_commands(command)) != 1:
                    self.ssh_warn("transfer command over SSH", command)
                words = uploads[0].words
                scppath = os.path.realpath(words[-1])
                forcedpath = os.path.realpath(self.conf["scpforce"])
                if scppath != forcedpath:
                    self.log.error(f"SCP: forced SCP directory: {scppath}")
                    self.conf["ssh"] = " ".join(
                        shlex.quote(word) for word in words[:-1] + [forcedpath]
                    )
            return requests

        if "ssh" in self.conf:
            if "SSH_CLIENT" in os.environ and "SSH_TTY" not in os.environ:
                # Apply aliases consistently for all SSH command paths.
                self.conf["ssh"] = utils.get_aliases(
                    self.conf["ssh"], _aliases_for_ssh_command()
                ).strip()

                # check if sftp is requested and allowed
                if "sftp-server" in self.conf["ssh"]:
                    if self.conf["sftp"] == 1:
                        _with_protocol_in_overssh(
                            variables.TRUSTED_SFTP_PROTOCOL_BINARIES
                        )
                        # sftp-server binary path may live outside restricted
                        # user paths; keep command-level checks but skip path ACL.
                        _validate_ssh_command(check_path=False)
                        self.log.error("SFTP connect")
                        retcode = _execute_trusted_ssh_protocol(trusted_protocol=True)
                        self.log.error("SFTP disconnect")
                        sys.exit(retcode)
                    else:
                        self.log.error("*** forbidden SFTP connection")
                        audit.log_command_event(
                            self.conf,
                            self.conf["ssh"],
                            allowed=False,
                            reason="forbidden SFTP connection",
                        )
                        sys.exit(1)

                scp_requests = _enforce_transfer_policy(self.conf["overssh"])

                # check if scp is requested and allowed
                if (
                    scp_requests
                    and scp_requests[0].position == 0
                    and scp_requests[0].words[0] == "scp"
                ):
                    if self.conf["scp"] == 1 or "scp" in self.conf["overssh"]:
                        _with_protocol_in_overssh(["scp"])
                        action = "GET" if scp_requests[0].direction == "download" else "PUT"
                        self.log.error(f'SCP: {action} "{self.conf["ssh"]}"')
                        _validate_ssh_command()
                        retcode = _execute_trusted_ssh_protocol(trusted_protocol=False)
                        self.log.error("SCP disconnect")
                        sys.exit(retcode)
                    else:
                        self.ssh_warn("SCP connection", self.conf["ssh"], "scp")

                # check if command is in allowed overssh commands
                elif self.conf["ssh"]:
                    _validate_ssh_command()
                    self.log.error(f'Over SSH: "{self.conf["ssh"]}"')
                    # if command is "help"
                    if self.conf["ssh"] == "help":
                        self.do_help(None)
                        retcode = 0
                    else:
                        retcode = utils.cmd_parse_execute(
                            self.conf["ssh"], shell_context=self
                        )
                    self.log.error("Exited")
                    sys.exit(retcode)

                # else warn and log
                else:
                    self.ssh_warn("command over SSH", self.conf["ssh"])
            else:
                # case of local shell escapes (e.g. pager/editor invoking
                # the login shell with -c). Validate against normal policy.
                self.conf["ssh"] = utils.get_aliases(
                    self.conf["ssh"], _aliases_for_ssh_command()
                )
                # "ssh -t" requests a terminal, and also ends up here.
                if "SSH_CLIENT" in os.environ:
                    _enforce_transfer_policy(self.conf["allowed"])
                ret_check_secure, self.conf = sec.check_secure(
                    self.conf["ssh"],
                    self.conf,
                    strict=self.conf["strict"],
                )
                if ret_check_secure:
                    self.log.error(f'*** forbidden shell escape: "{self.conf["ssh"]}"')
                    audit.log_command_event(
                        self.conf,
                        self.conf["ssh"],
                        allowed=False,
                        reason=audit.pop_decision_reason(
                            self.conf, "forbidden shell escape"
                        ),
                    )
                    sys.exit(1)

                self.log.error(f'Shell escape: "{self.conf["ssh"]}"')
                retcode = utils.cmd_parse_execute(
                    self.conf["ssh"], shell_context=self
                )
                self.log.error("Exited")
                sys.exit(retcode)
            return retcode

    def ssh_warn(self, message, command="", key="", reason=None):
        """log and warn if forbidden action over SSH"""
        audit.log_command_event(
            self.conf,
            command,
            allowed=False,
            reason=reason or f"forbidden over SSH: {message}",
        )
        if key == "scp":
            self.log.critical(
                messages.get_message(self.conf, "forbidden_scp_over_ssh", message=message)
            )
            self.log.error(f"lshell: SCP command: {command}")
        else:
            self.log.critical(
                messages.get_message(
                    self.conf,
                    "forbidden_command_over_ssh",
                    message=message,
                    command=command,
                )
            )
        sys.stderr.write(messages.get_message(self.conf, "incident_reported") + "\n")
        self.log.error("Exited")
        sys.exit(1)

    def run_script_mode(self, script):
        """Process commands from a script."""
        with open(script, "r") as script_file:
            for line in script_file:
                line = line.strip()
                if line:
                    line = self.precmd(line)
                    stop = self.onecmd(line)
                    stop = self.postcmd(stop, line)
                    if stop:
                        sys.exit(1)

    def cmdloop(self, intro=None):
        """Repeatedly issue a prompt, accept input, parse an initial prefix
        off the received input, and dispatch to action methods, passing them
        the remainder of the line as argument.
        """

        if self.conf.get("script"):
            self.run_script_mode(self.conf["script"])
            return

        self.preloop()
        if self.use_rawinput and self.completekey:
            self._read_history()
            self._keep_history_on_hangup()
            readline.set_history_length(self.conf["history_size"])
            readline.set_completer_delims(
                readline.get_completer_delims().replace("-", "")
            )
            self.old_completer = readline.get_completer()
            readline.set_completer(self.complete)
            readline.parse_and_bind(self.completekey + ": complete")
        try:
            if self.intro and isinstance(self.intro, str):
                self.stdout.write(f"{self.intro}\n")
            if self.conf["login_script"]:
                utils.cmd_parse_execute(self.conf["login_script"], shell_context=self)
            self.prompt2 = "> "  # PS2 prompt
            # for long commands, a user may escape the new line
            # by giving a bash like '\' character at the end of
            # the line. cmdloop() needs to recognize that and
            # create an appended line before sending it to onecmd()
            partial_line = ""
            stop = None
            while not stop:
                try:
                    # Check background jobs after each command
                    builtincmd.check_background_jobs()
                    end_of_input = False
                    if self.cmdqueue:
                        line = self.cmdqueue.pop(0)
                    else:
                        if self.use_rawinput:
                            try:
                                line = input(self.conf["promptprint"])
                            except EOFError:
                                line = "EOF"
                                end_of_input = True
                            except KeyboardInterrupt:
                                self.stdout.write("\n")
                                if partial_line:
                                    partial_line = ""
                                    self._update_prompt()
                                continue
                        else:
                            self.stdout.write(self.conf["promptprint"])
                            self.stdout.flush()
                            line = self.stdin.readline()
                            if not line:
                                line = "EOF"
                                end_of_input = True
                            else:
                                # chop \n
                                line = line[:-1]
                        # Only a terminal can give more input after Ctrl+D.
                        self.input_ended = end_of_input and not self.stdin.isatty()
                        if end_of_input and partial_line:
                            # Nothing can complete the line any more.
                            line = partial_line
                            if utils.continuation(line):
                                self.stderr.write(
                                    "lshell: unexpected end of input: missing quote\n"
                                )
                                self.retcode = 2
                                line = ""
                        else:
                            # Input that was saved on Windows has another end of line.
                            line = partial_line + line.rstrip("\r")
                            reason = utils.continuation(line)
                            if reason:
                                # Expect the rest of the command on the next line,
                                # and show it with a bash like PS2 prompt.
                                # A shell removes a final backslash, but a line break
                                # in quotes belongs to the text.
                                partial_line = (
                                    line[:-1] if reason == "backslash" else line + "\n"
                                )
                                self.conf["promptprint"] = self.prompt2
                                continue
                        partial_line = ""
                        self._update_prompt()
                    line = self.precmd(line)
                    stop = self.onecmd(line)
                    stop = self.postcmd(stop, line)
                    # The command may have changed the directory, or LPS1.
                    self._update_prompt()
                except KeyboardInterrupt:
                    # Keep prompt handling local to cmdloop even when Ctrl+C
                    # races outside input() (e.g. background-job checks).
                    self.stdout.write("\n")
                    self.stdout.flush()
                    partial_line = ""
                    self._update_prompt()
                    continue
            self.postloop()
        finally:
            if self.use_rawinput and self.completekey:
                try:
                    readline.set_completer_delims(
                        readline.get_completer_delims().replace("-", "")
                    )
                    readline.set_completer(self.old_completer)
                except ImportError:
                    pass
            self._write_history()

    def _history_path(self):
        """Return the file to open, or None when a user made it a forbidden link."""
        path = configured_files.resolve(self.conf["history_file"], self.conf)
        if path is None:
            self.log.error(
                f"WARN: history file {self.conf['history_file']} is a link to a "
                "forbidden path\n"
            )
        return path

    def _read_history(self):
        path = self._history_path()
        if path is None:
            return
        try:
            readline.read_history_file(path)
        except IOError:
            # if history file does not exist
            try:
                open(path, "w").close()
                readline.read_history_file(path)
            except IOError:
                pass

    def _keep_history_on_hangup(self):
        """Write the history when the window is closed or the connection is lost."""
        previous = signal.getsignal(signal.SIGHUP)
        if previous == signal.SIG_IGN:
            return
        session = os.getpid()

        def hang_up(signum, frame):
            if os.getpid() == session:
                self._write_history()
            if callable(previous):
                previous(signum, frame)
                return
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)

        signal.signal(signal.SIGHUP, hang_up)

    def _write_history(self):
        path = self._history_path()
        if path is None:
            return
        try:
            readline.write_history_file(path)
        except IOError:
            self.log.error(
                f"WARN: couldn't write history to file {self.conf['history_file']}\n"
            )

    def complete(self, text, state):
        """Return the next possible completion for 'text'.
        If a command has not been entered, then complete against command list.
        Otherwise try to call complete_<command> to get list of completions.
        """
        if state == 0:
            # Only what is before the cursor matters.
            origline = readline.get_line_buffer()[: readline.get_endidx()]
            line = completion.last_command(origline)
            stripped = len(origline) - len(line)
            begidx = readline.get_begidx() - stripped
            endidx = readline.get_endidx() - stripped
            # complete with sudo allowed commands
            command = line.split(" ")[0]
            if command == "sudo" and len(line.split(" ")) <= 2:
                compfunc = completion.complete_sudo
            # complete with directories
            elif command == "cd":
                compfunc = completion.complete_change_dir
            # complete local relative commands from allowed entries like ./foo
            elif command.startswith("./"):
                compfunc = completion.completenames
            # complete with files and directories
            elif (
                len(line.split(" ")) > 1 and line.split(" ")[0] in self.conf["allowed"]
            ):
                compfunc = completion.complete_list_dir
            elif begidx > 0:
                cmd, args, _ = self.parseline(line)
                if cmd == "":
                    compfunc = completion.completedefault
                else:
                    try:
                        compfunc = getattr(self, "complete_" + cmd)
                    except AttributeError:
                        compfunc = (
                            completion.completenames
                            if cmd.startswith("./")
                            else completion.completedefault
                        )
                    # exception called when using './' completion
                    except IndexError:
                        compfunc = completion.completenames
                    # exception called when using './' completion
                    except TypeError:
                        compfunc = completion.completenames
            else:
                # call the lshell allowed commands completion
                compfunc = completion.completenames

            matches = compfunc(self.conf, text, line, begidx, endidx)
            commands = (completion.completenames, completion.complete_sudo)
            if compfunc in commands and len(set(matches)) == 1:
                # The name is complete: its arguments can follow, as after a file.
                matches = [f"{matches[0]} "]
            self.completion_matches = matches
        try:
            return self.completion_matches[state]
        except IndexError:
            return None

    def default(self, line):
        """This method overrides the original default method.
        It was originally used to warn when an unknown command was entered
        (e.g. *** Unknown syntax: blabla).
        run_line() reports it, so its output is now empty.
        """
        self.stdout.write("")

    def completenames(self, text, line, *ignored):
        """Override the original completenames method."""
        return completion.completenames(self.conf, text, line, *ignored)

    def parseline(self, line):
        """Do not give a special meaning to "!", as there is no do_shell()."""
        if line.strip().startswith("!"):
            return "", "", line.strip()
        return super().parseline(line)

    def onecmd(self, line):
        """Run one command line.

        Lines that only contain a command of the session itself call its do_*()
        method. run_line() takes care of all the others.
        """
        cmd, arg, line = self.parseline(line)
        self.current_command = cmd
        if not line:
            return self.emptyline()
        if not cmd:
            # Such as "[ -d docs ] && ls". Comments do nothing.
            if not line.startswith("#"):
                self.run_line(line)
            return None
        self.lastcmd = line
        if hasattr(self, f"do_{cmd}"):
            return getattr(self, f"do_{cmd}")(arg)
        if utils.directory_was_removed():
            if cmd != "cd" or arg not in ("", "~"):
                self._report_removed_directory()
                return None
            os.chdir(self.conf["home_path"])
        self.run_line(line)
        return None

    def emptyline(self):
        """This method overrides the original emptyline method, so it doesn't
        repeat the last command if last command was empty.
        I just found this annoying..
        """
        if self.lastcmd:
            return 0

    def do_help(self, arg=None):
        """This method overrides the original do_help method.
        Instead of printing out the that are documented or not, it returns the
        list of allowed commands when '?' or 'help' is entered.
        Of course, it doesn't override the help function: any help_* method
        will be called (e.g. help_help(self) )
        """

        # Get list of allowed commands, remove duplicate 'help' then sort
        list_tmp = list(dict.fromkeys(self.completenames("", "")).keys())
        list_tmp.sort()
        self.columnize(list_tmp)

    def do_EOF(self, arg=None):  # pylint: disable=invalid-name
        """Handle Ctrl+D / EOF exactly like exit."""
        return self.do_exit(arg)

    def do_quit(self, arg=None):
        """Handle quit exactly like exit."""
        return self.do_exit(arg)

    def do_logout(self, arg=None):
        """Handle logout exactly like exit."""
        return self.do_exit(arg)

    def do_policy_show(self, arg=None):
        """Show resolved policy values and optional decision for a command."""
        command_line = (arg or "").strip() or None
        username = self.conf.get("username")
        groups = policy_mode._resolve_user_groups(username, [])
        try:
            result = policy_mode.resolve_policy(
                self.conf["configfile"],
                username,
                groups,
            )
        except ValueError as exception:
            self.stderr.write(f"lshell: {exception}\n")
            return 1

        decision = None
        if command_line:
            decision = policy_mode.policy_command_decision(command_line, result["policy"])

        policy_mode.print_user_view(result, command_line, decision)
        if decision is None:
            return 0
        return 0 if decision["allowed"] else 2

    def do_exit(self, arg=None):
        """This method overrides the original do_exit method."""
        # Check for background jobs
        if hasattr(builtincmd, "BACKGROUND_JOBS") and builtincmd.BACKGROUND_JOBS:
            # Filter out completed jobs
            active_jobs = [
                job
                for job in builtincmd.BACKGROUND_JOBS
                if builtincmd.job_is_running(job) and not builtincmd.outlives_session(job)
            ]

            if self.kill_jobs_at_exit:
                for job in active_jobs:
                    builtincmd.signal_job(job, signal.SIGKILL)
                    builtincmd.BACKGROUND_JOBS.remove(job)
            elif active_jobs:
                # Warn the user
                stopped = any(map(jobcontrol.is_stopped, active_jobs))
                print(
                    f"There are {'stopped' if stopped else 'running'} jobs. "
                    "Use 'jobs' to list them or 'exit' "
                    "to stop them and exit shell."
                )
                self.kill_jobs_at_exit = True
                return  # Return to the shell prompt instead of exiting

        # Proceed with exit if no active jobs or after stopping them
        if self.current_command == "EOF":
            self.stdout.write("\n")

        if self.conf["disable_exit"] != 1 or self.input_ended:
            sys.exit(0)

    def mytimer(self, timeout):
        """This function is kicks you out the the lshell after
        the 'timer' variable expires. 'timer' is set in seconds.
        """
        # set timer
        signal.signal(signal.SIGALRM, self._timererror)
        signal.alarm(timeout)

    def _timererror(self, signum, frame):
        raise LshellTimeOut("lshell timer timeout")


class LshellTimeOut(Exception):
    """Custom exception used for timer timeout"""

    def __init__(self, value="Timed Out"):
        self.value = value

    def __str__(self):
        return repr(self.value)
