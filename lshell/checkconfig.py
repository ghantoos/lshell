"""This module contains the checkconfig class of lshell"""

import sys
import os
import configparser
from getpass import getuser
import string
import re
import getopt
import shutil
import logging
import grp
import time
import glob
import subprocess
from logging.handlers import SysLogHandler

# import lshell specifics
from lshell import utils
from lshell import variables
from lshell import builtincmd
from lshell import configschema
from lshell import audit
from lshell import configured_files
from lshell import containment


class InvalidConfig(SystemExit):
    """The configuration files have a mistake, which was reported.

    It ends lshell at login. An open session keeps its policy instead.
    """


class CheckConfig:
    """Check the configuration file."""

    def noexec_library_usable(self, path_noexec):
        """Return True when a noexec library can be safely preloaded."""
        probe_env = dict(os.environ)
        probe_env["LD_PRELOAD"] = path_noexec
        probe_env.pop("BASH_ENV", None)
        probe_env.pop("ENV", None)
        true_binary = shutil.which("true")
        env_binary = shutil.which("env")
        if not true_binary or not env_binary:
            return False

        def probe(*command):
            return subprocess.run(
                list(command),
                env=probe_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode

        try:
            # Commands must still start with the library, but not run other ones. The
            # dynamic loader ignores a file that is not a library.
            return probe(true_binary) == 0 and probe(env_binary, true_binary) != 0
        except OSError:
            # The check did not start, which tells nothing about the library.
            return True

    def __init__(self, args, refresh=None, stdin=None, stdout=None, stderr=None):
        """Force the calling of the methods below"""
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

        self.refresh = refresh
        self.conf = {}
        self.conf, self.arguments = self.getoptions(args, self.conf)
        configfile = self.conf["configfile"]
        self.check_config_file_exists(configfile)
        self.conf["config_mtime"] = self.get_config_mtime(configfile)
        self.check_config_file(configfile)
        self.get_global()
        self.check_log()
        self.check_script()
        self.get_config()
        self.check_user_integrity()
        self.get_config_user()
        self.check_env()
        self.set_noexec()

    def check_config_file_exists(self, configfile):
        """Check if the configuration file exists, else exit with error"""
        if not os.path.exists(configfile):
            if self.refresh:
                raise InvalidConfig(1)
            self.stderr.write("lshell: config file doesn't exist\n")
            utils.usage()

    def check_script(self):
        """Check if lshell is invoked with the correct binary and script extension"""
        if sys.argv[0].endswith("bin/lshell") and sys.argv[-1].endswith(".lsh"):
            script_path = os.path.realpath(sys.argv[-1])
            self.log.debug(f"Detected script mode: {script_path}")
            if not os.path.isfile(script_path):
                self.log.error(f"Script file not found: {script_path}")
                sys.exit(1)
            else:
                self.conf["script"] = script_path

    def getoptions(self, arguments, conf):
        """This method checks the usage. lshell.py must be called with a
        configuration file.
        If no configuration file is specified, it will set the configuration
        file path to /etc/lshell.conf
        """
        # set configfile as default configuration file
        conf["configfile"] = variables.configfile

        try:
            optlist, args = getopt.getopt(arguments, "hc:", variables.configparams)
        except getopt.GetoptError:
            self.stderr.write("lshell: missing or unknown argument(s)\n")
            utils.usage()

        for option, value in optlist:
            if option in ["--config"]:
                conf["configfile"] = os.path.realpath(value)
            if option in ["--log"]:
                conf["logpath"] = os.path.realpath(value)
            if f"{option[2:]}=" in variables.configparams:
                conf[option[2:]] = value
            if option in ["-c"]:
                conf["ssh"] = value.strip()
            if option in ["-h", "--help"]:
                utils.usage(exitcode=0)
            if option in ["--version"]:
                utils.version()

        # if lshell is invoked using shh autorized_keys file e.g.
        # command="/usr/bin/lshell", ssh-dss ....
        if "SSH_ORIGINAL_COMMAND" in os.environ:
            conf["ssh"] = os.environ["SSH_ORIGINAL_COMMAND"]

        return conf, args

    def check_env(self):
        """Load environment variable set in configuration file"""
        if "env_vars" in self.conf:
            env_vars = self.conf["env_vars"]
            for key in env_vars.keys():
                os.environ[key] = str(env_vars[key])

        # Check paths to files that contain env vars
        if "env_vars_files" in self.conf:
            for envfile in self.conf["env_vars_files"]:
                path = os.path.expanduser(os.path.expandvars(envfile))
                if configured_files.resolve(path, self.conf) is None:
                    self.stderr.write(
                        f"lshell: env_vars_files: {path} is a link to a forbidden path\n"
                    )
                    continue
                builtincmd.cmd_source(envfile)

    def check_config_file(self, file):
        """This method checks the existence of the given configuration
        file passed via command line arguments
        """
        if not os.path.exists(file):
            self.stderr.write("lshell: config file doesn't exist\n")
            utils.usage()
        else:
            self.config = configparser.ConfigParser(interpolation=None)

    def get_global(self):
        """Loads the [global] parameters from the configuration file"""
        try:
            self.config.read(self.conf["configfile"])
        except (
            configparser.MissingSectionHeaderError,
            configparser.ParsingError,
        ) as argument:
            self.stderr.write(f"lshell: invalid config file: {argument}\n")
            raise InvalidConfig(1) from argument

        if not self.config.has_section("global"):
            self.stderr.write("lshell: config file missing [global] section\n")
            raise InvalidConfig(1)

        for item in self.config.items("global"):
            if item[0] not in self.conf:
                self.conf[item[0]] = item[1]

    def check_log(self):
        """Sets the log level and log file"""
        # define log levels dict
        self.levels = {
            1: logging.CRITICAL,
            2: logging.ERROR,
            3: logging.WARNING,
            4: logging.DEBUG,
        }

        # create logger for lshell application
        if self.conf.get("syslogname"):
            try:
                logname = str(self.conf["syslogname"])
            except (SyntaxError, NameError, TypeError):
                sys.stderr.write("lshell: syslogname must be a string\n")
                sys.exit(1)
        else:
            logname = "lshell"

        logger = logging.getLogger(f"{logname}.{self.conf['config_mtime']}")

        # close any logger handler/filters if exists
        # this is useful if configuration is reloaded
        for loghandler in logger.handlers:
            try:
                logging.shutdown(loghandler)
            except TypeError:
                pass
        for logfilter in logger.filters:
            logger.removeFilter(logfilter)

        logger.setLevel(logging.DEBUG)

        # set log to output error on stderr
        logsterr = logging.StreamHandler()
        logger.addHandler(logsterr)
        logsterr.setFormatter(logging.Formatter("%(message)s"))
        logsterr.setLevel(logging.CRITICAL)

        # log level must be 1, 2, 3 , 4 or 0
        if "loglevel" not in self.conf:
            self.conf["loglevel"] = 0
        try:
            self.conf["loglevel"] = int(self.conf["loglevel"])
        except ValueError:
            self.conf["loglevel"] = 0
        if self.conf["loglevel"] > 4:
            self.conf["loglevel"] = 4
        elif self.conf["loglevel"] < 0:
            self.conf["loglevel"] = 0

        try:
            structured_audit_enabled = int(self.conf.get("security_audit_json", 0)) == 1
        except (TypeError, ValueError):
            structured_audit_enabled = False

        if structured_audit_enabled:
            formatter = audit.EcsJsonFormatter()
            syslogformatter = audit.EcsJsonFormatter()
        else:
            formatter = audit.TextFormatter(f"%(asctime)s ({getuser()}): %(message)s")
            syslogformatter = audit.TextFormatter(
                f"{logname}[{os.getpid()}]: {getuser()}: %(message)s"
            )

        # Without %u, users share one file and all have to write to it.
        personal = "%u" in str(self.conf.get("logfilename") or "%u")
        # read logfilename is exists, and set logfilename
        if self.conf.get("logfilename"):
            try:
                logfilename = str(self.conf["logfilename"])
            except (SyntaxError, NameError, TypeError):
                sys.stderr.write("lshell: logfilename must be a string\n")
                sys.exit(1)
            currentime = time.localtime()
            logfilename = logfilename.replace("%y", f"{currentime[0]}")
            logfilename = logfilename.replace("%m", f"{currentime[1]:02d}")
            logfilename = logfilename.replace("%d", f"{currentime[2]:02d}")
            logfilename = logfilename.replace(
                "%h", f"{currentime[3]:02d}{currentime[4]:02d}"
            )
            logfilename = logfilename.replace("%u", getuser())
        else:
            logfilename = getuser()

        log_directory = self.conf["logpath"]

        if self.conf["loglevel"] > 0:
            try:
                if logfilename == "syslog":
                    syslog = SysLogHandler(address="/dev/log")
                    syslog.setFormatter(syslogformatter)
                    syslog.setLevel(self.levels[self.conf["loglevel"]])
                    logger.addHandler(syslog)
                else:
                    # if log file is writable add new log file handler
                    logfile = os.path.join(log_directory, logfilename + ".log")
                    configured_files.prepare_log(logfile, personal)
                    # set logging handler
                    self.logfile = logging.FileHandler(logfile)
                    self.logfile.setFormatter(formatter)
                    self.logfile.setLevel(self.levels[self.conf["loglevel"]])
                    logger.addHandler(self.logfile)

            except IOError:
                pass

        self.conf["logpath"] = logger
        self.log = logger

    def get_config(self):
        """Load default, group and user configuration. Then merge them all.
        The load priority is done in the following order:
            1- User section
            2- Group section
            3- Default section
        """
        try:
            self.config.read(self.conf["configfile"])

            # list the include_dir directory and read configuration files
            if "include_dir" in self.conf:
                self.conf["include_dir_conf"] = glob.glob(f"{self.conf['include_dir']}*")
                self.config.read(self.conf["include_dir_conf"])
        except configparser.Error as exception:
            self.log.critical(f"lshell: invalid config file: {exception}")
            raise InvalidConfig(1) from exception

        self.user = getuser()

        self.conf_raw = {}

        # get 'default' configuration if any
        self.get_config_sub("default")

        # get groups configuration if any.
        # for each group the user belongs to, check if specific configuration
        # exists.  The primary group has the highest priority.
        grplist = os.getgroups()
        grplist.reverse()
        for gid in grplist:
            try:
                grpname = grp.getgrgid(gid)[0]
                section = "grp:" + grpname
                self.get_config_sub(section)
            except KeyError:
                pass

        # get user configuration if any
        self.get_config_sub(self.user)
        self.get_config_sub(f"user:{self.user}")

    def get_config_sub(self, section):
        """this function is used to interpret the configuration +/-,
        'all' etc.
        """
        # convert commandline options from dict to list of tuples, in order to
        # merge them with the output of the config parser
        conf = []
        for key in self.conf:
            if key not in ["config_mtime", "logpath"]:
                conf.append((key, self.conf[key]))

        if self.config.has_section(section):
            conf = list(self.config.items(section)) + conf
            for item in conf:
                key = item[0]
                value = item[1]
                # if string, then split
                split = [""]
                if isinstance(value, str):
                    split = re.split(r"((?:\+|-)\s*\[[^\]]+\])", value)
                if len(split) > 1 and key in [
                    "path",
                    "overssh",
                    "allowed",
                    "allowed_shell_escape",
                    "allowed_file_extensions",
                    "forbidden",
                ]:
                    for stuff in split:
                        if not stuff.strip():
                            continue
                        if stuff.startswith("-") or stuff.startswith("+"):
                            self.conf_raw.update(
                                self.minusplus(self.conf_raw, key, stuff)
                            )
                        elif configschema.is_all_literal(stuff):
                            if key == "allowed":
                                self.conf_raw.update({key: self.expand_all()})
                            else:
                                self.log.critical(
                                    f"lshell: config: '{key}' cannot be set to 'all'"
                                )
                                raise InvalidConfig(1)
                        elif stuff and key == "path":
                            patterns = self._parse_config_value(stuff, key)
                            liste = [configured_files.path_entries(patterns), ""]
                            self.conf_raw.update({key: str(liste)})
                        elif stuff and isinstance(
                            self._parse_config_value(stuff, key), list
                        ):
                            self.conf_raw.update({key: stuff})
                # case allowed/sudo_commands is set to all
                elif key == "allowed" and configschema.is_all_literal(split[0]):
                    self.conf_raw.update({key: self.expand_all()})
                elif key == "allowed_shell_escape" and configschema.is_all_literal(
                    split[0]
                ):
                    self.log.critical(
                        "lshell: config: 'allowed_shell_escape' cannot be set to 'all'"
                    )
                    raise InvalidConfig(1)
                elif key == "path":
                    patterns = self._parse_config_value(value, "path")
                    liste = [configured_files.path_entries(patterns), ""]
                    self.conf_raw.update({key: str(liste)})
                else:
                    self.conf_raw.update(dict([item]))

    def minusplus(self, confdict, key, extra):
        """update configuration lists containing -/+ operators"""
        if key in confdict:
            liste = self._parse_config_value(confdict[key], key)
        elif key == "path":
            liste = ["", ""]
        else:
            liste = []

        sublist = self._parse_config_value(extra[1:], key)
        if extra.startswith("+"):
            if key == "path":
                for path in sublist:
                    liste[0] += os.path.realpath(path) + "/|"
            else:
                for item in sublist:
                    liste.append(item)
        elif extra.startswith("-"):
            if key == "path":
                for path in sublist:
                    liste[1] += os.path.realpath(path) + "/|"
            else:
                for item in sublist:
                    if item in liste:
                        liste.remove(item)
                    else:
                        self.log.error(
                            f"lshell: config: -['{item}'] ignored in '{key}' list."
                        )
        return {key: str(liste)}

    def expand_all(self):
        """expand allowed, if set to 'all'"""
        # initialize list to common shell built-ins
        expanded_all = [
            "bg",
            "break",
            "case",
            "cd",
            "continue",
            "eval",
            "exec",
            "exit",
            "fg",
            "if",
            "jobs",
            "kill",
            "login",
            "logout",
            "set",
            "shift",
            "stop",
            "suspend",
            "umask",
            "unset",
            "wait",
            "while",
        ]
        for directory in os.environ["PATH"].split(":"):
            if os.path.exists(directory):
                for item in os.listdir(directory):
                    if os.access(os.path.join(directory, item), os.X_OK):
                        expanded_all.append(item)
            else:
                self.log.error(
                    f'lshell: config: PATH entry "{directory}" does not exist'
                )

        return str(expanded_all)

    def _parse_config_value(self, value, key=""):
        """Safely parse config values and enforce key schema."""
        try:
            return configschema.parse_config_value(value, key)
        except ValueError as exception:
            self.log.critical(f"lshell: config: {exception}")
            raise InvalidConfig(1) from exception

    def _parse_history_file(self):
        """Parse and validate history_file from raw config."""
        history_value = self.conf_raw["history_file"].replace(
            "%u", self.conf["username"]
        )
        if (
            isinstance(history_value, str)
            and len(history_value) >= 2
            and history_value[0] in ("'", '"')
            and history_value[-1] == history_value[0]
        ):
            parsed = self._parse_config_value(history_value, "history_file")
        else:
            parsed = history_value

        if not isinstance(parsed, str):
            self.log.error(f"lshell: config: history file error: {history_value}")
            sys.exit(1)
        return parsed

    def check_user_integrity(self):
        """This method checks if all the required fields by user are present
        for the present user.
        In case fields are missing, the user is notified and exited from lshell
        """
        for item in variables.required_config:
            if item not in self.conf_raw:
                self.log.critical(f"lshell: missing parameter '{item}'")
                self.log.critical(
                    f"lshell: add it in the [{self.user}] or [default] section of config file."
                )
                raise InvalidConfig(1)

    def get_config_user(self):
        """Once all the checks above have passed, the configuration files
        values are entered in a dict to be used by the command line it self.
        The lshell command line is then launched!
        """
        # first, check user's loglevel
        if "loglevel" in self.conf_raw:
            try:
                self.conf["loglevel"] = int(self.conf_raw["loglevel"])
            except ValueError:
                pass
            if self.conf["loglevel"] > 4:
                self.conf["loglevel"] = 4
            elif self.conf["loglevel"] < 0:
                self.conf["loglevel"] = 0

            # if log file exists:
            try:
                self.logfile.setLevel(self.levels[self.conf["loglevel"]])
            except AttributeError:
                pass

        for item in [
            "allowed",
            "allowed_shell_escape",
            "allowed_file_extensions",
            "forbidden",
            "sudo_commands",
            "warning_counter",
            "env_vars",
            "env_vars_files",
            "timer",
            "scp",
            "scp_upload",
            "scp_download",
            "sftp",
            "overssh",
            "strict",
            "aliases",
            "messages",
            "prompt",
            "prompt_short",
            "allowed_cmd_path",
            "history_size",
            "login_script",
            "winscp",
            "disable_exit",
            "policy_commands",
            "quiet",
            "security_audit_json",
            "max_sessions_per_user",
            "max_background_jobs",
            "command_timeout",
            "max_processes",
        ]:
            try:
                if len(self.conf_raw[item]) == 0:
                    self.conf[item] = ""
                else:
                    self.conf[item] = self._parse_config_value(
                        self.conf_raw[item], item
                    )
            except KeyError:
                if item in [
                    "allowed",
                    "allowed_shell_escape",
                    "allowed_file_extensions",
                    "overssh",
                    "sudo_commands",
                    "env_vars_files",
                ]:
                    self.conf[item] = []
                elif item in ["history_size"]:
                    self.conf[item] = -1
                elif item in ["policy_commands"]:
                    self.conf[item] = 1
                # default scp is allowed
                elif item in ["scp_upload", "scp_download"]:
                    self.conf[item] = 1
                elif item in ["aliases", "env_vars", "messages"]:
                    self.conf[item] = {}
                # do not set the variable
                elif item in ["prompt"]:
                    continue
                else:
                    self.conf[item] = 0
            except TypeError:
                self.log.critical(
                    f"lshell: invalid value in '{item}'. Check the configuration file."
                )
                sys.exit(1)

        if self.conf["prompt_short"] not in [0, 1, 2]:
            self.log.critical("lshell: config: 'prompt_short' must be 0, 1, or 2")
            sys.exit(1)

        try:
            containment.validate_runtime_config(self.conf)
        except ValueError as exception:
            self.log.critical(f"lshell: config: {exception}")
            sys.exit(1)

        self.conf["username"] = self.user

        if "umask" in self.conf_raw:
            umask_raw = str(self.conf_raw["umask"]).strip().strip("'\"")
            if not re.fullmatch(r"[0-7]{1,4}", umask_raw):
                self.log.critical(
                    "lshell: config: umask must be an octal value (0000-0777), "
                    f"got: {self.conf_raw['umask']}"
                )
                sys.exit(1)
            self.conf["umask"] = umask_raw.zfill(4)
            os.umask(int(self.conf["umask"], 8))

        if "home_path" in self.conf_raw:
            home_path = self.conf_raw["home_path"]
            home_path = home_path.replace("%u", self.conf["username"])
            self.conf_raw["home_path"] = home_path
            self.conf["home_path"] = os.path.normpath(
                self._parse_config_value(self.conf_raw["home_path"], "home_path")
            )
        else:
            self.conf["home_path"] = os.environ["HOME"]

        # initialize previous path to home path
        self.conf["oldpwd"] = self.conf["home_path"]

        if "path" in self.conf_raw:
            self.conf["path"] = self._parse_config_value(self.conf_raw["path"], "path")
            self.conf["path"][0] += os.path.realpath(self.conf["home_path"])
        else:
            self.conf["path"] = ["", ""]
            self.conf["path"][0] = os.path.realpath(self.conf["home_path"])

        if "env_path" in self.conf_raw:
            self.conf["env_path"] = self._parse_config_value(
                self.conf_raw["env_path"], "env_path"
            )
        else:
            self.conf["env_path"] = ""

        if "scpforce" in self.conf_raw:
            self.conf_raw["scpforce"] = self._parse_config_value(
                self.conf_raw["scpforce"]
            )
            try:
                if os.path.exists(self.conf_raw["scpforce"]):
                    self.conf["scpforce"] = self.conf_raw["scpforce"]
                else:
                    self.log.error(
                        f"lshell: config: scpforce no such directory: {self.conf_raw['scpforce']}"
                    )
            except TypeError:
                self.log.error("lshell: config: scpforce must be a string")

        if "intro" in self.conf_raw:
            self.conf["intro"] = self._parse_config_value(self.conf_raw["intro"])
        else:
            self.conf["intro"] = variables.INTRO

        if os.path.isdir(self.conf["home_path"]):
            # change dir to home when initially loading the configuration
            if self.refresh is None:
                os.chdir(self.conf["home_path"])
            # if reloading the configuration, do not change directory
            else:
                pass
        else:
            self.log.critical(
                f'lshell: home directory "{self.conf["home_path"]}" does not exist'
            )
            sys.exit(1)

        if "history_file" in self.conf_raw:
            try:
                self.conf["history_file"] = self._parse_history_file()
            except (KeyError, TypeError):
                self.log.error(
                    f"lshell: config: history file error: {self.conf_raw.get('history_file')}"
                )
        else:
            self.conf["history_file"] = variables.HISTORY_FILE

        if not self.conf["history_file"].startswith("/"):
            self.conf["history_file"] = (
                f"{self.conf['home_path']}/{self.conf['history_file']}"
            )

        if self.conf["env_path"]:
            new_path = f"{self.conf['env_path']}:{os.environ['PATH']}"

            # Check if the new path is valid
            if all(
                c in string.ascii_letters + string.digits + "/:-_." for c in new_path
            ) and not new_path.startswith(":"):
                os.environ["PATH"] = new_path
            else:
                self.stderr.write(
                    f"lshell: config: env_path must be a valid $PATH: {self.conf['env_path']}\n"
                )
                sys.exit(1)

        # append default commands to allowed list
        self.conf["allowed"] += list(set(builtincmd.builtins_list) - set(["export"]))

        # Optionally hide policy introspection commands from users.
        if self.conf.get("policy_commands") != 1:
            self.conf["allowed"] = [
                cmd
                for cmd in self.conf["allowed"]
                if cmd not in builtincmd.POLICY_COMMANDS
            ]

        # in case sudo_commands is not empty, append sudo to allowed commands
        if self.conf["sudo_commands"]:
            self.conf["allowed"].append("sudo")

        # add all commands present in allowed_cmd_path if specified
        if self.conf["allowed_cmd_path"]:
            for path in self.conf["allowed_cmd_path"]:
                # add path to PATH env variable
                os.environ["PATH"] += f":{path}"
                # find executable file, and add them to allowed commands
                for item in os.listdir(path):
                    cmd = os.path.join(path, item)
                    if os.access(cmd, os.X_OK):
                        self.conf["allowed"].append(item)

        # case sudo_commands set to 'all', expand to all 'allowed' commands
        if "sudo_commands" in self.conf_raw and configschema.is_all_literal(
            str(self.conf_raw["sudo_commands"])
        ):
            # Keep shell-internal builtins out of sudo all-expansion while
            # preserving `ls`, which is executed via exec_cmd in lshell.
            exclude = [cmd for cmd in builtincmd.builtins_list if cmd != "ls"] + ["sudo"]
            self.conf["sudo_commands"] = list(
                dict.fromkeys(x for x in self.conf["allowed"] if x not in exclude)
            )

        # sort lsudo commands
        self.conf["sudo_commands"].sort()

        # Enable colored `ls` output by default while preserving explicit aliases.
        ls_color_alias = None
        self.conf["_auto_ls_alias"] = False
        if sys.platform.startswith("linux"):
            ls_color_alias = "ls --color=auto"
        elif sys.platform == "darwin" or "bsd" in sys.platform:
            ls_color_alias = "ls -G"

        if (
            ls_color_alias
            and "ls" in self.conf["allowed"]
            and isinstance(self.conf.get("aliases"), dict)
            and "ls" not in self.conf["aliases"]
        ):
            self.conf["aliases"]["ls"] = ls_color_alias
            self.conf["_auto_ls_alias"] = True

        # in case winscp is set, load the needed configuration
        if "winscp" in self.conf and self.conf["winscp"] == 1:
            # add minimum commands required for WinSCP to work
            self.conf["allowed"].extend(
                ["scp", "env", "pwd", "groups", "unset", "unalias"]
            )
            # WinSCP mode expects scp(1) transfers to be fully enabled.
            self.conf["scp_upload"] = 1
            self.conf["scp_download"] = 1
            # scpforce applies only to forced SSH scp uploads and is ignored
            # by WinSCP mode (which runs scp within session).
            self.conf.pop("scpforce", None)
            # remove duplicate commands, in case added in the above extension
            self.conf["allowed"] = list(set(self.conf["allowed"]))
            # allow the use of semicolon
            if ";" in self.conf["forbidden"]:
                self.conf["forbidden"].remove(";")

            self.log.error("WinSCP session started")

    def set_noexec(self):
        """This method checks the existence of the sudo_noexec library."""

        # check if alternative path is set in configuration file
        if "path_noexec" in self.conf_raw:
            self.conf["path_noexec"] = self._parse_config_value(
                self.conf_raw["path_noexec"]
            )
            # if path_noexec is empty, disable LD_PRELOAD
            # /!\ this feature should be used at the administrator's own risks!
            if self.conf["path_noexec"] == "":
                return
            if not os.path.exists(self.conf["path_noexec"]):
                self.log.critical(
                    "lshell: config: 'path_noexec': "
                    f"{self.conf['path_noexec']} no such file or directory"
                )
                sys.exit(2)
        else:
            # go through the list of standard lib locations
            for path_lib in variables.NOEXEC_LIBRARIES:
                if os.path.exists(path_lib):
                    self.conf["path_noexec"] = path_lib
                    break

        # in case the library was found, set the LD_PRELOAD aliases
        if self.conf.get("path_noexec") and not self.noexec_library_usable(
            self.conf["path_noexec"]
        ):
            self.log.error(
                f"lshell: disabling incompatible noexec library: {self.conf['path_noexec']}"
            )
            self.conf.pop("path_noexec", None)

        if not self.conf.get("path_noexec"):
            # if sudo_noexec.so file is not found,  write error in log file,
            # but don't exit tp  prevent strict dependency on sudo noexec lib
            self.log.error("lshell: noexec library not found")

        self.conf["allowed"] += self.conf["allowed_shell_escape"]

    def get_config_mtime(self, configfile):
        """get configuration file modification time, and store in the
        configuration dict. This should then be used to reload the
        configuration dynamically upon file changes
        """
        try:
            return os.path.getmtime(configfile)
        except OSError as exception:  # deleted just now
            raise InvalidConfig(1) from exception

    def returnconf(self):
        """returns the configuration dict"""
        return self.conf
