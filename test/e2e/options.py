"""The options of lshell.conf as administrators use them, seen by their users."""

import json
import re
import textwrap
import time
import unittest

from test.e2e.support import (
    CTRL_C, CTRL_D, SSH_OPTIONS, Terminal, UserTest, create_account, on_server,
)  # fmt: skip


class OptionsTest(UserTest):
    """Every test creates the account again, with its own configuration."""

    name = ""

    def configure(self, config="", files="", **options):
        """Create the account. The options replace the usual ones."""
        self.user = self.name
        values = {
            "prompt": "'P'",
            "allowed": "['cat', 'echo', 'grep', 'ls', 'pwd']",
            "forbidden": "[]",
            "warning_counter": "-1",
            **options,
        }
        lines = [f"[{self.name}]", *(f"{name} : {value}" for name, value in values.items())]
        create_account(self.name, "\n".join(lines) + "\n" + textwrap.dedent(config), files=files)

    def first_prompt(self, prompt):
        """Open a session that has another prompt."""
        window = Terminal(["ssh", *SSH_OPTIONS, "-tt", self.account], prompt=prompt)
        self.addCleanup(window.close)
        window.greeting = window.wait()
        return window


class TestCommands(OptionsTest):
    """allowed, forbidden, aliases, and the directories of programs."""

    name = "carl"

    def test_everything_except(self):
        """'all' - [...] and lists that are added (issue 213)."""
        self.configure(allowed="'all' - ['id', 'python3'] + ['export']")
        window = self.login()
        self.assertEqual(window.run("whoami").strip(), self.name)
        self.assertEqual(window.run("seq 2 | tail -n 1").strip(), "2")
        for line in ("id", "python3 -c 1", "echo a | id", "echo a && id", "id; echo a"):
            self.assertIn("lshell: unknown syntax: ", window.run(line))
        window.run("export NAME=value")
        self.assertEqual(window.run("echo $NAME").strip(), "value")

    def test_exact_arguments(self):
        """A command can be allowed with some arguments only (issue 168)."""
        self.configure(allowed="['echo ok', 'ls -l notes.txt', 'grep']", files="touch notes.txt")
        window = self.login()
        self.assertEqual(window.run("echo ok").strip(), "ok")
        self.assertIn("notes.txt", window.run("ls -l notes.txt"))
        self.assertIn("lshell: ", window.run("echo other"))
        self.assertIn("lshell: ", window.run("echo"))
        self.assertIn("lshell: ", window.run("echo ok; echo other"))

    def test_aliases(self):
        """At the start, after an operator, with arguments, and in place of a command."""
        self.configure(
            aliases="{'ll': 'ls -l', 'vi': 'cat', 'hi': 'echo hello there', 'ls': 'ls -1',"
            " '..': 'cd ..'}",
            files="touch a.txt b.txt; mkdir docs; echo text > docs/c.txt",
        )
        window = self.login()
        self.assertIn("-rw", window.run("ll a.txt"))
        self.assertIn("-rw", window.run("echo a && ll a.txt"))
        self.assertIn("hello there", window.run("echo a; hi"))
        self.assertEqual(window.run("hi you").strip(), "hello there you")
        self.assertEqual(window.run("hi | grep -c hello").strip(), "1")
        self.assertEqual(window.run("vi docs/c.txt").strip(), "text")
        self.assertIn("a.txt\nb.txt\n", window.run("ls"))
        self.assertEqual(window.run("echo ll").strip(), "ll")
        window.run("cd docs")
        window.run("..")
        self.assertEqual(window.directory(), "~")

    def test_forbidden_characters(self):
        """The characters of the list are refused, but not in the middle of a word (195, 121)."""
        self.configure(
            forbidden="[';', '&', '|', '>', '<', 'rm']",
            files="echo information > alarm.txt",
        )
        window = self.login()
        for line in ("echo a; echo b", "echo a | cat", "echo a &"):
            with self.subTest(line=line):
                self.assertIn("lshell: forbidden", window.run(line))
        self.assertEqual(window.run("echo plain").strip(), "plain")
        # Only the single ones are forbidden.
        self.assertEqual(window.run("echo a && echo b || echo c").strip(), "a\nb")
        self.assertIn("information", window.run("cat a*.txt"))

    def test_local_programs(self):
        """./script, a full path, and the programs of a directory."""
        self.configure(
            allowed="['echo', './deploy.sh', '/opt/carl/tool']",
            allowed_cmd_path="['/opt/carl/bin']",
            env_path="'/opt/carl/bin'",
            files="printf '#!/bin/sh\\necho deploy $1\\n' > deploy.sh; chmod 755 deploy.sh",
        )
        on_server("""
            mkdir -p /opt/carl/bin
            for name in tool bin/report bin/date; do
                printf '#!/bin/sh\\necho "own %s $1"\\n' $name > /opt/carl/$name
                chmod 755 /opt/carl/$name
            done
            """)
        window = self.login()
        self.assertEqual(window.run("./deploy.sh now").strip(), "deploy now")
        self.assertEqual(window.run("/opt/carl/tool a").strip(), "own tool a")
        self.assertEqual(window.run("report a").strip(), "own bin/report a")
        # env_path comes before the directories of the system (issue 180).
        self.assertEqual(window.run("date a").strip(), "own bin/date a")
        self.assertIn("lshell: ", window.run("./other.sh"))
        window.keys("repo\t")
        self.assertEqual(window.line(), "P:~$ report ")
        window.keys(CTRL_C)

    def test_scripts(self):
        """A script starts other programs only with allowed_shell_escape (issue 186)."""
        files = r"""
            printf '#!/bin/sh\necho start\n/bin/ls notes.txt\n' > one.sh
            cp one.sh two.sh
            chmod 755 one.sh two.sh
            touch notes.txt
        """
        self.configure(
            allowed="['echo', './one.sh']", allowed_shell_escape="['./two.sh']", files=files
        )
        window = self.login()
        output = window.run("./one.sh")
        self.assertIn("start", output)
        self.assertIn("Permission denied", output)
        output = window.run("./two.sh")
        self.assertIn("start\nnotes.txt", output)

    def test_lsh_script(self):
        """A script of lshell itself."""
        self.configure(
            allowed="['echo', './script.lsh']", allowed_shell_escape="['./script.lsh']",
            files="""
                printf '#!/usr/local/bin/lshell\\necho start\\nid\\necho end\\n' > script.lsh
                chmod 755 script.lsh
            """,
        )  # fmt: skip
        output = self.login().run("./script.lsh me")
        self.assertIn("start", output)
        self.assertIn("lshell: unknown syntax: id", output)
        self.assertIn("end", output)

    def test_lsh_script_on_several_lines(self):
        """A long command, and a text."""
        self.configure(
            allowed="['echo', './script.lsh']", allowed_shell_escape="['./script.lsh']",
            files=r"""
                printf '#!/usr/local/bin/lshell\necho one \\\n  two\necho "a\n  b"\n' > script.lsh
                chmod 755 script.lsh
            """,
        )  # fmt: skip
        self.assertEqual(self.login().run("./script.lsh"), "one two\na\n  b\n")

    def test_extensions(self):
        """allowed_file_extensions"""
        self.configure(
            allowed="['cat', 'echo', 'touch']",
            allowed_file_extensions="['.txt', '.log', '<none>']",
            files="echo text > a.txt; echo code > a.py",
        )  # fmt: skip
        window = self.login()
        self.assertEqual(window.run("cat a.txt").strip(), "text")
        self.assertIn("lshell: forbidden file extension", window.run("cat a.py"))
        window.run("touch new.log")
        self.assertEqual(window.status(), "0")

    def test_help(self):
        """help, ?, lshow and the list of Tab."""
        self.configure()
        window = self.login()
        for line in ("help", "?"):
            output = window.run(line)
            for name in ("cat", "echo", "cd", "history"):
                self.assertIn(name, output)
        self.assertIn("same as exit", window.run("help logout"))
        self.assertIn("grep", window.run("lshow"))
        self.assertIn("DENIED", window.run("lshow cat /etc/passwd"))
        self.assertIn("ALLOWED", window.run("lshow cat notes.txt"))
        window.keys("\t\t")
        shown = window.visible()
        self.assertIn("lshow", shown)
        self.assertIn("grep", shown)

    def test_disabled_builtins(self):
        """They look like commands that are not allowed."""
        self.configure(disabled_builtins="['lshow', 'history', 'source']")
        window = self.login()
        for line in ("lshow", "history", "source file"):
            self.assertIn("lshell: ", window.run(line))
        self.assertNotIn("lshow", window.run("help"))
        self.assertEqual(window.run("echo still").strip(), "still")


class TestPaths(OptionsTest):
    """path, home_path and what a user sees outside of them."""

    name = "petra"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        on_server("""
            rm -rf /srv/petra
            for name in web/site web-old logs1 logs2 closed; do
                mkdir -p /srv/petra/$name
                echo "in $name" > /srv/petra/$name/file.txt
            done
            """)

    def test_several_directories(self):
        """The home, a directory, and a wildcard."""
        self.configure(
            path="['/srv/petra/web', '/srv/petra/logs*']", allowed="['cat', 'cd', 'cp', 'ls']"
        )
        window = self.login()
        self.assertEqual(window.run("cat /srv/petra/web/site/file.txt").strip(), "in web/site")
        self.assertEqual(window.run("cat /srv/petra/logs2/file.txt").strip(), "in logs2")
        window.run("cd /srv/petra/web/site")
        self.assertEqual(window.directory(), "/srv/petra/web/site")
        self.assertEqual(window.run("cat file.txt").strip(), "in web/site")
        self.assertEqual(window.run("cat ../../logs1/file.txt").strip(), "in logs1")
        window.run("cp file.txt ~/copy.txt")
        window.run("cd")
        self.assertEqual(window.run("cat copy.txt").strip(), "in web/site")
        for line in (
            "cat /srv/petra/closed/file.txt", "cat /srv/petra/web-old/file.txt", "ls /srv/petra",
            "cd /srv/petra/closed", "cat /srv/petra/web/../closed/file.txt", "ls /", "cd /",
            "cd ..",
            "cat /etc/passwd", "cat ../root", "ls /srv/petra/*", "cp file.txt /tmp/", "cat ~root/x",
        ):  # fmt: skip
            with self.subTest(line=line):
                output = window.run(line)
                self.assertIn("lshell: forbidden path", output)
                self.assertNotIn("in ", output.replace("in web/site", ""))

    def test_exceptions(self):
        """+ and - in a list of paths."""
        self.configure(path="['/srv/petra'] - ['/srv/petra/closed']")
        window = self.login()
        self.assertEqual(window.run("cat /srv/petra/web/site/file.txt").strip(), "in web/site")
        self.assertIn("lshell: forbidden path", window.run("cat /srv/petra/closed/file.txt"))

    def test_words_that_are_not_paths(self):
        """Addresses, options and text do not count as forbidden paths by mistake."""
        self.configure(files="echo 'a/b' > notes.txt")
        window = self.login()
        for line, expected in (
            ("echo a/b", "a/b"), ("echo 1/2", "1/2"), ("grep a/b notes.txt", "a/b"),
            ("echo 50%", "50%"), ("echo user@example.com", "user@example.com"),
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertEqual(window.run(line).strip(), expected)

    def test_home_path(self):
        """Another home for the session. HOME makes ~ follow it."""
        self.configure(
            home_path="'/srv/petra/web'",
            env_vars="{'HOME': '/srv/petra/web'}",
            allowed="['cat', 'ls', 'pwd']",
        )
        window = self.login()
        self.assertEqual(window.run("pwd").strip(), "/srv/petra/web")
        self.assertEqual(window.run("cat ~/site/file.txt").strip(), "in web/site")
        window.run("cd site")
        self.assertEqual(window.directory(), "~/site")
        window.run("cd")
        self.assertEqual(window.directory(), "~")


class TestEnvironment(OptionsTest):
    """Variables, umask, scripts of the login."""

    name = "ernie"

    def test_variables(self):
        """env_vars, env_vars_files, source, export and unset (issues 57, 124)."""
        self.configure(
            allowed="['cat', 'echo', 'export', 'printenv', 'unset']",
            env_vars="{'EDITOR': 'vim', 'SITE': '/srv/site'}",
            env_vars_files="['~/.site.env']",
            files="""
                printf 'export COLOR=blue\\nexport QUOTED="two words"\\n' > .site.env
                printf 'export LATER=yes\\n' > later.env
            """,
        )
        window = self.login()
        self.assertEqual(
            window.run("printenv EDITOR SITE COLOR").split(), ["vim", "/srv/site", "blue"]
        )
        self.assertEqual(window.run('echo "$QUOTED"').strip(), "two words")
        window.run("source later.env")
        window.run("export MINE='a b'")
        self.assertEqual(window.run('echo "$LATER $MINE"').strip(), "yes a b")
        self.assertEqual(window.run("printenv MINE").strip(), "a b")
        window.run("unset MINE")
        self.assertEqual(window.run("printenv MINE"), "")
        for line in ("export PATH=/tmp", "export LD_PRELOAD=x.so", "HOME=/ ls"):
            with self.subTest(line=line):
                self.assertIn("lshell: ", window.run(line))

    def test_umask(self):
        """The rights of new files."""
        for umask, rights in (("0077", "600"), ("0002", "664"), ("0022", "644")):
            with self.subTest(umask=umask):
                self.configure(umask=umask, allowed="['stat', 'touch', 'umask']")
                window = self.login()
                window.run("touch new.txt")
                self.assertEqual(window.run("stat -c %a new.txt").strip(), rights)
                self.assertEqual(window.run("umask").strip(), umask)

    def test_login_script(self):
        """It runs before the first prompt, and can start programs."""
        self.configure(
            login_script="'/opt/ernie/login.sh'",
            allowed_shell_escape="['/opt/ernie/login.sh']",
        )
        on_server("""
            mkdir -p /opt/ernie
            printf '#!/bin/sh\\necho "Welcome $(whoami)"\\nmkdir -p ~/inbox\\n' > /opt/ernie/login.sh
            chmod 755 /opt/ernie/login.sh
            """)
        window = self.login()
        self.assertIn(f"Welcome {self.name}", window.greeting)
        self.assertIn("inbox", window.run("ls"))


class TestLook(OptionsTest):
    """What the session shows: greeting, prompt, messages."""

    name = "lucy"

    def test_greeting(self):
        """Text on several lines, with quotes and colors (issues 21, 56)."""
        self.configure(intro=r'''"== Welcome to \"srv\" ==\nIt's yours\n\033[1mBold\033[0m été"''')
        self.assertIn('== Welcome to "srv" ==\nIt\'s yours\nBold été', self.login().greeting)
        self.configure(intro="''")
        self.assertNotIn("limited shell", self.login().greeting)

    def test_prompts(self):
        """prompt and prompt_short, in three directories."""
        address = "lucy@lshell-ssh-target"
        for prompt, short, expected in (
            ("'%u@%h'", "0", [f"{address}:~$ ", f"{address}:~/a/b$ ", f"{address}:/tmp$ "]),
            ("'%u'", "1", ["lucy:~$ ", "lucy:b$ ", "lucy:tmp$ "]),
            ("'%u'", "2", ["lucy:~$ ", "lucy:/home/lucy/a/b$ ", "lucy:/tmp$ "]),
            (r'"\033[32m%u\033[0m"', "0", ["lucy:~$ ", "lucy:~/a/b$ ", "lucy:/tmp$ "]),
        ):
            with self.subTest(prompt=prompt, short=short):
                self.configure(
                    prompt=prompt, prompt_short=short, path="['/tmp']", files="mkdir -p a/b"
                )
                window = self.first_prompt(r"\$ $")
                shown = [window.line()]
                for line in ("cd a/b", "cd /tmp"):
                    window.keys(f"{line}\r")
                    shown.append(window.line())
                self.assertEqual(shown, expected)

    def test_prompt_of_the_user(self):
        """LPS1, set by the administrator or in the session."""
        self.configure(env_vars=r"{'LPS1': '[\\u@\\h \\W]\\$ '}", allowed="['echo', 'export']")
        window = self.first_prompt(r"\]\$ $")
        self.assertEqual(window.line(), "[lucy@lshell-ssh-target lucy]$ ")
        window.keys("export LPS1='now \\w> '\r")
        # The next prompt already has it.
        window.expect("\r\nnow ~> ")
        window.keys("echo typed\r")
        window.expect("\r\ntyped")

    def test_colored_prompt_and_long_lines(self):
        """Colors do not move the cursor when a line wraps or is edited."""
        self.configure(prompt=r'"\033[91m%u\033[97m@\033[96m%h\033[0m"')
        window = self.first_prompt(r"\$ $")
        window.child.setwinsize(24, 60)
        window.screen.resize(24, 60)
        window.settle()
        window.keys("echo " + "x" * 80, "\x01")
        self.assertTrue(window.visible().rstrip().endswith("x" * 20))
        window.keys("\x05", "y\r")
        window.expect("\r\n" + "x" * 80 + "y")

    def test_messages(self):
        """The administrator's own words."""
        self.configure(
            warning_counter="2",
            messages="{'unknown_syntax': 'Unknown: {command}',"
            " 'forbidden_path': 'Not here: {command}',"
            " 'warning_remaining': '{remaining} left', 'session_terminated': 'Goodbye'}",
        )
        window = self.login()
        self.assertIn("Unknown: nothing", window.run("nothing"))
        output = window.run("cat /etc/passwd")
        self.assertIn("Not here: ", output)
        self.assertIn("1 left", output)
        window.keys("cat /etc/passwd\r")
        window.wait()
        window.keys("cat /etc/passwd\r")
        window.expect("Goodbye")
        window.end()


class TestLimits(OptionsTest):
    """Warnings, time and number of commands."""

    name = "lenny"

    def end_after(self, line, count):
        """Type a line until the session ends, which must take this number of lines."""
        window = self.login()
        for _attempt in range(count - 1):
            window.keys(line, "\r")
            window.wait()
        window.keys(line, "\r")
        self.assertNotEqual(window.end(), 0)

    def test_warnings(self):
        """warning_counter and strict."""
        self.configure(warning_counter="2")
        self.end_after("cat /etc/passwd", 3)
        window = self.login()
        for _attempt in range(6):
            self.assertIn("lshell: unknown syntax", window.run("typo"))
        self.configure(warning_counter="2", strict="1")
        self.end_after("typo", 3)
        self.configure(warning_counter="-1", strict="1")
        window = self.login()
        for _attempt in range(12):
            self.assertIn("lshell: ", window.run("cat /etc/passwd"))

    def test_command_timeout(self):
        """A command that takes too long ends, and the session goes on."""
        self.configure(command_timeout="1", allowed="['cat', 'echo', 'sleep']")
        window = self.login()
        for line in ("sleep 100", "sleep 100 | cat", "cat"):
            with self.subTest(line=line):
                self.assertIn("lshell: ", window.run(line))
                self.assertEqual(window.run("echo here").strip(), "here")
        window.run("sleep 101 &")
        self.wait_for_process("sleep 101", running=False)

    def test_background_jobs(self):
        """max_background_jobs also counts the stopped ones."""
        self.configure(max_background_jobs="1", allowed="['echo', 'sleep']")
        window = self.login()
        window.run("sleep 100 &")
        self.assertIn("lshell: ", window.run("sleep 101 &"))
        self.assertEqual(window.run("echo here").strip(), "here")
        window.keys("fg\r")
        window.expect("sleep 100")
        window.keys(CTRL_C)
        window.wait()
        self.assertIn("[1]", window.run("sleep 102 &"))

    def test_timer(self):
        """The session ends when nothing is run for this time. A long command goes on."""
        self.configure(timer="1", allowed="['echo', 'sleep']")
        window = self.login()
        self.assertEqual(window.run("sleep 1.5; echo finished").strip(), "finished")
        window.keys("echo unfinished")
        window.expect("Time is up")
        window.end()

    def test_disable_exit(self):
        """The user stays."""
        self.configure(disable_exit="1")
        window = self.login()
        for keys in ("exit\r", "quit\r", "logout\r", CTRL_D):
            window.keys(keys)
            window.wait()
        self.assertEqual(window.run("echo here").strip(), "here")

    def test_history(self):
        """history_size and history_file."""
        self.configure(history_size="3", history_file="'/home/%u/.past'")
        window = self.login()
        for number in range(6):
            window.run(f"echo {number}")
        window.keys("exit\r")
        window.end()
        self.assertEqual(on_server(f"cat /home/{self.name}/.past"), "echo 4\necho 5\nexit\n")

    def test_programs_that_stay(self):
        """A service started from a session goes on after the logout (issue 14)."""
        self.configure(
            allowed="['echo', './start.sh']", allowed_shell_escape="['./start.sh']",
            files="""
                printf '#!/bin/sh\\nsetsid sleep 103 >/dev/null 2>&1 </dev/null &\\n' > start.sh
                chmod 755 start.sh
            """,
        )  # fmt: skip
        window = self.login()
        window.run("./start.sh")
        self.wait_for_process("sleep 103")
        window.keys("exit\r")
        self.assertEqual(window.end(), 0)
        time.sleep(0.3)
        self.wait_for_process("sleep 103")
        on_server(f"pkill -u {self.name} sleep")


class TestSections(OptionsTest):
    """Where the configuration comes from, and what happens when it changes."""

    name = "sally"

    def rewrite(self, text):
        """Change the configuration, as an administrator does with an editor."""
        on_server(f"cat > /etc/lshell.d/{self.name}.conf << 'END'\n{textwrap.dedent(text)}\nEND\n")

    def test_groups_and_users(self):
        """[default], then [grp:...], then the user, with + and -."""
        self.configure()
        on_server(f"""
            groupadd -f editors
            usermod -aG editors {self.name}
            """)
        self.rewrite(f"""
            [grp:editors]
            prompt : 'P'
            warning_counter : -1
            allowed : ['echo', 'ls', 'cat', 'whoami', 'touch']

            [{self.name}]
            allowed : + ['pwd'] - ['touch']
            """)
        window = self.login()
        self.assertEqual(window.run("whoami").strip(), self.name)
        self.assertEqual(window.run("pwd").strip(), f"/home/{self.name}")
        self.assertIn("lshell: ", window.run("touch a"))
        self.assertIn("lshell: ", window.run("id"))

    def test_mistakes(self):
        """The user is told, and does not get a session with other rights."""
        self.configure()
        for line in ("allowed : ['ls'", "strict : maybe", "no_such_option : 1", "path : 12"):
            with self.subTest(line=line):
                self.rewrite(f"[{self.name}]\n{line}\n")
                status, output = self.run_client("ssh", *SSH_OPTIONS, self.account, text="id\n")
                self.assertNotIn("Traceback", output)
                self.assertNotIn("uid=", output)
                if line != "no_such_option : 1":
                    self.assertNotEqual(status, 0, output)
                    self.assertIn("lshell: ", output)

    def test_policy_show(self):
        """The administrator checks an account before its first login."""
        self.configure(path="['/srv']")
        output = on_server(f"lshell policy-show --user {self.name}")
        self.assertIn("grep", output)
        for command, status in (("cat notes.txt", 0), ("id", 1), ("cat /etc/shadow", 1)):
            with self.subTest(command=command):
                output = on_server(
                    f"lshell policy-show --user {self.name} --command '{command}'; echo status=$?"
                )
                self.assertEqual("status=0" in output, status == 0, output)

    def test_log(self):
        """The administrator finds who did what, and other users do not."""
        self.configure()
        window = self.login()
        window.run("echo seen")
        window.run("cat /etc/passwd")
        window.keys("exit\r")
        window.end()
        log = on_server(f"cat /var/log/lshell/{self.name}.log")
        self.assertIn("Logged in", log)
        self.assertIn("/etc/passwd", log)
        self.assertRegex(log, r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
        rights = on_server(f"stat -c '%a %U' /var/log/lshell/{self.name}.log").split()
        self.assertEqual(rights, ["600", self.name])


class TestMainFile(OptionsTest):
    """Tests with a whole configuration of their own, given to lshell itself."""

    name = "mona"

    def run_with(self, lines, text):
        """Start lshell as the user, with another main file."""
        path = f"/etc/{self.name}-main.conf"
        on_server(f"cat > {path} << 'END'\n{textwrap.dedent(lines).strip()}\nEND\nchmod 644 {path}")
        script = (
            f"cd /home/{self.name}; runuser -u {self.name} -- lshell --config {path} << 'END'\n"
        )
        return on_server(f"{script}{text}\nEND\n", check=False)

    def test_reload(self):
        """An open session follows the file, and keeps its directory (issue 126)."""
        self.configure(files="mkdir -p docs/deep")
        path = f"/etc/{self.name}-main.conf"
        config = (
            "[global]\\nlogpath : /var/log/lshell\\n[default]\\nprompt : 'P'\\n"
            "warning_counter : -1\\nforbidden : []\\nallowed : %s\\n"
        )
        on_server(f"""printf "{config % "['echo']"}" > {path}; chmod 644 {path}""")
        command = f"cd /home/{self.name}; exec runuser -u {self.name} -- lshell --config {path}"
        window = Terminal(
            ["ssh", *SSH_OPTIONS, "-tt", f"root@{self.account.split('@')[1]}", command]
        )
        self.addCleanup(window.close)
        window.wait()
        window.run("cd docs/deep")
        self.assertIn("lshell: ", window.run("whoami"))
        on_server(
            f"""printf "{config % "['echo', 'whoami']"}" > {path}; touch -d '+1 minute' {path}"""
        )
        self.assertIn(self.name, window.run("whoami"))
        self.assertEqual(window.directory(), "~/docs/deep")
        on_server(f"""printf "[default\\nbroken" > {path}; touch -d '+2 minutes' {path}""")
        self.assertIn(self.name, window.run("whoami"))

    def test_logs(self):
        """The name of the log file, its level, and the JSON events."""
        self.configure()
        on_server("rm -f /var/log/lshell/mona-*")
        self.run_with(
            """
            [global]
            logpath : /var/log/lshell
            logfilename : %u-%y%m%d
            loglevel : 4
            security_audit_json : 1
            [default]
            allowed : ['echo']
            forbidden : []
            warning_counter : -1
            """,
            "echo seen\nid",
        )
        log = on_server("cat /var/log/lshell/mona-$(date +%Y%m%d).log")
        events = [json.loads(line[line.index("{") :]) for line in log.splitlines() if "{" in line]
        self.assertTrue(events, log)
        self.assertIn("echo seen", log)
        self.assertTrue(re.search(r"\bid\b", log), log)


if __name__ == "__main__":
    unittest.main()
