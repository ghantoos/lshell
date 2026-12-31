"""scp, sftp and rsync, with the options that people use."""

import hashlib
import os
import stat
import unittest
from concurrent.futures import ThreadPoolExecutor

from test.e2e.support import (
    PRIVATE, SSH, SSH_OPTIONS, Terminal, UserTest, on_server, without_controls,
)  # fmt: skip

RSYNC_REFUSED = "lshell: forbidden transfer command"
RSYNC_OPTIONS = (
    ["-a"], ["-av"], ["-avz"], ["-avzP"], ["-avzh", "--progress"], ["-rlptgoD"], ["-aH"],
    ["-r"], ["-rt"], ["-rtvu"], ["-a", "--partial"], ["-a", "--stats"], ["-ac"], ["-aq"],
    ["-a", "--delete"], ["-a", "--delete-after"], ["-a", "--info=progress2"], ["-ai"],
    ["-a", "--no-owner", "--no-group"], ["-a", "--chmod=D755,F644"], ["-aW"], ["-aS"],
    ["-a", "--bwlimit=50000"], ["-a", "--timeout=30"], ["-a", "--size-only"], ["-aE"],
    ["-a", "--inplace"], ["-a", "--numeric-ids"], ["-az", "--compress-level=9"], ["-a8"],
    ["-a", "--ignore-existing"], ["-a", "--human-readable", "--itemize-changes"], ["-aO"],
)  # fmt: skip


class TransferTest(UserTest):
    """An account that exchanges files in one directory."""

    config = """
        prompt               : 'P'
        allowed              : ['cat', 'ls']
        path                 : ['/srv/{user}']
        scp                  : 1
        sftp                 : 1
        overssh              : ['rsync']
        warning_counter      : -1
    """

    @classmethod
    def setUpClass(cls):
        cls.config = TransferTest.config.replace("{user}", cls.user)
        on_server(f"rm -rf /srv/{cls.user}; mkdir -p /srv/{cls.user}")
        super().setUpClass()
        on_server(f"chown {cls.user} /srv/{cls.user}")

    def setUp(self):
        super().setUp()
        self.place = f"/srv/{self.user}/{self.id().rpartition('.')[2]}"
        on_server(f"install -d -o {self.user} {self.place}")

    def make_tree(self):
        """Create files as people have them."""
        self.write("tree/a file.txt", "one\n")
        self.write("tree/été ☕.txt", "accents\n")
        self.write("tree/empty")
        self.write("tree/sub/deep/b.txt", "two\n")
        self.write("tree/run.sh", "#!/bin/sh\n")
        self.write("tree/quote's $HOME.txt", "special\n")
        os.chmod("tree/run.sh", 0o755)
        os.utime("tree/a file.txt", (1_600_000_000, 1_600_000_000))
        with open("tree/large.bin", "wb") as handle:
            handle.write(os.urandom(5_000_000))
        return "tree"

    def summary(self, top):
        """Return the names and the content of the files under a local directory."""
        result = {}
        for directory, _names, files in os.walk(top):
            for name in files:
                path = os.path.join(directory, name)
                with open(path, "rb") as handle:
                    result[os.path.relpath(path, top)] = hashlib.md5(handle.read()).hexdigest()
        return result

    def on_place(self, command):
        """Run a command of root in the directory of this test."""
        return on_server(f"cd {self.place}; {command}")


class TestScp(TransferTest):
    """scp, with its old protocol and with sftp, which is the default today."""

    user = "scott"

    def test_directory(self):
        """-r and -p, there and back."""
        self.make_tree()
        for protocol in ("-O", "-s"):
            with self.subTest(protocol=protocol):
                target = f"{self.place}/{protocol}"
                self.assert_works(self.scp("-rp", "tree", f":{target}", protocol=protocol))
                back = f"back{protocol}"
                self.assert_works(self.scp("-rp", f":{target}", back, protocol=protocol))
                self.assertEqual(self.summary(back), self.summary("tree"))
                self.assertEqual(os.stat(f"{back}/a file.txt").st_mtime, 1_600_000_000)
                self.assertTrue(os.stat(f"{back}/run.sh").st_mode & stat.S_IXUSR)

    def test_options(self):
        """-C, -q, -l and -P."""
        self.write("a.txt", "one\n")
        for protocol in ("-O", "-s"):
            for options in (["-C"], ["-q"], ["-v"], ["-l", "8000"], ["-P", "22"], ["-3"], ["-B"]):
                with self.subTest(protocol=protocol, options=options):
                    target = f":{self.place}/a.txt"
                    self.assert_works(self.scp(*options, "a.txt", target, protocol=protocol))

    def test_several_files(self):
        """Many files in one command, and wildcards of the server."""
        for name in ("one.log", "two.log", "three.txt"):
            self.write(name, name)
        for protocol in ("-O", "-s"):
            with self.subTest(protocol=protocol):
                target = f":{self.place}/"
                self.assert_works(
                    self.scp("one.log", "two.log", "three.txt", target, protocol=protocol)
                )
                os.mkdir(f"back{protocol}")
                self.assert_works(
                    self.scp(f":{self.place}/*.log", f"back{protocol}/", protocol=protocol)
                )
                self.assertEqual(sorted(os.listdir(f"back{protocol}")), ["one.log", "two.log"])

    def test_names(self):
        """Spaces, accents and quotes. The old protocol needs them escaped, as always."""
        for name, escaped in (
            ("a file.txt", r"a\ file.txt"),
            ("été ☕.txt", r"été\ ☕.txt"),
            ("it's.txt", r"it\'s.txt"),
        ):
            with self.subTest(name=name):
                self.write(name, name)
                self.assert_works(self.scp(name, f":{self.place}/"))
                self.assert_works(self.scp(f":{self.place}/{escaped}", "old"))
                self.assertEqual(self.read("old"), name)
                self.assert_works(self.scp(f":{self.place}/{name}", "new", protocol="-s"))
                self.assertEqual(self.read("new"), name)

    def test_replace(self):
        """A second copy replaces the first one, also when it is shorter."""
        for content in ("a long first version\n", "short\n", ""):
            self.write("a.txt", content)
            self.assert_works(self.scp("a.txt", f":{self.place}/a.txt"))
            self.assert_works(self.scp(f":{self.place}/a.txt", "back.txt"))
            self.assertEqual(self.read("back.txt"), content)

    def test_mistakes(self):
        """The usual messages of scp."""
        self.write("a.txt", "one\n")
        for protocol in ("-O", "-s"):
            with self.subTest(protocol=protocol):
                status, output = self.scp(f":{self.place}/missing.txt", ".", protocol=protocol)
                self.assertNotEqual(status, 0)
                self.assertIn("No such file or directory", output)
                status, output = self.scp("a.txt", f":{self.place}/no/such/dir/", protocol=protocol)
                self.assertNotEqual(status, 0)

    def test_limits(self):
        """Other directories stay closed for the old protocol."""
        self.write("a.txt", "one\n")
        self.assert_refused(self.scp(":/srv/private/file.txt", "."), "lshell: forbidden path")
        self.assert_refused(self.scp(f":{self.place}/../../private/file.txt", "."), "lshell: ")
        self.assert_refused(self.scp("a.txt", ":/tmp/a.txt"), "lshell: forbidden path")

    def test_progress(self):
        """In a terminal, with the progress of the copy."""
        self.write("a.txt", "one\n" * 1000)
        for protocol in ("-O", "-s"):
            target = f"{self.account}:{self.place}/a.txt"
            window = Terminal(["scp", protocol, *SSH_OPTIONS, "a.txt", target])
            window.expect("100%")
            self.assertEqual(window.end(), 0)


class TestSftp(TransferTest):
    """sftp in a terminal and in scripts."""

    user = "sofia"

    def test_usual_commands(self):
        """A visit with most commands of the client."""
        self.make_tree()
        self.assert_works(
            self.sftp(
                f"cd {self.place}",
                "pwd",
                "put -r tree",
                "mkdir incoming",
                'put "tree/a file.txt" incoming/',
                "ls",
                "ls -la incoming",
                "ls tree/*.txt",
                'rename "incoming/a file.txt" incoming/renamed.txt',
                "chmod 600 incoming/renamed.txt",
                "symlink incoming/renamed.txt mylink",
                "get -r tree back",
                "get -p incoming/renamed.txt",
                "df -h",
                "rm incoming/renamed.txt",
                "rmdir incoming",
                "lpwd",
                "!true",
                "bye",
            )
        )
        self.assertEqual(self.summary("back"), self.summary("tree"))
        self.assertEqual(self.read("renamed.txt"), "one\n")
        self.assertEqual(self.on_place("ls").split(), ["mylink", "tree"])

    def test_resume(self):
        """A transfer that stopped goes on where it was."""
        self.write("part.txt", "0123456789")
        self.on_place(f"printf 01234 > part.txt; chown {self.user} part.txt")
        self.assert_works(self.sftp(f"reput part.txt {self.place}/part.txt"))
        self.assertEqual(self.on_place("cat part.txt"), "0123456789")
        self.write("down.txt", "012")
        self.assert_works(self.sftp(f"reget {self.place}/part.txt down.txt"))
        self.assertEqual(self.read("down.txt"), "0123456789")

    def test_in_a_terminal(self):
        """The prompt, Tab, and a refused command."""
        self.write("report.txt", "one\n")
        window = Terminal(["sftp", *SSH_OPTIONS, self.account], prompt="sftp> ")
        self.addCleanup(window.close)
        window.wait()
        window.run(f"cd {self.place}")
        self.assertIn("100%", window.run("put report.txt"))
        window.keys("ls rep\t")
        window.expect("report.txt")
        self.assertIn("report.txt", window.run(""))
        self.assertIn("nvalid command", window.run("unknown"))
        window.keys("exit\r")
        self.assertEqual(window.end(), 0)

    def test_mistakes(self):
        """The usual messages of sftp."""
        for line, message in (
            (f"get {self.place}/missing.txt", "not found"),
            (f"rmdir {self.place}/missing", "No such file"),
            (f"cd {self.place}/missing", "No such file"),
        ):
            with self.subTest(line=line):
                status, output = self.sftp(line)
                self.assertNotEqual(status, 0)
                self.assertIn(message, output)


class TestRsync(TransferTest):
    """The options that people know by heart, and some that backup scripts have."""

    user = "ronda"

    def test_both_directions(self):
        """The same files on both sides with every usual set of options."""
        self.make_tree()

        def there_and_back(number):
            """Return the two results, and the files that came back."""
            target, back = f":{self.place}/{number}/", f"back{number}/"
            sent = self.rsync(*RSYNC_OPTIONS[number], "tree/", target)
            received = self.rsync(*RSYNC_OPTIONS[number], target, back)
            return sent, received, self.summary(back)

        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(there_and_back, range(len(RSYNC_OPTIONS))))
        for options, (sent, received, files) in zip(RSYNC_OPTIONS, results):
            with self.subTest(options=options):
                self.assert_works(sent)
                self.assert_works(received)
                self.assertEqual(files, self.summary("tree"))
        on_server(f"rm -rf {self.place}")

    def test_explicit_shell(self):
        """-e, as in most examples on the web."""
        self.write("a.txt", "one\n")
        result = self.run_client(
            "rsync",
            "-avz",
            "-e",
            SSH,
            "a.txt",
            f"{self.account}:{self.place}/",
            env={"RSYNC_RSH": ""},
        )
        self.assert_works(result, "a.txt")

    def test_selection(self):
        """The options that choose the files, and --remove-source-files."""
        self.make_tree()
        self.write("skip", "*.bin\nsub/\n")
        self.write("only", "a file.txt\nsub/deep/b.txt\n")
        everything = set(self.summary("tree"))
        for options, expected in (
            (["--exclude=*.txt"], {"empty", "run.sh", "large.bin"}),
            (
                ["--exclude", "sub", "--exclude", "*.bin"],
                everything - {"sub/deep/b.txt", "large.bin"},
            ),
            (["--exclude-from=skip"], everything - {"sub/deep/b.txt", "large.bin"}),
            (["--include=*.sh", "--exclude=*"], {"run.sh"}),
            (["--files-from=only"], {"a file.txt", "sub/deep/b.txt"}),
            (["--max-size=1M"], everything - {"large.bin"}),
        ):
            with self.subTest(options=options):
                name = f"set{len(options)}{abs(hash(str(options)))}"
                self.assert_works(self.rsync("-a", *options, "tree/", f":{self.place}/{name}/"))
                self.assert_works(self.rsync("-a", f":{self.place}/{name}/", f"{name}/"))
                self.assertEqual(set(self.summary(name)), expected)
        self.write("gone/a.txt", "one\n")
        self.assert_works(
            self.rsync("-a", "--remove-source-files", "gone/", f":{self.place}/gone/")
        )
        self.assertEqual(os.listdir("gone"), [])

    def test_changes(self):
        """A second run only sends what changed, --delete removes, and -n does nothing."""
        self.write("site/index.html", "version 1\n")
        self.write("site/old.html", "old\n")
        target = f":{self.place}/site/"
        self.assert_works(self.rsync("-a", "site/", target))
        self.assertNotIn("index.html", self.rsync("-av", "site/", target)[1])
        self.write("site/index.html", "the second version\n")
        os.remove("site/old.html")
        self.assert_works(self.rsync("-avn", "--delete", "site/", target), "deleting old.html")
        self.assertIn("old.html", self.on_place("ls site"))
        self.assert_works(self.rsync("-av", "--delete", "site/", target), "deleting old.html")
        self.assertEqual(
            self.on_place("ls site; cat site/index.html"), "index.html\nthe second version\n"
        )

    def test_snapshots(self):
        """--backup, --backup-dir and --link-dest, as in backup scripts."""
        self.write("data/a.txt", "first\n")
        self.assert_works(self.rsync("-a", "data/", f":{self.place}/one/"))
        self.assert_works(
            self.rsync("-a", f"--link-dest={self.place}/one", "data/", f":{self.place}/two/")
        )
        self.assertEqual(self.on_place("stat -c %h two/a.txt").strip(), "2")
        self.write("data/a.txt", "a second version\n")
        self.assert_works(self.rsync("-ab", "--suffix=.old", "data/", f":{self.place}/one/"))
        self.assertEqual(self.on_place("cat one/a.txt.old"), "first\n")

    def test_list_and_single_files(self):
        """rsync SERVER:DIRECTORY/ shows a list. A file can get another name."""
        self.write("a.txt", "one\n")
        self.assert_works(self.rsync("a.txt", f":{self.place}/b.txt"))
        self.assert_works(self.rsync(f":{self.place}/"), "b.txt")
        self.assert_works(self.rsync(f":{self.place}/b.txt", "c.txt"))
        self.assertEqual(self.read("c.txt"), "one\n")

    def test_limits(self):
        """Other directories stay closed, also through a link."""
        self.write("a.txt", "one\n")
        self.assert_refused(self.rsync(":/srv/private/file.txt", "."), RSYNC_REFUSED)
        self.assert_refused(
            self.rsync("a.txt", f":{self.place}/../../private/a.txt"), RSYNC_REFUSED
        )
        os.symlink("/srv/private", "link")
        self.assert_works(self.rsync("-l", "link", f":{self.place}/"))
        self.assert_refused(self.rsync(f":{self.place}/link/file.txt", "."), RSYNC_REFUSED)
        self.assert_refused(self.scp(f":{self.place}/link/file.txt", "."), "lshell: forbidden path")
        self.assertFalse(os.path.exists("file.txt"))
        self.assertNotIn(PRIVATE, without_controls(self.session(f"cat {self.place}/link/file.txt")))


if __name__ == "__main__":
    unittest.main()
