"""Ordinary command lines give the same result in lshell and in bash.

The same user types them in a terminal: in lshell, with both ways to run commands, and then
in bash. DIFFERENT has the few lines that lshell treats in its own way.
"""

import re
import textwrap
import unittest
from concurrent.futures import ThreadPoolExecutor

from test.e2e.support import (
    CTRL_C, HOST, PROMPT, SSH_OPTIONS, TIMEOUT, Terminal, UserTest, create_account,
)  # fmt: skip

import pexpect

FILES = r"""
    printf 'banana\napple\ncherry\napple\nDate palm\n' > notes.txt
    printf 'one\n' > 'my file.txt'
    printf 'été à Montréal\n' > été.txt
    printf 'id,name,qty\n1,bolt,10\n2,nut,25\n3,screw,7\n' > data.csv
    printf '{"name": "bolt", "size": [1, 2]}\n' > data.json
    printf 'hidden\n' > .hidden
    : > empty
    : > .lhistory
    seq 1 30 > numbers
    mkdir -p logs 'my dir' src/lib many
    printf '2026-01-01 INFO start\n2026-01-01 ERROR disk full\n2026-01-02 INFO stop\n' > logs/app.log
    printf 'old\n' | gzip > logs/app.log.1.gz
    printf 'int main() { return 0; }\n' > src/main.c
    printf '// TODO: write it\n' > src/lib/util.c
    for i in $(seq -w 1 25); do : > many/file_$i; done
    ln -s logs/app.log link
    ln -s logs dirlink
    printf '#!/bin/sh\necho "script $1"\nexit 4\n' > run.sh
    chmod 755 run.sh
    find . -exec touch -h -d '2026-01-02 03:04:05' {} +
"""


# What lshell shows, the status and the directory, when bash does something else
DIFFERENT = {
    # A link leads to the real directory, whose name is shown.
    "cd dirlink": "0\nin ~/logs",
    "cd missing": "lshell: missing: No such file or directory\n1\nin ~",
    "cd notes.txt": "lshell: notes.txt: Not a directory\n1\nin ~",
    # 'all' has the names of the commands, not their paths.
    '~/run.sh "two words"': 'lshell: unknown syntax: ~/run.sh "two words"\n1\nin ~',
    "/bin/ls logs": "lshell: unknown syntax: /bin/ls logs\n1\nin ~",
    "/usr/bin/id -un": "lshell: unknown syntax: /usr/bin/id -un\n1\nin ~",
    # A command that is not allowed and one that does not exist look the same.
    "nosuchcommand": "lshell: unknown syntax: nosuchcommand\n1\nin ~",
    "nosuchcommand | cat": "lshell: unknown syntax: nosuchcommand\n1\nin ~",
    "./missing.sh": "lshell: unknown syntax: ./missing.sh\n1\nin ~",
    "./notes.txt": "lshell: unknown syntax: ./notes.txt\n1\nin ~",
    "/usr/bin/nosuch": "lshell: unknown syntax: /usr/bin/nosuch\n1\nin ~",
    "src": "lshell: unknown syntax: src\n1\nin ~",
    "&& echo a": "lshell: unknown syntax: && echo a\n1\nin ~",
    "| cat": "lshell: unknown syntax: | cat\n1\nin ~",
    "echo a ;; echo b": "a\nb\n0\nin ~",
}

# What only bash can do, so runtime_executor : bash_compat has it
NEEDS_BASH = {
    "tr a-z A-Z < /dev/null": "redirection operators (<, >, <<, >>, <<<, 2>&1, ...)",
    "echo $((2+3))": "arithmetic expansion ($((...)))",
}

# Where Enter is pressed before the end of a command
NEXT_LINE = "¶"


class OrdinaryLines(UserTest):
    """Accounts that may use the usual programs, without a limit on the paths."""

    name = ""
    lines = ""
    options = """
        prompt               : 'P'
        intro                : ''
        allowed              : 'all' + ['export', './run.sh']
        forbidden            : []
        path                 : ['/']
        warning_counter      : -1
        allowed_shell_escape : ['tar', 'env', 'xargs', 'find', 'sh', 'bash', 'timeout', 'nice',
                                'nohup', 'zcat', 'gunzip', './run.sh']
    """

    def compare(self, executors=("shellless", "bash_compat")):
        """Type the lines in the three shells. All results are the same, or the known ones."""
        lines = [line for line in self.lines.strip("\n").split("\n") if line]
        windows = [self.open_bash(f"{self.name}0")]
        for number, executor in enumerate(executors, 1):
            windows.append(self.open_lshell(f"{self.name}{number}", executor))
        with ThreadPoolExecutor(3) as pool:
            bash, *others = pool.map(lambda window: self.type_all(window, lines), windows)
        needs_bash = {
            line: f"lshell: unsupported shell syntax: {syntax}\n1\nin ~"
            for line, syntax in NEEDS_BASH.items()
        }
        for executor, results in zip(executors, others):
            different = {**DIFFERENT, **(needs_bash if executor == "shellless" else {})}
            for line, result, expected in zip(lines, results, bash):
                with self.subTest(line=line, executor=executor):
                    self.assertEqual(result, different.get(line, expected))

    def open_lshell(self, user, executor):
        """Open a session with one of the two ways to run commands."""
        config = f"{textwrap.dedent(self.options)}\nruntime_executor : {executor}"
        create_account(user, config, files=FILES)
        window = Terminal(["ssh", *SSH_OPTIONS, "-tt", f"{user}@{HOST}"])
        self.addCleanup(window.close)
        window.wait()
        return window

    def open_bash(self, user):
        """Open bash with the environment of a login."""
        create_account(user, files=FILES)
        environment = (
            f"TERM=xterm-256color HOME=/home/{user} USER={user} LC_CTYPE=C.UTF-8"
            " SHELL=/usr/local/bin/lshell"
            " PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        )
        command = f"cd /home/{user} && exec runuser -u {user} -- env -i {environment} bash --norc"
        window = Terminal(["ssh", *SSH_OPTIONS, "-tt", f"root@{HOST}", command], prompt=r"\$ $")
        self.addCleanup(window.close)
        window.wait()
        window.run("bind 'set enable-bracketed-paste off'; alias ls='ls --color=auto'")
        window.prompt = PROMPT
        window.keys(r"PS1='P:\w\$ '", "\r")
        window.wait(r"\nP:~\$ $")
        return window

    def type_all(self, window, lines):
        """Return what each line shows, with its status and the directory after it."""
        results = []
        for line in lines:
            shown = []
            *first, line = line.split(NEXT_LINE)
            for typed in first:
                window.keys(typed, "\r")
                window.wait(r"\n> $")
            for typed in (line, "echo $?"):
                window.keys(typed, "\r")
                try:
                    output = window.wait(timeout=TIMEOUT)
                except pexpect.TIMEOUT:
                    output = f"{typed}\n(no prompt)\n"
                    window.keys(CTRL_C)
                    window.wait()
                shown.append(output.partition("\n")[2])
            results.append(f"{self.normalize(''.join(shown))}in {window.directory()}")
        return results

    def normalize(self, output):
        """Remove what changes between the accounts, and between two runs."""
        output = re.sub(rf"\b{self.name}\d", "USER", output)
        output = re.sub(r"=\d+(?=\(USER\))", "=ID", output)
        months = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
        output = re.sub(rf"({months}) +\d+ +(\d\d:\d\d| \d{{4}})", "DATE", output)
        return re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d", "DATE", output)


class TestFiles(OrdinaryLines):
    """Look around, Move around, Create, copy, move and remove"""

    name = "dora"
    lines = r"""
pwd
ls
ls -l
ls -la
ls -lah
ls -1
ls -a
ls -lt logs
ls -R src
ls -ld logs
ls -d */
ls logs src
ls notes.txt missing.txt
ls missing
ls -i nothing 2 3
ls --color=always
ls -l --time-style=long-iso
ls many
tree src
file data.csv
stat -c '%n %s %a' notes.txt
du -sh logs
du -a src | sort -k2
df -h / | head -n 1

cd logs
pwd
cd ..
cd logs/
cd -
cd src/lib
cd ../..
cd "my dir"
cd ..
cd my\ dir
cd
cd ~/src
cd ~
cd ./logs/../src
cd /
cd /usr/bin
cd
cd dirlink
cd ..
cd
cd missing
cd notes.txt
cd logs && ls
cd ~ && pwd
cd src; pwd; cd ..
cd src/l*
cd ~

mkdir new
mkdir new
mkdir -p a/b/c
mkdir -v made
touch new/file1 new/file2
ls -l new | wc -l
cp notes.txt copy.txt
cp notes.txt new/
cp -r src srccopy
cp -v notes.txt copy2.txt
cp "my file.txt" "my copy.txt"
cp src new
cp missing new
mv copy.txt renamed.txt
mv renamed.txt new
mv -v copy2.txt new
mv missing new
ls new
ln -s notes.txt mylink
readlink mylink
readlink -f logs/../notes.txt | xargs basename
realpath notes.txt
ls -l mylink | cut -c1
chmod 600 notes.txt
chmod u+x notes.txt
stat -c %a notes.txt
chmod 644 notes.txt
rm new/file1
rm new
rm missing
rm -f missing
rm -v new/file2
rm mylink
rm "my copy.txt"
rm -r srccopy
rmdir a
rmdir a/b/c
rmdir -p a/b
rmdir made
rm -rf new
ls -d new
truncate -s 5 five
wc -c five
rm five
basename /usr/share/doc.txt .txt
dirname /usr/share/doc.txt
echo hello | tee tee.txt
echo again | tee -a tee.txt
cat tee.txt
rm tee.txt
dd if=/dev/zero of=zeros bs=1k count=2 status=none
ls -s zeros
split -l 10 numbers part_
ls part_*
cat part_aa | wc -l
rm part_* zeros
"""

    def test_same_result(self):
        """Output, status and directory."""
        self.compare()


class TestText(OrdinaryLines):
    """Read files, Search and transform text"""

    name = "theo"
    lines = r"""
cat notes.txt
cat -n notes.txt
cat "my file.txt"
cat my\ file.txt
cat 'my file.txt' notes.txt
cat été.txt
cat missing.txt
cat empty
cat .hidden
cat ~/notes.txt
cat $HOME/notes.txt
cat ./notes.txt
cat logs
head -n 2 notes.txt
head -3 numbers
tail -n 2 notes.txt
tail -n +4 notes.txt
tail -1 numbers
head -n 1 notes.txt data.csv
nl notes.txt
tac notes.txt
wc notes.txt
wc -l notes.txt data.csv
less notes.txt | cat
zcat logs/app.log.1.gz
gunzip -c logs/app.log.1.gz
md5sum notes.txt
sha256sum notes.txt
diff notes.txt notes.txt
diff notes.txt data.csv
od -c "my file.txt"
hexdump -C "my file.txt"

grep apple notes.txt
grep -n apple notes.txt
grep -i date notes.txt
grep -c apple notes.txt
grep -v apple notes.txt
grep -r TODO src
grep -rn "TODO" .
grep -l apple *.txt
grep nothing notes.txt
grep -E "^(apple|banana)$" notes.txt
grep -E '^[a-z]+ery?$' notes.txt
grep "disk full" logs/app.log
grep -A1 ERROR logs/app.log
grep --color=always apple notes.txt
grep '\.c$' numbers
grep -o "[0-9]*" data.csv
sort notes.txt
sort -r notes.txt
sort -u notes.txt
sort -n numbers | tail -n 3
sort -t, -k3 -n data.csv
sort notes.txt | uniq
sort notes.txt | uniq -c
sort notes.txt | uniq -c | sort -rn | head -n 1
cut -d, -f2 data.csv
cut -c1-3 notes.txt
tr a-z A-Z < /dev/null
cat notes.txt | tr a-z A-Z
cat notes.txt | tr -d 'aeiou'
cat data.csv | tr ',' '\t'
sed 's/apple/pear/' notes.txt
sed -n '2,3p' notes.txt
sed -e 's/a/A/g' -e '1d' notes.txt
sed '$d' notes.txt
awk '{print $1}' logs/app.log
awk -F, 'NR>1 {sum+=$3} END {print sum}' data.csv
awk -F, '$3 > 9 {print $2, $3}' data.csv
awk '/ERROR/' logs/app.log
column -t -s, data.csv
paste -d: notes.txt notes.txt
jq .name data.json
jq -r '.size[]' data.json
cat data.json | jq '.size | length'
rev notes.txt
fold -w 3 notes.txt
seq 5
seq 1 2 9
seq -s, 3
printf '%s-%s\n' a b
printf 'a\tb\n'
echo "2 + 3 * 4" | bc
expr 2 + 3
expr 2 \* 3
xargs -a notes.txt echo
cat numbers | xargs echo
ls | wc -l
ls -1 | head -n 3
cat notes.txt | grep apple | wc -l
yes | head -n 3
"""

    def test_same_result(self):
        """Output, status and directory."""
        self.compare()


class TestWords(OrdinaryLines):
    """Quotes, wildcards and variables, Variables"""

    name = "wanda"
    lines = r"""
echo hello
echo hello world
echo  two   spaces
echo "two   spaces"
echo 'single $HOME'
echo "double $HOME"
echo $HOME
echo ${HOME}
echo "$HOME/src"
echo $USER
echo "it's fine"
echo 'say "hi"'
echo it\'s
echo \$HOME
echo a\ b
echo "a\"b"
echo "back\\slash"
echo 'a'"b"c
echo ""
echo -n no newline
echo -e 'a\tb'
echo $UNKNOWN end
echo "[$UNKNOWN]"
echo ~
echo ~/src
echo ~root
echo "~"
echo *.txt
echo *.nothing
echo "*.txt"
echo \*.txt
echo src/*
echo */*.c
echo ???.txt
echo [a-d]*
echo [!a-m]*
echo many/file_0[1-3]
echo .h*
echo {a,b,c}
echo file{1,2}.txt
echo {1..5}
echo {01..03}
echo {a..e}
echo a{,b}
echo {single}
ls {logs,src}
ls -d {lo,sr}*
echo $?
echo $? $?
ls missing; echo $?
ls notes.txt; echo $?
echo a # a comment
# only a comment
echo a#b
echo "a # b"
echo user@example.com:/path
echo 'http://example.com/?a=1&b=2'
echo 100%
echo a,b;echo c
echo -- -n
echo $((2+3))
echo !
echo a!
echo "hello!"
echo = == a=b
echo +x -x
echo été ☕ 日本
echo "été ☕ 日本" | wc -m
echo ^caret
echo a:b:c | cut -d: -f2
echo 'a b' "c d" e\ f

NAME=value
echo $NAME
echo "$NAME" '$NAME' ${NAME}s $NAMEs
NAME="two words"
echo $NAME
echo "$NAME"
export OTHER=1
echo $OTHER
export OTHER="a b"
echo "$OTHER"
printenv OTHER
export NAME
printenv NAME
LANG=C ls missing
FILE=notes.txt
cat $FILE
head -n 1 "$FILE"
DIR=~/src
ls $DIR
A=1 B=2
echo $A$B
unset OTHER
echo "[$OTHER]"
COPY=$NAME
echo "$COPY"
COPY=${NAME}/$NAME
echo "$COPY"
export COPY=$NAME
printenv COPY
TEXT="it's (a) \"b\" # c & d; e | f"
echo $TEXT
echo "$TEXT"
PRICE='5$ `a` \n'
COPY=$PRICE
echo "$COPY"
COPY="$PRICE"
echo "$COPY"
cd src/lib
echo $PWD $OLDPWD
cd ../..
echo "$PWD"
TZ=UTC date -d @0
date -d '2026-01-01' +%Y-%m-%d
date +%Y | wc -c
"""

    def test_same_result(self):
        """Output, status and directory."""
        self.compare()


class TestSeveralLines(OrdinaryLines):
    """Text and commands that are longer than one line"""

    name = "lina"
    lines = r"""
echo "first¶second"
echo 'first¶¶  third'
echo "it's¶fine" 'and¶"this"'
echo "a \"¶quote"
printf '%s|' 'a¶b' c
awk '{¶  print $1¶}' logs/app.log
sed -e 's/apple/pear/¶s/cherry/plum/' notes.txt
grep -e 'banana¶cherry' notes.txt
jq '.name,¶.size[0]' data.json
sqlite3 :memory: 'select 1¶ + 1;'
python3 -c 'for i in range(2):¶    print(i)'
sh -c 'echo one¶echo two'
echo 'a¶b' | wc -l
echo 'a¶b' && echo c
MESSAGE="line one¶line two"
echo $MESSAGE
echo "$MESSAGE"
COPY=$MESSAGE
echo "$COPY"
export COPY="$MESSAGE"
printenv COPY
touch "two¶lines.txt"
ls two*
rm two*
ls two*
echo one \¶two
echo one\¶two
echo "one \¶two"
ls -1 \¶  logs \¶  src
echo a && \¶echo b
cat notes.txt | \¶  grep apple | \¶  wc -l
"""

    def test_same_result(self):
        """Output, status and directory."""
        self.compare()


class TestPrograms(OrdinaryLines):
    """Archives, Several commands, Who and where"""

    name = "pablo"
    lines = r"""
tar cf t.tar logs src
tar tf t.tar
tar czf t.tar.gz logs
tar tzf t.tar.gz
mkdir out
tar xzf t.tar.gz -C out
ls out/logs
tar xvf t.tar -C out
tar cjf t.tar.bz2 logs
tar cJf t.tar.xz logs
tar tf t.tar.xz
zip -rq t.zip logs
unzip -l t.zip | tail -n 1
unzip -oq t.zip -d out
gzip -k notes.txt
gunzip -f notes.txt.gz
gzip -c notes.txt | gunzip | head -n 1
rm -r out t.tar t.tar.gz t.tar.bz2 t.tar.xz t.zip

echo a; echo b
echo a;
echo a && echo b
ls missing && echo no
ls missing || echo yes
true && echo yes || echo no
false && echo yes || echo no
false || true
echo a && false || echo c
echo a; false; echo $?
false; true
cd logs && ls && cd ..
mkdir x && cd x && pwd && cd .. && rmdir x
echo a | cat | cat | cat
ls missing | cat
false | true
true | false
echo a | grep b || echo none
echo a |cat
echo a|cat
echo a  &&  echo b
   echo leading spaces
echo a ;; echo b
&& echo a
| cat
echo one line ; ls missing && echo no || echo yes; echo end

whoami
id -un
id
groups
hostname
uname
uname -s -m
which ls
printenv HOME
printenv SHELL
printenv TERM
env | grep ^HOME=
tty | cut -c1-8
stty size
nproc | wc -l
uptime | wc -l
free | wc -l
umask
getconf PAGE_SIZE
sleep 0
sleep 0.1
test -f notes.txt
test -f missing.txt
test -f notes.txt && echo exists
[ -d src ] && echo directory
[ "$USER" = root ] || echo not root
[ 1 -lt 2 ] && echo less
true
false
kill -l 9
timeout 5 echo done
timeout 0.1 sleep 5
nice -n 5 echo nice
nohup echo hi
env echo from env
sh -c 'echo from sh; exit 3'
bash -c 'echo $0 $1' a b
python3 -c 'print("py", 1 + 1)'
python3 -c 'import sys; sys.exit(7)'
sqlite3 :memory: 'select 1 + 1;'
./run.sh
./run.sh arg
~/run.sh "two words"
/bin/ls logs
/usr/bin/id -un
find . -name '*.c'
find src -type f | sort
find . -maxdepth 1 -type d | sort
find . -name "*.log" -exec wc -l {} \;
find . -name "*.log" -exec wc -l {} +
find . -name '*.c' | xargs grep -l TODO
find src -name '*.c' -print0 | xargs -0 wc -l
nosuchcommand
nosuchcommand | cat
./missing.sh
./notes.txt
/usr/bin/nosuch
src
"""

    def test_same_result(self):
        """Output, status and directory."""
        self.compare()


class TestRedirections(OrdinaryLines):
    """What runtime_executor : bash_compat is for"""

    name = "remy"
    lines = r"""
echo first > out.txt
cat out.txt
echo second >> out.txt
cat out.txt
wc -l < out.txt
ls missing 2> errors.txt
cat errors.txt
ls missing 2>/dev/null
ls notes.txt missing > both.txt 2>&1
cat both.txt
ls missing 2>&1 | wc -l
sort < notes.txt > sorted.txt
cat sorted.txt
echo "today: $(date +%Y)"
echo $(ls logs)
echo `whoami`
echo "$(cat notes.txt | wc -l) lines"
echo $((3 * 2))
echo a > "my dir/a b.txt" && cat "my dir/a b.txt"
cat notes.txt | tee copy.txt > /dev/null
diff notes.txt copy.txt
echo to stderr >&2
rm out.txt errors.txt both.txt sorted.txt copy.txt
"""

    def test_same_result(self):
        """With bash, everything works as in bash."""
        self.compare(executors=("bash_compat",))

    def test_without_bash(self):
        """Every one is refused with a clear message, and nothing is created."""
        window = self.open_lshell(f"{self.name}2", "shellless")
        for line in (
            "echo a > out.txt",
            "ls 2>/dev/null",
            "wc -l < notes.txt",
            "echo $(id)",
            "echo `id`",
        ):
            with self.subTest(line=line):
                self.assertIn("lshell: unsupported shell syntax: ", window.run(line))
                self.assertEqual(window.status(), "1")
        self.assertIn("No such file", window.run("ls out.txt"))


class TestSyntaxOfBash(OrdinaryLines):
    """People try what they know from bash. Every line gives a message, and nothing runs."""

    name = "bastian"

    def test_refused(self):
        """The session goes on, and does not wait for the rest of a loop."""
        for number, executor in enumerate(("shellless", "bash_compat"), 1):
            window = self.open_lshell(f"{self.name}{number}", executor)
            for line in (
                "for i in 1 2; do echo ran; done", "while true; do echo ran; done",
                "if true; then echo ran; fi", "(cd logs; echo ran)", "{ echo ran; }",
                "[[ -f notes.txt ]]", "hello() { echo ran; }", "!!", "!echo", "alias x=ls",
                "set -x", "eval echo ran", "exec echo ran", "command echo ran", "builtin echo ran",
                "type ls", ". ./run.sh", "cat << END", "cat <<< ran", "echo $'ran'",
                "LIST=(1 2)", "let X=1", "read NAME", "trap ls EXIT", "ulimit -a", "pushd logs",
                "echo a &&", "echo a |",
            ):  # fmt: skip
                with self.subTest(line=line, executor=executor):
                    output = window.run(line)
                    self.assertIn("lshell: ", output)
                    self.assertNotIn("Traceback", output)
                    self.assertNotIn("\nran", f"\n{output}")
                    self.assertNotEqual(window.status(), "0")
                    self.assertEqual(window.directory(), "~")


if __name__ == "__main__":
    unittest.main()
