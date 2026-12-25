"""Tests for the classes crew-guard gives to what options, operands, awk programs, and sed scripts do.

Run: python3 -m unittest discover -s install -p 'test_option_classes.py'

The rows are strings that are only classified. Python 3.8+, standard library only.
"""
import sys
import unittest
from unittest import mock

import test_guard as base

guard = base.guard
options = sys.modules["guard_options"]
HOME = "/home/u"

CLASSES = {
    "read": [
        # everyday commands stay calm
        "awk -F, '{print $1}' f", "awk '{print ($1 > 5)}' f", "awk '$3 > 100' f", "awk 'NR==1{getline; print}' f", "awk '{print}' system.log",
        "awk '/system(/ {print \"a > b | c\"}' f", "awk '/ENVIRON/' f", "awk '{gsub(/>/, \"\"); print}' f", "awk 'BEGIN{getline < \"f\"; print}'",
        "awk '{print; fflush(\"x\")}' f",
        "sort -k1,2 -t: f", "sort -k1o f", "sort -rn f", "sort -to f", "sed -n 1,5p f", "sed -e s/a/b/ f", "sed 's/[^/]*$/example/' f",
        "sed ':a;N;$!ba;s/\\n/ /g' f", "sed -e p words.txt example.txt", "sed '" + "s/a/b/;" * 2000 + "' f", "less -R f", "less +G f", "less '+/some text' f",
        "date +%F", "date -d yesterday '+%F %T'", "tree -L 2", "tree -a -I node_modules", "uniq -c f", "man 3 printf", "hostname", "xxd -l 64 f",
        "file -b f", "info ls", "sed s/a/b/ f | awk '{print $2}' | sort | uniq -c | sort -rn | head",
        # globs that only name files
        "awk '{print $1}' *.log", "awk '{print $1}' [a-z]*.log", "awk '{print}' ?.log [-]e", "sed -n 1p *.txt report.md", "sort *.csv", "sort [0-9]*.csv",
        "awk '{print $1}' *.txt system", "awk '{print $1}' system", "sort [ab]*.csv [[:alpha:]]x","sort data?.csv", "sort -- [-]o x", "uniq *"],
    "unknown": [
        "sort -uo/tmp/x f", "sort -no x f", "gawk -of./p.awk", "gawk -v -- -f p.awk", "gawk --prof f", "gawk --dump '{print}' f", "gawk -p/tmp/x f",
        "less -ox f", "less -o x f", "xxd a b", "uniq a b", "tree -ao x", "info --output=x bash", "file -C -m x", "sed -n 'w x' f", "sed 's/a/b/w x' f",
        "sed -f x f", "awk '@include \"x\"' f", "awk '{getline x < f}' f", "man -P cat ls", "man -C x ls", "less '+!ls' f", "date 010112002026",
        "compgen -W 'a b' x", "compgen -F f x", "mapfile -C echo -c 1 a", "gsed -n p f",
        # a word that a file name can turn into an option
        "sort *", "man *", "awk '{print $1}' *", "sort [-]o f", "sort -[o] x f", "sort [-]of g", "sort ?.csv", "uniq [-]c a b",
        "less [-]ox f", "awk \"$prog\" system.log", "awk $X /var/log/syslog", "awk $X system/x.txt", "awk $X system.1.gz", "awk $X ./system", "awk $X my_system", "awk $X systems","awk '{print $1}' $FILES system", "awk -f $X system", "sed $OPTS s/a/b/ example.txt", "sed -e s/a/b/ \"$example\" \"$error\""],
    "change": ["gawk -i inplace '{print}' f", "gawk -iinplace '{print}' f", "gawk -bi inplace '{print}' f", "gawk --i inplace '{print}' f", "gawk --include=inplace '{print}' f",
               "gawk -i /usr/share/awk/inplace.awk '{print}' f", "gawk '@include \"inplace\"; {print}' f", "sed --in-pl s/a/b/ f", "sed -ni s/a/b/ f", "sed -[i] s/a/b/ f", "sed -n p *", "sed [-]ni s/a/b/ f",
               "sed s/a/b/ [-]-in-pl f", "date [-]s x", "date -s 2020-01-01", "hostname x", "hostname -F f"],
    "destroy": [
        "awk '{print > $1}' f", "awk '{print > \"a\" $1}' f", "awk '{print >> f}' f", "awk '{print | c}' f", "awk '@f(\"id\")' f", "awk 'BEGIN{system(\"id\")}'",
        "awk 'BEGIN{system(\"id \" x)}'", "awk 'BEGIN{\"id\" | getline}'", "awk '{system}' f", "awk '{print a,\n\n b > \"o\"}' f", "gawk -i inplace '{system(c)}' f",
        "sed --exp='1e id' f", "sed 1e f", "sed 's/a/b/e' f",
        # a word that can become an option, or nothing, moves the program text
        "awk [-]vx=1 'BEGIN{system(\"id\")}'", "awk $X 'BEGIN{system(\"id\")}'", "awk * 'BEGIN{system(\"id\")}'", "awk ~ 'BEGIN{system(\"id\")}'",
        "awk $X system f", "awk * system", "awk -F \"$X\" system f", "awk $X system-1 f", "awk $X 1-system f", "awk $X system~x f",
        "awk $X -system f", "awk $X src/system f", "awk $X system.5 f", "awk $X $Y-system f", "awk $X /x/-system f", "awk $X x~/[/].b/-system f",  # the awk of macOS runs $0 for a bare `system`
        "awk $X /var/log/system f", "awk $X $DIR/system", "awk $X ~/system", "awk \"$prog\" /etc/system-release",  # a path that is a program too: /var/ log /system/
        "awk $TMP 'BEGIN{system(\"id\")}'", "sed [-]e '1e id' f", "sed [-]n '1e id' f", "sed [-]e s/a/b/e f", "sed \"$X\" 's/a/b/;1e id' f",
        "man -P 'rm -rf X' ls", "man --pager='rm -rf X' ls", "sort --compress-program='rm -rf X' f", "less '+!rm -rf X' f", "less '+|arm -rf X' f",
        "mapfile -C 'rm -rf X' -c 1 a", "readarray -c1 -C'rm -rf X' a", "compgen -C 'rm -rf X'", "compgen -W '$(rm -rf X)'", "compgen -W 'a `rm -rf X`'"],
    "secret": ["awk 'BEGIN{print ENVIRON[\"X\"]}'", "awk 'BEGIN{while ((getline l < \".env\") > 0) print l}'", "sed 'r .env' f", "sort -o .env f",
               "man -P 'cat .env' ls"],
    "locked": [
        # a delete of the home folder keeps its hard limit inside a program text or an option
        "sed '1e rm -rf ~' f", "sed 's/x/rm -rf ~/e' f", "sed 's/x/rm -rf \\/home\\/u/e' f", "sed $X 's/x/rm -rf ~/ge' f", "sed --exp '1e rm -rf ~' f", "sed -n '/x/{e rm -rf ~\n}' f", "gsed '1e rm -rf ~' f", "awk 'BEGIN{system(\"rm -rf ~\")}'",
        "awk '{print | \"rm -rf ~\"}' f", "awk 'BEGIN{\"rm -rf ~\" | getline}'", "awk 'BEGIN{x \"rm -rf ~\" | getline}'", "awk 'BEGIN{system(\"rm -rf \" \"~\")}'",
        "awk 'BEGIN{system(\"cd /tmp; rm -rf $HOME\")}'", "mawk 'BEGIN{system((\"rm -rf ~\"))}'", "gawk -e 'BEGIN{system(\"rm -rf ~\")}'",
        "gawk [-]e 'BEGIN{system(\"rm -rf ~\")}'", "gawk ?e'BEGIN{system(\"rm -rf ~\")}'", "awk [!a]F : 'BEGIN{system(\"rm -rf ~\")}'",
        "awk [[:punct:]]vx=1 'BEGIN{system(\"rm -rf ~\")}'", "awk [+--]v x=1 'BEGIN{system(\"rm -rf ~\")}'", "gawk [-]vx=1 -e 'BEGIN{system(\"rm -rf ~\")}'",
        "sed -e p [-]? '1e rm -rf ~' f", "sed -e p -$X '1e rm -rf ~' f", "sed [-]l 5 '1e rm -rf ~' f", "sed $X -- '1e rm -rf ~' f",
        "sed ?-expr='1e rm -rf ~' f", "sort [-]-compress-prog 'rm -rf ~' f", "man [-]P 'rm -rf ~' ls", "less [+]'!rm -rf ~' f",
        "man -P 'rm -rf ~' ls", "sort --comp='rm -rf ~' f", "less '+!rm -rf ~' f", "mapfile -C 'rm -rf ~' a", "compgen -W '$(rm -rf ~)'",
        # a write into the runtime folder, also by a program that only reads otherwise
        "less -o ~/.claude/claude-crew/x f", "less --log-file=$HOME/.claude/claude-crew/x f", "sort -uo ~/.claude/claude-crew/x f",
        "awk '{print > \"/home/u/.claude/claude-crew/x\"}' f"],
}
SCRIPT_BEFORE_ITS_OPTION = [  # (command, class where options end at the first operand, class elsewhere)
    ("sed 'e id' -e p f", "destroy", "unknown"), ("sed 'e rm -rf ~' -e p f", "locked", "unknown"), ("sed 'w x' -e p", "unknown", "unknown"),
    ("sed example.txt -e s/a/b/", "destroy", "unknown"), ("sed README.md -e p", "read", "read"), ("sed -e p example.txt", "read", "read"),
]


# (command, class): `--` as the value of an option, which leaves the glob after it an option, and as the end of the options
DOUBLE_DASH = [(command, "unknown") for command in (
    "sort -T -- *", "sort -nT -- *", "sort -T -- ?o x", "sort --temporary-directory -- *", "sort --temp -- *", "man -aM -- *", "gawk -v -- *",
    "less -Np -- *", "less --pattern -- *", "tree -aP -- *", "info --node -- *", "file -bm -- *",
    # it may be the value: a variant of the program, an option nobody knows, or a word the shell fills in
    "sort -y -- *", "sort -Q -- *", "sort --nothing -- *", "sort $X -- *", "sort [-]T -- *")] + [
    (command, "change") for command in ("sed -ne -- *", "sed --expression -- *", "sed -l -- *", "date -d -- *")] + [
    (command, "read") for command in (
        "sort -- *", "sort -n -- *", "sort -T x -- *", "sort --key=1 -- *", "sort -T -- -- *", "sort -t -- -- ?o x", "sort *.csv -- *.csv", "man -- *", "gawk -- *",
        "sed -e p -- *", "less -N -- *", "tree -L 2 -- *", "file -b -- *", "grep -e x -- *")]
RUNS = "'BEGIN{system(\"rm -rf d\")}'"
# (command, class): words after one that the shell can remove, multiply, or turn into an option
MOVED = [(f"awk {word} {RUNS}", "destroy") for word in (
    # it can become an option, also with another glob behind it, or a set whose content is an expansion
    "?*", "[!a]*", "[^a]*", "[!.]*", "?", "[$X]vx=1", "[$(echo -)]vx=1", "[`echo -`]vx=1", "[a${X}]vx=1", "[$X]*", "[$X", "[a$X",
    # it can be no word at all (nullglob, X=), before and after `--`, and so can the value of an option
    "[g]x", "x*.y", "[a-z]*", "-F: x*", "-- $X", "-- *", "-- ~", "-- [$X]", "-F $X :", "-F$X :", "-v x*.y", "{,}", "{,} {,}")] + [
    (f"{setter}; {wrap}awk {word} {RUNS}", "destroy") for setter, word, wrap in (  # a value that the command sets, also an empty or a split one
        ("X=", "$X", ""), ("X=' '", "$X", ""), ("X='a b'", "$X", ""), ("X='-F -v'", "$X a=1", ""), ("X=", "-- $X", ""), ("X=", "-F $X :", ""), ("X=", "-F$X :", ""),
        ("X=; Y=$X", "$Y", ""), ("X=", "$X", "sudo "), ("X=", "$X", "timeout 5 "))] + [
    (f"sed {words} f", "destroy") for words in (
        # text that looks like a file name and is a sed command
        "$X e", "$X 1e", "$X 1e/tmp/x.sh", "$X 1s/a/b/e", "$X e/tmp/x.sh", "$X e./x.sh", "$X 1e./x.sh", "$X 1ereboot", "$X 0~2e/tmp/x", "$X /a/e",
        "$X /a/Ie/tmp/x", "$X /a/s/b/c/e", "$X s.a.b.e", "$X sxaxbxe", "$X s_a_b_ge", "$X sa[a]aXae", "$X s/a/b/ew/tmp/x", "$X e$Y", "* 1e", "[-]n 1e",
        "-- $X '1e id'", "-n a* '1e id'", "?* '1e id'", "{,} '1e id'",
        # an expansion is unknown text, also next to the flags; a name counts for the command it would run
        "$X s/a/b/e$Y", "$X 1s/a/b/e${Y}", "$X s/a/b/ge$(x)", "$X s/a/b$Y/e", "$X /$Y/e", "$X ereboot", "$X /x/ereboot", "$X eshutdown")] + [
    ("X=; sed $X '1e id' f", "destroy"), ("sed $X r.env f", "secret"), ("sed $X r.env.local f", "secret"), ("sed $X /x/r.env f", "secret"),
    ("X=; sort -T $X -- *", "unknown"), ("X='a -T'; sort $X -- *", "unknown"), ("X=; sed -e $X -- *", "change"), ("sed $X s/a/b/$Y f", "unknown"),
    ("sed [$X]ni s/a/b/ f", "change"), ("sed -e$X -- *", "change"), ("sort -T$X -- *", "unknown"),
    ("sed $X w/tmp/out f", "unknown"), ("sed $X 1w/tmp/out f", "unknown"), ("sed $X r/tmp/out f", "unknown"), ("sed $X r/home/u/.env f", "secret"),
    ("sed $X w/home/u/.claude/claude-crew/x f", "locked"), ("sed $X 1w$HOME/.claude/claude-crew/x f", "locked"),
    # file names stay file names
    ("sed $X example.txt", "unknown"), ("sed $OPTS src/e.py", "unknown"), ("sed $X s/a/b/ error.log /tmp/example.txt", "unknown"),
    ("sed $X p src/server/re.py home node name.txt words.txt", "unknown"), ("sed -n \"${a}p\" state/test.py s.txt e2e/x.py e.py", "unknown"),
    ("sed \"$a\" \"$e\" \"$error\"", "unknown"), ("sed $X /etc/systemd/e.conf ./e.sh ../e/x ~/e.txt e*", "unknown"),
    ("sed $X 10s.txt 1st.csv 2024report.csv statue.txt", "unknown"),
    ("sed -i \"$EXPR\" README.md", "change"), ("sed $X $e.txt ${d}error.log $d/e.txt", "unknown"), ("X=; sed -n $X wzo f", "unknown"),
    ("sed -n p *.txt example.txt x.sh", "unknown"),  # as the script it would run `xample.txt` ("awk \"$p\" system.log e", "unknown"), ("sort ?*", "unknown"), ("sort [!.]*", "unknown"),
    # and so do ordinary globs after the program, and sets that hold no expansion and no sign
    ("sed -n p *.txt report.md x.sh", "read"), ("sed -n p ? f", "read"), ("sed 's/[0-9]*//' /tmp/x.txt", "read"), ("awk \"\" f", "read"),
    ("F=x.txt; awk '{print $1}' $F", "read"), ("F='a.txt b.txt'; awk '{print $1}' $F", "read"), ("D=/tmp; awk '{print}' $D/x.log e", "read"),
    ("E='s/a/b/'; sed \"$E\" f", "read"), (f"awk x{{,}} {RUNS}", "read"), (f"awk -F{{,}} : {RUNS}", "read"),  # two words; `:` is the program ("awk '{print $1*2}' f x=1 g", "read"),
    ("awk '{print}' *.log '{print}'", "read"), ("awk -- '{print $1}' *.log", "read"), ("sed -- s/a/b/ *.txt f.log", "read"),
    ("awk [a-z]* f", "read"), ("awk ['$']x f", "read"), ("awk [g]x f", "read"), (f"awk {{a,b}} {RUNS}", "read"), ("sort *.csv -- *.csv", "read")]
DECISIONS = {"read": (None, None, "allow"), "unknown": (None, None, "allow"), "change": ("deny", "ask", "allow"), "destroy": ("deny", "ask", "allow"),
             "secret": ("deny", "deny", "allow"), "locked": ("deny", "deny", "deny")}  # strict, ask, yolo


class OptionClassTests(base.GuardTestCase):
    def setUp(self):
        for name, value in (("_ENV", {"HOME": HOME, "PATH": "/usr/bin:/bin"}), ("_CWD", HOME + "/proj")):
            patch = mock.patch.object(guard, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_classes(self):
        for expected, commands in CLASSES.items():
            for command in commands:
                with self.subTest(command=command[:80], expected=expected):
                    self.assertEqual(guard.classify_bash(command), expected)

    def check_decisions(self, rows):
        for command, expected in rows:
            with self.subTest(command=command):
                cls = guard.classify_bash(command)
                self.assertEqual((cls, *(guard.decide(mode, cls) for mode in ("strict", "ask", "yolo"))), (expected, *DECISIONS[expected]))

    def test_a_double_dash_ends_the_options_only_where_it_is_no_value(self):
        self.check_decisions(DOUBLE_DASH)

    def test_words_after_one_that_can_move_them_are_scanned(self):
        self.check_decisions(MOVED)

    def test_a_script_before_its_option_depends_on_the_platform(self):
        for platform, column in (("darwin", 0), ("linux", 1), ("win32", 1)):
            posix = guard.stops_at_operand([], platform)
            for command, *classes in SCRIPT_BEFORE_ITS_OPTION:
                with self.subTest(command=command, platform=platform):
                    words = guard.shlex.split(command)
                    self.assertEqual(guard.options_class(words[0], words[1:], 0, posix), classes[column])

    def test_the_posix_switch_counts_on_every_platform(self):
        for prefix in ("POSIXLY_CORRECT=1 ", "env POSIXLY_CORRECT=1 ", "export POSIXLY_CORRECT=1; ", "POSIXLY_CORRECT=; export POSIXLY_CORRECT; "):
            with self.subTest(prefix=prefix):
                self.assertEqual(guard.classify_bash(prefix + "sed 'e rm -rf ~' -e p f"), "locked")
        with mock.patch.dict(guard._ENV, {"POSIXLY_CORRECT": "1"}):
            self.assertEqual(guard.classify_bash("sed 'e id' -e p f"), "destroy")

    def test_an_effect_without_a_rule_is_a_destroy(self):
        for value in ("x", None):
            self.assertEqual(guard.effect_class(options.Effect("new kind", "x", value, 0), guard.OPTION_FLOORS, 0), "destroy")

    def test_every_effect_of_a_text_has_a_floor(self):
        for scan, floors, text in ((options.awk_effects, guard.AWK_FLOORS, '@load "x"; {print > f; system(c); getline < f; x = ENVIRON[1]}'),
                                   (options.sed_effects, guard.SED_FLOORS, "e id\nw o\nr f\ns/a/b/e")):
            self.assertEqual({e.kind for e in scan(text)}, set(floors))

    def test_a_locked_write_names_the_file(self):
        guard._LOCKED_FILES.clear()
        guard.classify_bash("less -o ~/.claude/claude-crew/mode.json f")
        self.assertTrue(any(name.endswith("claude-crew/mode.json") for name in guard._LOCKED_FILES))

    def test_long_inputs_stay_fast(self):
        for head, unit, tail in (("awk 'BEGIN{", 'system("a%d");', "}'"), ("sed '", "s/[/]/%d/e;", "' f"), ("awk '", '"a%d"|getline;', "'"), ("sort ", "?%d ", "f"),
                                 ("sort ", "[%d]* ", "f"), ("sort ", "-o%d ", "f"), ("less ", "'+!a%d' ", "f"), ("sed ", "-e 'e a%d' ", "f"),
                                 ("sed ", "[-]%d ", "f"), ("sed ", "[-]e'e a%d' ", "f"), ("awk ", "$X '{print %d}' ", "f"), ("sed ", "[[:%d:[.", " f"),
                                 ("sed $X ", "1s%d", " f"), ("sed $X ", "%dsaXa/", " f"), ("sed $X ", "/a[%d", " f"), ("sed $X ", "s_[a]_%d_ge ", "f"),
                                 ("awk ", "[$X%d", " f"), ("awk ", "[a%d$X ", "f"), ("sed $X ", "error%d.log ", ""),
                                 ("sed $X ", "e$Y%d", " f"), ("X=; sed ", "$X %d ", "f"), ("sed ", "{,} %d ", " f")):
            commands = []
            for wanted in (15_000, 60_000):
                parts, size = [], 0
                while size < wanted:
                    parts.append(unit % len(parts))
                    size += len(parts[-1])
                commands.append(head + "".join(parts) + tail)
            with self.subTest(command=commands[0][:40]):
                self.check_linear(*commands)


if __name__ == "__main__":
    unittest.main()
