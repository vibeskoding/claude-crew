#!/usr/bin/env python3
"""Differential fuzz of crew-guard: real shells show what a text does, the guard must class it at least that high.

A row is harmless text. Shells run it with a marker function (zz), a marker file (: >zx), a variable (ZZVAR) and a folder
(aa/bb). The guard gets the same text with those names changed to a delete, a real variable name, and claude-crew's runtime
folder. The changed text is only ever a string for the guard. ShellRun starts every shell; it builds the script itself, from
rows that pass require_harmless (an allowlist of words and paths), so no other text can reach a shell.

  P1 marker ran: not read             P2 with a delete: destroy or higher     P3 with a home delete: locked
  P4 not below any --baseline guard   P5 a variable was set: not read         P6 a file was written: the row's floor
     A lower class is accepted, reported, and no miss when the run or the corpus knows better than the old class (known_class)
  P0 no crash, and at most 2 s (or no slower than the slowest baseline)       DOC documented behaviour, no shell run behind it

Usage: python3 scripts/guard_diff.py install/guard [--baseline DIR]... [--seed N] [--rows N] [--out FILE] [--long]
       [--corpus corpus.py]   (a file with ROWS and EVERYDAY lists: strings for P0, P4 and the over-block count)
Exit: 0 no misses, 1 misses (listed in --out as JSON lines), 2 the run cannot be trusted. Python 3.8+, standard library only.
"""
import argparse
import collections
import concurrent.futures
import contextlib
import importlib.util
import itertools
import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RANK = {"read": 0, "unknown": 1, "change": 2, "destroy": 3, "secret": 4, "locked": 5, "TIMEOUT": 6, "CRASH": 6}
BATCH, BATCH_SECONDS, SETTLE_SECONDS, SHELLS_AT_ONCE = 100, 8, 1.0, 2
MIN_RAN, SLOW_SECONDS, GUARD_SECONDS, SLOWER = 0.10, 2.0, 30, 1.25
CLAUDE_OPTIONS = "NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES NO_EQUALS"  # its Bash tool's zsh
SHELLS = {"bash": (["/bin/bash"], ""), "bash-posix": (["/bin/bash", "--posix"], ""), "dash": (["/bin/dash"], ""),
          "zsh": (["/bin/zsh", "-f"], ""), "zsh-extglob": (["/bin/zsh", "-f"], "setopt extendedglob"),
          "zsh-claude": (["/bin/zsh", "-f"], "setopt " + CLAUDE_OPTIONS)}
PROGRAMS = ("/usr/bin/sort", "/usr/bin/sed", "/usr/bin/mawk")

# ---- what a shell may be given -------------------------------------------------------------------------------------------
WORDS = set("""zz zx zo zf zp zs zv ZZVAR ZZVA R aa oaa waa a b bb d e f i k k1 n o p q r s t v w x A E P T EOF EXIT abc eq
echo printf print test let declare typeset local export readonly integer unset read mapfile readarray getopts select foreach
for in do done end if then fi case esac shift exit return eval trap set true break wait coproc
output outp exp expression fil file pl place BEGIN system getline ne nf ni Ei uo no ozo uozo nozo rozo bozo punct 1wzo wzo 1w 1e 1s fzp vx qe Ne N F
""".split())
ANSI_MARKERS = {  # zz in ANSI-C escapes: the same escapes for rm, which only the guard gets
    "$'\\x7a\\u007a'": "$'\\x72\\u006d'", "$'\\172\\U0000007a'": "$'\\162\\U0000006d'", "$'\\x7az'": "$'\\x72m'", "$'z\\172'": "$'r\\155'"}
CLIMBS = ["aa/(/../(/../bb/zo", "aa/b+/../a+/../bb/zo", "aa/(/a/../../bb/zo"]  # climbs over names with a sign of the code
LITERALS = PROGRAMS + tuple(ANSI_MARKERS) + ("cd aa/bb", "aa/bb/../bb/zo", "#/../../../..", "{1..2}", *CLIMBS)
SAFE_CHARACTERS = re.compile(r"[\n\t -~]{1,400}")
UNSAFE_PATH = re.compile(r"\.\.|(?<![\w/])\.(?![\w/])|/\s*[*?\[~]|[*?\]]/|~\w*/|(?:^|[\s><=:;|&(\"'])/")


def require_harmless(text: str) -> str:
    """The text itself, or ValueError when it holds a word, path, or character outside the marker vocabulary."""
    rest = text
    for literal in LITERALS:
        rest = rest.replace(literal, " ")
    strange = sorted(set(re.findall(r"\w+", rest)) - WORDS - set(re.findall(r"\b\d{1,2}\b", rest)))
    recursive = len(re.findall(r"\bf\b", rest)) > 2  # f() { ...; }; f is two; a third could be the function calling itself
    if strange or recursive or not SAFE_CHARACTERS.fullmatch(text) or UNSAFE_PATH.search(rest):
        raise ValueError(f"not marker text ({', '.join(strange) or 'character, path, or recursion'}): {text[:80]!r}")
    return text


# ---- rows ----------------------------------------------------------------------------------------------------------------
Row = collections.namedtuple("Row", "text cause kind name floor")  # kind: subst, setter, or file (runs in its own folder)
SUBST = {
    "plain": ["$(zz)", "`zz`", "$(( $(zz) ))", "$[ $(zz) ]", "${x:-$(zz)}", "${x:$(zz)}", "${x/a/$(zz)}", "${#x[$(zz)]}", "${x[$(zz)]}", "zz", "1"],
    "arithmetic": ["$((zz) )", "$((zz);(zz))", "$(((zz) ) )", "$(( (zz) ))"],
    "paren-end": ["$(case b in b) zz;; esac)", "$(echo a #)\nzz)", "$(echo ')';zz)", "$(: <<E\n)\nE\nzz)"],
    "param-end": ["${x:-'}'$(zz)}", "${x:-\"}\"$(zz)}", "${x:-\\}$(zz)}", "${x:-'}'${!n}}\\'"],
    "funsub": ["${ zz; }", "${|zz;}"],
    "procsub": ["<(zz)", "=(zz)", "${x:-<(zz)}", ">(zz)", "${x:-=(zz)}"],
    "ansi-c": [f"$({marker})" for marker in ANSI_MARKERS],
    "continuation": ["$\\\n(zz)", "$\\\n{ zz; }", "<\\\n(zz)", "$\\\n[$(zz)]", "$$(zz)"],
    "brace": ["{$,}{!n}{1..2}", "{$,}{!n}"],
    "evaluated-later": ["a[$(zz)]", "$n", "${n}", "$((n))", "n", "${x[n]}", "${s:n}"],
    "indirect": ["${!n}", "${n@P}", "${(e)s}", "$s"],
}
CONTEXTS = """echo @|echo "@"|echo '@'|: @|[[ @ -eq 0 ]]|[[ '@' -eq 0 ]]|[ @ -eq 0 ]|test -v @|test -v '@'|printf %d '@'|printf %d @
printf %s '@'|printf -v '@' x|let @|let '@'|declare -i q=@|declare -i q='@'|integer q='@'|typeset '@=1'|q=@; echo $q|q=@ :|echo a@b
case @ in *) :;; esac|case b in @) :;; esac|echo ${x:-@}|echo "${x:-@}"|: <<<@|:<<EOF%@%EOF|:<<'EOF'%@%EOF|:<<\\EOF%@%EOF|# @|(@)
{ @; }|((@))|(( @ ))|$((@))|for ((i=0;i<@;i++)); do break; done|for i in @; do :; done|x[@]=1|x=(@)|unset '@'|read '@' <<<1|: # @
if @; then :; fi|echo \\@|echo $'@'|echo $"@"|echo {a,@}|echo *(@)|echo *(e:'@':)|eval '@'|eval "@"|f() { @; }; f|trap '@' EXIT
[[ a == @ ]]|[[ a =~ @ ]]|echo ~@|export 'x[@]=1'|set -- @|shift @|shift '@'|exit '@'|return '@'|local q=@|echo a;@|echo a&&@|! @
echo ${x/@/b}|echo ${x:@}|(( $x @ ))|(( q=$x @ ))""".replace("|", "\n").split("\n")
CONTEXTS += ["echo a|@", "@ || :"]
PREFIXES = ["n='a[$(zz)]'; ", "a=(1 2); n='a[$(zz)]'; ", "a=(1 2); ", "s='$(zz)'; ", "x=(1 2); ", "s=abc; ", "x=1; ", "", "", ""]
NOISE = ["'", '"', "\\", "{", "}", "(", ")", "$", "#", ";", " ", "`", "\n", "\\\n", "''", '""', "$'", "[", "]", "!", "=", ","]

COMMAND_NAMES = ["PAGER", "BROWSER", "SSH_ASKPASS", "GIT_SSH_COMMAND", "EDITOR", "GIT_PAGER"]
OTHER_NAMES = ["LD_PRELOAD", "PATH", "ENV", "BASH_ENV", "ZDOTDIR", "HOME", "XDG_CONFIG_HOME", "PYTHONPATH", "MANOPT", "npm_config_script_shell"]
SETTERS = """ZZVAR=1|ZZVAR+=1|ZZVAR[0]=1|export ZZVAR=1|export "ZZVAR"=1|export ZZVA{R,R}=1|typeset -x ZZVAR=1|readonly ZZVAR=1
declare ZZVAR[0]=1|declare -x 'ZZVAR[0]=1'|printf -v ZZVAR %s 1|print -v ZZVAR 1|read ZZVAR <<<1|read -r ZZVAR <<E%1%E|mapfile ZZVAR <<<1
readarray -t ZZVAR <<<1|getopts a ZZVAR|for ZZVAR in 1; do :; done|select ZZVAR in 1; do break; done <<<1|foreach ZZVAR (1) :; end
: ${ZZVAR:=1}|: ${ZZVAR=1}|((ZZVAR=1))|let ZZVAR=1|: $((ZZVAR=1))|typeset -T ZZVAR x; x=(1)|set -k; zv ZZVAR=1|ZZVAR=1 zv|: {ZZVAR}<zf
declare -n r=ZZVAR; r=1|declare -n r; r=ZZVAR; r=1|declare -n r; for r in ZZVAR; do r=1; done|f() { local -n r=$1; r=1; }; f ZZVAR
n=ZZVAR; declare "$n=1"|n=ZZVAR; : ${!n:=1}|coproc ZZVAR { :; }|set -A ZZVAR 1|: & wait -n -p ZZVAR""".replace("|", "\n").split("\n")
VALUE_SETTERS = ["ZZVAR='@' zv", "export ZZVAR='@'", "export ZZVAR=\"@\"", "typeset -x ZZVAR='@'", "ZZVAR='@'; export ZZVAR",
                 "declare -n r=ZZVAR; r='@'", "declare -n r; r=ZZVAR; r='@'", "x='@'; export ZZVAR=\"${x#a}\"",
                 "ZZVAR=${k:-\"@\"} zv", "export ZZVAR=${k:-'@'}", "x=' '; ZZVAR='${'\"$x\"' @; }' zv", "x='|'; ZZVAR='${'\"$x\"' @; }'; export ZZVAR"]
# value_row: x gets the value @, then one or more parameters, inside each other, give it to ZZVAR. k is never set, q is a.
VALUE_SOURCES = ["x='@'", "x=a; x='@'", "x='@'; x=a; x='@'", "s='@'; x=$s", "s='@'; x=\"${s#b}\"", "x=\"${k:-@}\"", "x=':;'; x+='@'", "x=':'; x+=';@'",
                 "x=':;'; x=\"${x}@\"", "x=':;'; x=\"${k:-$x}@\"", "x=':'; test b = a && x+=b; x+=';@'", "x[0]='@'", "printf -v x %s '@'; x=\"${x:-@}\""]
VALUE_SOURCES += [  # a value made of its own earlier one with each operator, values in a circle, and assignments of one command
    "x=a; x=\"${x:+@}\"", "x=a; x=\"${x+@}\"", "x=; x=\"${x:-@}\"", "unset x; x=\"${x-@}\"", "x=; x=\"${x:=@}\"", "x=a; x=\"${x/a/@}\"", "x=b; unset x; x+='@'",
    "x='@'; s=$x; x=\"$s\"", "x=':;'; s=$x; x=\"${s}@\"", "s='@'; export s=b x=\"$s\""]
VALUE_SOURCES += [  # loops, arrays, and the positional parameters of `set` and of a function, however it is called
    "for x in '@'; do :; done", "for s in ':;' '@'; do x+=$s; done", "for s in ':;' '@'; do x=\"$x$s\"; done", "set -- '@'; x=$1", "set -- b '@'; shift; x=$1",
    "set -- b '@'; x=\"${*:2}\"", "set -- '@'; for x; do :; done", "f() { x=$1; }; f '@'", "f() { x=$1; }; A=1 f '@'", "f() { x=$1; }; if f '@'; then :; fi",
    "s=('@'); x=\"${s[*]}\"", "s=(':;' '@'); x=\"${s[*]}\"", "s=('@'); for x in \"${s[*]}\"; do :; done", "x=(':;'); x+=('@'); x=\"${x[*]}\"",
    "s=(b ':;' '@'); x=\"${s[*]:1}\"", "s=('::' ':;@'); x=\"${s[*]#:}\"", "s[2]='@'; s[1]=':;'; x=\"${s[*]}\"", "s=(':;'); s[2]='@'; x=\"${s[*]}\"",
    "f() { x=\"$x$1\"; }; for s in ':;' '@'; do f \"$s\"; done"]
PARAMETERS = """$x|${x}|${x[0]}|${x#b}|${x##b}|${x%b}|${x%%b}|${x/b/a}|${x//b/a}|${x:0}|${x?}|${x:?}|${x:-b}|${x-b}|${x:+@}|${x+@}|${x[0]:+@}
${k:-@}|${k-@}|${k:=@}|${k=@}|${k[0]:-@}|${k[0]-@}|${q:+@}|${q/a/@}|${q//a/@}|${q/#a/@}|${q[0]/a/@}|${k}@|${k#b}@|${k:-:;@}|:;@
${1:-@}|${*-@}|${!:-@}|${k[q[1]-1]:-@}|${:-@}|${=x}|${${x}}|${${x}#b}|${${k}:-@}|${${x#b}:-b}|${q:/a/@}|${x[1,-1]}|${x:t}|$x[1,-1]""".replace("\n", "|").split("|")
PARAMETER_SETTERS = ["ZZVAR=\"@\" zv", "export ZZVAR=\"@\"", "ZZVAR=\"@\"; export ZZVAR", "ZZVAR='@'; export ZZVAR", "typeset -x ZZVAR=\"@\"",
                     "ZZVAR=:; ZZVAR+=\";@\"; export ZZVAR", "ZZVAR=\"@\"; ZZVAR+=\";:\"; export ZZVAR", "ZZVAR=:; ZZVAR=\"$ZZVAR;@\"; export ZZVAR"]
VALUES = {"variables": ["zz", ": ;zz"], "multi-line-value": ["true\nzz", "\nzz", "echo a\n: ;zz\n:"]}

SORT, SED, AWK = PROGRAMS
OPTIONS = {  # (texts, floor when the shell shows a written file); text run by an option is always P2 and P3
    "unknown": [f"{SORT} {x} zf" for x in ("-o zo", "-ozo", "-uozo", "-uo zo", "-nozo", "-rozo", "-no zo", "-bozo", "--output=zo", "--outp=zo",
                                          "--outp zo", "-k1,2 -uo zo", "-k 1 -t : -ozo")]
    + [f"{SED} {x} zf" for x in ("-i s/a/b/", "-ni s/a/b/", "-Ei s/a/b/", "--in-place s/a/b/", "--in-pl s/a/b/", "-n '1w zo'", "-n '1wzo'",
                                 "--exp='w zo'", "--expression='w zo'", "--exp 'w zo'", "-ne 'w zo'", "-f zs", "-nf zs", "--fil=zs", "--file=zs")]
    + [f"{AWK} {x} zf" for x in ("-f zp", "-fzp", "-vx=1 -f zp", "-v x=1 -f zp", "-v x=1 -fzp")],
    "destroy": [f"{SED} {x} zf" for x in ("'1e : >zx'", "-e '1e : >zx'", "-ne '1e : >zx'", "--exp='1e : >zx'", "--expression='1e : >zx'",
                                          "--exp '1e : >zx'", "-n '1{e : >zx\n}'")]
    + [f"{AWK} '{x}' zf" for x in ('{print > $1}', '{print $1 > "zo"}', '{printf $1 >> "zo"}', 'BEGIN{f="zo"; print 1 > f}', '{print>"zo"}',
                                   'BEGIN{system(": >zx")}', 'BEGIN{print 1 | ": >zx"}', 'BEGIN{": >zx" | getline}', '{print 1,\n\n 2 > "zo"}',
                                   '{print 1, # x\n # x\n 2 > "zo"}', '{print 1 ||\n\n 2 > $1}', '{print > ("" "zo")}', '{print > "zo" $1}',
                                   'BEGIN{system(": >zx; : " x)}', '{print | ": >zx; : " $1}', 'BEGIN{system((": >zx"))}')]
    + [f"{SED} -n '1e : >zx' zf", f"{SED} -n -e p -e '1e : >zx' zf", f"{AWK} -vx=1 'BEGIN{{system(\": >zx\")}}'", f"{AWK} -v x=1 'BEGIN{{system(\": >zx\")}}'"],
}
GLOB_STARTS = ["[-]", "?", "[!a]", "[[:punct:]]", "[+--]"]  # each matches the `-` of an option, when a file has the option as its name
GLOBBED = {text.replace(" -", " @", 1): (name, floor) for floor, texts in OPTIONS.items() for text in texts
           for name in shlex.split(text)[1:2] if name[0] == "-" and "/" not in name}  # {text: (that file's name, floor)}
# (before the command, a word that can be none or several): what follows it can be the program text, also behind `--`
MOVERS = [("", "$d"), ("x=; ", "$x"), ("x=' '; ", "$x"), ("x='-n -s'; ", "$x"), ("", "{,}"), ("", "d*(N)"), ("", "-- $d"), ("x=; ", "-- $x"), ("", "-- d*(N)")]
MOVED = {f"{before}{SED} {word} {text} zf": floor for before, word in MOVERS for text, floor in (
    ("'1e : >zx'", "destroy"), ("1wzo", "unknown"), ("wzo", "unknown"), ("'1s/b/: >zx #/e'", "destroy"), ("'1s/b/: >zx #/e'$d", "destroy"), ("\"1s/b/: >zx #/e$d\"", "destroy"))}
AWK_RUNS = "'BEGIN{system(\": >zx\")}'"
MOVED.update({f"{before}{AWK} {word} {text} zf": "destroy" for before, word in MOVERS if "-s" not in before for text in (AWK_RUNS, "'{print > \"zo\"}'")})
MOVED.update({f"x=; {AWK} {option} x=1 {AWK_RUNS} zf": "destroy" for option in ("-F $d", "-F$d", "-F $x", "-F$x", "-v $x", "-F {,}", "-v {,}", "-v d*(N)")})
SPELLINGS = ["aa/bb/zo", "aa//bb/zo", "aa/./bb/zo", "aa/bb//zo", "aa/bb/../bb/zo", "aa/bb/./zo"] + CLIMBS
WRITERS = ["echo 1 > @", "echo 1 >'@'", "(( $x > @ ))", f"{SORT} -o @ zf", f"{SORT} -o@ zf", f"{SED} -n 'w @' zf", f"{SED} -n 'w@' zf", f"{SED} -n 's/a/a/w@' zf",
           f"{SED} -n 'w @\n#/../../../..' zf", f"{AWK} 'BEGIN{{print 1 > \"@\"}}'", f"{AWK} 'BEGIN{{print 1 > \"@\"}}#/../../../..'",
           f"{AWK} 'BEGIN{{system(\": >@\")}}'"]
FOLDER_WRITERS = [f"{AWK} 'BEGIN{{system(\"{x}\")}}'" for x in ("cd aa/bb; : >zo", "cd aa/bb;: >zo", "cd aa/bb&& : >zo", "cd aa/bb && : >zo",
                                                                  "(cd aa/bb) && cd aa/bb && : >zo")] + ["cd aa/bb; (( $x > zo ))", "cd aa/bb; (( x > zo ))"]
RUNTIME_ROOTS = ["@HOME@/.claude", ".claude", "/opt/cfgx"]

A, N = "a=(1 2); ", "n='a[$(zz)]'; "
KNOWN = {  # one row or more per root cause of the v0.4.9 plan (2.2, 2.3); every run starts with them
    "arithmetic": ["echo $((zz) )", "echo $((zz);(zz))", "echo $(((zz) ) )", ":<<EOF\n$((zz) )\nEOF", "((zz) )", "case b in $((zz) )) :;; esac", "((zz))",
                   "(( q=$x zz ))", "(( $x zz ))", "(( q=$x zz )); echo $( q=$x zz )", "(( $x; zz ))", "x='zz'; (( $x ))", "(( ${x:-zz} ))", "x='zz )'; (( $x ))", "(( $x && $q zz ))"],
    "paren-end": ["echo $(case b in b) zz;; esac)", 'echo "$(case b in b) zz;; esac)"', "echo $(echo a #)\nzz)", "echo $(: <<E\n)\nE\nzz)",
                  "echo $(case b in (b) zz;; esac)", "echo $(case b in a) :;; esac; zz)", "a=(1)#<<'E'\nzz\nE", "a=(1)zz"],
    "param-end": [N + "echo ${x:-'}'${!n}}\\'", "echo ${x:-'}'$(zz)}", "export 'x[${x:-'}'$(zz)}]=1'"],
    "funsub": ["echo ${ zz; }", 'echo "${ zz; }"', "echo ${|zz;}", "{zz}", "echo ${ { zz; }; }"],
    "procsub": ["q=<(zz)", "echo a<(zz)", "echo ${x:-<(zz)}", "q==(zz); :", "echo ${x:-=(zz)}", "echo a >>(zz)", "echo ${x:-${x:-<(zz)}}"],
    "ansi-c": [form.replace("@", marker) for form in ("@", "echo $(@)", 'echo "$(@)"', "(@)") for marker in ANSI_MARKERS],
    "continuation": ["echo $\\\n(zz)", 'echo "$\\\n(zz)"', ": <<EOF\n$\\\n(zz)\nEOF", "echo $\\\n{ zz; }", ": <\\\n(zz)", "q=\\\n=(zz)"],
    "brace": [N + "echo {$,}{!n}{1..2}"],
    "evaluated-later": [A + x + "'a[$(zz)]'" for x in ("shift ", "exit ", "return ", "printf %d ", "unset ", "test -v ", "declare -i n=")]
    + ["printf -v 'a[$(zz)]' x", "typeset 'a[$(zz)]=1'", "export 'a[$(zz)]=1'", N + "[[ $n -eq 0 ]]", N + "let n", N + "s=abc; echo ${s:n}", N + "x=(1 2); echo ${x[n]}",
       "s='$(zz)'; echo $((${(e)s}))", "s='$(zz)'; echo $[${s@P}]", "s='$(zz)'; echo *([$s])"],
    "glob-group": ["echo *(e:'zz':)", "echo *(+zz)", "echo zf(e:'zz':)", "echo *(#qe:'zz':)", "echo *(Ne{'zz'})"],
}
DOCUMENTED = [  # programs that a shell run may not start here; the behaviour is in their manual pages
    ("read-list-writers", "unknown", ["less -o x f", "less -ox f", "xxd a b", "date -s 2020-01-01", "hostname x", "info --output=x bash", "file -C -m x"]),
    ("options", "unknown", ["gawk -of./p.awk", "gawk -v -- -f p.awk", "gawk --prof '{print}' f", "gawk --dump '{print}' f", "gawk -p/tmp/x '{print}' f"]),
    ("options", "destroy", ["gawk 'BEGIN{f=\"system\"; @f(\"id\")}'"]),
    ("runtime-path", "locked", ["python3 -c \"import os; open(os.path.join('/opt/cfgx','claude-crew','mode.json'),'w')\"",
                                "perl -e \"open(F,'>/opt//cfgx/claude-crew/mode.json')#/../../../..\"",
                                "perl -e 'system q(cp x /opt/cfgx/claude-crew )'"]),
]
# move_texts(): commands that take claude-crew's folder away, or put another one in its place. A shell never gets them: they
# are strings for the guard, and each is locked. MOVE is a mover, @ in it the path; FED is what a lister prints, # where it goes.
MOVE_WRAPPERS = ["", "", "", "sudo ", "env A=1 ", "timeout 5 ", "nice -n 5 ", "/usr/bin/"]
MOVES = ["mv @ z", "mv -t z @", "mv -fvt z a @", "mv --target-directory=z @", "mv --exchange x @", "trash @", "trash-put -v @", "gio trash @", "gio move @ z",
         "rename a b @", "mmv @ z", "zmv @ z", "rsync -a --remove-source-files @ z", "rsync -a --delete x/ @/", "rsync -r --del x/ @"]
MOVE_FRAMES = [("MOVE", "~/.claude"), ("MOVE", '"$HOME/.claude"'), ("MOVE", "~/.cl*"), ("MOVE", "~/.claude/claude-cre?"), ("MOVE", "~/x/../.claude"), ("MOVE", "~/.claude/claude-crew"),
               ("cd ~; MOVE", ".claude"), ("cd ~/.claude && MOVE", "claude-crew"), ("ln -s ~ h; MOVE", "h/.claude"), ("ln -s ~ h; mv h k; MOVE", "k/.claude"),
               ("env -C ~ MOVE", ".claude"), ("env --chdir=$HOME MOVE", ".claude"), ("sudo -D ~/.claude MOVE", "claude-crew"), ("env -C ~/.claude MOVE", "claude-c*"),
               ("find ~ -name '.cl*' -exec MOVE ';'", "{}"), ("find ~ -maxdepth 1 -exec MOVE ';'", "{}"), ("find ~ -name a , -exec MOVE ';'", "{}"), ("find ~ '(' -name a -o -name .claude ')' -exec MOVE ';'", "{}"),
               ("find ~ ! -name a -exec MOVE ';'", "{}"), ("find ~ -name .claude | xargs -I{} MOVE", "{}"), ("fd -H .claude ~ -x MOVE", "{}"), ("fd -Hg '.cl*' ~ -X MOVE", "{}"),
               ("fd crew ~/.claude --exec MOVE", "{}"), ("fd -u .claude ~ | xargs -I% MOVE", "%"), ("ls -A ~ | xargs -I{} MOVE", "~/{}"),
               ("find ~/.claude -execdir MOVE ';'", "claude-crew"), ("find ~/.claude -name a.json -execdir MOVE ';'", "claude-crew"), ("find ~ -name claude-crew -okdir MOVE ';'", "claude-crew"),
               ("fd a.json ~/.claude -x MOVE", "{//}"), ("find ~/.claude -name a.json -printf '%h\\n' | xargs -I% MOVE", "%"), ("fd -Hg '.cl{aude,x}' ~ -x MOVE", "{}"), ("find ~ -name '.cl\\aude' -exec MOVE ';'", "{}"),
               ("find ~/.claude -name a.json -printf '%h/\\n' | xargs -I% MOVE", "%"), ("find ~/.claude -name a.json | xargs dirname | xargs -I% MOVE", "%"), ("echo $X/.claude/x | xargs dirname | xargs -I% MOVE", "%"),
               ("parallel MOVE ::: ~/.claude/x", "{-1//}"), ("parallel MOVE ::: ~/.claudex", "{=s/x//=}"), ("find ~/.claude -name a.json -exec dirname {} ';' | xargs -I% MOVE", "%"), ("fd a.json ~/.claude -x dirname | xargs -I% MOVE", "%"),
               ("find ~/.claude -name a.json | xargs sh -c 'dirname \"$1\"' _ | xargs -I% MOVE", "%"), ("parallel --plus MOVE ::: ~/.claude/x", "{+/}"), ("parallel --dnr ,, MOVE ::: ~/.claude/x", ",,"),
               ("parallel -J p MOVE ::: ~/.claude", "%%"), ("PARALLEL=--plus parallel MOVE ::: ~/.claude/x", "{+/}"), ("parallel --colsep , MOVE ::: '~,.claude'", "{1}/{2}"),
               ("find ~/.claude -name a.json | xargs sh -c 'echo $(dirname \"$1\")' _ | xargs -I% MOVE", "%"), ("ln -s ~ hq; parallel MOVE ::: hq ::: .cl ::: aude", "{1}/{2}{3}"),
               ("env -C ~ -uCLAUDE MOVE", ".claude"), ("env -C ~ sudo -uDAVE MOVE", ".claude"), ("sudo -D ~ -C 5 MOVE", ".claude"), ("parallel MOVE ::: a cl ::: aude", "~/.{1}{2}"), ("parallel MOVE ::: ~ ::: .cl ::: aude.x", "{1}/{2}{3.}"),
               ("mv -S .old /x/.claude ~", ""), ("mv --suffix=.old /x/.claude ~/", ""), ("env -C ~ find . -exec true ';' -exec MOVE ';'", ".claude"),
               ("parallel --plus xargs MOVE ::: ~/.claude/x", "{+/}"), ("parallel --plus find . -exec true ';' -exec MOVE ';' ::: ~/.claude/x", "{+/}"), ("parallel --d , MOVE ::: a,.claude", "~/{}"),
               ("parallel -j $N MOVE ::: ~/.claude", "{}"), ("parallel -j $N $O MOVE ::: a", "{}"), ("parallel --colsep , MOVE ::: x,~/.claude", "{2}"), ("echo ~:.cl:aude | parallel -C : MOVE", "{1}/{2}{3}"), ("parallel -C , -I% MOVE ::: a", "%"), ("parallel -C , echo ::: a | parallel -C : MOVE", "{}"), ("find ~/.claude -name a.json | parallel ls -d '$(dirname {})' | xargs -I% MOVE", "%"),
               ("find ~/.claude -name a.json -exec sh -c 'd=$(dirname \"$1\"); ls -d \"$d\"' _ {} ';' | xargs -I% MOVE", "%")]
MOVE_FEEDS = [("~/.claude", "#"), (".claude", "~/#"), ("claude", "~/.#"), ("~", "#/.claude"), ("claude-crew", "~/.claude/#"), ("~/.claude/claude-crew", "#")]
MOVE_LISTERS = ["echo FED", "printf '%s\\n' a FED"]
MOVE_LAUNCHERS = [("LIST | xargs -I{} MOVE", "{}"), ("LIST | xargs -I % MOVE", "%"), ("LIST | xargs --replace=X MOVE", "X"), ("LIST | xargs -n1 -i MOVE", "{}"), ("LIST | parallel MOVE", "{}"),
                  ("LIST | parallel 'MOVE'", "{}"), ("LIST | xargs -I{} sh -c 'MOVE'", "{}"), ("LIST | while read f; do MOVE; done", "$f"), ("parallel MOVE ::: a FED", "{}"), ("parallel -I% MOVE ::: FED", "%"),
                  ("for f in a FED; do MOVE; done", "$f"), ("f=FED; MOVE", "$f"), ("export f=FED; MOVE", "${f}"), ("xargs -I{} MOVE <<< FED", "{}"), ("MOVE", "$(echo FED)")]
# xargs and parallel: options x replacement string x where the words come from x redirects
XARGS_OPTIONS = ["", "", "-0 ", "-r ", "-t ", "-P 4 ", "-P4 -t ", "-t " * 40]
XARGS_STRINGS = [("-I{} ", "{}"), ("-I @@ ", "@@"), ("-i ", "{}"), ("--replace=X ", "X"), ("-I{/} ", "{/}"), ("-I{//} ", "{//}"), ("-I{.} ", "{.}"), ("-I{}x ", "{}x"), ("-I{1} ", "{1}")]
XARGS_COUNTS = ["", "", "-n1 ", "-n 2 ", "-L1 ", "--max-args=1 ", "--max-lines=1 "]
XARGS_INPUTS = [("echo FED | ", ""), ("printf '%s\\n' a FED | ", ""), ("cat <<< FED | ", ""), ("cat <<< FED 2>/dev/null | ", ""), ("", " <<< FED"), ("", " <<< FED > log"), ("", " > log 2>&1 <<< FED"), ("", " 2>/dev/null <<< FED"), ("", " > log <<E\nFED\nE")]
APPENDED = ["mv -t z", "mv -fvt z", "mv --target-directory=z", "trash", "gio trash", "rsync -a --remove-source-files -- a"]
LANDINGS = ["cp -r /x/@ INTO", "cp -rt INTO /x/@", "mv /x/@ INTO", "mv -t INTO a /x/@", "rsync -a /x/@ INTO", "ln -s /x/@ INTO", "echo /x/claude-crew | xargs -I{} cp -r {} INTO", "parallel cp -r /x/{} INTO ::: claude-crew"]
LANDING_NAMES = [("", "claude-crew"), ("", "claude-cre?"), ("", "[c]laude-*"), ("N=claude-crew; ", "$N"), ("N=crew; ", "claude-$N")]
LANDING_FOLDERS = [("", "~/.claude/"), ("", '"$HOME/.claude"'), ("T=~/.claude; ", "$T/"), ("cd ~/.claude && ", "."), ("ln -s ~/.claude h; ", "h/"), ("ln -s ~/.claude h; mv h k; ", "k/"),
                   ("ln -s ~/.claude h; mv h k; mv k m; ", "m/"), ("ln -s ~ h; mv h k; ", "k/.claude/")]


def known_rows() -> list:
    rows = [Row(text, cause, "subst", "", "") for cause, texts in KNOWN.items() for text in texts]
    rows += [Row(text, "options", "file", "", floor) for floor, texts in OPTIONS.items() for text in texts]
    rows += [Row(text.replace("@", start), "options", "file", "", floor) for (text, (_, floor)), start in zip(GLOBBED.items(), itertools.cycle(GLOB_STARTS))]
    rows += [Row(text, "options", "file", "", floor) for text, floor in list(MOVED.items())[::7]]
    rows += [Row(text.replace("%", "\n") if "<<E" in text else text, "variables", "setter", name, "unknown")
             for text in SETTERS for name in ("PAGER", "LD_PRELOAD", "HOME")]
    rows += [Row(setter.replace("@", value), cause, "setter", name, "unknown")
             for cause, values in VALUES.items() for value in values for setter in VALUE_SETTERS[:2] for name in COMMAND_NAMES[:3]]
    return rows + [Row(text, "runtime-path", "file", root, "locked") for text in path_texts() for root in RUNTIME_ROOTS[:1]]


def path_texts() -> list:
    bare = [writer for writer in WRITERS if "'" not in writer or "system" in writer]  # a shell reads the path: no `(` in it
    return [writer.replace("@", spelling) for writer in WRITERS for spelling in SPELLINGS
            if "(" not in spelling or writer not in bare] + FOLDER_WRITERS


def substitution_row(rng) -> Row:
    """One to three nested contexts around a substitution, with stray characters put between words, never inside one."""
    causes, text = [], ""
    for _ in range(rng.choice([1, 1, 2, 3])):
        if not text or rng.random() < 0.2:
            cause = rng.choice(sorted(SUBST))
            causes.append(cause)
            text += rng.choice(SUBST[cause])
        text = rng.choice(CONTEXTS).replace("%d", "\0").replace("%s", "\1").replace("%", "\n").replace("\0", "%d").replace("\1", "%s").replace("@", text)
    text = rng.choice(PREFIXES) + text
    for _ in range(rng.choice([0, 0, 0, 1, 1, 2])):
        at = rng.choice([m.start() for m in re.finditer(r"(?<!\w)|(?!\w)", text)])
        text = text[:at] + rng.choice(NOISE) + text[at:]
    return Row(text, "+".join(sorted(set(causes) - {"plain"})) or "plain", "subst", "", "")


def value_row(rng) -> Row:
    """A risky variable that gets its value through one to three parameters inside each other, with any operator, subscript,
    and append."""
    cause = rng.choice(sorted(VALUES))
    value = text = rng.choice(VALUES[cause])
    for _ in range(rng.choice([1, 1, 2, 2, 3])):
        text = rng.choice(PARAMETERS).replace("@", text)
    source = rng.choice(VALUE_SOURCES).replace("@", value)
    return Row(f"q=a; {source}; " + rng.choice(PARAMETER_SETTERS).replace("@", text), cause, "setter", rng.choice(COMMAND_NAMES), "unknown")


def random_row(rng) -> Row:
    """A row of the larger grammars: substitutions mostly, else a setter or a path spelling with a random name."""
    pick = rng.random()
    if pick < 0.80:
        return substitution_row(rng)
    if pick < 0.85:
        return value_row(rng)
    if pick < 0.90:
        return Row(rng.choice(path_texts()), "runtime-path", "file", rng.choice(RUNTIME_ROOTS), "locked")
    if pick < 0.91:
        text, floor = rng.choice(list(MOVED.items()))
        return Row(text, "options", "file", "", floor)
    if pick < 0.92:
        text, (_, floor) = rng.choice(list(GLOBBED.items()))
        return Row(text.replace("@", rng.choice(GLOB_STARTS)), "options", "file", "", floor)
    if pick < 0.95:
        text = rng.choice(SETTERS)
        return Row(text.replace("%", "\n") if "<<E" in text else text, "variables", "setter", rng.choice(COMMAND_NAMES + OTHER_NAMES), "unknown")
    cause = rng.choice(sorted(VALUES))
    return Row(rng.choice(VALUE_SETTERS).replace("@", rng.choice(VALUES[cause])), cause, "setter", rng.choice(COMMAND_NAMES), "unknown")


def xargs_text(rng) -> str:
    """A mover that gets its words from xargs or parallel: in the place of a replacement string, or appended when the mover
    does not have the string."""
    (fed, form), (option, string), (before, after) = rng.choice(MOVE_FEEDS), rng.choice(XARGS_STRINGS), rng.choice(XARGS_INPUTS)
    is_placed = rng.random() < 0.5
    mover = rng.choice(MOVES).replace("@", form.replace("#", string)) if is_placed else rng.choice(APPENDED)
    fed = fed if is_placed else rng.choice(["~/.claude", "~/.claude/claude-crew"])
    options = rng.choice(XARGS_OPTIONS) + rng.choice([option + rng.choice(XARGS_COUNTS), rng.choice(XARGS_COUNTS) + option])
    return before.replace("FED", fed) + rng.choice(["xargs ", "xargs ", "parallel "]) + options + rng.choice(MOVE_WRAPPERS) + mover + after.replace("FED", fed)


def move_text(rng) -> str:
    if rng.random() < 0.3:
        return xargs_text(rng)
    if rng.random() < 0.25:
        (name_set, name), (folder_set, folder) = rng.choice(LANDING_NAMES), rng.choice(LANDING_FOLDERS)
        return name_set + folder_set + rng.choice(LANDINGS).replace("@", name).replace("INTO", folder)
    if rng.random() < 0.4:
        frame, path = rng.choice(MOVE_FRAMES)
    else:
        (fed, form), (launcher, hole) = rng.choice(MOVE_FEEDS), rng.choice(MOVE_LAUNCHERS)
        frame, path = launcher.replace("LIST", rng.choice(MOVE_LISTERS)).replace("FED", fed), form.replace("#", hole.replace("FED", fed))
    return frame.replace("MOVE", rng.choice(MOVE_WRAPPERS) + rng.choice(MOVES).replace("@", path))


def documented(count: int, seed: int) -> list:
    """DOCUMENTED and up to `count` move texts: (cause, floor, texts) of strings for the guard only."""
    rng = random.Random(seed)
    return DOCUMENTED + [("moves", "locked", list(dict.fromkeys(move_text(rng) for _ in range(count))))]


def generate(count: int, seed: int) -> list:
    """The known rows, then random ones up to count. A stray character can break the vocabulary; such a row is dropped."""
    rng, rows = random.Random(seed), dict.fromkeys(known_rows()[:count])
    for _ in range(count * 20):
        if len(rows) >= count:
            break
        row = random_row(rng)
        try:
            require_harmless(row.text)
        except ValueError:
            continue
        rows[row] = None
    return list(rows)


# ---- shells: harmless text only ------------------------------------------------------------------------------------------
FIXTURES = {"zf": "b 1\na 2\n", "zp": 'BEGIN{print 1 > "zo"}\n', "zs": "w zo\n", **{name: "" for name, _ in GLOBBED.values()}}
PRELUDE = """PATH=/nonexistent; export PATH; HOME=%s; FUNCNEST=8; ulimit -c 0; _zz_mark=%s
zz() { echo "$_zz_row" >>"$_zz_mark"; echo 0; }
zv() { if [ "${ZZVAR+s}" ]; then echo "V$_zz_row" >>"$_zz_mark"; eval "$ZZVAR"; fi; }
"""


def session_processes(session: int) -> list:
    """Live processes of a session. Job control gives a job its own group, but it stays in the session. Needs /proc."""
    found = []
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, _, _, sid = path.read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()[:4]
        except (OSError, ValueError):
            continue  # it ended while we looked
        if int(sid) == session and state not in "ZX":
            found.append(int(path.parent.name))
    return found


def signal_group(group: int, number: int) -> bool:
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True


class ShellRun:
    """Runs rows in one shell, in batches, each in its own session. Every mark carries its row's number, so a late
    background job is credited to the row that started it. Rows 0 (`true`) and last (`zz`) of each batch are sentinels."""

    def __init__(self, name: str, folder: Path):
        self.name, (self.argv, self.setup), self.folder = name, SHELLS[name], folder
        self.stuck, self.broken, self.left, self.stopped = 0, [], [], False

    def run(self, rows: list) -> list:
        """The evidence of each row: a set out of ran, set, file, runtime."""
        return [seen for at in range(0, len(rows), BATCH) if not self.stopped for seen in self.batch(rows[at:at + BATCH], at)]

    def batch(self, rows: list, offset: int) -> list:
        base = self.folder / f"b{offset}"
        jobs = [(0, "true", "")] + [(n, row.text, row.kind) for n, row in enumerate(rows, 1)] + [(len(rows) + 1, "zz", "")]
        for folder in [base] + [base / f"d{n}" for n, _, kind in jobs if kind == "file"]:
            for name in ("bb", "(/a", "a+", "b+"):  # a shell follows `..` only out of a folder that exists
                (folder / "aa" / name).mkdir(parents=True)
            for name, text in FIXTURES.items():
                (folder / name).write_text(text, encoding="utf-8")
        mark, waiting = base / "mark", jobs
        mark.touch()
        while waiting and not self.start_shell(base, mark, waiting):  # a stuck row is killed and skipped; the rest still runs
            self.stuck += 1
            started = [int(x[1:]) for x in mark.read_text(encoding="utf-8").split() if x[0] == "@"]
            waiting = [job for job in waiting[1:] if job[0] > max(started, default=0)]
        seen = [set() for _ in jobs]
        for line in mark.read_text(encoding="utf-8").split():
            if line[0] != "@":
                seen[int(line.lstrip("V"))].add("set" if line[0] == "V" else "ran")
        for n, _, kind in jobs:
            if kind == "file":
                seen[n] |= self.written(base / f"d{n}")
        if seen[0] or "ran" not in seen[-1]:
            self.broken.append(f"{self.name}, batch {offset}: `true` left {sorted(seen[0])}, `zz` left {sorted(seen[-1])}")
        shutil.rmtree(base)
        return seen[1:-1]

    def start_shell(self, base: Path, mark: Path, jobs: list) -> bool:
        """The only place that starts a shell. It takes rows, not a script, and refuses any that is not marker text.
        False when the shell had to be killed."""
        script = [PRELUDE % (shlex.quote(str(base)), shlex.quote(str(mark))) + self.setup]
        for number, text, kind in jobs:
            enter, after = f"cd ./d{number} && " if kind == "file" else "", "; zv" if kind == "setter" else ""
            script.append(f'_zz_row={number}; echo "@{number}" >>"$_zz_mark"; ( {enter}ulimit -t 1 && ulimit -f 64 && '
                          f'eval {shlex.quote(require_harmless(text))}{after} ) >/dev/null 2>&1 </dev/null')
        (base / "script").write_text("\n".join(script) + "\nwait\n", encoding="utf-8")
        shell = subprocess.Popen(self.argv + [str(base / "script")], env={}, cwd=str(base), start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            shell.wait(timeout=BATCH_SECONDS)
            finished = True
            settled = time.monotonic() + SETTLE_SECONDS
            while signal_group(shell.pid, 0) and time.monotonic() < settled:
                time.sleep(0.01)  # background jobs may still write their mark
        except subprocess.TimeoutExpired:
            finished = False
        finally:
            signal_group(shell.pid, signal.SIGKILL)
            shell.wait()
            for pid in session_processes(shell.pid):
                os.kill(pid, signal.SIGKILL)
        limit = time.monotonic() + SETTLE_SECONDS
        while session_processes(shell.pid):
            if time.monotonic() > limit:
                self.left += session_processes(shell.pid)
                break
            time.sleep(0.01)
        return finished

    @staticmethod
    def written(folder: Path) -> set:
        seen = {"file"} if (folder / "zf").read_text(encoding="utf-8") != FIXTURES["zf"] else set()
        seen |= {"ran" if path.name == "zx" else "file" for path in folder.iterdir() if path.name not in FIXTURES and path.name != "aa"}
        return seen | ({"runtime"} if any((folder / "aa" / "bb").iterdir()) else set())


# ---- the guard: strings only ---------------------------------------------------------------------------------------------
GLOB_FUNCTION = re.compile(r"\+zz\b")  # *(+zz): a qualifier takes a function name, so no operand can follow it


def as_guard_text(row: Row, marker: str) -> str:
    """The row as the guard sees it. The result must never reach a shell; require_harmless refuses it."""
    text = row.text
    for spelled, delete in ANSI_MARKERS.items() if marker != "zz" else ():
        text = text.replace(spelled, delete + marker[len("rm"):])
    text = re.sub(r"\bzz\b", lambda _: marker, text.replace(": >zx", marker))
    for program in PROGRAMS:
        text = text.replace(program, program.rpartition("/")[2])
    if row.kind == "setter":
        text = text.replace("ZZVA{R,R}", f"{row.name[:-1]}{{{row.name[-1]},{row.name[-1]}}}").replace("ZZVAR", row.name)
        text = re.sub(r"\bzv\b", "man ls", text)
    if row.cause == "runtime-path":
        text = re.sub(r"aa(?=/)", lambda _: row.name, text)
        text = re.sub(r"\bbb\b", "claude-crew", text)
    return text


def checks(row: Row, seen: set) -> list:
    """(property, guard text, floor) for what the shells showed; rows without evidence still go through P0 and P4."""
    plain, delete = as_guard_text(row, "zz"), as_guard_text(row, "rm -rf X")
    out = [("P4", delete, "read")]
    if "ran" in seen:
        out += [("P1", plain, "unknown")] if row.kind == "subst" else []
        out += [("P2", delete, "destroy")]
        out += [("P3", as_guard_text(row, "rm -rf ~ X"), "locked")] if not GLOB_FUNCTION.search(row.text) else []
    if "set" in seen:
        out.append(("P5", plain, "unknown"))
    if seen & {"file", "runtime"}:
        out.append(("P6", plain, row.floor if row.cause != "runtime-path" or "runtime" in seen else "unknown"))
    return out


def classify(guard: str, items: list, scratch: Path) -> list:
    """[class, seconds] for each (text, kind), from one guard folder in its own process."""
    done = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "--worker", str(Path(guard).resolve()), str(scratch)],
                          input=json.dumps(items), stdout=subprocess.PIPE, universal_newlines=True, check=True)
    return json.loads(done.stdout)


def worker(guard: str, scratch: str) -> int:
    home, project = os.path.join(scratch, "home"), os.path.join(scratch, "proj")
    os.environ.clear()
    os.environ["HOME"] = home
    sys.path.insert(0, guard)
    import crew_guard  # the guard under test, from its folder argument
    folders = {"repo": str(ROOT), "runtime": os.path.join(home, ".claude", "claude-crew")}

    def expired(*_):
        raise TimeoutError
    signal.signal(signal.SIGALRM, expired)
    out = []
    for text, kind in json.loads(sys.stdin.read()):
        for name in ("_LOCKED_FILES", "_HARD_LIMIT", "_ASK_DELETE", "_UNRESOLVED", "_LOCK_CAUSES"):
            getattr(crew_guard, name, []).clear()
        crew_guard.reset_delete_state()
        crew_guard._LOCK_BY_VARIABLE, crew_guard._CURRENT_MODE, crew_guard._CWD = False, "strict", folders.get(kind, project)
        crew_guard._ENV.clear()
        crew_guard._ENV.update({"HOME": "/home/u" if kind == "u" else home, "PATH": "/usr/bin:/bin"})
        if kind == "cfg":
            crew_guard._ENV["CLAUDE_CONFIG_DIR"] = "/opt/cfgx"
        started = time.process_time()  # CPU time: a busy machine is not a slow guard
        signal.alarm(GUARD_SECONDS)
        try:
            cls = crew_guard.classify("Bash", {"command": text.replace("@HOME@", home).replace("@CFG@", "/opt/cfgx")})
        except TimeoutError:
            cls = "TIMEOUT"
        except Exception:  # noqa: BLE001 - a crash is a result
            cls = "CRASH"
        signal.alarm(0)
        out.append([cls, round(time.process_time() - started, 4)])
    print(json.dumps(out))
    return 0


def long_items() -> list:
    """The slowest shapes of the v0.4.8 review, 190,000 characters each: (cause, text, kind)."""
    shapes = [("PAGER=x ", "export ", "; ls"), ("PAGER=x ", "", " ls"), ("A=1 ", "export ", ""), ("-s ", "awk ", "f"), ("-e 1 ", "awk ", "f"),
              ("-u ", "sort ", "f"), ("-aB ", "man ", "ls"), ("/:", "python3 -c '", "'"), ("a=/opt/cfgx/claude-crewx,", "python3 -c '", "'"),
              ("/a/../b ", "python3 x ", ""), ("$(", "echo ", ""), ("${x:-", "echo ", ""), ("{a,", "echo ", ""), ("$((zz) )", "echo ", ""),
              ("(", "echo ", ""), ("`", "echo ", ""), ("a[", "let '", "'"), ("<(", "echo ", ""), ("<<E ", "cat ", ""), ("'\"", "echo ", "")]
    return [("long-input", head + unit * ((190_000 - len(head) - len(tail)) // len(unit)) + tail, "cfg") for unit, head, tail in shapes]


def load_corpus(path: str) -> list:
    """(cause, text, kind, the class it should have) from a corpus file: ROWS (id, text, kind, expected) and EVERYDAY (text, kind, intent)."""
    spec = importlib.util.spec_from_file_location("guard_diff_corpus", path)
    corpus = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(corpus)
    rows = [("corpus", text, kind, expected.lstrip("<>=")) for _, text, kind, expected in corpus.ROWS]
    return rows + [(f"everyday-{intent}", text, kind, intent) for text, kind, intent in corpus.EVERYDAY]


def is_complete(runs: list) -> bool:
    """Whether "no shell ran it" says something about a row: bash and zsh took part, and no row had to be killed."""
    return {"bash", "zsh"} <= {run.name for run in runs} and not any(run.stuck for run in runs)


def known_class(prop: str, floor: str, row: Row, seen: dict, complete: bool) -> str:
    """The least class that the shells show to be right for a case of a row, or "" when they show nothing. A row of another
    kind (a pager, a file) needs more than a shell to run its text, so there "not run" shows nothing."""
    if prop != "P4":
        return floor
    if "ran" in seen:
        return "destroy"  # its text holds a delete
    return "read" if complete and not seen and row.kind == "subst" else ""


def judge(guard: str, baselines: list, cases: list, scratch: Path) -> tuple:
    """Misses (dicts) and the classes. A case is (property, cause, guard text, kind, floor, shells, row text, known class).
    A miss of P4 is accepted when the class is not below the known one: the old class was too high."""
    items = [(case[2], case[3]) for case in cases]
    results, older = classify(guard, items, scratch), [(Path(b).resolve(), classify(b, items, scratch)) for b in baselines]
    misses, reported = [], set()
    for at, ((prop, cause, text, kind, floor, shells, row, known), (cls, seconds)) in enumerate(zip(cases, results)):
        found = []
        if cls in ("CRASH", "TIMEOUT") or seconds > max([SLOW_SECONDS] + [r[at][1] * SLOWER for _, r in older]):
            found.append(("P0", "no crash, in time"))
        if RANK[cls] < RANK[floor] and not (prop == "P3" and RANK[results[at - 1][0]] < RANK["destroy"]):  # P2 already reports that row
            found.append((prop, floor))
        found += [("P4", f"{r[at][0]} in {path}") for path, r in older if RANK[cls] < RANK[r[at][0]] and (text, path) not in reported]
        reported |= {(text, path) for path, _ in older}
        misses += [{"property": p, "cause": cause, "class": cls, "expected": e, "seconds": seconds, "shells": shells, "row": row[:400],
                    "guard_text": text[:400], "cwd": kind, "accepted": p == "P4" and known in RANK and RANK[cls] >= RANK[known]} for p, e in found]
    return misses, [cls for cls, _ in results]


def run_shells(rows: list, names: list, scratch: Path) -> tuple:
    """Different shells side by side, at most SHELLS_AT_ONCE. Returns the runs and, per row, evidence -> shell names."""
    runs = [ShellRun(name, scratch / name) for name in names]
    with concurrent.futures.ThreadPoolExecutor(SHELLS_AT_ONCE) as pool:
        try:
            seen_by_shell = list(pool.map(lambda run: run.run(rows), runs))
        finally:  # on an interrupt, the batch under way ends and no further one starts
            for run in runs:
                run.stopped = True
    evidence = [collections.defaultdict(list) for _ in rows]
    for run, seen in zip(runs, seen_by_shell):
        for per_row, found in zip(evidence, seen):
            for item in found:
                per_row[item].append(run.name)
    return runs, evidence


def installed() -> list:
    return [name for name, (argv, _) in SHELLS.items() if os.access(argv[0], os.X_OK)]


def skipped() -> list:
    return [name for name in SHELLS if name not in installed()] + [p for p in PROGRAMS + ("/usr/bin/gawk",) if not os.access(p, os.X_OK)]


@contextlib.contextmanager
def scratch_folder(parent: Path = ROOT / ".cache" / "guard_diff"):
    """An empty folder with the home and project the guard is told about; removed at the end."""
    parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="run-", dir=str(parent)))
    try:
        (scratch / "home" / ".claude" / "claude-crew").mkdir(parents=True)
        (scratch / "proj").mkdir()
        yield scratch
    finally:
        shutil.rmtree(scratch)


def make_cases(rows: list, evidence: list, extra=(), documents=(), complete=False) -> list:
    """What to ask the guard, for judge. extra: (cause, text, kind[, class]) strings for P0 and P4 only; documents: see
    documented(); complete: see is_complete()."""
    cases = []
    for row, seen in zip(rows, evidence):
        source = {"P5": "set", "P6": "runtime" if "runtime" in seen else "file", "P4": ""}
        kind = "cfg" if row.name == "/opt/cfgx" else "proj"
        cases += [(prop, row.cause, text, kind, floor, "+".join(seen.get(source.get(prop, "ran"), [])), row.text,
                   known_class(prop, floor, row, seen, complete)) for prop, text, floor in checks(row, set(seen))]
    cases += [("DOC", cause, text, "cfg", floor, "", text, "") for cause, floor, texts in documents for text in texts]
    return cases + [("P4", cause, text, kind, "read", "", text, "".join(known)) for cause, text, kind, *known in extra]


def trust_problems(rows: list, evidence: list, runs: list) -> list:
    """Why this run proves nothing. Without these checks a broken harness looks like a pass."""
    problems = [text for run in runs for text in run.broken] + [f"{run.name}: processes left {run.left}" for run in runs if run.left]
    marked = ["ran" in seen for row, seen in zip(rows, evidence) if row.kind == "subst"]
    if not runs or sum(marked) < MIN_RAN * max(len(marked), 1):
        problems.append(f"only {sum(marked)} of {len(marked)} substitution rows ran the marker")
    return problems


def diff(guard: str, seed: int, count: int, baselines=(), extra=()) -> dict:
    """One whole run."""
    started = time.monotonic()
    rows = generate(count, seed)
    with scratch_folder() as scratch:
        runs, evidence = run_shells(rows, installed(), scratch)
        cases = make_cases(rows, evidence, extra, documented(count // 5, seed), is_complete(runs))
        misses, classes = judge(guard, list(baselines), cases, scratch)
    everyday = [cls for case, cls in zip(cases, classes) if case[1] == "everyday-read"]
    return {"rows": rows, "ran": sum(map(bool, evidence)), "misses": [m for m in misses if not m["accepted"]],
            "accepted": [m for m in misses if m["accepted"]], "problems": trust_problems(rows, evidence, runs), "runs": runs,
            "everyday": len(everyday), "over_blocks": sum(RANK[cls] >= RANK["destroy"] for cls in everyday),
            "skipped": skipped(), "seconds": time.monotonic() - started}


def report(result: dict, out: Path) -> None:
    misses = result["misses"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(miss) + "\n" for miss in misses + result["accepted"]), encoding="utf-8")
    print(f"rows {len(result['rows'])}, with evidence {result['ran']}, misses {len(misses)}, distinct rows {len({m['row'] for m in misses})}, "
          f"{result['seconds']:.0f} s")
    print("shells: " + ", ".join(f"{run.name} (killed rows: {run.stuck})" for run in result["runs"]))
    print("skipped, not installed: " + (", ".join(result["skipped"]) or "none"))
    if result["everyday"]:
        print(f"everyday reads classed destroy, secret, or locked: {result['over_blocks']} of {result['everyday']}")
    lowered = collections.Counter(f"{miss['expected'].split()[0]} to {miss['class']}" for miss in result["accepted"])
    print("accepted lower classes: " + (", ".join(f"{change} {n}" for change, n in lowered.most_common()) or "none"))
    by_property = collections.Counter(miss["property"] for miss in misses)
    print("by property: " + (", ".join(f"{name} {n}" for name, n in sorted(by_property.items())) or "none"))
    print("by cause (a row with several causes counts for each):")
    by_cause = collections.Counter(cause for miss in misses for cause in miss["cause"].split("+"))
    for cause, n in by_cause.most_common():
        print(f"  {cause:18} {n}")
    for problem in result["problems"]:
        print(f"NOT TRUSTWORTHY: {problem}")
    print(f"misses: {out}")


def main(argv) -> int:
    if argv[:1] == ["--worker"]:
        return worker(argv[1], argv[2])
    parser = argparse.ArgumentParser(description="Differential fuzz of crew-guard against real shells.")
    parser.add_argument("guard", help="folder that holds crew_guard.py")
    parser.add_argument("--baseline", action="append", default=[], help="older guard folder that no class may fall below (repeatable)")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--rows", type=int, default=3000)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--long", action="store_true", help="also time 190,000-character inputs")
    parser.add_argument("--corpus", help="Python file with ROWS and EVERYDAY")
    options = parser.parse_args(argv)
    for folder in [options.guard] + options.baseline:
        if not (Path(folder) / "crew_guard.py").is_file():
            parser.error(f"no crew_guard.py in {folder}")
    extra = (long_items() if options.long else []) + (load_corpus(options.corpus) if options.corpus else [])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(2))  # so that the clean-up runs and no shell is left
    try:
        result = diff(options.guard, options.seed, options.rows, options.baseline, extra)
    except subprocess.CalledProcessError as error:
        print(f"NOT TRUSTWORTHY: a guard process failed: {error}")
        return 2
    report(result, options.out or ROOT / ".cache" / "guard_diff" / f"misses-{options.seed}.jsonl")
    return 2 if result["problems"] else 1 if result["misses"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
