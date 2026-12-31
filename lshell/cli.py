"""CLI entry points for lshell."""

import os
import signal
import sys
import uuid

from lshell import account
from lshell.config import diagnostics as policy_mode
from lshell import systemsetup as system_setup
from lshell import hardeninit as harden_init
from lshell import audit
from lshell import containment
from lshell import variables
from lshell.config.runtime import CheckConfig
from lshell.shellcmd import LshellTimeOut, ShellCmd


def main():
    """Main CLI entry point."""
    containment.name_process()
    account.update_environment()
    if len(sys.argv) > 1 and sys.argv[1] == "policy-show":
        sys.exit(policy_mode.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "setup-system":
        sys.exit(system_setup.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "harden-init":
        sys.exit(harden_init.main(sys.argv[2:]))

    args = sys.argv[1:]
    userconf = CheckConfig(args).returnconf()

    # Programs started from lshell may run "$SHELL -c". That child lshell only reads
    # the default configuration file: options are never passed on through the
    # environment, which users control. With another --config, disable the escape
    # instead of letting it apply a different policy.
    default_config = os.path.realpath(variables.configfile)
    if os.path.realpath(userconf["configfile"]) == default_config:
        os.environ["SHELL"] = os.path.realpath(sys.argv[0])
    else:
        os.environ["SHELL"] = "/usr/bin/false"

    userconf["session_id"] = os.environ.get("LSHELL_SESSION_ID", uuid.uuid4().hex)
    os.environ["LSHELL_SESSION_ID"] = userconf["session_id"]
    try:
        session_accountant = containment.SessionAccountant(userconf)
        session_accountant.acquire()
    except containment.ContainmentViolation as exception:
        logger = userconf.get("logpath")
        if logger:
            logger.critical(exception.log_message)
        audit.log_security_event(
            userconf,
            action="session_start",
            allowed=False,
            reason=exception.reason_code,
            command="lshell startup",
            level="warning",
            message="lshell runtime containment decision",
        )
        sys.stderr.write(exception.user_message + "\n")
        sys.exit(1)

    # Ctrl+Z and Ctrl+\ at the prompt do nothing. Unlike SIG_IGN, a handler is
    # not inherited by the commands.
    def ignore_signal(_signum, _frame):
        return None

    for signum in (signal.SIGTSTP, signal.SIGQUIT):
        signal.signal(signum, ignore_signal)

    cli = ShellCmd(userconf, args)
    try:
        while True:
            try:
                cli.cmdloop()
                break
            except KeyboardInterrupt:
                # Keep interactive sessions alive when Ctrl+C races outside
                # command-specific handlers.
                sys.stdout.write("\n")
                continue
            except EOFError:
                sys.stdout.write("\nExited on user request\n")
                sys.exit(0)
    except LshellTimeOut:
        userconf["logpath"].error("Timer expired")
        sys.stdout.write("\nTime is up.\n")
    finally:
        session_accountant.release()
