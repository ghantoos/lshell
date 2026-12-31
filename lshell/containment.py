"""Runtime containment helpers for per-session guardrails."""

import atexit
import contextlib
import errno
import json
import os
import signal
import stat
import tempfile
import uuid
from dataclasses import dataclass

from lshell import account

try:  # POSIX-only file lock support.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback.
    fcntl = None

try:  # POSIX rlimits.
    import resource
except ImportError:  # pragma: no cover - non-POSIX fallback.
    resource = None


RUNTIME_LIMIT_INT_KEYS = (
    "max_sessions_per_user",
    "max_background_jobs",
    "command_timeout",
    "max_processes",
)

# Other users can create these names first, so some spare ones are needed.
_MAX_STATE_DIRECTORIES = 100
_PROCESS_NAME = "lshell"


@dataclass(frozen=True)
class RuntimeLimits:
    """Resolved runtime limits for one shell session."""

    max_sessions_per_user: int = 0
    max_background_jobs: int = 0
    command_timeout: int = 0
    max_processes: int = 0


class ContainmentViolation(Exception):
    """Raised when a containment guardrail denies an action."""

    def __init__(self, reason_code, user_message, log_message):
        super().__init__(log_message)
        self.reason_code = reason_code
        self.user_message = user_message
        self.log_message = log_message


def reason_with_details(reason_code, **details):
    """Return a machine-readable reason with optional k=v details."""
    if not details:
        return reason_code
    ordered = ",".join(f"{key}={details[key]}" for key in sorted(details))
    return f"{reason_code} ({ordered})"


def _as_non_negative_int(conf, key):
    value = conf.get(key, 0)
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exception:
        raise ValueError(f"'{key}' must be an integer") from exception
    if parsed < 0:
        raise ValueError(f"'{key}' must be a non-negative integer")
    return parsed


def validate_runtime_config(conf):
    """Validate runtime containment keys from parsed config."""
    for key in RUNTIME_LIMIT_INT_KEYS:
        _as_non_negative_int(conf, key)


def get_runtime_limits(conf):
    """Return parsed runtime limits with disabled defaults."""
    return RuntimeLimits(
        max_sessions_per_user=_as_non_negative_int(conf, "max_sessions_per_user"),
        max_background_jobs=_as_non_negative_int(conf, "max_background_jobs"),
        command_timeout=_as_non_negative_int(conf, "command_timeout"),
        max_processes=_as_non_negative_int(conf, "max_processes"),
    )


def _is_private_directory(path):
    """Return True for a directory that only the current user can change."""
    status = os.lstat(path)
    return (
        stat.S_ISDIR(status.st_mode)
        and status.st_uid == os.geteuid()
        and not status.st_mode & 0o022
    )


def _session_state_root():
    """Return the directory that holds the session records, creating it if needed.

    The default one is private to the user. All sessions of a user must agree on it,
    so its name is predictable, and names taken by other users are skipped.
    """
    configured = os.environ.get("LSHELL_SESSION_DIR")
    if configured:
        return configured

    base = os.path.join(tempfile.gettempdir(), f"lshell-{os.geteuid()}")
    for number in range(_MAX_STATE_DIRECTORIES):
        path = f"{base}-{number}" if number else base
        with contextlib.suppress(FileExistsError):
            os.mkdir(path, mode=0o700)
        if _is_private_directory(path):
            return path
    raise FileExistsError(errno.EEXIST, "no usable session directory", base)


def _sanitize_component(value):
    safe = []
    for char in str(value or ""):
        if char.isalnum() or char in {".", "_", "-"}:
            safe.append(char)
        else:
            safe.append("_")
    sanitized = "".join(safe).strip("._")
    return sanitized or "unknown"


def _read_proc_start_time(pid):
    """Return process start time ticks from /proc when available."""
    stat_path = f"/proc/{pid}/stat"
    try:
        with open(stat_path, "r", encoding="utf-8") as handle:
            fields = handle.read().split()
    except OSError:
        return None

    if len(fields) < 22:
        return None
    return fields[21]


def name_process():
    """Give this process the name that pgrep and running_sessions() look for (Linux)."""
    with contextlib.suppress(OSError):
        with open("/proc/self/comm", "w", encoding="ascii") as comm:
            comm.write(_PROCESS_NAME)


def _session_of_process(pid):
    """Return (parent, LOGNAME) for a process of this user that runs lshell, or None."""
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return None
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            name, _separator, fields = handle.read().rpartition(")")
        with open(f"/proc/{pid}/environ", "rb") as handle:
            environment = handle.read().split(b"\0")
    except (OSError, ValueError):
        return None
    if name.partition("(")[2] != _PROCESS_NAME:
        return None
    names = [item[8:] for item in environment if item.startswith(b"LOGNAME=")]
    return int(fields.split()[1]), os.fsdecode(names[0]) if names else None


def running_sessions(username):
    """Count the other sessions of a user by their processes, or return None without /proc.

    Users can delete the records of their sessions, for example with SFTP.
    """
    if _session_of_process(os.getpid()) is None:
        return None
    processes = [int(name) for name in os.listdir("/proc") if name.isdigit()]
    found = {pid: _session_of_process(pid) for pid in processes if pid != os.getpid()}
    sessions = {pid: session for pid, session in found.items() if session}
    # The child of a session has the same name until it starts its program. Accounts
    # can share a user id.
    return sum(
        parent not in sessions and _account_name(logname) in (None, username)
        for parent, logname in sessions.values()
    )


def _account_name(logname):
    """Return the name that a session of this user takes from its LOGNAME, or None."""
    entry = account.find(os.getuid(), logname) if logname else None
    return entry.pw_name if entry else logname


def _is_pid_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError as exception:
        if exception.errno == errno.ESRCH:
            return False
        if exception.errno == errno.EPERM:
            return True
        return False
    return True


def _matches_running_process(record):
    """Return True when record points to a still-running PID."""
    try:
        pid = int(record.get("pid", 0))
    except (TypeError, ValueError):
        return False

    if pid <= 0 or not _is_pid_alive(pid):
        return False

    expected_start = record.get("pid_start")
    if not expected_start:
        return True

    current_start = _read_proc_start_time(pid)
    if current_start is None:
        return True

    return str(expected_start) == str(current_start)


class SessionAccountant:
    """Track active shell sessions per user using lock-protected files."""

    def __init__(self, conf):
        self.conf = conf
        self.limits = get_runtime_limits(conf)
        self.username = str(conf.get("username") or os.environ.get("USER") or "unknown")
        self.session_id = str(conf.get("session_id") or uuid.uuid4().hex)
        self.user_dir = None
        self.session_file = None
        if self.limits.max_sessions_per_user > 0:
            self._locate_records()
        self._registered = False
        self._previous_signal_handlers = {}

    def _locate_records(self):
        """Set the paths of the session records.

        Other users can prevent it. Refuse the session if nothing else can count.
        """
        try:
            self.user_dir = os.path.join(
                _session_state_root(), _sanitize_component(self.username)
            )
            os.makedirs(self.user_dir, mode=0o700, exist_ok=True)
        except OSError as exception:
            self.user_dir = None
            if running_sessions(self.username) is not None:
                return
            raise ContainmentViolation(
                reason_code=reason_with_details(
                    "runtime_limit.session_records_unavailable", user=self.username
                ),
                user_message="lshell: session denied: cannot count active sessions",
                log_message=(
                    "lshell: runtime containment denied session start: "
                    f"user={self.username}, cannot use {exception.filename}: "
                    f"{exception.strerror}"
                ),
            ) from exception
        self.session_file = os.path.join(
            self.user_dir,
            f"session-{_sanitize_component(self.session_id)}-{os.getpid()}.json",
        )

    @contextlib.contextmanager
    def _user_lock(self):
        os.makedirs(self.user_dir, mode=0o700, exist_ok=True)
        lock_path = os.path.join(self.user_dir, ".lock")
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def _read_session_record(self, path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError, ValueError):
            return None

    def _write_session_record(self):
        payload = {
            "pid": os.getpid(),
            "pid_start": _read_proc_start_time(os.getpid()),
            "session_id": self.session_id,
            "username": self.username,
        }
        with open(self.session_file, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)

    def _active_sessions_locked(self):
        active = []
        for entry in os.listdir(self.user_dir):
            if not (entry.startswith("session-") and entry.endswith(".json")):
                continue
            path = os.path.join(self.user_dir, entry)
            record = self._read_session_record(path)
            if not record or not _matches_running_process(record):
                with contextlib.suppress(OSError):
                    os.remove(path)
                continue
            active.append(path)
        return active

    def acquire(self):
        """Register this session and enforce max concurrent sessions per user."""
        max_sessions = self.limits.max_sessions_per_user
        if max_sessions <= 0:
            return

        # Without records there is no lock. Sessions that start together then all count
        # each other, so they can only be refused too early.
        with self._user_lock() if self.user_dir else contextlib.nullcontext():
            active_sessions = running_sessions(self.username) or 0
            if self.user_dir:
                active_sessions = max(active_sessions, len(self._active_sessions_locked()))
            if active_sessions >= max_sessions:
                reason = reason_with_details(
                    "runtime_limit.max_sessions_per_user_exceeded",
                    active=active_sessions,
                    limit=max_sessions,
                    user=self.username,
                )
                raise ContainmentViolation(
                    reason_code=reason,
                    user_message=(
                        "lshell: session denied: "
                        f"max_sessions_per_user={max_sessions} reached"
                    ),
                    log_message=(
                        "lshell: runtime containment denied session start: "
                        f"user={self.username}, active={active_sessions}, "
                        f"limit={max_sessions}"
                    ),
                )
            if self.user_dir:
                self._write_session_record()

        if not self._registered:
            atexit.register(self.release)
            self._install_signal_handlers()
            self._registered = True

    def release(self):
        """Remove this session from accounting storage."""
        if self.limits.max_sessions_per_user <= 0:
            return

        if not self.session_file:
            return

        with contextlib.suppress(OSError):
            with self._user_lock():
                with contextlib.suppress(OSError):
                    os.remove(self.session_file)

        self._restore_signal_handlers()

    def _install_signal_handlers(self):
        for sig_name in ("SIGHUP", "SIGTERM"):
            signum = getattr(signal, sig_name, None)
            if signum is None:
                continue
            previous = signal.getsignal(signum)
            self._previous_signal_handlers[signum] = previous
            signal.signal(signum, self._signal_cleanup_handler)

    def _restore_signal_handlers(self):
        for signum, previous in self._previous_signal_handlers.items():
            with contextlib.suppress(OSError, ValueError):
                signal.signal(signum, previous)
        self._previous_signal_handlers.clear()

    def _signal_cleanup_handler(self, signum, frame):
        self.release()
        previous = self._previous_signal_handlers.get(signum, signal.SIG_DFL)
        if callable(previous):
            previous(signum, frame)
            return
        if previous == signal.SIG_IGN:
            return
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)


def apply_rlimits(limits, resource_module=None):
    """Apply configured rlimits in the current process context."""
    if resource_module is None:
        resource_module = resource

    unsupported = []
    if resource_module is None:
        if limits.max_processes > 0:
            unsupported.append("max_processes")
        return unsupported

    if limits.max_processes > 0:
        rlimit_nproc = getattr(resource_module, "RLIMIT_NPROC", None)
        if rlimit_nproc is None:
            unsupported.append("max_processes")
        else:
            try:
                resource_module.setrlimit(
                    rlimit_nproc,
                    (limits.max_processes, limits.max_processes),
                )
            except (OSError, ValueError):
                unsupported.append("max_processes")

    return unsupported


def unsupported_rlimits(limits, resource_module=None):
    """Return containment limit keys unsupported by the current platform."""
    if resource_module is None:
        resource_module = resource

    unsupported = []
    if resource_module is None:
        if limits.max_processes > 0:
            unsupported.append("max_processes")
        return unsupported

    if limits.max_processes > 0 and getattr(resource_module, "RLIMIT_NPROC", None) is None:
        unsupported.append("max_processes")

    return unsupported


def build_preexec_fn(detached_session, limits, enter_group=None):
    """Build subprocess pre-exec hook to apply process/session limits.

    enter_group is called to join a process group, when lshell does job control.
    """

    def _preexec():
        if enter_group is not None:
            enter_group()
        elif detached_session:
            os.setsid()
        apply_rlimits(limits)

    return _preexec
