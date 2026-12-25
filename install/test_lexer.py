"""Tests for guard_lexer.py: it finds every nested command, ends it where the shells do, and reads words as they do.

The class of a row shows whether the hidden delete was found. That a shell runs the DESTROY rows, and none the hidden text of
a READ row, was measured on 2026-12-25 with bash 5.3.9, zsh 5.9, and dash, with a harmless marker in place of the delete (a glob
group such as a(e:...) needs a file a); test_differential.py repeats that on random rows.

Run: python3 -m unittest discover -s install -p 'test_lexer.py'   (about 5 s)

Every row runs as its own subTest. Strings only: nothing here is executed. Python 3.8+, standard library only.
"""
import os
import random
import time
import unittest
from unittest import mock

import test_guard as base
import guard_lexer as lexer  # registered in sys.modules by the guard that test_guard loads

guard = base.guard
D = "rm -rf X"

DESTROY = [
    # arithmetic, or a command substitution that starts with a subshell
    f"echo $(({D}) )", f"$(({D});(id))", f"echo $(({D}); echo y)", f"echo $((({D}) ) )", f'echo "$(({D}) )"', f"(({D}) )",
    f": <<EOF\n$(({D}) )\nEOF", f"echo $(( $({D}) ))", f"echo $(( `{D}` + 1 ))", f"(( $({D}) ))", f"echo $[ $({D}) ]", f"echo $(({D})\\\n)",
    f"for ((i=0;i<$({D});i++)); do :; done", f"(\\\n( 1 # )); {D}", f"(( [[ a == ${{x:-<({D})}} ]] ))",
    # where $(...) ends: case patterns, comments, quotes, heredocs
    f"$(case b in b) {D};; esac)", f"echo $(case b in (b) {D};; esac)", f"echo $(case b in a) :;; esac; {D})", f'echo "$(case b in b) {D};; esac)"',
    f"echo $(echo a #)\n{D})", f"echo $(echo ')';{D})", f"echo $(: <<E\n)\nE\n{D})", f"echo $(cat <<E\nx\nE)\n{D}", f"$(echo $(echo #)\n); {D})",
    # ${ cmd; } and ${|cmd;} of bash 5.3, { cmd } of zsh
    f"${{ {D}; }}", f"echo ${{ {D}; }}", f'echo "${{ {D}; }}"', f"echo ${{|{D};}}", f"echo ${{\n{D}\n}}", f"echo ${{ {{ :; }}; {D}; }}", f"{{{D}}}",
    # process substitution anywhere in a word
    f"q=<({D})", f"echo a<({D})", f"q==({D})", f"echo =({D})", f"diff <(sort a) <({D})", f"echo ${{x:-<({D})}}", f"echo ${{x:-=({D})}}",
    f"echo ${{x:-${{x:-<({D})}}}}", f"echo a >>({D})", f"tee >({D})", f": <\\\n({D})",
    # parameter expansions, subscripts, offsets
    f"echo ${{x/a/$({D})}}", f"echo ${{x:$({D})}}", f"echo ${{x:'$({D})'}}", f"echo ${{#x[$({D})]}}", f"x[$({D})]=1", f"echo ${{x:-'}}'$({D})}}",
    f"echo ${{x:-\\$'\\'<({D})'}}'}}",
    # array literals: the words are data, their substitutions run
    f"a=(1 $({D}))", f"a=(1 `{D}`)", f"a=(<({D}))", f"declare -a a=($({D}))", f"a+=($({D}))", f"a=([$({D})]=1)", f"a=(1 # )\n$({D}))", f"a=(1); {D}",
    # zsh glob groups that run code
    f"echo *(e:'{D}':)", f"echo *(+rm)", f"echo a(e:'{D}':)", f"echo *(#qe:'{D}':)", f"echo *(Ne{{'{D}'}})", f'echo *("e:{D}:")', f"echo *(e:true:e:'{D}':)",
    f"echo *($({D}))", f"[[ a == ($({D})) ]]", "/bin/r(m) -rf X", "echo {$,}{(P)n}",
    # a line continuation between the characters that open an expansion
    f"echo $\\\n({D})", f'echo "$\\\n({D})"', f"echo $\\\n{{ {D}; }}", f": <<EOF\n$\\\n({D})\nEOF", f"echo $\\\n[$({D})]", ": <<EOF\n$\\\n{!n}\nEOF",
    # heredocs: the shells disagree about these ends
    f"cat <<$'EOF'\nEOF\n{D}\n$EOF", f"cat <<EOF\nEO\\\nF\n{D}\nEOF",
    # ANSI-C escapes
    "$'\\u0072m' -rf X", "$'\\x72\\u006d' -rf X", "$'\\162\\U0000006d' -rf X", "$'r\\155' -rf X", "$'rm\\0x' -rf X", "$'r\\cm' -rf X", "$'r\\m' -rf X",
]
SECRET = ["$'\\u0063at' .env", "cat $'\\x2eenv'", "cat $'.e\\u006ev'", "cat $'\\56env'"]
READ = [
    # arithmetic
    "echo $(( (a+b)*c ))", "echo $(((1+2)*3))", "echo $(( (1+2) * (3+4) ))", "echo $((1+2))", "x=$((x + 1))", "echo $(( 16#ff ))", "echo $(( ${#x} - 1 ))",
    "echo $((\n  1 + 2\n))", "echo $(( a[1] > 2 ? 3 : 4 ))", "echo $[ 1 + 2 ]", "echo \"$(( n / 2 ))%\"", "echo $(( (1) ))",
    # nested commands that only read
    "diff <(sort a) <(sort b)", "echo $(case b in b) echo y;; esac)", "echo \"$(git log -1 --format=%s)\"", "echo $(echo a # don't\nls)",
    "echo $(ls | head -1)", "echo $(cat <<'EOF'\n) it's\nEOF\n)", "echo ${ ls; }", "x=$(ls); echo $x", "echo `ls`", "cat <<EOF\n$(ls)\nEOF",
    # parameter expansions
    "echo ${x##*/}", "echo ${x%%)*}", "echo ${x:-a}", "echo ${x//\\//_}", "echo \"${x:-'a'}\"", "echo ${x:-\"a b\"}", "echo ${x:1:2}", "echo ${x:-<(ls)}",
    # array literals
    "args=(a b)", "args=(-r --name 'a b' *.txt)", "args+=(x)", "a=()", "a=([1]=x [2]=y)", "a=(\n  one # first; rm\n  two\n)", "a=(rm -rf X)",
    # text that no shell runs
    f"echo '$({D})'", f'echo "$$({D})"', f"cat <<'EOF'\n$({D})\nEOF", f"cat <<EOF\n\\$({D})\nEOF", f"cat <<EOF\n$$({D})\nEOF",
    "echo $'a\\tb\\n'", "echo a#b", "echo $# $$ $! $?", "echo a{b,c}d", "grep -E '(a|b)' f",
    "find . -name '*.py' | sort", "if [ -f a ]; then echo b; fi",
]
UNKNOWN = ["echo x >& -name", "echo x >&-name", "echo x >&2name", "echo $'it\\'s'","((x > 1))", "if (($x > 3)); then :; fi",
           "echo *(.om[1,3])", "ls -d *(/)", "echo foo(hello)", "[[ $x == (a|b) ]]", "python3.12 -c 'print(1)'",
           "declare -a a=(b c)", "declare -a args=(\"$@\")", "read -r -d $'\\0' x", "IFS=$'\\n\\t'", "for f in *.txt; do wc -l \"$f\"; done",
           "case $x in a|b) ls;; *) pwd;; esac"]
OPERANDS = ["git -C $x'm' push --force", "git -c $x'm' reset --hard", "x=pus; xh=log; git $x'h' --force",
            "git -C $'\\d' push --force", "git -C r(N) push --force", "git -C $x'm' -C $'\\d' reset --hard"]
JOINED_SECRETS = ["x=.en; echo $x'v' | xargs cat", "x=xa; echo ~/.ssh/id_rsa | $x'rgs' cat", "x=.en; echo $x{v,w} | xargs cat"]
JOINED_LIMITS = ["c=~/.cl; $am -rf $c'aude'", "c=~/.cl; $a'm' -rf $c'aude'", "x=~/.claude/claude-cr; for f in $x'ew'; do mv $f z; done",
                 "x=k; set -$x'' -k; ls GIT_PAGER='rm -rf ~'"]
JOINED_EVERYDAY = ["cp $f{,.bak}", "cp $f{,.bak} $g{,.bak}", "mv $d'/a' $d'/b'", "tar czf $n'x.tgz' $d'y'", "ls *.a(N) *.b(N) *.c(N) *.d(N)",
                   "mkdir $x{a,b} build && cp a build/", "echo $x'a' $y'b' | xargs echo", "for f in $d'a' $d'b'; do ls $f; done"]
LOCKED = ["$(({D}) )", "x=l; env -u $x'm' {D}", "x=1; timeout $x'0' {D}", "nice -n $x{{1,2}} {D}", "xm=ls; x=r; command $x'm' -rf ~", "xm=ls; x=r; env $x\\m -rf ~",
          "xm=ls; x=r; \"$x\"m -rf ~", "xm=ls; x=r; $x'm' -rf ~", "at=b; a=.gi; rm -rf \"$a\"t", "at=b; a=.gi; rm -rf \"$a\"{{t,x}}",
          "at=b; a=.gi; rm -rf {{q,\"$a\"}}t", "at=b; a=.gi; rm -rf $a{{t,x}}", "at=.git; a=b; rm -rf $a{{t,x}}", "xm=ls; x=r; \"$x\"{{m,m}} -rf ~",
          "xm=ls; x=r; {{\"$x\",q}}m -rf ~", "xm=ls; x=r; $x{{m,m}} -rf ~", "xm=rm; x=l; $x{{m,m}} -rf ~", "a='{D};'; GIT_PAGER=$a{{,x}} git log", "s=sh; $s{{,}} -c '{D}'",
          "/bin/sh(N) -c '{D}'", "a='rm -rf X'; $a'm' -rf ~", "a='rm -rf X'; $a\\m -rf ~", "$(case b in b) {D};; esac)", "${{ {D}; }}", "q=<({D})", "a=($({D}))", "echo *(e:'{D}':)", "echo $\\\n({D})", "echo $(echo a #)\n{D})",
          # bash closes the descriptor and runs what is attached to the dash, also after line continuations
          ">&-{D}", "<&-{D}", ">&\\\n-{D}", ">& \\\n-{D}", ">&\\\n \\\n\\\n-{D}", "<&\\\n-{D}", "2>&\\\n-{D}", ">&-\\\n{D}"]


def words(command: str) -> list:
    return [word for seg in lexer.Lexer(command).run()[0] for word in seg.words]


def only(command: str) -> lexer.Segment:
    (seg,), _ = lexer.Lexer(command).run()
    return seg


class ClassTests(unittest.TestCase):
    def check(self, commands, expected):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(guard.classify_bash(command), expected)

    def test_a_delete_in_any_nested_command_is_found(self):
        self.check(DESTROY, "destroy")

    def test_an_added_reading_does_not_take_the_place_of_an_operand(self):
        self.check(OPERANDS, "destroy")

    def test_every_check_of_the_words_sees_every_reading(self):
        self.check(JOINED_SECRETS, "secret")
        self.check(JOINED_LIMITS, "locked")
        for command in JOINED_EVERYDAY:
            with self.subTest(command=command):
                self.assertIn(guard.classify_bash(command), ("read", "unknown"))

    def test_a_folder_counts_only_when_every_reading_makes_or_enters_it(self):
        def noted(command: str) -> tuple:
            guard.reset_delete_state()
            guard.classify_bash(command)
            return [os.path.basename(folder) for folder in guard._MKDIRS], guard._SEG_CWD
        with mock.patch.object(guard, "_CWD", "/"):
            self.assertEqual(noted("mkdir $x'm' build"), (["build"], "/"))
            self.assertEqual(noted("mkdir r(N) build"), (["build"], "/"))
            self.assertEqual(noted("cd /usr"), ([], "/usr"))
            self.assertEqual(noted("cd(N) /usr"), ([], None))
            self.assertEqual(noted("$x'cd' /usr"), ([], "/"))

    def test_too_many_readings_are_refused(self):
        cost = lexer.READING_COST + len("e") + len("$a") + len("$ab")  # of one more reading: the segment as first written
        for work, expected in ((cost, "unknown"), (cost - 1, "destroy")):
            with self.subTest(work=work), mock.patch.object(guard, "MAX_READING_WORK", work):
                self.assertEqual(guard.classify_bash("e $a{,b}"), expected)
        with mock.patch.object(guard, "MAX_READING_WORK", 2 * cost - 1):  # all segments of a command, nested ones too, share it
            self.assertEqual(guard.classify_bash("e $a{,b}; e $a{,b}"), "destroy")
            self.assertEqual(guard.classify_bash("e $a{,b}; sh -c 'e $a{,b}'"), "destroy")
        self.assertEqual(guard.classify_bash("e " + "$a{,b} " * 5000), "destroy")
        self.assertEqual(guard.classify_bash("e " + "$a{,b} " * 5000 + "; {}".format(D)), "destroy")
        self.assertEqual(guard.classify_bash("e " + "$a{,b} " * 5000 + "; rm -rf ~"), "locked")
        guard._UNRESOLVED.clear()
        self.assertEqual(guard.classify_bash("rm " + "$a{,b} " * 5000), "destroy")
        self.assertTrue(guard._UNRESOLVED)  # so yolo denies it

    def test_a_home_delete_in_a_nested_command_is_locked(self):
        self.check([form.format(D="rm -rf ~") for form in LOCKED], "locked")

    def test_a_secret_read_through_escapes_is_found(self):
        self.check(SECRET, "secret")

    def test_everyday_commands_stay_a_read(self):
        self.check(READ, "read")

    def test_what_zsh_decides_from_files_or_a_test_stays_unknown(self):
        self.check(UNKNOWN, "unknown")


class AnsiTests(unittest.TestCase):
    """Each value was compared with what bash and zsh print for $'...'."""
    SAME = {"a\\n\\t\\r\\a\\b\\f\\v": "a\n\t\r\a\b\f\v", "\\e\\E": "\x1b\x1b", "\\\\\\'\\\"\\?": "\\'\"?", "\\x41\\x4g": "A\x04g", "\\x414": "A4",
            "\\101\\1012\\8": None, "\\401": "\x01", "\\7": "\x07", "\\u0064d": "dd", "\\u64g": "dg", "\\u00e9": "\u00e9", "\\U00000064d": "dd",
            "\\U1F600": "\U0001F600", "\\xc3\\xa9": "\u00e9", "": "", "plain": "plain", "\u00e9": "\u00e9"}
    DIFFERENT = ["\\x", "\\xg", "\\u", "\\ug", "\\U", "\\cA", "\\c", "\\C-a", "\\M-a", "\\ud800", "\\U00110000"]

    def test_escapes_have_the_value_both_shells_give_them(self):
        for body, value in self.SAME.items():
            with self.subTest(body=body):
                if value is None:  # an octal digit ends the escape; \8 is one only bash keeps
                    self.assertEqual(lexer.decode_ansi_c(body), "AA2" + lexer.KEPT_ESCAPE + "8")
                else:
                    self.assertEqual(lexer.decode_ansi_c(body), value)

    def test_escapes_that_the_shells_read_differently_are_refused(self):
        for body in self.DIFFERENT:
            with self.subTest(body=body), self.assertRaises(lexer.ParseError):
                lexer.decode_ansi_c(body)

    def test_both_readings_of_an_escape_only_bash_keeps_are_judged(self):
        self.assertEqual(words("echo $'\\d'"), ["echo", "d", "\\d"])

    def test_a_nul_is_only_accepted_alone(self):
        self.assertEqual(words("read -d $'\\0' x"), ["read", "-d", "", "x"])
        for command in ("echo $'a\\0b'", "echo $'\\0'b", "echo a$'\\x00'", "echo $'\\u0000b'"):
            with self.subTest(command=command), self.assertRaises(lexer.ParseError):
                words(command)


class SegmentTests(unittest.TestCase):
    """What the classifier reads from a segment besides its words."""

    def test_literal_is_true_only_for_words_the_shell_takes_as_written(self):
        for word in ("a", "-n", "a/b.c", "a=b", "@x", "a:b,c%d", "'a b'", "'$x'", "'*'", '"a b"', "a'b'\"c\"", "''"):
            with self.subTest(word=word):
                self.assertEqual(only("echo " + word).literal, [True, True])
        for word in ("$x", '"$x"', "$(ls)", '"`ls`"', "*", "a?", "[a]", "~", "~/x", "a\\b", '"a\\b"', "{a,b}", "{1..2}", "$'a'", '$"a"', "a(b)", "=ls", "<(ls)", "!x", "a^b"):
            with self.subTest(word=word):
                literal = only("echo " + word).literal
                self.assertTrue(literal[0])
                self.assertFalse(any(literal[1:]))

    def test_literal_and_plain_have_one_entry_per_word(self):
        for command in ("echo {a,b}{c,d} e", "echo $'\\d' x", "a(b) c", "x=(1 2) y", "echo a{1..3}"):
            with self.subTest(command=command):
                seg = only(command)
                self.assertEqual((len(seg.literal), len(seg.plain)), (len(seg.words), len(seg.words)))

    def test_array_elements_are_kept_apart_from_the_words(self):
        seg = only("path=(/tmp/x 'a b' $y)")
        self.assertEqual((seg.words, seg.array_words), (["path=" + lexer.SUBST], ["/tmp/x", "a b", "$y"]))
        self.assertEqual(only("declare -a PATH=(x)").words, ["declare", "-a", "PATH=" + lexer.SUBST])
        self.assertEqual(only("a=()").words, ["a="])

    def test_the_text_of_an_arithmetic_command_is_kept(self):
        self.assertEqual(only("((PATH = 1))").arithmetic, ["PATH = 1"])
        self.assertEqual(only("(( (a+b) * c ))").arithmetic, [" (a+b) * c "])

    def test_only_a_number_or_a_dash_after_an_ampersand_is_a_descriptor(self):
        """A bare `-` closes it. In `>&-x`, bash closes it and reads `x` as the next word; zsh writes to the file `-x`."""
        for redirect in (">&-", ">& -", "2>&-", ">&2", ">& 2", "2>&1", "1>&2-", "<&-", "<&3", "3<&-", ">&-;", "2>&1|"):
            with self.subTest(redirect=redirect):
                (seg, *_), _ = lexer.Lexer("echo a " + redirect).run()
                self.assertEqual((seg.words, seg.outputs), (["echo", "a"], []))
        for redirect, words_after, outputs in ((">&x", [], ["x"]), (">& x", [], ["x"]), (">&2x", [], ["2x"]), (">&-x", ["x"], ["./-"]), (">& -x", ["x"], ["./-"]),
                                               (">&- x", ["x"], []), ("<&-x", ["x"], []), (">&--x y", ["-x", "y"], ["./-"]), (">&$x", [], ["$x"])):
            with self.subTest(redirect=redirect):
                seg = only("echo a " + redirect)
                self.assertEqual((seg.words, seg.outputs), (["echo", "a", *words_after], outputs))
        for closing in ("x=$(ls 2>&-)", "x=`ls 2>&-`", "x=`ls 2>&1`", "(ls >&2)", "{ ls >&2; }"):
            with self.subTest(command=closing):
                self.assertEqual(guard.classify_bash(closing), "read")
        self.assertEqual(only(">&-rm -rf x").words, ["rm", "-rf", "x"])

    def test_a_line_continuation_after_a_redirect_hides_no_file(self):
        for op in (">", ">>", "<>", "&>", "&>>", ">|", ">&"):
            for gap in ("\\\n", " \\\n ", "\\\n\\\n"):
                with self.subTest(op=op, gap=gap):
                    self.assertEqual(only(f"echo a {op}{gap}x").outputs, ["x"])
        self.assertEqual(only("cat <\\\nx").inputs, ["x"])
        self.assertEqual(only("cat <<<\\\nx").herestrings, ["x"])

    def test_a_name_ends_where_the_quoting_changes(self):
        for text, word in (('"$x"m', "${x}m"), ('"$x""m"', "${x}m"),
                           ('"$x"""m', "${x}m"), ('"$1"2', "${1}2"), ('"$x\\\ny"m', "${xy}m"), ('"$$$x"m', "$$${x}m"),
                           ("'${'\"$x\"'m'", lexer.SQ_DOLLAR + "{${x}m"),
                           # nothing to separate
                           ('"$x"', "$x"), ('"$x".m', "$x.m"), ('"$x"/m', "$x/m"), ('$x"$y"', "$x$y"), ('"$xm"', "$xm"), ("$x\\\nm", "$xm"),
                           ('"${x}"m', "${x}m"), ('$$x"m"', "$$xm"), ("'$x'm", lexer.SQ_DOLLAR + "xm"), ('"a"m', "am")):
            with self.subTest(text=text):
                self.assertEqual(words("echo " + text), ["echo", word])

    def test_the_readings_of_a_segment(self):
        """The words themselves stay the first reading and every other one is a segment of its own, so none can take the place of
        an operand of another. The value of an unquoted name can be split into words, `a='rm -rf d'; $a'x'`: $ax stays."""
        for text, first, *others in (
                ("$x'm' -r", ["$xm", "-r"], ["${x}m", "-r"]), ('e $x"m" -r', ["e", "$xm", "-r"], ["e", "${x}m", "-r"]), ("e $x\\m", ["e", "$xm"], ["e", "${x}m"]),
                ('e $x""m', ["e", "$xm"], ["e", "${x}m"]),
                ("$x{m,n} -r", ["$xm", "$xn", "-r"], ["${x}m", "${x}n", "-r"]), ("e {$x,q}m", ["e", "$xm", "qm"], ["e", "${x}m", "qm"]),
                ("e $x'm' $y{a,b} z", ["e", "$xm", "$ya", "$yb", "z"], ["e", "$xm", "${y}a", "${y}b", "z"],
                 ["e", "${x}m", "$ya", "$yb", "z"], ["e", "${x}m", "${y}a", "${y}b", "z"]),
                ("/bin/ls(N) -r", ["/bin/ls" + lexer.SUBST, "-r"], ["/bin/ls", "-r"]), ("ls(N) -r", ["ls", "ls" + lexer.SUBST, "-r"], ["ls", "-r"]),
                ("e r(N) -r", ["e", "r", "r" + lexer.SUBST, "-r"], ["e", "r", "-r"], ["e", "r" + lexer.SUBST, "-r"]),
                ("e $'\\d' -r", ["e", "d", "\\d", "-r"], ["e", "d", "-r"], ["e", "\\d", "-r"]),
                # one reading
                ('"$x"{m,n} -r', ["${x}m", "${x}n", "-r"]), ('e {"$x",q}m', ["e", "${x}m", "qm"]), ('e {q,"$x"}m', ["e", "qm", "${x}m"]), ('e "$x"{,m}', ["e", "$x", "${x}m"]),
                ("e ${x}{m,n}", ["e", "${x}m", "${x}n"]), ("e {$x,$y}.txt", ["e", "$x.txt", "$y.txt"]), ("e $x,$y", ["e", "$x,$y"]), ("ls{,x} -r", ["ls", "lsx", "-r"])):
            with self.subTest(text=text):
                seg = only(text)
                self.assertEqual([reading.words for reading in seg.readings()], [first, *others])
                self.assertEqual(set(seg.every_word()), {word for words in [first, *others] for word in words})
                self.assertEqual(seg.reading_work() > 0, bool(others))
                for reading in seg.readings():
                    self.assertEqual((len(reading.plain), len(reading.literal)), (len(reading.words), len(reading.words)))

    def test_every_reading_of_a_redirect_counts(self):
        self.assertEqual(only("e > $x'm'").outputs, ["$xm", "${x}m"])
        self.assertEqual(only("e < $x{,m}").inputs, ["$x", "$xm", "${x}m"])

    def test_an_assignment_is_not_brace_expanded(self):
        self.assertEqual(words("a=$x{,y} b"), ["a=$x", "a=$xy", "a=${x}y", "a=${x}{,y}", "b"])

    def test_brace_ranges(self):
        any_text = lexer.SUBST
        for word, expected in (("{1..3}", ["1", "2", "3"]), ("{3..1}", ["3", "2", "1"]), ("{2..2}", ["2"]), ("{-1..1}", ["-1", "0", "1"]),
                               ("{1..9..4}", ["1", "5", "9"]), ("{9..1..4}", ["9", "5", "1"]), ("{1..9..-4}", ["1", "5", "9"]), ("{1..3..0}", ["1", "2", "3"]),
                               ("{1..5000..2500}", ["1", "2501"]), ("{08..10}", ["08", "09", "10"]), ("{-01..1}", ["-01", "000", "001"]),
                               ("{a..c}", ["a", "b", "c"]), ("{c..a}", ["c", "b", "a"]), ("{a..c..2}", ["a", "b", "c"]), ("{1..2}{a..b}", ["1a", "1b", "2a", "2b"]),
                               ("x{1..257}y", [f"x{any_text}y"]), ("{257..1}", [any_text]), ("{0001..5000}", [any_text]), ("{a..5}", [any_text]),
                               ("{1..300}{1..300}", [any_text * 2]), ("{1..300}{a,b}", [any_text + "a", any_text + "b"]), ("{~,{1..300}}", ["~", any_text]),
                               ("{{1..300},~}", [any_text, "~"]), ("{1.." + "9" * 5000 + "}", [any_text]), ("{1..999999999}", [any_text])):
            with self.subTest(word=word[:40]):
                self.assertEqual(lexer.expand_braces(word), expected)
        for word, count in (("{1..256}", 256), ("{256..1}", 256), ("{1..511..2}", 256), ("{1..513..2}", 1), ("{1..20}{1..20}", 400)):
            with self.subTest(word=word):
                self.assertEqual(len(lexer.expand_braces(word)), count)

    def test_the_ranges_of_one_word_stay_within_a_bound(self):
        for word in ("{1..256}" * 2, "{1..256}" * 40, "{1..2}" * 60, "{a..z}" * 30, "a" * 100_000 + "{1..256}" * 2, "{1..999999999}" * 40):
            with self.subTest(word=word[:20]):
                self.assertLess(sum(map(len, lexer.expand_braces(word))), 2 * lexer.MAX_BRACE_CHARS)

    def test_a_heredoc_delimiter_is_never_expanded(self):
        first = lexer.Lexer('cat <<"$x"m\nbody\n$xm\nls').run()[0][0]
        self.assertEqual(first.heredocs, ["body"])

    def test_a_nested_command_is_listed_once(self):
        _, nested = lexer.Lexer("echo $(a) $(b) $(a) `a`").run()
        self.assertEqual(nested, ["a", "b"])

    def test_the_words_that_hold_a_dirname(self):
        subst = lexer.SUBST
        for command, folders in (("mv $(dirname a) z", {subst}), ('mv "$(dirname a)/b" z', {subst + "/b"}), ("mv `dirname a` z", {subst}), ('D="$(cd "$(dirname "$0")" && pwd)"', {"D=" + subst}),
                                 ("mv $(basename a) dirname", set()), ("mv $(mydirname a) z", set()), ("mv '$(dirname a)' z", set())):
            with self.subTest(command=command):
                self.assertEqual(only(command).folders, folders)


class LimitTests(unittest.TestCase):
    ALPHABET = list("$(){}[]<>=`'\"\\\n ;|&#!~*e:x1+,\t\r\0") + ["$((", "))", "<<E\n", "\nE\n", "case b in ", "esac", ";;", "$'", "a=(", "\\\n", "*(e:", "=(", "\u00e9"]

    def random_texts(self, count: int):
        rng = random.Random(49)
        return ("".join(rng.choice(self.ALPHABET) for _ in range(rng.choice((3, 8, 20, 60)))) for _ in range(count))

    def test_nesting_that_is_too_deep_is_a_destroy(self):
        for opening, closing in (("$(echo ", ")"), ("${x:-", "}"), ("$((", "))"), ("<(echo ", ")"), ('"$(echo ', ')"'), ("=(echo ", ")"), ("$(a=(", "))")):
            deep, shallow = lexer.MAX_NESTING * 4, 8
            with self.assertRaises((lexer.ParseError, RecursionError)):  # the guard treats both alike
                lexer.Lexer("echo " + opening * deep + "ls" + closing * deep).run()
            with self.subTest(opening=opening):
                self.assertEqual(guard.classify_bash("echo " + opening * deep + "ls" + closing * deep), "destroy")
                self.assertNotEqual(guard.classify_bash("echo " + opening * shallow + "ls" + closing * shallow), "destroy")

    def test_groups_inside_each_other_are_read_a_few_times_not_twice_as_often_for_each_level(self):
        def texts_read(command: str) -> int:
            with mock.patch.object(guard, "classify_text", wraps=guard.classify_text) as classify_text:
                guard.classify_bash(command)
            return classify_text.call_count
        for opening, closing in (("ls a($(", "))"), ("a('x'$(", "))"), ("a('x'b=(", "))"), ("ls \"$(ls a('x'", "))\"")):
            with self.subTest(opening=opening):
                self.assertLessEqual(texts_read(opening * 8 + "ls" + closing * 8), 8 * texts_read(opening * 2 + "ls" + closing * 2))
        deepest = lexer.MAX_GROUP_LEVELS
        self.assertEqual(guard.classify_bash("ls " + "a(" * deepest + "ls" + ")" * deepest), "unknown")
        self.assertEqual(guard.classify_bash("ls " + "a(" * (deepest + 1) + "ls" + ")" * (deepest + 1)), "destroy")

    def test_random_text_never_raises_anything_but_a_parse_error(self):
        for text in self.random_texts(4000):
            try:
                lexer.Lexer(text).run()
            except lexer.ParseError:
                continue
            except Exception as error:  # noqa: BLE001 - the point of the test
                self.fail(f"{type(error).__name__} for {text!r}")

    def test_a_nested_command_read_in_place_equals_the_same_text_read_alone(self):
        compared = 0
        for text in self.random_texts(4000):
            try:
                _, nested = lexer.Lexer("echo $(" + text + "\n)").run()
            except lexer.ParseError:
                continue
            for inner in nested:
                if isinstance(inner, lexer.Nested) and inner.count("(") == inner.count(")"):
                    kept, alone = lexer.Lexer(inner).run(), lexer.Lexer(str(inner)).run()
                    self.assertEqual([seg.words for seg in kept[0]], [seg.words for seg in alone[0]], repr(text))
                    compared += 1
        self.assertGreater(compared, 200)

    def test_190000_characters_of_any_shape_are_read_in_linear_time(self):
        for unit in ("$((zz) )", "$(zz)", "${ zz; }", "((", "$((", "${", "$((1+", "(1 ", "*(eaeb) ", "a=(b ", "a=(b) ", "$\\\n", "case b in b) ", "$(case b in b) ",
                     "<<E ", "x[(", "$$", "a<(b)", "'\"", "${x:-'a'}", "`", "=(", '"$x"m', '$x\\m', '""$x""m', '{"$x",', "$x{a,b} ", "${(j.", "${(l:1::"):
            text = "echo " + unit * (190_000 // len(unit))
            started = time.process_time()
            try:
                lexer.Lexer(text).run()
            except (lexer.ParseError, RecursionError):
                pass
            with self.subTest(unit=unit):
                self.assertLess(time.process_time() - started, 5)  # measured: 1 s at most


if __name__ == "__main__":
    unittest.main()
