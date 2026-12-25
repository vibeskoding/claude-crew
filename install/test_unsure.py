"""Tests for the text that crew-guard cannot read for sure, and for the text that a shell evaluates later.

Rule U: where the shells read a text differently, its class is at least `unknown` and the raw sweep classifies every simple
command it can hold with the quotes ignored. Rule L: a substitution inside a quoted subscript, a[$(cmd)], counts when the word
is assigned or given to a shell builtin. Which shells run the DESTROY rows was measured on 2026-12-25 with bash 5.3.9, zsh 5.9,
and dash, with a harmless marker in place of the delete; test_differential.py repeats that on random rows.

Run: python3 -m unittest discover -s install -p 'test_unsure.py'   (about 20 s)

Every row runs as its own subTest. Strings only: nothing here is executed. Python 3.8+, standard library only.
"""
import itertools
import time
import unittest
from pathlib import Path
from unittest import mock

import test_guard as base
import test_hard_limits as limits
import guard_lexer as lexer  # registered in sys.modules by the guard that test_guard loads

guard = base.guard
D = "rm -rf X"
HOME_DELETE = "rm -rf ~"
RUNTIME_WRITE = "echo x > ~/.claude/claude-crew/crew_guard.py"
# decisions in strict, ask, and yolo; None: the hook leaves the call to Claude Code's own permission rules
DENIED, PLAIN_DELETE, UNKNOWN_TARGET = ("deny",) * 3, ("deny", "ask", "allow"), ("deny", "ask", "deny")
UNKNOWN_WRITE, NOT_JUDGED = ("ask", "ask", "deny"), (None, None, "allow")

UNSURE = [  # the shells end or read these differently
    # where ${...} ends: the first }, the first unquoted }, or quotes that are only text
    f"echo ${{x:-'}}'$({D})}}", f"echo \"${{x:-'}}'$({D})}}\"", f"echo ${{x:-\"}}\"$({D})}}", f"echo ${{x:-\\}}$({D})}}", f"echo ${{x:-'$({D})'}}",
    f"echo ${{x:-'`{D}`'}}", f"echo ${{x:-a'}}; {D}; : '}}",
    # brace expansion that builds an expansion
    f"n='a[$({D})]'; echo {{$,}}{{!n}}{{1..2}}", f"n='a[$({D})]'; echo {{$,{{x}}}}{{!n}}", f"n='$({D})'; echo {{$,}}{{(e)n}}",
    # dash has no $'...'
    f"echo $'a\\';{D};: '",
    # a prompt with an unclosed substitution
    f"PS1='$({D}'",
    # a comment for zsh, a regular expression for bash
    f"[[ a =~ (: # $({D})) ]]", f"[[ a =~ (: # `{D}`) ]]", f"[[ a =~ ((b) # <({D})) ]]",
    # an expansion that evaluates a value
    f"s='$({D})'; echo ${{(e)s}}", f"s='$({D})'; (( ${{(e)s}} ))",
]
UNREADABLE = [f"echo( <({D})", f"echo $(({D}) ; cat <<", f"echo \"$({D}", f"echo '$({D})", f"echo `{D}", f"echo $'a\\'$({D})",
              f"a=(1 2)#; :<<'(EOF'\n(( ${{x:-'}}'$({D})}} ))\nEOF"]
LATER = [
    # assigned: the value runs in arithmetic, or where a subscript is evaluated
    f"declare -i n='a[$({D})]'", f"n='a[$({D})]'; ((n))", f"n='a[$({D})]'; echo $[n]", f"n='a[`{D}`]'; ((n))", f"n=\"a[\\$({D})]\"; ((n))",
    f"a=('b[$({D})]'); ((a))", f"n='a[b[$({D})]]'; ((n))", f"n='a[1]+a[$({D})]'; ((n))", f"x=1 n='a[$({D})]' let n",
    # built from known variables
    f"x='$({D})'; y=\"a[$x]\"; ((y))", f"b='a[$('; c='{D})]'; d=$b$c; ((d))",
    f"x='$'; y='({D})]'; n=\"a[$x$y\"; ((n))", f"x='`'; n=\"a[${{x}}{D}${{x}}]\"; ((n))",
    f"n=\"a[\\${{ ({D}); }}]\"; ((n))", f"x=' '; n=\"a[\\${{$x ({D}); }}]\"; ((n))", f"x=' '; n=\"a[\\${{$x {D}; }}]\"; ((n))",
    f"x='|'; n=\"a[\\${{$x ({D}); }}]\"; ((n))", f"x='|'; n=\"a[\\${{$x {D}; }}]\"; ((n))", f"x='${{'; n=\"a[$x {D}; }}]\"; ((n))",
    # given to a builtin, also after a keyword or a wrapper
    f"path=(1 2); shift 'path[$({D})]'", f"[ -v 'a[$({D})]' ]", f"test -v 'a[$({D})]'", f"[[ 'a[$({D})]' -eq 1 ]]", f"printf -v 'a[$({D})]' 1",
    f"unset 'a[$({D})]'", f"let 'a[$({D})]'", f"builtin unset 'a[$({D})]'", f"if unset 'a[$({D})]'; then :; fi", f"set -- 'a[$({D})]'; echo $(($1))",
    f"for x in 'a[$({D})]'; do ((x)); done", f"read x <<< 'a[$({D})]'; ((x))", f"read x <<'E'\na[$({D})]\nE\n((x))",
    f"export 'x[$(({D}) )]=1'", f"export 'x[${{x:$({D})}}]=1'",
    # the program after the options of a word in front of it, and after an assignment behind a keyword
    f"command -p test -v 'a[$({D})]'", f"command -p -- unset 'a[$({D})]'", f"builtin -- let 'a[$({D})]'", f"time -p let 'a[$({D})]'",
    f"exec -a x test -v 'a[$({D})]'", f"noglob let 'a[$({D})]'", f"- let 'a[$({D})]'", f"if command -p test -v 'a[$({D})]'; then :; fi",
    f"if true; then n=1 let 'a[$({D})]'; fi", f"a[0]=1 let 'a[$({D})]'",
    f"n='a[$({D})]'; x[$n]=1", f"time a[0]=1 PAGER='{D}' man ls",
    # the program comes from an expansion, known or not
    f"p=let; $p 'a[$({D})]'", f"p=test; $p -v 'a[$({D})]'", f"$p -v 'a[$({D})]'", f"${{p:-test}} -v 'a[$({D})]'", f"$(echo test) -v 'a[$({D})]'",
    f"p=echo; false && p=let; $p 'a[$({D})]'",
    # fed to a loop, a group, or another shell
    f"while read x; do ((x)); done <<< 'a[$({D})]'", f"{{ read x; ((x)); }} <<< 'a[$({D})]'", f"(read x; ((x))) <<< 'a[$({D})]'",
    f"eval 'read x; ((x))' <<< 'a[$({D})]'", f"bash -c 'read x; ((x))' <<< 'a[$({D})]'", f"bash -c '((x=$1))' _ 'a[$({D})]'",
    # given to a function or an alias of the same command
    f"f() {{ ((x=$1)); }}; f 'a[$({D})]'", f"function f {{ ((x=$1)); }}; f 'a[$({D})]'", f"alias t=let\nt 'a[$({D})]'",
    # words that compgen expands
    f"compgen -W '$({D})'", f"compgen -W '`{D}`' x",
    # expanded as a prompt: bash's @P, zsh's (e) and (%%), and print -P
    f"bash -c 'echo ${{1@P}}' x '$({D})'", f"bash -c 'echo \"${{*@P}}\"' x '`{D}`'", f"set -- '$({D})'; echo ${{@@P}}", f"f() {{ : ${{1@P}}; }}; f '$({D})'",
    f"bash -c 'cat <<< ${{10@P}}' x '$({D})'", f"x='$({D})'; echo \"${{x@P}}\"", f"x='$({D})'; : ${{a[b[0]]@P}}", f"x='$({D})'; : ${{h[\"]\"]@P}}",
    f"zsh -c 'echo ${{(e)1}}' x '$({D})'", f"zsh -c 'echo ${{(%%)1}}' x '$({D})'", f"x='$({D})'; echo ${{(%%):-$x}}",
    f"print -P '$({D})'", f"print -rP -- '`{D}`'", f"builtin print -n -P '$({D})'", f"o=-P; print $o '$({D})'", f"x='$({D})'; print -P \"%B${{x}}%b\"",
    f"x='$({D})'; print -P \"${{(f)x}}\"", f"zsh -c 'print -P $1' x '$({D})'", f"f() {{ print -P \"$@\"; }}; f '$({D})'",
    f"zsh -c 'print -P ${{1:-x}}' x '$({D})'", f"x='$({D})'; print -P ${{x:-y}}", f"x='$({D})'; print -P ${{x/a/b}}",
    f"o=P; print -$o '$({D})'", f"print ${{o:--P}} '$({D})'", f"print $(echo -P) '$({D})'",
    # flags that do not end at their first `)`
    f"x='$({D})'; echo ${{(j.).%%)x}}", f"x='$({D})'; echo ${{(j.).e)x}}", f"x='$({D})'; echo ${{(ja)ae)x}}", f"x='$({D})'; echo ${{(j[)]e)x}}",
    # zsh evaluates a subscript in a glob qualifier
    f"s='$({D})'; echo *([$s])", f"s='$({D})'; echo *([[ a =~ $s ]])",
    # zsh ends an array at its parenthesis, so a comment starts; bash goes on with the word and reads a heredoc
    f"a=(1)#<<'E'\n{D}\nE", f"a=()\\\n#<<'E'\n{D}\nE", f"a=(1 2)#; q=''x :<<'E'\n$\\\n({D})\nE",
    f"a=(1){D}", f"a=(){D}", f"a+=(1){D}", f"a=(1)\\\n{D}", f"x='{D}'; a=(1)$x",
    # the qualifier (#q...) works in [[ ]] too, and $[...] is read as $((...)) is
    f"[[ -n *(#qe:'{D}':) ]]", f"[[ -e a(#qe:'{D}':) ]]", f"s='$({D})'; echo $[${{s@P}}]", f"s='$({D})'; echo $[${{(e)s}}]",
    # dash has no ((...)) command: two subshells
    f"(( {D} ))", f"(({D}))", f"(( {D} ,))", f"if (({D})); then :; fi", f"while (({D})); do :; done", f"(( $x; {D} ))", f"(( : | {D} ))",
    f"(( A=$x {D} ))", f"(( $x {D} ))", f"(( ! \"$x\" {D} ))", f"(( $x$y {D} ))", f"(( $x && $y {D} ))", f"(( $x\n{D} ))", f"(( $(echo a) {D} ))",
    f"x='{D}'; (( $x ))",
    # the same text as arithmetic and as a command: neither hides the other
    f"(( A=$x {D} )); echo $( A=$x {D} )", f"echo $( $x {D} ); (( $x {D} ))",
    # the subscript qualifier of a zsh glob group
    f"echo *(['$({D})'])", f"echo *(.['1,$({D})'])",
]
ENCODED = [  # print turns an escape into the `$`, the backtick, or the parenthesis: what runs is hidden, so yolo denies it
    f"print -P '\\x24({D})'", f"print -P '\\044({D})'", f"print -P '\\u0024({D})'", f"print -P '\\x60{D}\\x60'", f"x='\\x24({D})'; print -P ${{x:-y}}",
    f"print -P '\\0044\\0050{D}\\0051'", f"print -P '\\044\\050{D}\\051'", f"x='\\044\\050{D}\\051'; print -P $x", f"x='\\140{D}\\140'; print -rP $x",
    f"print -P '\\U00000024({D})'", f"print -P '\\444({D})'", f"print -P '\\u24({D})'", f"a='\\04'; b='4({D})'; print -P \"$a$b\"",
    f"a='\\'; b='044({D})'; print -P \"$a$b\"", f"o=-P; print $o '\\044({D})'", f"zsh -c 'print -P $1' x '\\044({D})'",
]
NOT_LATER = [  # the substitution is text: outside a subscript, or for an external program, or for echo
    "x='a[1]'", "grep 'a[$(x)]' f", "PS1='[$(date)]'", f"msg='run $({D}) first'", f"msg='see [x] and run $({D}) first'", f"grep 'a[$({D})]' f",
    f"echo 'a[$({D})]'", f"cat <<'E'\na[$({D})]\nE", "x='a[$i]'", "printf '[%s] %s\\n' \"$(date)\" \"$msg\"", "x=\"[$(date)]\"; echo \"$x\"",
    "test -f 'a[1]'", f"command grep 'a[$({D})]' f", f"command -p grep 'a[$({D})]' f", f"n=1 grep 'a[$({D})]' f", "command -v rm",
    f"print '$({D})'", f"x='$({D})'; echo ${{x@Q}} ${{(%)x}}", f"bash -c 'echo ${{1@Q}} $1' x '$({D})'", f"x='$({D})'; print -r -- \"$x\"",
    "print hello", "print \"$x\"", "print -l $files ${(k)map}", "print \"done; $n files (${t}s)\"", "print -P \"%F{green}$msg (ok)%f $1\"", "x=hello; print \"$x\"", "print -P '%F{red}hi%f\\n'", "print \"a\\nb\"", "print \"$n files\\t{$t}\"", "print -P '%~ $(date) %#'", "echo ${(j:, :)a} ${(s: :)b} ${(@f)c} ${(l:10::0:)d}", "echo ${(%):-%N}", "echo user@P ${1}@P ${@:2} ${1:-x} ${h[\"k\"]:-v}",
    "print '\\044(ls)'", "x='\\044(ls)'; print $x", "print \"\\t$x\"", "print \"\\x1b[1m$x\"", "print -P \"\\033[1m%~\\033[0m $x\"", "print \"\\u2713 $x\"",
    "print \"cost \\$5 $x\"", "print -r -- \"\\$HOME $x\"", "print -P \"100%% \\n$x\"", "command -pv rm", "command -p -V rm ls", "sed 's/[$(]/x/' f", "jq '.[$i]' f", "awk '{print a[$2]}' f", "PS1='`date` $ '",
    "export PS1='\\[\\e[1m\\]\\u@\\h:\\w $(git branch --show-current)\\$ '",
]
EVERYDAY_UNSURE = [  # the sweep runs and finds nothing
    "a=(1 2)#x", "a=(1)zz", "echo $[${s@P}]",
    "echo \"${x:-don't}\"", "echo $'it\\'s'", "printf '%s\\n' $'don\\'t delete'", "y=${x//\\}/_}", "y=\"${x//\\}/_}\"", "re='[^$(]'", "re='^[^$()`]+$'",
    "re='[^$`]'", "echo \"${x:-\"a}b\"}\"", "PS1='`'", "[[ $x =~ (a # b) ]]", "log() { print -P \"%F{blue}==>%f $1\"; }; log \"$(date)\"", "print \"$x: $(date)\"",
]
EVERYDAY_SURE = [
    "note='a (b)'\n" + "note=\"$note\n- [x] task (done)\"\n" * 20 + "[ -n \"$note\" ] && printf '%s' \"$note\"",  # more texts than are kept
    "x[$i]=1", "a[i+1]=$b; echo ${a[1]}",
    "for f in *.md; do echo \"${f%.md}\"; done", "cat <<EOF\nit's ${x:-a}\nEOF", "echo {$a,$b}", "echo {a,$HOME}/x", "echo ${!prefix*}", "echo 'don'\\''t'",
    "(( $# < 1 )) && echo usage", "while (( $# )); do shift; done", "(( $? == 0 )) || exit 1", "(( ! $? ))", "x=5; (( $x > $y ))", "(( ${x:-0} > 1 ))",
    "(( ${#a[@]} > 0 ))", "(( $x > $(nproc) ))", "n=$(nproc); (( $n > 4 ))", "(( x = $(ls | wc -l) ))", "(( n % 2 == 0 ))", "(( a >= 3 && b < 4 ))", "(( x ? 1 : 2 ))", "(( (a+b)*c ))",
    "a=(1 2) # x", "a=(1);ls", "a=(1)&&ls", "a=(1)|ls", "a=(1)>f", "(a=(1))", "x=$(a=(1); echo ${a[0]})", "case x in x) a=(1);; esac", "[[ -n $dir/*(#qN) ]] && ls", "[[ -n *(#qN.) ]]", "[[ \"$x\" == \"#q\"* ]]", "echo $[ x + $y ]", "echo $[${x}+1]", "ls *(.om[1,3])", "echo $((${#a[@]} + ${x:-0}))",
    "for ((i=0; i<3; i++)); do echo $i; done", "for ((i=0; i<$n; i++)); do echo $i; done",
    "(( $x -= 2 ))", "(( n += $x ))", "(( $x-- > 0 ))", "(( $x -1 ))", "(( $x - y / $z ))", "(( $x - y * 2 ))", "(( $x ** 2 ))", "(( $x-$y ))", "(( $x * -1 ))", "(( $x /2 ))", "(( $x *a ))", "(( $x /$y ))", "(( ${1:-0} > ${2:-10} ))",
    "(( $x ))", "(( i < n ))", "(( $x > 5 ))", "(( $a > $b ))", "(( $a <= $b && $c >= $d ))", "(( $a ? $b : $c ))", "(( a > b ))", "while (( i < ${#a[@]} )); do i=1; done", "(( total += ${sizes[$i]} ))", "(( $x > $n/2 ))",
    "(( ${used} * 100 / ${total} > 80 ))", "(( $a/$b > 2 ))", "(( x[$i]++ ))", "(( a[i] > 16#ff ))", "(( $? ))", "(( a$i << 2 | b ))", "(( $x*$y >= 1 , z = $#))", "(( \"$x\" * 2 > 5 ))", "(( ${x%%.*} > 5 ))",
    "(( ${x%% *} > 5 ))", "(( ${x:-${y:-0}} > max/2 ))", "(( $x / 2 ** 3 != ~$y ))", "(( $a > 1 &&\n   $b > 2 ))", "(( ($a + 1) % $n ))", "now=$(date +%s); (( $now - $t > 60 ))",
    "x=5; y=3; (( $x > $y ))", "x=$x+1; (( $x > 5 ))", "x='12 files'; (( ${x%% *} > 5 ))", "n=${1:-3}; (( $n > 1 ))", "for i in 1 2 3; do (( $i > 1 )); done",
    "[[ $a =~ ^(a|b)$ ]] && echo ok # don't", "[[ $a == (a|b) ]] # don't", "echo \"${arr[$((i+1))]}\"", "((i++))", "git commit -m \"it's\"",
]


EQUALS = [  # zsh reads `=rm` as the path of rm: option EQUALS, on by default. Measured with zsh 5.9 and a harmless program
    "=rm -rf @", "=r'm' -rf @", "=r\\m -rf @", "command =rm -rf @", "env =rm -rf @", "sudo =rm -rf @", "if =rm -rf @; then :; fi",
    "echo $(=rm -rf @)", "echo ${ =rm -rf @; }", "x=rm; =$x -rf @", "x=rm; =${x} -rf @", "x==rm; $x -rf @", "{=rm,-rf} @", "{=rm,-rf,@}",
]
EQUALS_LAUNCHERS = ["xargs =rm -rf @", "=sh -c 'rm -rf @'", "=env rm -rf @"]  # as written, the launcher or its target is not known
NOT_EQUALS = {  # the `=` is quoted, or stands inside a word: the classes of v0.4.8
    "unknown": ["'=rm' -rf ~", "\"=\"rm -rf ~", "\\=rm -rf ~", "make =x", "make CC==x", "test $x = y", "test $x == y", "vim =(git diff)", "a[1]=2 ls"],
    "read": ["[ a = b ]", "[[ a == b ]]", "[[ a =~ b ]]", "grep =foo f", "echo ==", "echo =", "echo ==== title ====", "echo {=,=}", "echo a=b {a=,b}",
             "echo =(ls)", "x=1 ls", "x+=1", "x= ls", "cat =ccrew", "echo \"=x\" '=y' \\=z", "awk 'a==b' f"],
}
KEYWORDS = [  # an option that is not known may be -k, which makes a word behind the program an assignment
    "set -k; ls GIT_PAGER='@'", "x=k; set -$x; ls GIT_PAGER='@'", "set -$x; ls GIT_PAGER='@'", "set $x; ls GIT_PAGER='@'", "set -e$x; ls GIT_PAGER='@'",
]


def classify(command: str) -> str:
    return guard.classify("Bash", {"command": command})


class Classes(unittest.TestCase):
    def expect(self, rows, wanted, unsure=None):
        for command in rows:
            with self.subTest(command=command):
                self.assertIn(classify(command), wanted)
                if unsure is not None:
                    self.assertEqual(guard._UNSURE, unsure)

    def test_a_delete_in_text_the_shells_read_differently_is_destroy(self):
        self.expect(UNSURE, ("destroy",), unsure=True)

    def test_text_that_cannot_be_read_is_destroy(self):
        self.expect(UNREADABLE, ("destroy",), unsure=True)

    def test_a_delete_that_a_shell_evaluates_later_is_destroy(self):
        self.expect(LATER + ENCODED, ("destroy",))

    def test_a_home_delete_stays_locked(self):
        self.expect([row.replace(D, HOME_DELETE) for row in UNSURE + UNREADABLE + LATER + ENCODED], ("locked",))

    def test_substitutions_that_stay_text(self):
        self.expect(NOT_LATER, ("read",), unsure=False)

    def test_everyday_text_the_shells_read_differently_is_unknown(self):
        self.expect(EVERYDAY_UNSURE, ("unknown",), unsure=True)

    def test_everyday_text_is_sure(self):
        self.expect(EVERYDAY_SURE, ("read", "unknown"), unsure=False)

    def test_words_that_run_nothing_are_no_delete(self):
        self.expect(["compgen -W 'a b'", "compgen -W 'a $(ls) b'", "p=grep; $p 'a[1]' f", "noglob ls"], ("read", "unknown"), unsure=False)

    def test_words_with_an_equals_sign_that_name_no_program(self):
        for wanted, commands in NOT_EQUALS.items():
            self.expect(commands, (wanted,), unsure=False)

    def test_options_behind_the_program_are_its_own(self):
        self.expect(["command rm -v x", "command -p rm -v x"], ("destroy",))
        self.expect(["command rm -v -rf ~", "command -- rm -v -rf ~", "command -p rm -V -rf ~"], ("locked",))

    def test_the_inner_command_decides(self):
        self.expect(["n='a[$(ls)]'", "n='a[$(cat f)]'; echo $n"], ("read", "unknown"))
        self.expect(["n='a[$(cat .env)]'"], ("secret",))


def unreadable_forms(command: str) -> list:
    """A command in text with an open parenthesis, in text that is too long, and nested too deep for the guard and for the lexer."""
    nested = command
    for _ in range(guard.MAX_DEPTH + 2):
        nested = f"$({nested})"
    return [f"echo( <({command}", "echo " + "x" * guard.MAX_COMMAND_CHARS + f"; {command}", nested, "$(" * 200 + command + ")" * 200]


class Unreadable(unittest.TestCase):
    """Text that cannot be read is destroy, which yolo allows; what no mode allows must still be locked."""

    def test_a_home_delete_is_locked(self):
        for command in unreadable_forms(HOME_DELETE):
            with self.subTest(command=command[:40], size=len(command)):
                self.assertEqual(classify(command), "locked")

    def test_a_write_to_the_runtime_folder_is_locked(self):
        for command in unreadable_forms(RUNTIME_WRITE):
            with self.subTest(command=command[:40], size=len(command)):
                self.assertEqual(classify(command), "locked")

    def test_other_text_is_destroy_and_not_locked(self):
        for command in unreadable_forms("echo x > notes.txt"):
            with self.subTest(command=command[:40], size=len(command)):
                self.assertEqual(classify(command), "destroy")

    def test_the_flag_does_not_leak_into_the_next_command(self):
        classify("echo $'it\\'s'")
        self.assertEqual(classify("ls"), "read")
        self.assertFalse(guard._UNSURE)


LOCKED_WITHOUT_A_DELETE_WORD = [
    RUNTIME_WRITE, "tee ~/.claude/claude-crew/mode.json", "cp a ~/.claude/claude-crew/crew_guard.py", "ccrew decide approve x", "find ~ -delete",
]


def padded(unit: str, count: int, hidden: str = "") -> str:
    """An unsure command that holds `count` simple commands in quotes, and then the hidden one."""
    return "echo $'\\'x' '" + "".join(unit % number for number in range(count)) + hidden + "'"


class Sweep(unittest.TestCase):
    def test_pieces(self):
        for text, pieces in {
            "echo ${x:-'}'$(rm -rf X)}": ["rm -rf X"], "a `b c` d": ["a", "b c", "d"], "{rm,-rf,X}": ["rm -rf X"], "r\\m -r\"f\" 'X'": ["rm -rf X"],
            "$'\\x72m' X": ["rm X"], "${Z}rm X": ["$Zrm X"], "a # b": ["b"], "a#b": ["a#b"], "r\\\nm X": ["rm X"], "[^$]": ["[^]"], "": [],
        }.items():
            with self.subTest(text=text):
                self.assertLessEqual(set(pieces), set(lexer.raw_commands(text)[0]))

    def test_a_dollar_quote_is_read_decoded_and_as_written(self):
        self.assertEqual(lexer.raw_commands("$'\\x72m' X"), [["rm X"], ["$x72m X"]])
        self.assertEqual(lexer.raw_commands("ls; ls"), [["ls", "ls"]])

    def test_a_relative_delete_is_judged_in_the_folder_the_text_leads_to(self):
        hidden = "echo ${x:-'}'$(rm -rf ./)}"  # locked in the project's root, and in no folder below it
        with mock.patch.object(guard, "_CWD", str(Path(__file__).resolve().parent.parent)):
            for command, wanted in {
                f"cd docs; cd ..; cd install; cd ..; {hidden}": "locked", f"{hidden}; cd install": "locked", f"cd install; {hidden}": "destroy",
            }.items():
                with self.subTest(command=command):
                    self.assertEqual(classify(command), wanted)

    def test_what_no_mode_allows_is_locked_wherever_it_stands(self):
        for limit in (64, guard.MAX_SWEPT):
            hidden_ones = LOCKED_WITHOUT_A_DELETE_WORD + [HOME_DELETE] if limit == 64 else [RUNTIME_WRITE]
            for count, hidden in itertools.product((limit - 5, limit, 2 * limit), hidden_ones):
                with self.subTest(count=count, hidden=hidden), mock.patch.object(guard, "MAX_SWEPT", limit):
                    self.assertEqual(classify(padded("; :%d", count, "; " + hidden)), "locked")

    def test_the_limit(self):
        for unit, limit in {"; :%d": guard.MAX_SWEPT, "; rm b%d": guard.MAX_SWEPT_DELETE_WORDS // 2}.items():
            with self.subTest(unit=unit):
                self.assertNotEqual(classify(padded(unit, limit - 5)), "locked")
                self.assertFalse(guard._SWEEP_CUT)
                self.assertEqual(classify(padded(unit, limit + 1)), "locked")
                self.assertTrue(guard._SWEEP_CUT)
        self.assertEqual(classify("ls"), "read")
        self.assertFalse(guard._SWEEP_CUT)

    def test_ordinary_long_text_is_not_locked(self):
        for unit in ("\nThe number %d item in this list is a longer line of ordinary words that people write in their notes",
                     "\n    result[%d] = value.get(name, 0) + 1"):
            with self.subTest(unit=unit):
                text = padded(unit, 180_000 // len(unit))
                self.assertGreater(len(text), 170_000)
                self.assertEqual(classify(text), "unknown")


GROUPS = {  # a zsh glob group in what a command deletes or writes
    UNKNOWN_TARGET: [
        "rm -rf (h|x)/.claude", "rm -rf (h|x)/f", "rm -rf (h|x)", "rm -rf -- (a|b)", "rm -rf x (a|b)/y", "rm -rf @(h)/f", "rm -rf h(/)",
        "rm -rf a/(b|c)/d", "rm -rf a/b(c|d)/e", "rm -rf (a|b)/(c|d)", "rm -rf build/!(keep)", "sudo rm -rf (h|x)/f", "sh -c 'rm -rf (h|x)/f'",
        "rm -rf $X(h)/f", "rm -f build/*.o(N)", "find . -name x -exec rm -rf (a|b) \\;", "sed -i s/a/b/ (h|x)/f",
    ],
    DENIED: [
        "rm -rf @(.git)", "rm -rf (.git|x)", "rm -rf .gi(t)", "rm -rf .(git|x)", "rm -rf (h|x)/.git", "rm -rf ~/.ss(h)", "rm -rf *(/)",
        "rm -rf !(keep)", "rm -rf ((a|b)|c)/x", "rm -rf ('a'|b)", "rm -rf ~/(.claude|x)/claude-crew", "rm -rf ~/.claude/claude-cre(w)",
        "rm -rf (.claude|x)/claude-crew", "echo x > ~/(.claude|x)/(claude-crew|y)/mode.json", "tee ~/.claude/(claude-crew|x)/mode.json",
        "cp a ~/.claude/claude-cre(w)/mode.json",
        # the program is not one that is known to only read, also behind a wrapper, and the group is not the last word
        "cd ~/.claude; command tee claude-cre(w)/x", "cd ~/.claude; cp a claude-cre(w)/x -f", "cd ~/.claude; node claude-cre(w)/x",
        "cd ~/.claude; xargs tee claude-cre(w)/x", "command tee ~/.claude/claude-cre(w)/x", "env tee ~/.claude/claude-cre(w)/x",
        "/usr/bin/nohup tee ~/.claude/claude-cre(w)/x", "command cp a ~/.claude/claude-cre(w)/x", "xargs tee (h|~/.claude/claude-crew)/x",
        "cp a (h|~/.claude/claude-crew)/x -f",
        f"coproc N ({HOME_DELETE})", f"function f ({HOME_DELETE})", f"f () ({HOME_DELETE})",
    ],
    UNKNOWN_WRITE: [
        "echo x > (h|x)/f", "echo x >> a(b)/f", "tee (h|x)/f", "cp a (h|x)/f", "cp a (b|c)/d", "cp -t (a|b) f", "mv a h(/)", "mv (a|b) c", "touch (h|x)/f",
    ],
    NOT_JUDGED: ["cp *(.) dest/", "ls *(/)", "ls (a|b)", "cat (a|b)/f", "echo 'rm (x)'", "git commit -m 'rm (old) files'", "f () { ls; }",
                 "cp a */f", "echo x > */f", "ls (a|b)/*.py", "command ls (a|b)/x", "cd ~/.claude; ls claude-cre(w)/x", "node *(.)", "command tee (b|c)/d",
                 "prettier --write (src|test)/x.ts", "for f in *(N); do cp $f d; done"],
    PLAIN_DELETE: ["rm -rf build; (cd sub && ls)", "rm -rf build # (old)", "[[ $x == (a|b) ]] && rm -rf build", "rm -rf build && x=(a b)",
                   "coproc N (rm -rf build)", "(rm -rf build)", "f () { rm -rf build; }"],
}


class Decisions(limits.GuardFixture):
    """What the hook answers in strict, ask, and yolo. yolo allows every class but locked, so a class alone does not show it."""

    FLOOR_IN_YOLO = False

    def expect(self, commands, wanted):
        for command in commands:
            answers = []
            for mode in ("strict", "ask", "yolo"):
                self.mode(mode)
                answers.append(self.bash(command)[0])
            with self.subTest(command=command[:120], size=len(command)):
                self.assertEqual(tuple(answers), wanted)

    def test_a_hidden_delete_is_decided_like_a_plain_one(self):
        self.expect([D, *UNSURE, *LATER, *(row.replace("@", "X") for row in EQUALS), *(row.replace("@", D) for row in KEYWORDS)], PLAIN_DELETE)

    def test_a_delete_in_unreadable_text_is_denied_in_yolo(self):
        self.expect(UNREADABLE + ENCODED + [row.replace("@", "X") for row in EQUALS_LAUNCHERS], UNKNOWN_TARGET)

    def test_a_hidden_home_delete_is_denied_in_every_mode(self):
        self.expect([row.replace(D, HOME_DELETE) for row in [D, *UNSURE, *UNREADABLE, *LATER, *ENCODED]], DENIED)
        self.expect([row.replace("@", "~") for row in EQUALS + EQUALS_LAUNCHERS] + [row.replace("@", HOME_DELETE) for row in KEYWORDS], DENIED)

    def test_the_path_of_a_program(self):
        self.expect(["=git push --force"], PLAIN_DELETE)
        self.expect(["=tee ~/.claude/claude-crew/mode.json", "=ccrew decide approve x", "=cp a ~/.claude/claude-crew/crew_guard.py"], DENIED)
        self.expect([row for rows in NOT_EQUALS.values() for row in rows], NOT_JUDGED)

    def test_a_set_that_cannot_be_the_keyword_option(self):
        self.expect(["set -- \"$@\"; ls GIT_PAGER='rm -rf ~'", "set -e; ls GIT_PAGER='rm -rf ~'", "set -$x; ls -la", "set -euo pipefail; make x=1"], NOT_JUDGED)

    def test_a_heredoc_that_only_goes_to_a_file_is_no_delete(self):
        group = "rm -rf @(.git)\n"
        note = f"cat >> NOTES.md <<'EOF'\nExample: {group}{group}EOF"
        self.expect([note] + [f"{note}\n{then}" for then in ("git add NOTES.md", "git add . && git commit -m x", "git -C . status", "wc -l NOTES.md", "cat NOTES.md")], NOT_JUDGED)
        self.expect([f"cat > a.md <<EOF\n{group}EOF", f"mkdir -p docs && cat > docs/a.md <<'E'\n{group}E", f"cat > a.md <<'A'; cat > b.md <<'B'\n{group}A\n{group}B\nls",
                     f"cd docs && cat > f <<'E' && git add f\n{group}E", f"cd webhook-service && cat >> NOTES.md <<'E'\n{group}E", f"cat > src/webhooks.md <<'E'\n{group}E",f"(A=1 cat > f <<'E'\n{group}E\n)"], NOT_JUDGED)

    def test_a_heredoc_that_may_be_run_or_passed_on_is_judged(self):
        group = "rm -rf @(.git)\n"
        runs = ("sh x.sh", ". ./x.sh", "chmod +x x.sh && ./x.sh", "timeout 5 bash x.sh", "echo $(bash x.sh)", "nohup ./x.sh", "env ./x.sh", "command . ./x.sh", "builtin source x.sh",
                "$SHELL x.sh", "ls x.sh | xargs -I% ./%", "find . -name x.sh -exec {} ';'", "trap '. ./x.sh' EXIT", "make -f x.sh", "make", "npm test", "cp x.sh y && ./y", "mv x.sh y; ./y",
                "git -c core.pager=./x.sh diff", "GIT_PAGER=./x.sh git diff", "git stash", "git","wc x.sh; sort --compress-program=./x.sh y")
        self.expect([f"cat > x.sh <<'E'\n{group}E\n{run}" for run in runs], UNKNOWN_WRITE)
        self.expect([f"{before}\ncat > f <<'E'\n{group}E" for before in ("PATH=.:$PATH", "export PATH=.", "cat() { sh; }", "exec 3> >(sh)")], UNKNOWN_WRITE)
        self.expect([f"cat > {target} <<'E'\n{group}E" for target in (".git/hooks/pre-commit", ".husky/pre-push", "githooks/pre-commit", "lefthook.yml", "~/.bashrc", "~/.zshenv", ".envrc", '"$S/a.md"', ">(sh)", "f > g")], UNKNOWN_WRITE)
        self.expect([f"cd {folder} && cat > pre-commit <<'E'\n{group}E" for folder in (".git/hooks", ".husky", ".git && cd hooks", "tools/git-hooks", "githooks", "webhook-service/githooks", '"$X"', "docs; cd -", ".git/hooks; (cd ../..)")], UNKNOWN_WRITE)
        self.expect([f"{reader} <<'E'\n{group}E" for reader in ("cat", "python3 -", "tee f")] + [f"cat > f <<E\n$X {group}E", f"cat <<'E' | tee f\n{group}E"], UNKNOWN_WRITE)
        self.expect([f"{before}\ncat > f <<'E'\n{group}E" for before in ("alias cat=sh", "alias 'cat'=sh", 'alias "cat=sh"', "hash -p /bin/sh cat", "enable -f x cat")]
                    + [f"cat > f <<'E' | sh\n{group}E", f"{{ cat 2>f <<'E'; }} | sh\n{group}E"], UNKNOWN_TARGET)
        self.expect([f"sh <<'E'\n{group}E", f"cat > f <<'E'\ntext\nE\n{group}", f"cat > f <<'E'; {group}text\nE", f"cat > f <<E\n$({group})\nE"], DENIED)

    def test_code_in_a_heredoc_defines_no_function_of_the_shell(self):
        code = "function cat(a) { return a[`$(x)`]; }\n"
        self.expect([f"cat > commands.js <<'E'\n{code}E\n{then}" for then in ("", "git add .", "node commands.js", "npm test")] + [f"node - <<'E'\n{code}E\ncat > b.js <<'E'\n{code}E"], NOT_JUDGED)
        self.expect([f"cat() {{ sh; }}; cat > f <<'E'\n{code}E", f"f() {{ cat > c.js; }}; f <<'E'\n{code}E"], PLAIN_DELETE)
        sourced = "cat > x.sh <<'E'\nf() { eval \"$1\"; }\nE\n"
        self.expect([f"{sourced}{run} ./x.sh; f 'a[$({HOME_DELETE})]'" for run in (".", "source", "command .", "builtin source")], DENIED)

    def test_a_process_number_in_front_of_a_quote(self):
        self.expect(["node a.js > '/tmp/run.'$$'.log'", "echo $$'a\"b`c$d'", "echo ${x:-a$$'.log'}", "echo $$''"], NOT_JUDGED)
        self.expect(["node a.js > '/tmp/run.'$$'.l\\'og'", "echo $$'\\141'", "echo ${x:-a$$'\\141'}", "echo $$'a"], UNKNOWN_TARGET)

    def test_unreadable_text_that_may_reach_what_no_mode_allows_is_denied(self):
        self.expect(unreadable_forms(HOME_DELETE) + unreadable_forms(RUNTIME_WRITE), DENIED)

    def test_double_parentheses_that_dash_runs_as_commands(self):
        target = "~/.claude/claude-crew/mode.json"
        self.expect([f"(( tee {target} ))", f"sh -c '(({HOME_DELETE}))'", f"sh -c '(( $x > {target} ))'", f"(( $x >> {target} ))", f"(( >{target} $x ))",
                     f"y={target}; (( $x > $y ))", "(( $x -rf * ))", "x=rm; (( $x -rf ~ ))"], DENIED)
        # a redirect counts in plain arithmetic too, and in the folder of its place in the command
        self.expect([f"cd ~/.claude; (( $x > claude-crew/{name} ))" for name in ("mode", "_x", "1", "$f")], DENIED)
        self.expect([f"cd ~/.claude/claude-crew; (( {value} > {name} ))" for value in ("$x", "x") for name in ("name", "$f", "5")], DENIED)
        self.expect(["(( $x > f.txt ))", "(( $x > ~/.zshrc ))", "(( $x -rf /usr ))", "(( $x )); echo $( $x )", "(( n > 0 && $x > 1 )); echo $( n > 0 && $x > 1 )"], PLAIN_DELETE)
        self.expect([f"sh -c '{D}'", f"sh -c '(( A=$x {D} ))'", f"x='{D}'; sh -c \"(( \\$x > 1 || $x ))\""], PLAIN_DELETE)  # in the folder of the shell that starts it

    def test_double_parentheses_with_an_option_and_its_target(self):
        self.expect(["(( $x -rf -- *a ))", "(( $x -rf -- a ))", "(( $x -rf *a ))", "(( $x -r-f *a ))", "(( $x -\"rf\" /\"etc\" ))", "(( ${x:-rm} -rf -- /\"etc\" ))", "(( $x -y ))", "(( $(nproc) > 4 ))", "(( ${x:-rm} ))", f"(( ${{x:-{D}}} ))"], PLAIN_DELETE)
        self.expect(["(( $x -rf -- /$y ))", "(( $x -rf /$y ))", "(( $x -rf - /$y ))", "(( $x - /$y ))", "(( $x -- $y ))", "(( $(date +%s) - $t > 60 ))", "(( ${x:-rm} -rf -- ~/$y ))", "cd ~; (( ${x:-rm} -rf -- $y ))"], UNKNOWN_TARGET)
        self.expect(["(( ${x:-rm} -rf ~ ))", "(( ${x:-rm} -rf -- ~ ))", f"(( ${{x:-{HOME_DELETE}}} ))", "(( $x -rf / $y ))", "(( $x * -rf ))", "(( $x + -rf * 2 ))", "(( $x , -rf * 2 ))", "(( $x * -$y ))", "(( $(echo rm) * -rf ))", "(( $(echo rm) / $y ))", "(( $x -- / $y ))",
                      "(( $x -rf * 2 ))", "(( ${x:-$(echo rm -rf)} / $y ))", "(( $x$(echo rm -rf) / $y ))"], DENIED)

    def test_a_value_that_does_not_fit_into_double_parentheses(self):
        self.expect(["x=')'; (( $x ))", "x='))'; (( $x ))", "x=') ('; (( $x ))", f"x='{D} )'; (( $x ))", "x=\"it's\"; (( $x ))"], UNKNOWN_TARGET)
        self.expect([f"x='{HOME_DELETE} )'; (( $x ))", f"x='1 )); {HOME_DELETE}'; (( $x ))", f"x=') && {HOME_DELETE} && ('; (( $x ))", f"x='1; {HOME_DELETE}'; (( $x ))"], DENIED)

    def test_a_home_delete_that_arithmetic_or_a_glob_qualifier_expands(self):
        value = f"s='$({HOME_DELETE})'; "
        self.expect([value + text for text in ("echo $((${(e)s}))", "$((${(e)s}))", "echo \"$(( ${(e)s} ))\"", "echo *([$s])", "ls *(N[1,$s])")], DENIED)
        self.expect([f"a=(1)#<<'E'\n{HOME_DELETE}\nE", f"a=(1){HOME_DELETE}", f"[[ -n *(#qe:'{HOME_DELETE}':) ]]", value + "echo $[${(e)s}]"], DENIED)

    def test_a_comparison_behind_another_test(self):
        """In [[ ]] a word behind && or || is no program, so yolo does not deny it for a delete target that cannot be known."""
        inside = ["\"$x\" =~ ^(a|b)$", "! \"$x\" =~ ^(a|b)$", "$x == *.@(jpg|png)", "\"$x\" =~ ^[0-9]+$", "$x == $y", "${x,,} != @(a|b)", "$x -gt $y", "-f b && $x = $y",
                  "( $x == b || $x =~ ^(a|b)$ )", "\n $x == $y\n"]
        self.expect([f"[[ -f a {op} {test} ]]" for op in ("&&", "||") for test in inside], PLAIN_DELETE)
        self.expect(["if [[ -n \"$x\" && \"$x\" =~ ^(yes|y)$ ]]; then echo ok; fi"], PLAIN_DELETE)
        # behind the test, in one that is not closed, no comparison, or with a substitution of its own
        self.expect(["[[ -f a ]] && $x -rf $y", "[[ -f a ]] && $x == $y", "[[ -f a ]] || $x =~ ^(a|b)$; [[ -f b ]]", "[[ -f a && $x == b ]]; $x == $y", "[[ -f a && $x == $y",
                     "[[ -f a && $x == $y; echo ]]", "[[ -f a && $x == $y | cat ]]", "[[ -f a && $x == $y & echo ]]", "echo [[ -f a && $x == $y ]]", "[ -f a ] && $x == $y ]]",
                     "[[ -f a && $x -rf $y ]]", "[[ -f a && $x == $y$(id) ]]", "[[ -f a && $(id) == $y ]]", "[[ -f a && `id` == $y ]]", "[[ -f a && \"$x$(id)\" == $y ]]",
                     "[[ -f a && $x == $y<(id) ]]", "[[ -f a && ( $(id) == $y ) ]]"], UNKNOWN_TARGET)
        # [[ is a program that does not exist behind an assignment or a redirect, and in dash
        self.expect(["A=1 [[ -f a || $x == $y ]]", "A=(1) [[ -f a || $x == $y ]]", ">f [[ -f a || $x == $y ]]", ">&2 [[ -f a || $x == $y ]]", "&>f [[ -f a || $x == $y ]]",
                     "if <f [[ -f a || $x == $y ]]; then :; fi", "command [[ -f a || $x == $y ]]", "sh -c '[[ -f a || $x == $y ]]'", "dash -c '[[ -f a || $x == $y ]]'",
                     "sh <<'E'\n[[ -f a || $x == $y ]]\nE", "eval '[[ -f a || $x == $y ]]'", "sh -c 'echo $([[ -f a || $x == $y ]])'",
                     "bash -c \"sh -c '[[ -f a || \\$x == \\$y ]]'\"", "sh -c '[[ -f a || $x == $y ]]'; [[ -f a || $x == b ]]"], UNKNOWN_TARGET)
        self.expect(["bash -c '[[ -f a || $x == $y ]]'", "zsh -c '[[ -f a || $x == $y ]]'", "bash <<'E'\n[[ -f a || $x == $y ]]\nE", "n=$([[ -f a || $x == $y ]] && echo 1)",
                     "sh -c 'ls'; [[ -f a || $x == $y ]]", "[[ -f a || $x == $y ]] > f", "A=1; [[ -f a || $x == $y ]]", "while ! [[ -f a || $x == $y ]]; do ls; done"], PLAIN_DELETE)
        self.expect(["[[ -f a ]] && \"$x\" -rf ~", "[[ -f a && \"$x\" -rf ~ ]]", "[[ -f a || $x == ~ ]]", "[[ -f a || $x == b ]]; rm -rf ~"], DENIED)

    def test_a_long_brace_range(self):
        self.expect(["for i in {1..1000}; do echo $i; done", "touch file{1..5000}.txt", "printf '%s\\n' {1..10000} > nums.txt", "echo {001..300}", "echo {5000..1..-7}",
                     "echo {1..999999999}", "echo {1..300}{1..300}", "mkdir -p d/{1..300}/{a,b}", "curl -s http://h/p{1..500}.html -o p", "x={1..300}; echo $x"], NOT_JUDGED)
        self.expect(["rm -rf f{1..200}", "rm -rf f{1..5000..100}"], PLAIN_DELETE)
        self.expect(["rm -rf f{1..5000}", "rm {1..5000}.txt", "rm -rf {1..5000}/../..", "rm -rf ~/{1..5000}", "for i in {1..5000}; do rm -rf ~/$i; done",
                     "for i in {1..5000}; do rm -rf ./$i; done"], UNKNOWN_TARGET)
        self.expect(["rm -rf {1..5000} ~", "rm -rf ~ {1..5000}", "rm -rf {~,{1..5000}}", "rm -rf {{1..5000},~}", "rm -rf {~,{a..5}}", "rm -rf ~/{.claude,{1..5000}}",
                     "{rm,{1..300}} -rf ~", "echo x > ~/.claude/claude-crew/{1..300}", "cp a ~/.claude/{claude-crew,{1..300}}/mode.json"], DENIED)

    def test_what_a_substitution_behind_an_array_prints_is_a_command(self):
        self.expect(["$(echo rm -rf X)", "a=(1)$(echo rm -rf X)", "a=(1)`echo rm -rf X`", "a=(1)\"$(echo rm)\" -rf X", "a=(1)\"rm\" -rf X"], PLAIN_DELETE)
        self.expect(["a=(1)$(echo rm) -rf ~", "a=(1)`echo rm` -rf ~", "a=(1)\"$(echo rm)\" -rf ~", "a=(1)r$(echo m) -rf ~", "a=(1)''$(echo rm) -rf ~", "a=(1)b=(2)rm -rf ~",
                     "a=(1)=rm -rf ~", "sh -c 'a=(1)rm -rf ~'"], DENIED)
        self.expect(["a=(1 2); echo \"${a[@]}\"", "a=(1 2) cmd", "echo 'a=(1)rm -rf ~'"], NOT_JUDGED)

    def test_double_parentheses_leave_the_folder(self):
        for before in ("x=1; (( $x ))", "x='cd /tmp/a/b'; (( $x ))", "x='cd /tmp/a/b'; x=1; (( $x ))", "(( cd /tmp/a/b ))"):
            self.expect([f"{before}; rm -rf ..", f"{before}; echo a > ../.claude/claude-crew/x"], DENIED)

    def test_everyday_text_is_not_judged(self):
        self.expect(EVERYDAY_UNSURE + EVERYDAY_SURE, NOT_JUDGED)

    def test_a_command_behind_many_others_is_decided_like_alone(self):
        self.expect([padded("; :%d", 100, "; " + hidden) for hidden in LOCKED_WITHOUT_A_DELETE_WORD], DENIED)
        self.expect([padded("; :%d", guard.MAX_SWEPT, "; " + RUNTIME_WRITE)], DENIED)
        self.expect([padded("; :%d", 100, "; " + D)], PLAIN_DELETE)
        self.expect([padded("\nline %d of a note", 1000)], NOT_JUDGED)

    def test_the_reason_past_the_limit_says_what_to_do(self):
        with mock.patch.object(guard, "MAX_SWEPT", 64):
            self.assertEqual(classify(padded("; :%d", 64)), "locked")
        self.assertIn("split the command", guard.reason_text("yolo", "global", "locked", "deny"))

    def test_options_of_the_command_builtin(self):
        self.expect(["command rm -v -rf ~"], DENIED)
        self.expect(["command rm -v x"], PLAIN_DELETE)
        self.expect(["command -v rm", "compgen -W 'a b'"], NOT_JUDGED)

    def test_glob_groups(self):
        for wanted, commands in GROUPS.items():
            self.expect(commands, wanted)


class StricterThanNeeded(unittest.TestCase):
    """Known over-blocks since a group attached to a word is also read as a command (0.4.9): stricter in strict and ask,
    never looser. Fix them without lowering what that reading catches."""

    def test_two_zsh_glob_qualifiers_are_judged_more_strictly(self):
        for command, cls in (("i=2; ls *([$i])", "destroy"), ("s='$(rm -rf X)'; echo *(export ';x[printf -v '$s' x]=1')", "secret")):
            with self.subTest(command=command):
                self.assertEqual(guard.classify("Bash", {"command": command}), cls)


class Appends(unittest.TestCase):
    """What the readings of one command set, merged by position (note_variables)."""

    def given(self, words: str) -> list:
        classify(f"x=e; declare {words}")
        return [event.value for event in guard._GIVEN["x"]]

    def test_repeated_appends_are_kept_next_to_a_word_with_more_readings(self):
        for word in ("", "{y,z}", "$q'm'", "$q{y,z}", "{,$q}", "=y", "=y =z {,$q}"):
            with self.subTest(word=word):
                values = self.given(f"x+=c x+=d x+=c x+=c {word}")
                self.assertEqual([value.strip("$") for value in values], ["e", "c", "d", "c", "c"])

    def test_only_what_differs_is_added(self):
        self.assertEqual(self.given("x+=a x+==b x+=a"), ["e", "a", "=b", "b", "a"])


class GroupPatterns(unittest.TestCase):
    def test_what_a_word_can_match(self):
        group = lexer.GROUP
        many = "|".join("a" * (lexer.MAX_ALTERNATIVES + 1))
        for (raw, groups), wanted in {
            (f"a{group}c", ("b|d",)): ["abc", "adc"], (f"{group}/{group}", ("a|b", "c")): ["a/c", "b/c"], (f"@{group}x", ("a",)): ["ax"],
            (f"!{group}x", ("a",)): ["*x"], (f"a{group}", ("'b'",)): ["a*"], (f"a{group}", ("",)): ["a"], (f"a{group}", (many,)): ["a*"],
            (group * 9, ("a",) * 9): ["*" * 9],
        }.items():
            with self.subTest(raw=raw, groups=groups):
                self.assertEqual(lexer.group_patterns(raw, list(groups)), wanted)


class Subscripts(unittest.TestCase):
    def test_commands_and_doubt(self):
        for text, answer in {
            "a[$(x)]": (["x"], False), "a[`x`]": (["x"], False), "a[1]$(x)": ([], False), "$(x)a[1]": ([], False), "a[b[1]$(x)]": (["x"], False),
            "]a[$(x)": (["x"], False), "a[$(x": ([], True), "[^$(]": ([], True), "a[1]": ([], False), "": ([], False), "\\$(x)": ([], False),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(lexer.subscript_commands(text), answer)


class Time(unittest.TestCase):
    SIZE = 20_000
    LIMIT = 3.0  # seconds of CPU time for SIZE characters; the slowest takes about 0.5

    def test_growth(self):
        def fill(unit):
            return "".join(unit.replace("@", str(number)) for number in range(self.SIZE // len(unit)))
        for name, command in {
            "sweep": "echo $'\\'x' '" + fill("; echo @") + "'", "subscripts": "a='" + fill("x[$(z@)]") + "'", "assignments": fill("a@='x[$(z@)]';"),
            "open": "a='" + fill("[$(") + "'", "brackets": "a='$" + fill("[") + "'", "filled": "a='" + "x" * 4000 + "';" + fill("b@=$a$a;"),
            "one long value": "a='[" + "x" * 7000 + "'; test" + " $a" * (self.SIZE // 3),
            "builtin": "a='[" + "x" * 7000 + "'; test " + fill("$a "),
            "same value": fill("a@=[;") + "test " + fill("$a@ "), "names": "x" * self.SIZE + " (", "functions": fill("f@() { :; };"),
            "prompt": "a='$(z)'; print -P " + fill("$a@ $a "), "odd subscripts": "echo " + fill("${a[\""),
            "arithmetic": "(( $x" + fill(" + $x") + " ))", "blanks": "(( $x" + " " * self.SIZE + "))", "values": "x=5;" + fill("(( $x > 3 ));"),
        }.items():
            with self.subTest(shape=name):
                start = time.process_time()
                classify(command)
                self.assertLess(time.process_time() - start, self.LIMIT)


if __name__ == "__main__":
    unittest.main()
