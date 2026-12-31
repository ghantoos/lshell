""" This module contains the built-in commands of lshell """

import contextlib
import glob
import sys
import os
import re
import readline
import signal

# import lshell specifics
from lshell import bashwords
from lshell import configured_files
from lshell import jobcontrol
from lshell import variables
from lshell import utils


# Store background jobs
BACKGROUND_JOBS = []

POLICY_COMMANDS = [
    "policy-show",
    "policy-path",
    "policy-sudo",
    "lpath",
    "lsudo",
]

builtins_list = [
    "cd",
    "ls",
    "clear",
    "exit",
    "export",
    "history",
    "policy-show",
    "policy-path",
    "policy-sudo",
    "lpath",
    "lsudo",
    "help",
    "fg",
    "bg",
    "jobs",
    "source",
]


def _cancel_job_timeout(job):
    """Cancel a watchdog timer attached to a background job, if any."""
    timer = getattr(job, "lshell_timeout_timer", None)
    if timer is not None:
        timer.cancel()


def _job_members(job):
    """Return the processes of a job: one, or two for a pipeline that starts with sudo."""
    return getattr(job, "lshell_pipeline", None) or (job,)


def job_is_running(job):
    """Return True until every process of a job has ended."""
    return any([member.poll() is None for member in _job_members(job)])


def signal_job(job, signum):
    """Send a signal to a job. Return False when nothing received it."""
    process_group = getattr(job, "lshell_process_group", None)
    if process_group and job_is_running(job):
        with contextlib.suppress(OSError):
            os.killpg(process_group, signum)
            return True

    delivered = False
    for member in _job_members(job):
        if member.poll() is not None:
            continue
        with contextlib.suppress(OSError):
            if getattr(job, "lshell_detached", True):
                os.killpg(os.getpgid(member.pid), signum)
            else:
                os.kill(member.pid, signum)
            delivered = True
    return delivered


def outlives_session(job):
    """Return True for a running job that nohup started: it goes on after the logout."""
    return _job_command(job).split()[:1] == ["nohup"] and not jobcontrol.is_stopped(job)


def suspend_job(job):
    """Add a stopped job to the list, or keep its entry, and tell the user."""
    job.lshell_stopped = True
    if job not in BACKGROUND_JOBS:
        BACKGROUND_JOBS.append(job)
    job_id = BACKGROUND_JOBS.index(job) + 1
    sys.stdout.write(f"\n[{job_id}]+  Stopped        {_job_command(job)}\n")
    sys.stdout.flush()


def cmd_lpath(conf):
    """Show path policy in a concise, readable format."""
    current_dir = os.path.realpath(os.getcwd())
    current_match = current_dir if current_dir.endswith("/") else f"{current_dir}/"
    allowed_re = str(conf["path"][0])
    denied_re = str(conf["path"][1][:-1])
    current_allowed = bool(re.findall(allowed_re, current_match))
    current_denied = bool(re.findall(denied_re, current_match)) if denied_re else False
    current_status = "allowed" if current_allowed and not current_denied else "denied"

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


def cmd_lsudo(conf):
    """Show sudo policy in a concise, readable format."""
    sudo_commands = sorted(conf.get("sudo_commands", []))
    enabled = bool(sudo_commands)

    sys.stdout.write("Sudo Policy\n")
    sys.stdout.write("-----------\n")
    sys.stdout.write(f"Sudo access            : {'enabled' if enabled else 'disabled'}\n")
    if enabled:
        sys.stdout.write(f"Allowed via sudo       : {', '.join(sudo_commands)}\n")
        return 0

    sys.stdout.write("Allowed via sudo       : none\n")
    return 1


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


def cmd_clear():
    """Clear the terminal and its scrollback."""
    if sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb":
        sys.stdout.write("\033[H\033[2J\033[3J")
    return 0


def cmd_export(args):
    """Export environment variables.

    Return the status, and the name of the variable that users cannot set, if any.
    """
    try:
        tokens = bashwords.literal_words(args)
    except ValueError:
        return 0, None

    assignments = [word.split("=", 1) for word in tokens[1:] if "=" in word]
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


def cmd_source(envfile):
    """Source a file in the current shell context"""
    envfile = envfile.strip().strip("'").strip('"')
    envfile = os.path.expanduser(os.path.expandvars(envfile))
    try:
        with open(envfile, encoding="utf-8") as env_vars:
            for env_var in env_vars.readlines():
                line = env_var.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    cmd_export(line)
    except (OSError, IOError):
        sys.stderr.write(f"lshell: unable to read environment file: {envfile}\n")
        return 1
    return 0


def _remember_directories(previous, conf):
    """Set what "cd -", $OLDPWD and $PWD stand for."""
    conf["oldpwd"] = os.environ["OLDPWD"] = previous
    os.environ["PWD"] = os.getcwd()


def cmd_cd(directory, conf):
    """implementation of the "cd" command"""
    # expand user's ~
    directory = os.path.expanduser(directory)

    # remove quotes if present
    directory = directory.strip("'").strip('"')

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
        to_previous = directory == "-"
        if to_previous:
            directory = conf["oldpwd"]

        # store current directory in oldpwd variable
        previous = os.getcwd()

        # change directory
        try:
            os.chdir(os.path.realpath(directory))
            conf["promptprint"] = utils.updateprompt(os.getcwd(), conf)
        except OSError as excp:
            sys.stdout.write(f"lshell: {directory}: {excp.strerror}\n")
            return 1, conf
        _remember_directories(previous, conf)
        if to_previous:
            print(os.getcwd(), flush=True)
    else:
        previous = os.getcwd()
        os.chdir(conf["home_path"])
        _remember_directories(previous, conf)
        conf["promptprint"] = utils.updateprompt(os.getcwd(), conf)

    return 0, conf


def check_background_jobs():
    """Check the status of background jobs and print a completion message if done."""
    active_jobs = []
    for idx, job in enumerate(BACKGROUND_JOBS, start=1):
        if job_is_running(job):
            active_jobs.append(job)
            continue

        _cancel_job_timeout(job)
        if getattr(job, "lshell_timeout_triggered", False):
            print(f"[{idx}]+  Timed Out               {_job_command(job)}")
            continue

        status = "Done" if job.returncode == 0 else "Failed"
        args = _job_command(job)
        # only print if the job has not been interrupted by the user
        if job.returncode != -2:
            print(f"[{idx}]+  {status}                    {args}")

    BACKGROUND_JOBS[:] = active_jobs


def get_job_status(job):
    """Return the status of a background job."""
    if getattr(job, "lshell_timeout_triggered", False):
        return "Timed Out"
    if job_is_running(job):
        status = "Stopped" if jobcontrol.is_stopped(job) else "Running"
    elif job.poll() == 0:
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
        if not job_is_running(job):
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


def _resume_in_foreground(job):
    """Continue a job, wait for it, and return its exit status."""

    class CtrlZForeground(Exception):
        """Raised when the foreground job is suspended with Ctrl+Z."""

    def handle_sigtstp(signum, frame):
        """Suspend the foreground job."""
        signal_job(job, signal.SIGSTOP)
        raise CtrlZForeground()

    job_control = getattr(job, "lshell_process_group", None)
    terminal = None
    if job_control and jobcontrol.controls_terminal():
        terminal = jobcontrol.ForegroundTerminal()

    stopped = False
    previous_sigtstp_handler = signal.getsignal(signal.SIGTSTP)
    try:
        signal.signal(signal.SIGTSTP, handle_sigtstp)
        print(_job_command(job))
        # Bring it to the foreground and wait
        if terminal:
            terminal.lend(job)
        signal_job(job, signal.SIGCONT)
        job.lshell_stopped = False
        if job_control:
            stopped = jobcontrol.wait_through_interrupts(job)
        else:
            for member in _job_members(job):
                member.wait()
    except CtrlZForeground:
        stopped = job_is_running(job)
    except KeyboardInterrupt:
        signal_job(job, signal.SIGINT)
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
    BACKGROUND_JOBS.remove(job)
    returncode = job.returncode or 0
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
        if job_is_running(job):
            return _resume_in_foreground(job)
    print(f"lshell: {job_type}: {job_id}: no such job")
    return 1
