""" This module contains the built-in commands of lshell """

import contextlib
import glob
import sys
import os
import re
import shlex
import readline
import signal

# import lshell specifics
from lshell import configured_files
from lshell import jobcontrol
from lshell import variables
from lshell import utils
from lshell import sec as sec_policy


# Store background jobs
BACKGROUND_JOBS = []

builtins_list = [
    "cd",
    "ls",
    "clear",
    "exit",
    "export",
    "history",
    "lshow",
    "help",
    "fg",
    "bg",
    "jobs",
    "source",
]

# lshell runs these itself, and never a program that has the same name: Fedora has a
# /usr/bin/jobs that gives its arguments to bash.
INTERNAL_BUILTINS = frozenset(builtins_list) - {"clear", "ls"}

# Shell builtins without an executable, available when listed in 'allowed'.
OPTIONAL_BUILTINS = ("umask", "unalias", "unset")

# Commands that lshell runs itself. Every user can run 'ls', but it is a program.
RUN_BY_LSHELL = (frozenset(builtins_list) - {"ls"}) | frozenset(OPTIONAL_BUILTINS)

# Builtins whose output can be piped to a command.
OUTPUT_BUILTINS = ("help", "history", "jobs", "lshow")

# They only print that they are not supported, so nothing lists them.
UNSUPPORTED_BUILTINS = frozenset({"bg"})

# Available unless 'disabled_builtins' has them. 'export' has to be allowed, and users
# see 'ls' as a program like the others.
AVAILABLE_BY_DEFAULT = frozenset(builtins_list) - {"export", "ls"}

# Names that 'disabled_builtins' accepts. 'disable_exit' is the setting for 'exit'.
DISABLEABLE_BUILTINS = frozenset(builtins_list) - {"exit", "export"}

# Lists of commands that 'disabled_builtins' takes precedence over.
COMMAND_LISTS = ("allowed", "allowed_shell_escape", "overssh")

# Printed by "help COMMAND".
BUILTIN_HELP = {
    "?": "? [command]: same as help",
    "bg": "bg: not supported",
    "cd": "cd [directory]: change the current directory, to your home by default",
    "clear": "clear: clear the terminal",
    "exit": "exit [status]: end the session",
    "export": "export NAME=value: set an environment variable",
    "fg": "fg [n]: bring a job to the foreground, the last one by default",
    "help": "help [command]: list the commands, or describe a built-in command",
    "history": "history: print the command history",
    "jobs": "jobs: list the background and stopped jobs",
    "lshow": "lshow [command]: show your policy, or check if a command is allowed",
    "quit": "quit [status]: same as exit",
    "source": "source file: set the variables that a file exports",
    "umask": "umask: print the file mode mask",
    "unalias": "unalias: accepted without any effect",
    "unset": "unset NAME: remove an environment variable",
}


def validate_disabled_builtins(names):
    """Raise ValueError when disabled_builtins has a name that it does not support.

    A typo must not leave a command enabled.
    """
    for name in sorted(set(names) - DISABLEABLE_BUILTINS):
        if name in ("exit", "quit"):
            hint = "use 'disable_exit' instead"
        elif name == "export" or name in OPTIONAL_BUILTINS:
            hint = "remove it from 'allowed' instead"
        else:
            hint = f"the possible values are {', '.join(sorted(DISABLEABLE_BUILTINS))}"
        raise ValueError(f"'disabled_builtins' cannot contain '{name}': {hint}")


def remove_disabled_builtins(conf):
    """Take the disabled built-in commands out of the lists of commands.

    An entry can also be a command with its arguments, such as 'lshow echo'. Programs
    that have the same name are no longer allowed either.
    """
    disabled = conf["disabled_builtins"]
    if not disabled:
        return
    for key in COMMAND_LISTS:
        conf[key] = [
            entry for entry in conf[key] if utils._parse_command(entry)[0] not in disabled
        ]


def _cancel_job_timeout(job):
    """Cancel a watchdog timer attached to a background job, if any."""
    timer = getattr(job, "lshell_timeout_timer", None)
    if timer is not None:
        timer.cancel()


def _job_members(job):
    """Return every process member that belongs to a tracked job."""
    members = getattr(job, "lshell_pipeline", None)
    if not members:
        return [job]
    return [member for member in members if member is not None]


def _job_is_running(job):
    """Return True while any pipeline member is still alive."""
    return any(member.poll() is None for member in _job_members(job))


def _job_returncode(job):
    """Return the job's terminal stage return code once known."""
    members = _job_members(job)
    if not members:
        return getattr(job, "returncode", None)

    terminal = members[-1]
    if terminal.returncode is not None:
        return terminal.returncode

    poll_value = terminal.poll()
    if poll_value is not None:
        return terminal.returncode if terminal.returncode is not None else poll_value

    return getattr(job, "returncode", None)


def _signal_job(job, signum):
    """Send a signal to all running members of a job.

    Members of a detached job each lead their own process group. With job control, all
    members share one. Return False when nothing received the signal.
    """
    detached = getattr(job, "lshell_detached", False)
    process_group = getattr(job, "lshell_process_group", None)
    if process_group and _job_is_running(job):
        with contextlib.suppress(OSError):
            os.killpg(process_group, signum)
            return True

    delivered = False
    for member in _job_members(job):
        if member.poll() is not None:
            continue
        if detached:
            try:
                os.killpg(member.pid, signum)
                delivered = True
                continue
            except OSError:
                pass
        try:
            os.kill(member.pid, signum)
            delivered = True
        except OSError:
            continue
    return delivered


def suspend_job(job):
    """Add a stopped job to the list, or keep its entry, and tell the user."""
    job.lshell_stopped = True
    if job not in BACKGROUND_JOBS:
        BACKGROUND_JOBS.append(job)
    job_id = BACKGROUND_JOBS.index(job) + 1
    sys.stdout.write(f"\n[{job_id}]+  Stopped        {_job_command(job)}\n")
    sys.stdout.flush()


def _wait_job_members(job):
    """Wait for every still-running process in a job."""
    for member in _job_members(job):
        if member.poll() is not None:
            continue
        wait_method = getattr(member, "wait", None)
        if callable(wait_method):
            wait_method()


def leave_forbidden_directory(conf):
    """Go back to the home directory when the current one is not allowed."""
    if sec_policy.path_allowed(os.path.realpath(os.getcwd()), conf):
        return
    os.chdir(conf["home_path"])
    conf["promptprint"] = utils.updateprompt(os.getcwd(), conf)


def cmd_lpath(conf):
    """Show path policy in a concise, readable format."""
    current_dir = os.path.realpath(os.getcwd())
    current_status = "allowed" if sec_policy.path_allowed(current_dir, conf) else "denied"

    sys.stdout.write("Path Policy\n")
    sys.stdout.write("-----------\n")
    sys.stdout.write(f"Current directory      : {current_dir} ({current_status})\n")
    sys.stdout.write("\nAllowed paths\n")
    sys.stdout.write("-------------\n")
    lpath_allowed = sorted(path for path in conf["path"][0].split("|") if path)
    if lpath_allowed:
        for path in lpath_allowed:
            sys.stdout.write(f"{path}\n")
    else:
        sys.stdout.write("none\n")

    lpath_denied = sorted(path for path in conf["path"][1].split("|") if path)
    if lpath_denied:
        sys.stdout.write("\nDenied paths\n")
        sys.stdout.write("------------\n")
        for path in lpath_denied:
            sys.stdout.write(f"{path}\n")
    return 0


def cmd_clear():
    """Clear the terminal and its scrollback."""
    if sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb":
        sys.stdout.write("\033[H\033[2J\033[3J")
    return 0


def cmd_history(conf, log):
    """print the commands history"""
    path = configured_files.resolve(conf["history_file"], conf)
    if path is None:
        log.critical(
            f"lshell: history file: {conf['history_file']} is a link to a forbidden path"
        )
        return 1
    try:
        try:
            readline.write_history_file(path)
        except IOError:
            log.error(f"WARN: couldn't write history to file {conf['history_file']}\n")
            return 1
        with open(path, "r", encoding="utf-8") as history_file:
            i = 1
            for item in history_file.readlines():
                sys.stdout.write(f"{i}:  {item}")
                i += 1
    except (
        OSError,
        IOError,
        FileNotFoundError,
    ) as exception:  # Catch specific exceptions
        log.critical(f"** Unable to read the history file: {exception}")
        return 1
    return 0


def cmd_export(args):
    """Run an "export" line of an environment file. See export_words()."""
    try:
        tokens = shlex.split(args, posix=True)
    except ValueError:
        return 0, None
    return export_words(tokens[tokens.index("export") + 1 :] if "export" in tokens else [])


def export_words(words):
    """Set the variables in NAME=value words.

    Return the status, and the name of the variable that users cannot set, if any.
    """
    # Every variable of the session is exported already, so names alone change nothing.
    assignments = [word.split("=", 1) for word in words if "=" in word]
    # Check all of them before setting any.
    for var, _value in assignments:
        if variables.is_forbidden_environment_variable(var):
            return 1, var
    if any(not var for var, _value in assignments):
        sys.stderr.write("lshell: export: a variable has no name\n")
        return 1, None
    os.environ.update(assignments)
    return 0, None


def cmd_unset(names):
    """Remove environment variables, except those users cannot set."""
    retcode = 0
    for name in names.split():
        if variables.is_forbidden_environment_variable(name):
            sys.stderr.write(f"lshell: forbidden environment variable: {name}\n")
            retcode = 1
        else:
            os.environ.pop(name, None)
    return retcode


def cmd_umask(mask):
    """Show the umask. Only the lshell configuration can change it."""
    if mask:
        sys.stderr.write("lshell: umask: changing the umask is not supported\n")
        return 1
    current = os.umask(0o077)
    os.umask(current)
    sys.stdout.write(f"{current:04o}\n")
    return 0


def cmd_source(envfile, conf=None):
    """Source a file in the current shell context.

    conf is given for the source command. Variables are already expanded then, and the
    file that is really opened must pass the path policy.
    """
    if conf is None:
        envfile = os.path.expandvars(envfile)
    envfile = os.path.expanduser(envfile)
    target = os.path.realpath(envfile)
    if conf and not sec_policy.path_allowed(target, conf):
        sec_policy.warn_count("path", target, conf)
        return 126
    retcode = 0
    try:
        with open(envfile, encoding="utf-8") as env_vars:
            for env_var in env_vars.readlines():
                line = env_var.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    export_ret, var = cmd_export(line)
                    if export_ret == 1 and var:
                        sys.stderr.write(
                            f"lshell: forbidden environment variable: {var}\n"
                        )
                        retcode = 1
    except (OSError, IOError):
        sys.stderr.write(f"lshell: unable to read environment file: {envfile}\n")
        return 1
    return retcode


def cmd_cd(directory, conf):
    """implementation of the "cd" command

    The caller has already removed quotes: any quote left belongs to the name.
    """
    # "--" ends the options, unless it is the start of a name with a space.
    if directory.split(" ", 1)[0] == "--" and not os.path.isdir(directory):
        directory = directory[2:].lstrip(" ")

    # expand user's ~
    directory = os.path.expanduser(directory)

    if len(directory) >= 1:
        # add wildcard completion support to cd
        if directory.find("*"):
            # get all files and directories matching wildcard
            wildall = glob.glob(directory)
            wilddir = []
            # filter to only directories
            for item in wildall:
                if os.path.isdir(item):
                    wilddir.append(item)
            # sort results
            wilddir.sort()
            # if any results are returned, pick first one
            if len(wilddir) >= 1:
                directory = wilddir[0]
        # go previous directory
        if directory == "-":
            directory = conf["oldpwd"]

        # Check the directory that is really entered, whatever was typed.
        target = os.path.realpath(directory)
        if not sec_policy.path_allowed(target, conf):
            _, conf = sec_policy.warn_count(
                "path", sec_policy._format_path_for_message(target), conf
            )
            return 126, conf

        # store current directory in oldpwd variable
        conf["oldpwd"] = os.getcwd()
        os.environ["OLDPWD"] = conf["oldpwd"]

        # change directory
        try:
            os.chdir(target)
            conf["promptprint"] = utils.updateprompt(os.getcwd(), conf)
        except OSError as excp:
            sys.stderr.write(f"lshell: {directory}: {excp.strerror}\n")
            return 1, conf
    else:
        previous = os.getcwd()
        os.chdir(conf["home_path"])
        conf["oldpwd"] = os.environ["OLDPWD"] = previous
        conf["promptprint"] = utils.updateprompt(os.getcwd(), conf)

    return 0, conf


def check_background_jobs():
    """Check the status of background jobs and print a completion message if done."""
    active_jobs = []
    for idx, job in enumerate(BACKGROUND_JOBS, start=1):
        if _job_is_running(job):
            active_jobs.append(job)
            continue

        _cancel_job_timeout(job)
        if getattr(job, "lshell_timeout_triggered", False):
            print(f"[{idx}]+  Timed Out               {_job_command(job)}")
            continue

        returncode = _job_returncode(job)
        status = "Done" if returncode == 0 else "Failed"
        args = _job_command(job)
        # only print if the job has not been interrupted by the user
        if returncode != -2:
            print(f"[{idx}]+  {status}                    {args}")

    BACKGROUND_JOBS[:] = active_jobs


def get_job_status(job):
    """Return the status of a background job."""
    if getattr(job, "lshell_timeout_triggered", False):
        return "Timed Out"
    if _job_is_running(job):
        status = "Stopped" if jobcontrol.is_stopped(job) else "Running"
    elif _job_returncode(job) == 0:
        status = "Completed"  # Process completed successfully
    else:
        status = "Killed"  # Process was killed or terminated with a non-zero code
    return status


def _job_command(job):
    """Return the original command line for a tracked job."""
    return getattr(job, "lshell_cmd", " ".join(job.args))


def jobs():
    """Return a list of background jobs."""
    joblist = []
    active_jobs = []
    for job in BACKGROUND_JOBS:
        if not _job_is_running(job):
            _cancel_job_timeout(job)
            continue

        active_jobs.append(job)
        idx = len(active_jobs)
        status = get_job_status(job)
        cmd = _job_command(job)
        joblist.append([idx, status, cmd])

    BACKGROUND_JOBS[:] = active_jobs
    return joblist


def cmd_jobs():
    """List all backgrounded jobs."""
    joblist = jobs()
    job_count = len(joblist)

    try:
        for i, job in enumerate(joblist, start=1):
            idx, status, cmd = job
            # Add '+' symbol for the most recent job
            job_symbol = "+"
            if job_count > 1:
                if i == job_count - 1:
                    # Add '-' for the second-to-last job
                    job_symbol = "-"
                elif i < job_count:
                    # No symbol for other jobs
                    job_symbol = " "
            print(f"[{idx}]{job_symbol}  {status}        {cmd}")
    except IndexError:
        return 1
    return 0


def _wait_foreground_job(job):
    """Wait for a resumed job, and return True when it stopped again."""
    while True:
        try:
            if getattr(job, "lshell_process_group", None):
                return jobcontrol.wait(job)
            _wait_job_members(job)
            return False
        except KeyboardInterrupt:
            # The program decides what Ctrl+C does.
            if not _signal_job(job, signal.SIGINT):
                raise


def _resume_in_foreground(job):
    """Continue a job, wait for it, and return its exit status."""

    class CtrlZForeground(Exception):
        """Raised when the foreground job is suspended with Ctrl+Z."""

    def handle_sigtstp(signum, frame):
        """Suspend the foreground job."""
        if _job_is_running(job):
            _signal_job(job, signal.SIGSTOP)
        raise CtrlZForeground()

    terminal = None
    if getattr(job, "lshell_process_group", None) and jobcontrol.controls_terminal():
        terminal = jobcontrol.ForegroundTerminal()

    stopped = False
    previous_sigtstp_handler = signal.getsignal(signal.SIGTSTP)
    try:
        signal.signal(signal.SIGTSTP, handle_sigtstp)
        print(_job_command(job))
        # Bring it to the foreground and wait
        if terminal:
            terminal.lend(job)
        _signal_job(job, signal.SIGCONT)
        job.lshell_stopped = False
        stopped = _wait_foreground_job(job)
    except CtrlZForeground:
        stopped = _job_is_running(job)
    except KeyboardInterrupt:
        if job in BACKGROUND_JOBS:
            BACKGROUND_JOBS.remove(job)
        return 130
    finally:
        signal.signal(signal.SIGTSTP, previous_sigtstp_handler)
        if terminal:
            terminal.take_back(job, stopped)

    if stopped:
        suspend_job(job)
        return 0
    _cancel_job_timeout(job)
    if job in BACKGROUND_JOBS:
        BACKGROUND_JOBS.remove(job)
    if getattr(job, "lshell_timeout_triggered", False):
        return 124
    returncode = _job_returncode(job) or 0
    return 128 - returncode if returncode < 0 else returncode


def cmd_bg_fg(job_type, job_id):
    """Resume a backgrounded job."""
    if job_type == "bg":
        print("lshell: bg not supported")
        return 1

    # %1 is job 1, as in other shells. %% and %+ are the last one.
    if job_id in ("%%", "%+"):
        job_id = ""
    elif re.fullmatch(r"%\d+", job_id or ""):
        job_id = job_id[1:]

    if job_id:
        # Check if job ID is valid
        try:
            job_id = int(job_id)
        except ValueError:
            print("lshell: invalid job ID")
            return 1
    else:
        # Use the last job if no specific job_id is provided
        if BACKGROUND_JOBS:
            job_id = len(BACKGROUND_JOBS)
        else:
            print(f"lshell: {job_type}: current: no such job")
            return 1

    if 0 < job_id <= len(BACKGROUND_JOBS):
        job = BACKGROUND_JOBS[job_id - 1]
        if _job_is_running(job):
            if job_type == "fg":
                return _resume_in_foreground(job)
            # bg not supported at the moment
            # elif job_type == "bg":
            #     print(f"lshell: bg not supported")
            #     return 1
        else:
            print(f"lshell: {job_type}: {job_id}: no such job")
            return 1
    else:
        print(f"lshell: {job_type}: {job_id}: no such job")
        return 1
