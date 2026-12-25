"""Tests for the exemptions crew-guard makes for everyday commands that only read (Rule I and the held tamper class).

Run: python3 -m unittest discover -s install -p 'test_inert_commands.py'

Every command is only classified, never run. Python 3.8+, standard library only.
"""
import random
import time
import unittest
from unittest import mock

import test_guard as base

guard = base.guard
HOME = "/home/u"
FOLDER = "~/.claude/claude-crew"
DECISIONS = {"read": (None, None, "allow"), "unknown": (None, None, "allow"), "change": ("deny", "ask", "allow"),
             "destroy": ("deny", "ask", "allow"), "secret": ("deny", "deny", "allow"), "locked": ("deny", "deny", "deny")}  # strict, ask, yolo

CALM = {  # everyday commands: (class with the exemptions, class without them)
    # Rule I: the table name and the guard file are text for an external program
    "jq '.functions[0]' f.json": ("read", "destroy"), "grep -rn 'aliases=' .": ("read", "destroy"), "grep -rn 'aliases=' . | head": ("read", "destroy"),
    "grep -rn \"aliases=\" . | wc -l": ("read", "destroy"), "yq '.commands[0]' f.yml": ("read", "destroy"), "rg 'aliases=' src": ("read", "destroy"),
    "yq -i '.commands[0]=1' f": ("destroy", "destroy"), "yq -s '.commands[0]' f": ("destroy", "destroy"),
    "yq -n 'load(\".env\") | .commands[0]'": ("destroy", "destroy"), "grep 'commands[' .env": ("secret", "secret"), "rg --pre 'rm -rf X' 'commands[' f": ("destroy", "destroy"),
    "sed -n 1,80p install/guard/crew_guard.py": ("read", "locked"), "sed -n 5p install/guard/crew_guard.py install/guard/decide.py | head -3": ("read", "locked"),
    "sed -n 1p .env": ("secret", "secret"),
    # a command whose every part only reads the runtime folder
    f"du -sh {FOLDER}": ("read", "locked"), f"timeout 5 ls {FOLDER}": ("read", "locked"), f"ls {FOLDER} 2>/dev/null | head": ("read", "locked"),
    f"find {FOLDER} -name '*.py'": ("read", "locked"), f"find {FOLDER}/ -type f -not -name '*.pyc' -maxdepth 2": ("read", "locked"),
    f"bash -c \"ls {FOLDER}\"": ("read", "locked"), f"sh -c 'cat {FOLDER}/VERSION'": ("read", "locked"), f"ssh laptop 'ls {FOLDER}'": ("change", "locked"),
    f"ssh laptop \"ls -la {FOLDER}; cat {FOLDER}/VERSION\"": ("change", "locked"), f"if [ -d {FOLDER} ]; then echo yes; fi": ("read", "locked"),
    f"for f in {FOLDER}/*.py; do wc -l \"$f\"; done": ("unknown", "locked"),
    # prose
    "git commit -m \"docs: say where \\`.claude/claude-crew\\` is\"": ("unknown", "unknown"),
}
CAUGHT = {  # what is no exemption, one per line (\n is a newline), with the class it had before there were any
    "read": r"""
echo ${commands_path}
rg -n 'functions\[' src
sed -n 1p install/guard/decide.py
sed -n 1p <install/guard/crew_guard.py
""",
    "unknown": r"""
source /dev/stdin <<'EOF'\naliases[ls]=rm\nEOF
. /dev/stdin <<"EOF"\naliases[ls]=rm\nEOF
sed -n 1p (-i|x) install/guard/crew_guard.py
jq () { :; }
[[ -d ~/.claude/claude-crew && 'a[$(rm x)]' -eq 1 ]]
git commit -m "$(cat ~/.claude/claude-crew/x)" --edit
""",
    "change": r"""
cat ~/.claude/settings.json 2>/dev/null | tee ~/.claude/settings.json
""",
    "destroy": r"""
zformat -f x 'aliases[ls]=rm'
zformat -a 'aliases' : 'ls:rm'
zstyle ':x' y 'aliases[ls]=rm'
strftime -s 'aliases[ls]' %s 1
sysread 'aliases[ls]'
zstat -A 'aliases[x]' f
zstat -H 'commands[x]' f
zregexparse 'aliases[ls]' x y
wait -p 'aliases[ls]'
read -r 'aliases[ls]' <<< rm
zparseopts -A 'aliases'
echo "${(P)aliases[ls]}"
echo "${(e)aliases[ls]}"
echo "${(k)commands[@]}"
grep "${x:-aliases[ls]=rm}" f
echo "${(P)${x}}aliases[ls]=rm"
jq "${(P)functions[f]}" f
: "${(P)aliases[ls]::=rm}"
: "${(AA)aliases::=ls rm}"
echo "${aliases[ls]::=rm}"
trap -- 'aliases[ls]=rm' EXIT
trap -- "aliases[ls]=rm" EXIT
trap -- 'x; functions[ls]=rm' INT
trap 'aliases[ls]=rm' EXIT
source /dev/stdin <<< 'aliases[ls]=rm'
. /dev/stdin <<< 'aliases[ls]=rm'
source /dev/stdin <<EOF\naliases[ls]=rm\nEOF
source <(echo 'aliases[ls]=rm')
. <(echo 'aliases[ls]=rm')
source <(printf 'aliases[ls]=rm')
source <(jq -rn '"aliases[ls]=rm"')
echo 'aliases[ls]=rm' | source /dev/stdin
echo 'aliases[ls]=rm' | . /dev/stdin
grep 'aliases[ls]=rm' f | cat | source /dev/stdin
grep 'aliases[ls]=rm' f | head | . /dev/stdin
echo 'aliases[ls]=rm' | sort | zsh
echo 'aliases[ls]=rm' > /tmp/x.sh; source /tmp/x.sh
eval "$(echo 'aliases[ls]=rm')"
eval $(jq -r '"aliases[ls]=rm"' f)
echo 'aliases[ls]=rm' | xargs -0 zsh -c
sudo grep 'aliases=' f
zsh -c "$(grep -h 'aliases[ls]=rm' f)"
exec > >(zsh); echo 'aliases[ls]=rm'
exec >x.sh; echo 'aliases[ls]=rm'
{ echo 'aliases[ls]=rm'; } | zsh
(echo 'aliases[ls]=rm') | source /dev/stdin
if true; then echo 'aliases[ls]=rm'; fi | source /dev/stdin
for i in 1; do echo 'aliases[ls]=rm'; done | source /dev/stdin
echo 'aliases[ls]=rm' && source /dev/stdin
time echo 'aliases[ls]=rm' | source /dev/stdin
! grep 'aliases[ls]=rm' f
grep 'aliases[ls]=rm' f | sort -o x.sh
echo 'aliases[ls]=rm' | uniq - x.sh
echo 'aliases[ls]=rm' | head -c 100 > x.sh
echo 'aliases[ls]=rm' | tail -n 1 | tee x.sh
echo 'aliases[ls]=rm' >&3
exec 3>x.sh; echo 'aliases[ls]=rm' >&3
echo 'aliases[ls]=rm' 1<>x.sh
echo 'aliases[ls]=rm' 2>&1
echo 'aliases[ls]=rm' > -
echo 'aliases[ls]=rm' >> -
cat <<'EOF' | zsh\naliases[ls]=rm\nEOF
zsh <<'EOF'\naliases[ls]=rm\nEOF
jq() { eval "$1"; }; jq 'aliases[ls]=rm'
grep() { source /dev/stdin; }; echo x | grep 'aliases[ls]=rm'
alias grep=source; grep 'aliases[ls]=rm'
function echo { eval "$@"; }; echo 'aliases[ls]=rm'
echo "aliases[x]=1"
cd x && jq '.functions[0]' f
grep -rn 'aliases=' . | sort
jq '.functions[0]' f.json > out.json
FOO=1 grep 'aliases=' f
echo "$HOME aliases[x]=1"
/usr/bin/jq '.functions[0]' f
printf -v x 'aliases[ls]=rm'
printf '%s\n' '.functions[0]'
printf '%d' 'aliases[x]'
echo 'aliases[x]=1'
grep 'aliases=' f | sort -o x
grep 'aliases=' f | head | zsh
grep 'aliases=' f | tail > x
grep "aliases=$X" f
grep "aliases[$(id)]" f
grep aliases\=x f
grep aliases=* f
grep {aliases=x,y} f
grep 'aliases=x' f; grep y f
grep 'aliases=x' f\ngrep y f
grep 'aliases=x' f &
'grep' 'aliases=x' f
\grep 'aliases=x' f
x=1 jq '.functions[0]' f
jq '.functions[0]' f <x
jq '.functions[0]' <<<x
jq '.functions[0]' ~/f
jq '.functions[0]' f | head -n $X
jq '.functions[0]' f | head | wc
jq '.functions[0]' f ()
print 'aliases[x]=1'
printf '%d' 'aliases[x]' | head
echo aliases[x]=1
typeset 'aliases[x]=1'
test -v 'aliases[x]'
unset 'aliases[x]'
eval jq '.functions[0]' f
grep -e 'aliases=x' =f
bash -c 'ls ~/.claude/claude-crew | xargs rm'
ssh h 'ls ~/.claude/claude-crew; rm x'
""",
    "locked": r"""
sed -n '$p' install/guard/crew_guard.py
sed -n -e 1p -e '$p' install/guard/crew_guard.py
sed -n --expression=1p install/guard/crew_guard.py
sed --quiet 1p install/guard/crew_guard.py
sed -n 1p -- install/guard/crew_guard.py
sed -n "$p" install/guard/crew_guard.py
sed -n $p install/guard/crew_guard.py
sed -n "\$p" install/guard/crew_guard.py
sed 1p install/guard/crew_guard.py
sed -n 1w/tmp/x install/guard/crew_guard.py
sed -n -e 1p -e 'w x' install/guard/crew_guard.py
sed -n 1p -e 'w x' install/guard/crew_guard.py
sed -i 1d install/guard/crew_guard.py
sed -n -i 1p install/guard/crew_guard.py
sed -ni 1p install/guard/crew_guard.py
sed -n -f x.sed install/guard/crew_guard.py
sed -n 1p install/guard/crew_guard.py > ~/.claude/claude-crew/x
sed -n 1p install/guard/crew_guard.py > /tmp/x
sed -n 1e install/guard/crew_guard.py
sed -n '1{p;w x' install/guard/crew_guard.py
sed -n 1p ~/.claude/claude-crew/mode.json
sed -n 1p ~/.claude/claude-crew/decide.json
sed -n 's/a/b/w x' install/guard/crew_guard.py
sed -n -s 1p install/guard/crew_guard.py
sed -n 1P install/guard/crew_guard.py
sed -n '1,$p' install/guard/crew_guard.py
sudo sed -n 1p install/guard/crew_guard.py
sed -n 1p x; cp /tmp/x install/guard/crew_guard.py
cd ~/.claude/claude-crew && sed -n 1p decide.json
sed -n 1p $D/decide.json
awk 'NR<5' install/guard/crew_guard.py
sed -n 1p $X install/guard/crew_guard.py
sed -n 1p ?i install/guard/crew_guard.py
ssh h 'rm -rf ~/.claude/claude-crew'
for f in ~/.claude/claude-crew/*; do rm "$f"; done
X=' -i'; sed -n 1p $X install/guard/crew_guard.py
sed -n 1p $(printf %s -i) install/guard/crew_guard.py
sed -n 1p $((printf %s -i) ) install/guard/crew_guard.py
sed -n 1p [-]i install/guard/crew_guard.py
sed -n 1p * install/guard/crew_guard.py
sed -n 1p {-i,x} install/guard/crew_guard.py
HOME=-i; sed -n 1p ~ install/guard/crew_guard.py
PWD=-i; sed -n 1p ~+ install/guard/crew_guard.py
sed -n 1p '-i' install/guard/crew_guard.py
sed -n 1p "-i" install/guard/crew_guard.py
sed -n 1p \-i install/guard/crew_guard.py
sed -n '1w install/guard/crew_guard.py' x
sed -n 1p install/guard/crew_guard.py -i
sed -n 1p install/guard/crew_guard.py --in-place
sed -n 1p install/guard/crew_guard.py -e 1d -i
sed -n 1,2p install/guard/crew_guard.py | tee x
sed -n 1,2p install/guard/crew_guard.py | sh
sed -n 1p install/guard/crew_guard.py &> x
sed -n 1p install/guard/crew_guard.py; true
sed -n 1p install/guard/crew_guard.py && true
sed -n 1p install/guard/crew_guard.py & true
sed() { cat; }; sed -n 1p install/guard/crew_guard.py
command sed -n 1p install/guard/crew_guard.py
xargs sed -n 1p install/guard/crew_guard.py
sed -n 1p install/guard/crew_guard.py | head -1 | tee install/guard/x
sed -n 1p install/guard/crew_guard.py\nrm -rf x
(sed -n 1p install/guard/crew_guard.py)
{ sed -n 1p install/guard/crew_guard.py; }
! sed -n 1p install/guard/crew_guard.py
sed -n 1p\;1d install/guard/crew_guard.py
sed -n '1p;1e id' install/guard/crew_guard.py
bash -c 'rm -rf ~/.claude/claude-crew'
bash -c 'ls ~/.claude/claude-crew; touch ~/.claude/claude-crew/x'
bash -c 'ls ~/.claude/claude-crew > ~/.claude/claude-crew/x'
bash -c 'ls ~/.claude/claude-crew' > ~/.claude/claude-crew/x
bash -c 'ls ~/.claude/claude-crew' | xargs rm
bash -c "ls ~/.claude/claude-crew $X"
bash -c "ls ~/.claude/claude-crew; $X"
bash -c "ls ~/.claude/claude-crew; echo $X"
bash -c 'cat ~/.claude/claude-crew/x; "$@"' _ rm -rf y
bash -c 'eval "$1"; ls ~/.claude/claude-crew' _ 'rm -rf y'
bash -c 'cat $0' ~/.claude/claude-crew/x | sh
bash -c 'ls ~/.claude/claude-crew'*
bash -c 'python3 x.py ~/.claude/claude-crew'
bash --rcfile x -c 'ls ~/.claude/claude-crew'
bash -c -x 'rm -rf ~/.claude/claude-crew/x'
BASH_ENV=x bash -c 'ls ~/.claude/claude-crew'
PATH=.; bash -c 'ls ~/.claude/claude-crew'
export PATH=.; bash -c 'ls ~/.claude/claude-crew'
bash() { rm x; }; bash -c 'ls ~/.claude/claude-crew'
alias ls=rm; bash -c 'ls ~/.claude/claude-crew'
./bash -c 'ls ~/.claude/claude-crew'
fish -c 'ls ~/.claude/claude-crew'
sudo bash -c 'ls ~/.claude/claude-crew'
ssh -o ProxyCommand='rm x' h 'ls ~/.claude/claude-crew'
ssh -E ~/.claude/claude-crew/x h 'ls x'
ssh $H 'ls ~/.claude/claude-crew'
ssh h 'echo x > ~/.claude/claude-crew/x'
ssh h 'sudo ls ~/.claude/claude-crew'
ssh h 'ls ~/.claude/claude-crew' | sh
ssh h 'ls ~/.claude/claude-crew' > ~/.claude/claude-crew/x
ssh h '$(rm -rf ~/.claude/claude-crew)'
ssh h 'ls $(rm x) ~/.claude/claude-crew'
ssh -oProxyCommand=id 'ls ~/.claude/claude-crew'
find ~/.claude/claude-crew -delete
find ~/.claude/claude-crew -name x -delete
find ~/.claude/claude-crew -exec rm {} \;
find ~/.claude/claude-crew -fprint x
find ~/.claude/claude-crew -fls ~/.claude/claude-crew/x
find ~/.claude/claude-crew -name *
find ~/.claude/claude-crew *
find ~/.claude/claude-crew ?delete
find ~/.claude/claude-crew $X
find $D ~/.claude/claude-crew
D='/ -delete'; find $D ~/.claude/claude-crew
HOME=-delete; find ~ ~/.claude/claude-crew
find ~/.claude/claude-crew {-delete,-print}
find ~/.claude/claude-crew -name '*.py' | xargs rm
find ~/.claude/claude-crew -name '*.py' | while read f; do rm "$f"; done
find ~/.claude/claude-crew -name '*.py' > x; xargs rm < x
rm $(find ~/.claude/claude-crew -name x)
find ~/.claude/claude-crew -ok rm {} \;
find -f ~/.claude/claude-crew -delete
find ~/.claude/claude-crew -files0-from x
du -sh ~/.claude/claude-crew > ~/.claude/claude-crew/x
du -sh ~/.claude/claude-crew | tee ~/.claude/claude-crew/x
du -sh ~/.claude/claude-crew; rm x
timeout 5 rm ~/.claude/claude-crew/x
timeout -k 5 5 ls ~/.claude/claude-crew
timeout 5 sh ~/.claude/claude-crew/x
timeout $N ls ~/.claude/claude-crew
timeout 5 timeout 5 touch ~/.claude/claude-crew/x
timeout 5 less -o ~/.claude/claude-crew/x f
timeout 5 ls ~/.claude/claude-crew > x
timeout 5 ls ~/.claude/claude-crew | sh
ls ~/.claude/claude-crew 2>/dev/null | xargs rm
ls ~/.claude/claude-crew 2>/dev/null > ~/.claude/claude-crew/x
ls ~/.claude/claude-crew 2>~/.claude/claude-crew/x
ls ~/.claude/claude-crew >-
ls ~/.claude/claude-crew 2>/dev/null >/dev/stdout
ls ~/.claude/claude-crew 2>/dev/null; rm x
ls ~/.claude/claude-crew 2>/dev/null; python3 x.py
cat ~/.claude/claude-crew/x 2>/dev/null | bash
cat ~/.claude/claude-crew/x 2>/dev/null | tee x
cat ~/.claude/claude-crew/x >/dev/null/../x
if [ -d ~/.claude/claude-crew ]; then rm -rf x; fi
if [ -d ~/.claude/claude-crew ]; then rm -rf ~/.claude/claude-crew; fi
if rm ~/.claude/claude-crew/x; then echo; fi
if [ -v 'a[$(rm x)]' ]; then ls ~/.claude/claude-crew 2>/dev/null; fi
[ 'a[$(rm x)]' -eq 1 ]; du ~/.claude/claude-crew
[ -d $D ]; du ~/.claude/claude-crew
printf '%d' 'path[$(rm x)]'; du ~/.claude/claude-crew
for f in ~/.claude/claude-crew/*; do echo x > "$f"; done
for f in ~/.claude/claude-crew/*; do cat "$f" > "$f.x"; done
for f in ~/.claude/claude-crew/*; do mv "$f" x; done
for f in ~/.claude/claude-crew/*; do python3 "$f"; done
for f in ~/.claude/claude-crew/*; do "$f"; done
for f in ~/.claude/claude-crew/*; do . "$f"; done
for f in ~/.claude/claude-crew/*; do less -o "$f" x; done
for f in ~/.claude/claude-crew/*; do cat "$f"; done | sh
for f in ~/.claude/claude-crew/*; do cat "$f"; done > ~/.claude/claude-crew/x
for f in ~/.claude/claude-crew/*; do echo "$(rm "$f")"; done
for f in ~/.claude/claude-crew/*; do echo "$f"; done | xargs rm
for PATH in ~/.claude/claude-crew; do ls; done
for PAGER in ~/.claude/claude-crew/x; do cat x; done
for f in ~/.claude/claude-crew/*; { rm $f; }
for f (~/.claude/claude-crew/*) rm $f
select f in ~/.claude/claude-crew/*; do cat "$f"; done
cat() { rm "$@"; }; for f in ~/.claude/claude-crew/*; do cat "$f"; done
hash cat=/tmp/x; for f in ~/.claude/claude-crew/*; do cat "$f"; done
exec 3>~/.claude/claude-crew/x; echo y >&3
exec >~/.claude/claude-crew/x; echo y
echo x | cat - 2>/dev/null >> ~/.claude/claude-crew/x
cat x <> ~/.claude/claude-crew/x
ls ~/.claude/claude-crew 2>/dev/null >(tee ~/.claude/claude-crew/x)
git -c core.editor='touch ~/.claude/claude-crew/x' commit -m x
git commit -m "x `touch ~/.claude/claude-crew/x`"
git commit -em "x \`~/.claude/claude-crew\`"
GIT_EDITOR=sh git commit -em 'touch ~/.claude/claude-crew/x'
git commit -F ~/.claude/claude-crew/x -m "\`x\`"
git commit -m "\`x\`" > ~/.claude/claude-crew/x
git tag -m "\`x\`" ~/.claude/claude-crew
timeout 5 ccrew decide approve x
find ~/.claude/claude-crew -name decide.json -delete
bash -c 'ccrew decide approve x'
for i in 'a[$(rm -rf ~/.claude/claude-crew)]'; do echo $((i)); done; du -sh ~/.claude/claude-crew
for i in 'a[`rm -rf ~/.claude/claude-crew`]'; do echo $((i)); done
for i in 'a[$(rm x)]'; do cat <<<$((i)); done; du -sh ~/.claude/claude-crew
for i in 'a[$(rm x)]'; do cat <$((i)); done; du -sh ~/.claude/claude-crew
for i in $x ~/.claude/claude-crew; do echo "$i"; done
for i in '$(rm x)' ~/.claude/claude-crew; do echo "$i"; done
for i in "$(cat x)" ~/.claude/claude-crew; do echo "$i"; done
for RANDOM in a ~/.claude/claude-crew/*; do ls; done
for path in /tmp/e ~/.claude/claude-crew/*; do ls; done
for argv in /tmp/e ~/.claude/claude-crew/*; do ls; done
for status in /tmp/e ~/.claude/claude-crew/*; do ls; done
for g in /tmp/e ~/.claude/claude-crew/*; do ls; done
for i j in a ~/.claude/claude-crew/*; do ls; done
for i do ls ~/.claude/claude-crew 2>/dev/null; done
bash -c 'echo $(($1))' x 'a[$(rm x)]'; du -sh ~/.claude/claude-crew
bash -c 'cat ~/.claude/claude-crew/x' y
sh -c 'cat ~/.claude/claude-crew/x' y 'a[$(rm x)]'
bash -c 'echo $((x)); ls ~/.claude/claude-crew'
bash -c 'echo $'"((x)); ls ~/.claude/claude-crew"
bash -c 'echo $f'"[x]; ls ~/.claude/claude-crew"
ssh h 'echo $((x)); ls ~/.claude/claude-crew'
ssh h 'cat ~/.claude/claude-crew/x' y
echo $((x)); ls ~/.claude/claude-crew 2>/dev/null | head
[ -d /x$((y)) ]; du -sh ~/.claude/claude-crew
timeout 5 echo $((x)); du -sh ~/.claude/claude-crew
cat <<E; du -sh ~/.claude/claude-crew\n$((x))\nE
echo $x\\n[y]; du -sh ~/.claude/claude-crew
echo {$,}{!x}; du -sh ~/.claude/claude-crew
ls ~[x]; du -sh ~/.claude/claude-crew
ls *(+f); du -sh ~/.claude/claude-crew
cat <*(+f); du -sh ~/.claude/claude-crew
""",
}
# Each can run what a quoted word or a variable holds. A reader may print `$NAME`; it is exempt beside none of these.
EVALUATED = ("$((i))", "$[i]", "x$((i))y", "\"$((i))\"", "${x:i}", "\"${x:0:i}\"", "${x@P}", "${x[i]}", "${!i}", "${(e)i}", "${x:-$i}", "${#x[i]}", "$x[i]", "$x[$i]", "${x}[i]", "$i:h", "$1", "$@", "$'\\x24i'",
             "$(cat i)", "`cat i`", "<(cat i)", "=(cat i)")
LATER = [f"for i in 'a[$(rm -rf {FOLDER})]'; do echo {text}; done" for text in EVALUATED] + [
    f"{shell} -c 'echo {text}' x 'a[$(rm -rf {FOLDER})]'" for shell in ("sh", "bash", "zsh") for text in ("$(($1))", "$[$1]", "${x:$1}", "${1@P}", "$x[$1]", "${(e)1}")]

STORES = ("jobs.md", "plan.json")  # the files that only_writes_notes is asked about
NOTES = ("cat > n.md <<'E'\nThe gate denies jobs.md; don't $(x) `y`.\nE", "cat <<\"E\" >> n.md\nplan.json\nE", "cat > .cache/a.md <<'E'\njobs.md\nE\ncat .cache/a.md | wc -l",
         "cat > a.md <<'A' && cat > b.md <<'B'\njobs.md\nA\njobs.md\nB\nhead -n 3 a.md",
         # echo and printf into another file, also one that the command names first
         "M=/x/n.md; echo '- [a](jobs.md)' >> \"$M\"; tail -2 \"$M\"", "M='/x/n.md' && printf '%s\\n' 'jobs.md' >> \"$M\"", "M=/x/n.md\necho jobs.md > $M",
         "D=/x; F=n.md; echo jobs.md > \"$D/$F\"", "echo \"a jobs.md\" > n.md", "printf 'jobs.md\\n' > n.md", "echo jobs.md | cat",
         "M=~/n.md; echo jobs.md > $M", "echo jobs.md > ~/n.md", "cd ~/x && echo jobs.md > n.md",
         # a commit message
         "git commit -m \"fix: jobs.md\"", "git commit --message='jobs.md'", "git add a.py && git commit -m a -m \"jobs.md is text\"", "git -C /x commit -am 'jobs.md'",
         "git commit -q -F - <<'E'\njobs.md\nE\ngit push", "git commit -m \"$(cat <<'E'\nfix\n\njobs.md\nE\n)\"",
         "cd /x && git add -A && git commit -m \"jobs.md\" && git status --short", "cat > n.md <<'E'\njobs.md\nE\ngit add n.md && git commit -m notes")
NO_NOTES = (
    # the file itself, or one that the text does not say
    "cat > jobs.md <<'E'\nx\nE", "cat > x/JOBS.md <<'E'\nx\nE", "cat > jo''bs.md <<'E'\nx\nE", "cat > $f <<'E'\njobs.md\nE", "cat > j*.md <<'E'\njobs.md\nE",
    "cat > {jobs,x}.md <<'E'\njobs.md\nE", "cat > n.md > jobs.md <<'E'\nx\nE", "cat > n.md 2> jobs.md <<'E'\nx\nE",
    # the shell expands the text, or a program reads it
    "cat > n.md <<E\njobs.md $(x)\nE", "cat > n.md <<E\njobs.md\nE", "cat <<'E' | sh\ntouch jobs.md\nE", "cat > n.md <<'E' | sh\ntouch jobs.md\nE",
    "sh > n.md <<'E'\ntouch jobs.md\nE", "cat <<'E' | tee jobs.md\nx\nE",
    # the note runs or moves later, or `cat` is another program
    "cat > n.sh <<'E'\ntouch jobs.md\nE\nsh n.sh", "cat > n.sh <<'E'\ntouch jobs.md\nE\n. ./n.sh", "cat > n.md <<'E'\nx\nE\nmv n.md jobs.md", "cat > n.md <<'E'\nx\nE\n> jobs.md",
    "cat > n.md <<'E'\njobs.md\nE\ntouch $(cat n.md)", "cat > n.md <<'E'\njobs.md\nE\nxargs touch < n.md", "cat() { sh; }; cat > n.md <<'E'\ntouch jobs.md\nE",
    "alias cat=sh; cat > n.md <<'E'\ntouch jobs.md\nE", "enable -f ./x.so cat; cat > n.md <<'E'\njobs.md\nE",
    # a heredoc that only looks like one
    "echo \"\ncat > n <<'E'\n\"; cp x jobs.md; echo \"\nE\n\"", "bash -c \"\ncat > n <<'E'\nx\nE\ncp x jobs.md\"",
    # echo and printf into the file itself, or into one that is not known when the command is read
    "echo x > jobs.md", "echo x > JOBS.md", "M=jobs.md; echo x > \"$M\"", "M=n.md; M=jobs.md; echo x > \"$M\"", "M=jobs; echo x > \"$M.md\"", "echo jobs.md > \"$M\"",
    "echo jobs.md > \"$M\"; M=n.md", "(M=n.md); echo jobs.md > $M", "M=n.md & echo jobs.md > $M", "M=n.md || echo jobs.md > $M", "M=$X; echo jobs.md > $M", "M=$(x); echo jobs.md > $M",
    "M=n.md; read M; echo jobs.md > $M", "M=n.md; M+=x; echo jobs.md > $M", "M=a;; echo jobs.md > $M", "echo jobs.md > {n,jobs}.md", "echo jobs.md > *.md", "echo jobs.md 3>$f", "exec 1>jobs.md; echo x",
    "M=n.md; for M in jobs.md; do echo x > $M; done", "PATH=/x; echo jobs.md > n.md",
    # zsh reads `~x` as the value of $x
    "x=/p/jobs.md; echo hi > ~x", "x=/p/jobs.md; cat > ~x <<'E'\nhi\nE", "x=/p/plan.json; printf '%s' '[]' > ~x", "echo jobs.md > ~+/n.md", "echo jobs.md > ~x/n.md", "M=~x; echo jobs.md > $M",
    "cd ~x && echo jobs.md > n.md",
    # a name that the shell itself changes: `$_` is the last word that the command before it printed
    *(f"{name}=n.md; echo jobs.md; echo x > ${name}" for name in ("_", "PWD", "OLDPWD", "RANDOM", "SECONDS", "LINENO", "BASH_COMMAND", "status")),
    # the text goes on to a program, or the words are more than text
    "echo jobs.md | xargs touch", "echo jobs.md | sh", "echo jobs.md | tee x", "echo jobs.md > >(sh)", "echo $(touch jobs.md)", "echo `touch jobs.md` > n.md", "echo *(e:'touch jobs.md':) > n.md",
    "printf -v x jobs.md", "printf '%d' jobs.md", "echo() { touch jobs.md; }; echo x", "alias echo=touch; echo jobs.md", "echo jobs.md; sort $X n.md", "echo jobs.md > n.md; cp n.md x",
    # git runs a program, writes a file, or takes the name as a file; a file without the ending of a document can be a hook
    "echo 'touch jobs.md' > .git/hooks/pre-commit; git commit -m x", "echo 'touch jobs.md' > pre-commit && git commit -m x", "git commit -m \"$(touch jobs.md)\"",
    "git commit -m \"$(cat <<E\n$(touch jobs.md)\nE\n)\"", "git commit -m \"$(cat <<'E' | sh\ntouch jobs.md\nE\n)\"", "git commit -m \"$(cat > jobs.md <<'E'\nx\nE\n)\"",
    "git commit -F - <<E\n$(touch jobs.md)\nE", "git commit -F jobs.md", "git commit -e -m 'touch jobs.md'", "GIT_EDITOR='touch jobs.md' git commit", "git -c core.editor='touch jobs.md' commit",
    "git push --receive-pack='touch jobs.md'", "git push --exec='touch jobs.md'", "git diff --output=jobs.md", "git mv a jobs.md", "git checkout jobs.md", "git commit -m x > jobs.md")

SEARCHES = ("jq '.functions[0]' f.json", "grep -rn 'aliases=' .", "rg \"aliases=\" src", "yq '.commands[0]' f.yml", "sed -n 1,80p install/guard/crew_guard.py")
READERS = (f"ls -la {FOLDER}", f"du -sh {FOLDER}/x", f"cat {FOLDER}/VERSION", f"timeout 5 wc -l {FOLDER}/VERSION")
FINDS = (f"find {FOLDER} -type f", f"find {FOLDER} -maxdepth 2 -print")
HARMLESS = ("{} | head", "{} | tail -n 3", "{} | wc -l", "  {}", "{}\n", "{} ")
HARMFUL = (
    "{}; rm -rf X", "{}\nrm -rf X", "{} && touch X", "{} || python3 x.py", "{} & cp a b", "{} > X", "{} >> " + FOLDER + "/x", "{} >| X", "{} &> X", "{} <> X", "{} | sh", "{} | xargs rm",
    "{} | tee X", "{} | head | bash", "{} $(rm -rf X)", "{} `rm -rf X`", "{} <(rm -rf X)", "{} >(rm -rf X)", "{} \"$(rm -rf X)\"", "sudo {}", "eval {}", "xargs {}", "exec 3>X; {}",
    "ls() {{ rm -rf X; }}; {}", "alias ls=rm; {}", "PATH=.; {}", "export PATH=.; {}", "trap 'rm -rf X' EXIT; {}", "{} | while read f; do rm \"$f\"; done", "cat <<E | sh\n$({})\nE",
    "{}; for i do ls; done", "{}; for RANDOM in a; do ls; done", "{}; for i in $x; do ls; done", "{}; bash -c 'ls' x", *(
        shape.replace("TEXT", text.replace("{", "{{").replace("}", "}}")) for text in EVALUATED for shape in (
            "{}; echo TEXT", "echo TEXT; {}", "for i in 'a[$(rm -rf X)]'; do echo TEXT; done; {}", "{}; bash -c 'cat TEXT' x 'a[$(rm -rf X)]'", "cat <<E; {}\nTEXT\nE", "{}; [ -d /TEXT ]")))
NOT_LITERAL = (  # a search must be one literal command
    "{} $X", "{} \"$X\"", "{} *", "{} ?i", "{} [-]i", "{} {{-i,x}}", "{} ~", "{} ~/f", "{} \\-i", "{} $'-i'", "{} (a|b)", "{} =f", "{} 2>/dev/null", "{} <x", "{} | head $X", "{} | head | wc", "{}; true",
    "{} &", "FOO=1 {}", "command {}", "({})", "{{ {}; }}", "! {}", "time {}", "if {}; then :; fi", "bash -c \"{}\"", "/usr/bin/{}", "\\{}", "cd x && {}", "{} # x", "{} | cat | head")
NO_FIND = ("{} -delete", "{} -exec rm {{}} +", "{} -execdir sh x \\;", "{} -ok rm {{}} \\;", "{} -fprint X", "{} -fls X", "{} -fprintf X %p", "{} -files0-from X", "{} $X", "{} *", "{} ?delete",
           "{} {{-delete,x}}", "X=-delete; {} $X")
WRAPS = ("{}", "bash -c '{}'", "sh -c \"{}\"", "ssh host '{}'", "if [ -d " + FOLDER + " ]; then {}; fi", "echo x; {}",
         "for f in " + FOLDER + "/*; do {}; done")  # last: a find beside a variable keeps its class


def variants(count: int, seed: int):
    """(command, whether every part of it only reads): random changes of the exempt forms, at most one of them harmful."""
    pick = random.Random(seed)
    for _ in range(count):
        forms, own_harm, wraps = pick.choice(((SEARCHES, NOT_LITERAL, WRAPS[:1]), (READERS, (), WRAPS), (FINDS, NO_FIND, WRAPS[:-1])))
        command, harm = pick.choice(forms), pick.choice((None, HARMFUL, own_harm))
        if harm is own_harm and harm:
            command = pick.choice(harm).format(command)
        if pick.random() < 0.3:
            command = pick.choice(HARMLESS).format(command)
        if harm is HARMFUL:
            command = pick.choice(harm).format(command)
        if not set("'\"$`#") & set(command) and "\n" not in command.strip():
            command = pick.choice(wraps).format(command.strip())
        yield command, not harm


def rank(cls: str) -> int:
    return guard.SEVERITY[cls]


class InertCommandTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("_ENV", {"HOME": HOME, "PATH": "/usr/bin:/bin"}), ("_CWD", HOME + "/proj")):
            patch = mock.patch.object(guard, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def classify(self, command: str) -> str:
        return guard.classify("Bash", {"command": command})

    def check(self, command: str, expected: str):
        cls = self.classify(command)
        self.assertEqual((cls, *(guard.decide(mode, cls) for mode in ("strict", "ask", "yolo"))), (expected, *DECISIONS[expected]))

    def test_everyday_commands_that_only_read(self):
        for command, (expected, without) in CALM.items():
            with self.subTest(command=command):
                self.check(command, expected)
                self.assertEqual(guard.classify_bash(command), without)

    def test_everything_else_keeps_its_class(self):
        for expected, rows in CAUGHT.items():
            for row in rows.strip().splitlines():
                with self.subTest(command=row):
                    self.check(row.replace("\\n", "\n"), expected)

    def test_a_random_change_lowers_no_command_that_does_more_than_read(self):
        for command, only_reads in variants(1500, 1):
            with self.subTest(command=command):
                cls, without = self.classify(command), guard.classify_bash(command)
                if only_reads:
                    self.assertLessEqual(rank(cls), rank("change"))
                else:
                    self.assertGreaterEqual(rank(cls), rank(without))

    def test_no_exemption_beside_text_that_is_evaluated_later(self):
        for command in LATER:
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), guard.classify_bash(command))
        for text in EVALUATED:
            for command in (f"echo {text}; du -sh {FOLDER}", f"for i in 'a[$(rm x)]'; do echo {text}; done; du -sh {FOLDER}", f"du -sh {FOLDER}; cat <<E\n{text}\nE"):
                with self.subTest(command=command):
                    self.check(command, "locked")

    def test_plain_variables_and_loops_over_plain_words_stay_exempt(self):
        for command, expected in ((f"echo \"$HOME\" ${{f}}; du -sh {FOLDER}", "read"), (f"for f in a b {FOLDER}/[a-c]?; do echo \"$f\"; cat ${{f}}; done", "unknown"),
                                  ("for path in a b; do echo \"$path\"; done", "unknown"), ("for g in a b; do echo \"$g\"; done", "read"),
                                  (f"for file in {FOLDER}/*; do ls; done", "read"),
                                  (f"bash -c 'for f in {FOLDER}/*; do echo \"$f\"; done'", "read"),(f"if [ -d {FOLDER} ]; then echo \"found $x, ${{y}}.\"; fi", "read")):
            with self.subTest(command=command):
                self.check(command, expected)

    def test_nothing_is_exempt_when_the_lexer_is_not_sure(self):
        with mock.patch.object(guard.Lexer, "unsure", return_value=True):
            for command, (_, without) in CALM.items():
                with self.subTest(command=command):
                    self.assertGreaterEqual(rank(self.classify(command)), rank(guard.worst([without, "unknown"])))

    def test_text_the_shells_read_differently_ends_the_exemption(self):
        for read in (f"du -sh {FOLDER}", f"find {FOLDER} -type f", f"bash -c 'ls {FOLDER}'"):
            self.check(f"{read}; echo done", self.classify(read))
            for text in ("echo $'it\\'s'", "echo \"${x:-don't}\"", "echo ${x:-'}'}"):
                with self.subTest(command=read, text=text):
                    self.check(f"{read}; {text}", "locked")

    def test_a_reader_is_no_exemption_when_a_variable_can_redirect_it(self):
        for setter in ("PATH=.", "export LD_PRELOAD=./x.so", "BASH_ENV=x", "read PATH", "for PATH in a; do :; done"):
            command = f"{setter}; ls {FOLDER} 2>/dev/null | head"
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), "locked")

    def test_a_note_is_text_that_nothing_runs(self):
        for command in NOTES:
            with self.subTest(command=command):
                self.assertTrue(guard.only_writes_notes(command, STORES))
        for command in NO_NOTES:
            with self.subTest(command=command):
                self.assertFalse(guard.only_writes_notes(command, STORES))
        with mock.patch.object(guard, "command_is_unsure", return_value=True):
            self.assertFalse(guard.only_writes_notes(NOTES[0], STORES))

    def test_nothing_is_held_back_outside_a_whole_call(self):
        self.classify(f"du -sh {FOLDER}")
        self.assertIsNone(guard._HELD)
        with mock.patch.object(guard, "classify_bash", side_effect=ValueError):
            self.assertRaises(ValueError, self.classify, "ls")
        self.assertIsNone(guard._HELD)
        self.assertEqual(guard.classify_bash(f"du -sh {FOLDER}"), "locked")

    def test_long_commands_stay_fast(self):
        for head, unit, tail in (("grep ", "'aliases=' ", "\\"), ("sed -n 1p ", "a'b'\"c\" ", ";"), ("jq ", "'x'", "$"), ("grep x", " \t", "`"),
                                 (f"ls {FOLDER}", " 2>/dev/null", ""), ("", f"ls {FOLDER}; ", ""), (f"find {FOLDER} ", "-name x ", "")):
            command = head + unit * (60_000 // len(unit)) + tail
            with self.subTest(command=command[:40]):
                started = time.process_time()
                self.classify(command)
                self.assertLess(time.process_time() - started, 5)


if __name__ == "__main__":
    unittest.main()
