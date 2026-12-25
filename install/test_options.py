"""Tests for guard_options.py: what options, awk programs, and sed scripts do, read without running anything.

Run: python3 -m unittest discover -s install -p 'test_options.py'

The rows call the module directly. Three classes compare it with the programs installed here: their --help lists, the files
they write in an empty scratch folder, and how they compile a text (`mawk -W dump` and `sed --sandbox` run nothing). Programs
that are missing, or are another implementation, are skipped. Python 3.8+, standard library only.
"""
import json
import random
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import test_guard as base

guard = base.guard
options = sys.modules["guard_options"]  # loaded by the guard, from its own folder
BLOCK = json.loads(guard.CATALOG_PATH.read_text(encoding="utf-8"))["options"]
SPECS = options.compile_specs(BLOCK)
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-options"
TEXT_READERS = {"sed": options.sed_effects, "awk": options.awk_effects, "gawk": options.awk_effects, "mawk": options.awk_effects}


def effects(command: str) -> list:
    """[(kind, value)] of a command line, with what its awk or sed text does in place of the text itself."""
    words = shlex.split(command)
    size = 2 if words[0] == "git" else 1
    program = " ".join(words[:size])
    reading = options.read_options(SPECS[program], words[size:])
    found = [(e.kind, e.value) for e in reading.effects if e.kind not in ("program", "posix_program", "name")]
    texts = options.program_texts(reading) + [e.value for e in reading.effects if e.kind == "posix_program"]
    names = [e.value for e in reading.effects if e.kind == "name" and TEXT_READERS[program] is options.sed_effects]
    return found + [(e.kind, e.value) for text in texts for e in TEXT_READERS[program](text)] + [
        (e.kind, e.value) for name in names for e in options.name_effects(name)[0]]


DOES = [  # (command, an effect it must report)
    # clusters, attached and separate values
    ("sort -uo/tmp/x f", ("write", "/tmp/x")), ("sort -no./x f", ("write", "./x")), ("sort -no x f", ("write", "x")), ("sort f -o x", ("write", "x")),
    ("sort -y -o x f", ("write", "x")), ("tree -ao x", ("write", "x")), ("tree -Lo 2 x", ("write", "x")), ("tree -L2o x", ("write", "x")),
    ("tree -R -L 1", ("write", None)),
    ("man -aPid ls", ("exec", "id")), ("man -Hid ls", ("exec", "id")), ("file -C -m x", ("write", None)),
    ("date -s 2020-01-01", ("change", "2020-01-01")),
    # `--` as a value, and after an option that takes one only in some variants
    ("gawk -v -- -f p.awk", ("code", "p.awk")), ("sort -t -- -o x f", ("write", "x")), ("awk -l -- '-1{system(\"id\")}'", ("exec", "id")),
    ("sed -l -- -n 'e id' f", ("exec", "id")),
    ("awk -l x -f p.awk", ("code", "p.awk")), ("xxd --p -c8 -E f -i", ("write", "-i")),
    # abbreviated long options, exact and ambiguous
    ("sort --outp x f", ("write", "x")), ("sort --comp=id f", ("exec", "id")), ("info --drib=x bash", ("write", "x")),
    ("gawk --p f", ("write", None)), ("gawk --prof f", ("write", None)),
    ("gawk --profile=/tmp/x f", ("write", "/tmp/x")), ("gawk --dump f", ("write", None)), ("gawk --dump-variables=/tmp/x f", ("write", "/tmp/x")),
    ("gawk --pre=/tmp/x f", ("write", "/tmp/x")),
    ("gawk --debug=x f", ("code", "x")), ("sed --in-pl s/a/b/ f", ("change", None)), ("sed --fil=x f", ("code", "x")),
    ("git commit --mess=text", ("message", "text")),
    # gawk's file-writing options, in clusters too
    ("gawk -of./p.awk", ("write", "f./p.awk")), ("gawk -p/tmp/x f", ("write", "/tmp/x")), ("gawk -d/tmp/x f", ("write", "/tmp/x")),
    ("gawk -bo/tmp/x f", ("write", "/tmp/x")), ("gawk -D f", ("code", None)),
    # unknown options, and words that can be any option
    ("sort -Qo x f", ("unknown", None)), ("sort -Qo x f", ("write", "x")), ("sort --nothing f", ("unknown", None)),
    ("sort -[o] x f", ("write", None)), ("sort -? x f", ("write", None)),
    ("sort --*=x f", ("write", None)), ("sort '-u$X' x f", ("write", None)), ("sed -[l] 5 'e id' f", ("exec", "id")),
    # operands
    ("uniq f x", ("write", "x")), ("uniq -f 1 f x", ("write", "x")), ("xxd f x", ("write", "x")), ("xxd -ps -c 8 f x", ("write", "x")),
    ("hostname x", ("change", "x")), ("date 010100002020", ("unknown", "010100002020")),
    # less: `$` ends a value, letters go on after a number, `+` is a command
    ("less -o x f", ("write", "x")), ("less -Nox f", ("write", "x")), ("less '-Pa$-ox' f", ("write", "x")), ("less -b20ox f", ("write", "x")),
    ("less -N--log-file=x f", ("write", "x")), ("less --window=5ox f", ("write", "x")),
    ("less --LOG-F=x f", ("write", "x")), ("less -+Nox f", ("write", "x")), ("less '+!id' f", ("keys", "!id")),
    ("less '-N+!id' f", ("keys", "!id")), ("less -k x f", ("code", "x")),
    # which word is the program: awk variants skip options they do not know, sed's -l takes a value only in GNU sed
    ("awk -l 'BEGIN{system(\"id\")}'", ("exec", "id")), ("awk -sf 'BEGIN{system(\"id\")}'", ("exec", "id")),
    ("mawk -W i 'BEGIN{system(\"id\")}'", ("exec", "id")), ("gawk -W source 'BEGIN{system(\"id\")}'", ("exec", "id")),
    ("gawk -W source='BEGIN{system(\"id\")}'", ("exec", "id")), ("gawk -f lib.awk -e 'BEGIN{system(\"id\")}'", ("exec", "id")),
    ("sed -l 5 'e id' f", ("exec", "id")), ("sed 'e id' -e p f", ("exec", "id")), ("sed 'w x' -e p", ("write", "x")), ("sed -n 'w x' --expr=p f", ("write", "x")),
    ("awk 'BEGIN{system(\"id\")}' -f x", ("exec", "id")), ("gawk 'BEGIN{system(\"id\")}' -e 1 f", ("exec", "id")),
    ("sed --exp='1e id' f", ("exec", "id")), ("sed --exp '1e rm -rf ~' f", ("exec", "rm -rf ~")), ("sed -ne '1e id' f", ("exec", "id")),
    ("sed -nl -e -e 'e id' f", ("exec", "id")),
    # an option that only some variants know does not make the first operand a file
    ("awk -e 1 'BEGIN{system(\"id\")}' f", ("exec", "id")), ("awk -E x 'BEGIN{system(\"id\")}'", ("exec", "id")),
    ("awk -sfx 'BEGIN{system(\"id\")}'", ("exec", "id")), ("mawk -W file 'BEGIN{system(\"id\")}'", ("exec", "id")),
    ("gawk -i inplace '{print > \"x\"}' f", ("write", "x")), ("mawk -W source -vx=1 'BEGIN{system(\"id\")}'", ("exec", "id")),
    # bash builtins that run a value
    ("mapfile -tC id -c 1 a", ("exec", "id")), ("compgen -abC id x", ("exec", "id")), ("compgen -W '$(id)'", ("words", "$(id)")),
    # prose
    ("git commit -am 'a b'", ("message", "a b")), ("git commit -qm'a b' --amend", ("message", "a b")),
    ("git tag -a v1 -m 'a b'", ("message", "a b")), ("git merge --no-ff -m 'a b' c", ("message", "a b")),
    ("git notes --ref x add -m 'a b'", ("message", "a b")),
]
NOTHING = [  # everyday commands without an effect
    "sort -k1,2 -t: f", "sort -k1o f", "sort -to f", "sort -T -ox f", "sort -- -ox", "sort -rn -k 2 f", "sort -u a b", "sort --key=2 --reverse f",
    "man ls", "man -k x", "man 3 printf", "man -s 3 -a x",
    "awk '{print $1}' f", "awk -F: '{print $1}' /etc/passwd", "awk -F '|' '{print $2}' f", "awk -v n=5 '$3 > n' f", "awk 'NR>1' OFS=, f",
    "awk '{print}' system.log", "awk '{print}' a.txt system.log ENVIRON", "mapfile -t rows", "readarray -n 5 rows", "compgen -A function x",
    "sed -e p f", "sed -e p words.txt example.txt", "sed -n --expression=p words.txt", "sed f -e p", "sed src/app.py -n -e p",
    "sed -n 1,80p f", "sed -e s/a/b/ -e s/c/d/ f", "sed -E 's/(a)/\\1/g' f", "sed -n '/a/,/b/p' f",
    "less f", "less -R -N f", "less +G f", "less +F f", "less '+/some text' f", "less -FRX f", "less -p word f", "uniq -c f", "uniq -cd",
    "uniq -f 1 f", "uniq --count f", "tree -L 2 -a .", "tree -aI '*.pyc' src", "tree -P '*.py' .",
    "xxd f", "xxd -l 64 f", "xxd -c 8 -g1 f", "date", "date +%s", "date -u '+%Y %m'", "date -d yesterday +%F", "date -Iseconds", "date -r f +%F",
    "date --iso-8601=seconds", "hostname", "hostname -f", "hostname -I", "info bash", "info -f x -n Top",
    "file -b --mime-type f", "file -m x f", "git commit -F f", "git commit --amend --no-edit", "git tag -l 'v*'", "git merge --no-ff b",
]

AWK_DOES = [
    ('{print > $1}', ("write", None)), ('{print $1 > "o"}', ("write", "o")), ('{print>"o"}', ("write", "o")),
    ('{printf("%s", a) >> "o" ".txt"}', ("write", "o.txt")), ('{print (a)(b) > f}', ("write", None)),
    ('{print a,\n b > "o"}', ("write", "o")), ('{print a, # note\n b > "o"}', ("write", "o")), ('{print a \\\n > "o"}', ("write", "o")),
    ('{print a ||\n b > "o"}', ("write", "o")), ('{print a[1] > "o"}', ("write", "o")),
    ('{print a,\n\n b > "o"}', ("write", "o")), ('{print a, # x\n # y\n b > "o"}', ("write", "o")), ('{print a &&\n\n # y\n\n b > "o"}', ("write", "o")),
    ('{print a ||\n \\\n\n b | "id"}', ("exec", "id")), ('{print > ("o" ".txt")}', ("write", "o.txt")), ('BEGIN{system(("id"))}', ("exec", "id")),
    ('BEGIN{("id") | getline}', ("exec", "id")),
    ('{print /a>b/ > "o"}', ("write", "o")), ('{print a / 2 > "o"}', ("write", "o")), ('{ if (x) print; else print y > "o" }', ("write", "o")),
    ('{print | "sort"}', ("exec", "sort")), ('{print | c}', ("exec", None)), ('BEGIN{"id" | getline x}', ("exec", "id")),
    ('BEGIN{while (("id" | getline x) > 0) n++}', ("exec", "id")), ('BEGIN{c |& getline}', ("exec", None)),
    ('BEGIN{"echo " "id" | getline}', ("exec", "id")), ('BEGIN{"echo " "id" | getline}', ("exec", "echo id")),
    ('BEGIN{system("rm -rf ~")}', ("exec", "rm -rf ~")), ('BEGIN{system ("rm -rf ~/" x)}', ("exec", "rm -rf ~/")),
    ('BEGIN{system\\\n("id")}', ("exec", "id")), ('BEGIN{system("a \\"b\\"")}', ("exec", 'a "b"')), ('BEGIN{system("\\151d")}', ("exec", None)),
    ('{system}', ("exec", None)), ('/x/ {system; next}', ("exec", None)),  # the awk of macOS runs $0
    ('BEGIN{system(c)}', ("exec", None)), ('BEGIN{0xasystem("id")}', ("exec", "id")),
    ('BEGIN{f="system"; @f("id")}', ("exec", None)), ('BEGIN{@ f ("id")}', ("exec", None)), ('@include "x"\n{print}', ("code", "x")),
    ('@load "x"', ("code", "x")), ('BEGIN{while ((getline l < "o") > 0) n++}', ("read", "o")),
    ('BEGIN{for (k in ENVIRON) print k}', ("secret", None)), ('BEGIN{x = SYMTAB["a"]}', ("secret", None)),
    # `/` as a division or a regular expression, where a wrong guess would hide the rest in a string
    ('{ if (x) /"/; print > "o" }', ("write", "o")), ('{ n = a / b; m = "/"; system("id") }', ("exec", "id")),
    ('{ x = a[1] / 2; y = "/"; system("id") }', ("exec", "id")), ('/[/"]/ {system("id")}', ("exec", "id")),
    ('/[/]/ {system("id")} #"', ("exec", "id")), ('{ n = x++ / 2; s = "/"; system("id") }', ("exec", "id")),
    ('{ print length /"/; system("id") } #"', ("exec", "id")), ('/\\//{system("id")}', ("exec", "id")), ('# it\'s "\n{system("id")}', ("exec", "id")),
]
AWK_NOTHING = ['{print ($1 > 5)}', '$3 > 100', '{ if ($1 > 5) print }', '{print a; b = c > d}', '{print a\n c > d}', '{print a\n\n c > d}', '{print a, b\n # x\n c > d}',
    '{print a[(b > c)]}', '/a|b/',
    '/system(/', '{print "a > b | c"}', '{print "system(1)"}', '# system("id") | x\n{print}',
               '{sum += $1 / 2} END {print sum / NR}', '{ x = a >= b }', '{print a || b}', '/var/log/f', '{print "system"}', '{systems = 1}', '/system|ENVIRON/', '{gsub(/>/, ""); print}',
                   'BEGIN{printf "%d\\n", 1 / 2}', '', '"', '/', '(', '@']

AWK_PARTIAL = [  # the visible part, and whether awk joins something unseen to it
    ('BEGIN{system("rm " x)}', "rm ", True), ('BEGIN{system("rm x")}', "rm x", False), ('BEGIN{system("rm" " x")}', "rm x", False),
    ('BEGIN{system(("rm ") x)}', "rm ", True), ('BEGIN{system("rm " (x))}', "rm ", True), ('BEGIN{system("rm " substr(x, 1))}', "rm ", True),
    ('BEGIN{system("rm " "\\151")}', None, False), ('BEGIN{system(x "rm ")}', None, False), ('{print | "sh " f}', "sh ", True),
    ('{print | "sh"}', "sh", False), ('{print | "sh"; x}', "sh", False), ('{print | "sh" # c\n}', "sh", False), ('print | "sh"', "sh", False),
    ('{print > "a" $1}', "a", True), ('{print > "a"\n}', "a", False), ('{print > ("a" $1)}', "a", True), ('{print > ("a") $1}', "a", True),
    ('{print > "a" 1 "b"}', "a", True), ('{print > $1 "a"}', None, False), ('BEGIN{x "id" | getline}', "id", True),
    ('BEGIN{(x "id") | getline}', "id", True), ('BEGIN{"id" | getline}', "id", False), ('BEGIN{y = "id" | getline x}', "id", False),
    ('BEGIN{while (("id" | getline x) > 0) n++}', "id", False), ('{getline x < "a" $1}', "a", True), ('{getline x < "a"}', "a", False),
]

SED_DOES = [
    ("s/[/]/e", ("exec", "]")),  # for a sed that ends the expression at a delimiter inside [...]
    ("e id", ("exec", "id")), ("1e rm -rf ~", ("exec", "rm -rf ~")), ("$!{e id\n}", ("exec", "id")), ("/x/Ie id", ("exec", "id")),
    ("/x/I,/y/M!e id", ("exec", "id")), ("\\,x\\,,e id", ("exec", "id")), ("0~3e id", ("exec", "id")), ("e", ("exec", None)),
    ("e r\\m x", ("exec", None)), ("s/a/&/e", ("exec", None)), ("s/a/\\1/e", ("exec", None)), ("s/a/x\\/y/e", ("exec", "x/y")),
    ("s/a//e", ("exec", None)), ("s/a/b/e", ("exec", "b")), ("s/a/b/2pe", ("exec", "b")), ("s/a/b/ e", ("exec", "b")),
    ("s|a|b|e;p", ("exec", "b")), ("s/[/]/x/e", ("exec", "x")), ("s/[]/]/x/e", ("exec", "x")), ("s/[[:a:]/]/x/e", ("exec", "x")),
    ("s/[a[.].]/]/x/e", ("exec", "x")), ("s/[/]x/e/e", ("exec", "e")), ("/[/]/e id", ("exec", "id")), ("w o", ("write", "o")),
    ("wo", ("write", "o")), ("s/a/b/gw o", ("write", "o")), ("1W o", ("write", "o")), ("r o", ("read", "o")),
    ("a\\\ns/x\ne id", ("exec", "id")), ("a foo\ne id", ("exec", "id")), ("i\\\n\ne id", ("exec", "id")), (":a;e id", ("exec", "id")),
    # a label ends at `;` in GNU sed and at the end of the line in BSD sed: both readings count, with those of [...]
    (":x;a\\\nw o", ("write", "o")), ("bx;a\\\ne id", ("exec", "id")), ("/a/{tx};i\\\nw o", ("write", "o")), (":x;s/[/]/a\\\nw o", ("write", "o")),
    ("ba;e id", ("exec", "id")), ("# s/x\ne id", ("exec", "id")), ("y/a/b/;e id", ("exec", "id")), ("{p};e id", ("exec", "id")),
]
SED_NOTHING = ["p", "1,80p", "$d", "s/a/b/g", "s/e/w/", "/e/d", "/w x/p", "a e id", "a\\\ne id", "a foo\\\ne id", "# e id", "p;# w o", "y/ew/we/",
    "s/[^/]*$//", "s/[^/]*$/example/", "s/a/\\/e/", ":e;N;$!be;s/\\n/ /g", "be", "te", "/start/,/end/{s/x/e/;p}", "s,/e,/w,", "", "s", "/", "\\", "["]


class ReadingTests(unittest.TestCase):
    def assert_rows(self, rows, read):
        for text, expected in rows:
            with self.subTest(text=text, expected=expected):
                self.assertIn(expected, read(text))

    def assert_nothing(self, texts, read):
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual([e for e in read(text) if e[0] != "message"], [])

    def test_options_with_an_effect_are_found_with_their_value(self):
        self.assert_rows(DOES, effects)

    def test_everyday_options_have_no_effect(self):
        self.assert_nothing(NOTHING, effects)

    def test_awk_programs(self):
        def read(text):
            return [(e.kind, e.value) for e in options.awk_effects(text)]
        self.assert_rows(AWK_DOES, read)
        self.assert_nothing(AWK_NOTHING, read)

    def test_a_literal_joined_to_something_else_is_partial(self):
        for text, value, partial in AWK_PARTIAL:
            with self.subTest(text=text):
                found = options.awk_effects(text)[0]
                self.assertEqual((found.value, found.partial), (value, partial))

    def test_sed_scripts(self):
        def read(text):
            return [(e.kind, e.value) for e in options.sed_effects(text)]
        self.assert_rows(SED_DOES, read)
        self.assert_nothing(SED_NOTHING, read)

    def test_a_file_name_is_read_as_one_sed_command(self):
        for word, found, sure in (
                ("1e", ("exec", None), True), ("e/tmp/x", ("exec", "/tmp/x"), True), ("e", ("exec", None), True), ("error.log", ("exec", "rror.log"), False),
                ("/tmp/example.txt", ("exec", "xample.txt"), False), ("0~2w/tmp/o", ("write", "/tmp/o"), True), ("r.env", ("read", ".env"), False),
                ("s.a.b.e", ("exec", "b"), True), ("1s/a/b/e$Y", ("exec", "b"), True), ("sxaxbxew", ("exec", "b"), True)):
            with self.subTest(word=word):
                effects_found, is_sure = options.name_effects(word)
                self.assertEqual(([(e.kind, e.value) for e in effects_found][:1], is_sure), ([found], sure))
        for word in ("src/e.py", "state/test.py", "settee", "s", "1s", "home", "node", "LICENSE.md", "$e", "${n}e", "$Y/e", "~/e.txt", "./e.sh", "../e", ""):
            with self.subTest(word=word):
                self.assertEqual(options.name_effects(word)[0], [])

    def test_an_option_value_is_never_an_effect_of_its_own(self):
        for command in ("sort -t -o x", "sort -k -o x", "git commit -F -m x", "tree -P -o x", "date -d -s x", "xxd -n -o f"):
            with self.subTest(command=command):
                self.assertFalse({kind for kind, _ in effects(command)} & {"write", "message", "change"})

    def test_the_index_names_the_word_that_holds_the_value(self):
        for args, index in ((["-a", "-m", "text"], 2), (["-amtext"], 0), (["--message=text"], 0), (["f", "--message", "text"], 2)):
            with self.subTest(args=args):
                found = options.read_options(SPECS["git commit"], args).effects
                self.assertEqual([(e.kind, e.value, e.index) for e in found], [("message", "text", index)])

    def test_operands(self):
        for program, args, operands in (("sort", ["-k", "1", "a", "--", "-o"], [(2, "a"), (4, "-o")]), ("uniq", ["-", "-c"], [(0, "-")]),
            ("awk", ["-F", ":", "p", "-f", "x"], [(2, "p"), (3, "-f"), (4, "x")]), ("sort", [], [])):
            with self.subTest(program=program, args=args):
                self.assertEqual(options.read_options(SPECS[program], args).operands, operands)

    def test_sed_expressions_are_read_together(self):
        self.assertNotIn(("exec", "id"), effects("sed -e 'a\\' -e 'e id' f"))  # the second is the text of the first
        self.assertIn(("exec", "id"), effects("sed -e 'a\\' -e x -e 'e id' f"))

    def test_a_quoted_dollar_as_the_lexer_passes_it(self):
        dollar = guard.SQ_DOLLAR
        self.assertEqual([e.kind for e in options.awk_effects("{print > " + dollar + "1}")], ["write"])
        self.assertEqual(options.awk_effects("{print " + dollar + "1 / 2}"), [])
        self.assertEqual([e.value for e in options.sed_effects(dollar + "!{e id\n}")], ["id"])
        found = options.read_options(SPECS["less"], ["-Pa" + dollar + "-ox"]).effects
        self.assertEqual([(e.kind, e.value) for e in found], [("write", "x")])

    def test_a_value_or_option_at_the_very_end(self):
        for program in SPECS:
            for word in ("-", "--", "-o", "-W", "-m", "--o", "--output", "-*", "+", "--=", "-é", ""):
                with self.subTest(program=program, word=word):
                    options.read_options(SPECS[program], [word])


class SpecificationTests(unittest.TestCase):
    KINDS = {"script", ""} | set(guard.OPTION_FLOORS)  # a kind without a floor would be refused

    def test_every_effect_names_a_listed_option_and_a_known_kind(self):
        for program, spec in SPECS.items():
            with self.subTest(program=program):
                self.assertLessEqual(set(spec.effects) | spec.script_by, set(spec.short) | set(spec.long))
                self.assertLessEqual(set(spec.effects.values()) | set(spec.operands), self.KINDS)
                self.assertLessEqual(set(spec.short.values()) | set(spec.long.values()), {"", ":", "::", "#", "?", ";", "=", "=?"})

    def test_every_awk_name_has_the_awk_specification(self):
        self.assertLessEqual(guard.AWKS, set(SPECS))

    def test_no_program_is_listed_twice(self):
        names = [name for raw in BLOCK.values() for name in raw["programs"]]
        self.assertEqual(len(names), len(set(names)))


class LinearTimeTests(unittest.TestCase):
    SIZE, SECONDS = 190_000, 5.0

    def assert_fast(self, read, label):
        started = time.process_time()
        read()
        self.assertLess(time.process_time() - started, self.SECONDS, label)

    def test_long_texts(self):
        for scan, units in ((options.awk_effects, ["/", "\\/", "/[\\]/ ", "/[/]", "x++ / 2 ", "[[:", '"a" ', "print a > b\n", 'system("a");',
                                             "print >(", ",\n\n", '|"a"']),
            (options.sed_effects, ["s/[", "s/[[:", "[[.", "s/a/b/;", "s/[/]/b/;", "\\", "a\\\n", "s/[/]/b/;s/a/b/e;"])):
            for unit in units:
                for start in ("/x++ / 1 ", "{x++ / 1}\n"):
                    self.assert_fast(lambda: scan(start + unit * (self.SIZE // len(unit))), start + unit)

    def test_long_option_lists(self):
        for program in ("awk", "less", "sed", "sort"):
            for unit in ("-", "-l ", "-* ", "-W a ", "--a ", "-l -- ", "x ", "-b--b=$"):
                args = (unit * (self.SIZE // len(unit))).split(" ")
                self.assert_fast(lambda: options.read_options(SPECS[program], args), (program, unit))


# ---------------------------------------------------------------- the programs installed here

def run(argv, folder=None):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=folder, timeout=20,
                          env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "TERM": "dumb"}, errors="replace")


def implementation(program: str, known: str):
    """The path of a program whose --version (mawk: -W version) says it is the implementation the row is about, or None."""
    path = shutil.which(program)
    if path is None:
        return None
    said = run([path] + (["-W", "version"] if program == "mawk" else ["--version"])).stdout
    return path if re.search(known, said) else None


class HelpTests(unittest.TestCase):
    """Every option that a program's own --help lists is in its specification."""
    PROGRAMS = {"sort": "coreutils", "uniq": "coreutils", "date": "coreutils", "sed": "GNU sed", "man": r"^man 2\.", "less": "^less",
        "tree": "^tree", "info": "texinfo", "file": r"^file-5", "hostname": "^hostname 3", "mawk": "^mawk"}
    LETTER = re.compile(r"(?<![\w\[/-])-([A-Za-z0-9#~\"])(?![A-Za-z0-9-])")
    NAME = re.compile(r"--(?:\[no-\])?([A-Za-z][\w-]*)")

    def assert_listed(self, program, text):
        lines = [re.split(r"\s{2,}(?=[A-Za-z(])", line.strip())[0] for line in re.sub(".\x08", "", text).splitlines() if re.match(r"\s*-", line)]
        letters, names = ({found for line in lines for found in pattern.findall(line)} for pattern in (self.LETTER, self.NAME))
        self.assertGreater(len(letters | names), 3, f"{program}: no options found in its help")
        self.assertEqual((letters - set(SPECS[program].short), {name.lower() for name in names} - set(SPECS[program].long)), (set(), set()))

    def test_help_lists(self):
        for program, known in self.PROGRAMS.items():
            path = implementation(program, known)
            if path is not None:
                with self.subTest(program=program):
                    self.assert_listed(program, run([path, "--help"]).stdout)

    def test_git_and_xxd_help_lists(self):
        for program, argv in (("git commit", ["git", "commit", "-h"]), ("git tag", ["git", "tag", "-h"]), ("git merge", ["git", "merge", "-h"]),
            ("git notes", ["git", "notes", "add", "-h"]), ("xxd", ["xxd", "-h"])):
            if shutil.which(argv[0]):
                with self.subTest(program=program):
                    self.assert_listed(program, run(argv).stdout)


class RealProgramTests(unittest.TestCase):
    """Random harmless words: a file the program wrote, or a program text it ran, must be in the reading."""
    ROWS = 120
    FIXTURES = {"f": "b 1\na 2\n", "sf": "w xS\n", "pf": 'BEGIN{print "Zpf"}\n'}
    WORDS = {
        "sort": "-o x1 x2 -ox3 -uo -nox4 -k1 -k 1 -t : -to -- f --output=x5 --outp --o=x6 -y -T . -u --key=1 --key - --sort general -c --batch -s".split(),
        "sed": ["-n", "-e", "p", "w x1", "w x2", "-l", "5", "-l5", "f", "--", "-ne", "-nl", "--expr", "--expr=w x3", "-ew x4", "--line-length",
            "--quiet", "-nlu", "-new x5", "-", "-f", "sf", "-nf", "--fil", "--file=sf"],
        "mawk": ['BEGIN{print "Z1"}', 'BEGIN{print "Z2"}', "-F", "-F:", "-v", "-vx=1", "x=1", "--", "-W", "i", "-Wi", "posix", "f", "exec",
            "random=1", "source", "-f", "pf", "-fpf", "--interactive", "-Wexec", "--exec"],
        "uniq": "f x1 x2 -c -d -f 1 -s -w -w2 -- - --skip-f --skip-f=1 --group -u -cd -cf -1".split(),
    }

    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=str(SCRATCH)))
        self.addCleanup(shutil.rmtree, str(self.root), True)

    def done_by(self, path, program, args) -> set:
        folder = Path(tempfile.mkdtemp(dir=str(self.root)))
        for name, text in self.FIXTURES.items():
            (folder / name).write_text(text, encoding="utf-8")
        said = run([path, *args], str(folder)).stdout
        return set(re.findall(r"^Z\w+", said, re.M)) if program == "mawk" else {p.name for p in folder.iterdir()} - set(self.FIXTURES)

    @staticmethod
    def read_as(program, args) -> set:
        reading = options.read_options(SPECS[program], args)
        texts = options.program_texts(reading)
        texts += [RealProgramTests.FIXTURES[e.value] for e in reading.effects if e.kind == "code" and e.value in RealProgramTests.FIXTURES]
        if program == "mawk":
            return set(re.findall(r"Z\w+", "\n".join(texts)))
        return {e.value for text in texts for e in options.sed_effects(text)} | {e.value for e in reading.effects if e.kind == "write"}

    def test_every_real_effect_is_in_the_reading(self):
        rng, seen = random.Random(4), 0
        for program, known in (("sort", "coreutils"), ("sed", "GNU sed"), ("mawk", "^mawk"), ("uniq", "coreutils")):
            path = implementation(program, known)
            for _ in range(self.ROWS if path else 0):
                args = [rng.choice(self.WORDS[program]) for _ in range(rng.randint(1, 6))]
                real = self.done_by(path, program, args)
                seen += bool(real)
                with self.subTest(program=program, args=args):
                    self.assertLessEqual(real, self.read_as(program, args))
        if shutil.which("mawk") and implementation("sed", "GNU sed"):
            self.assertGreater(seen, 20, "hardly any row had an effect, so this test shows nothing")


class CompiledTextTests(unittest.TestCase):
    """mawk and GNU sed compile random texts and say what is in them, without running them."""
    ROWS = 300
    AWK_BITS = ['print', 'getline', 'length', 'system("zz")', 'x', '$1', '1', '"a"', '"b/c"', '/a/',
        '/["/]/', '/a>b/', '/', '/', '>', '>>', '<', '|', '||', '++', '-', ',', '(', ')', ';', '\n', '\\\n', '# "\n', 'a[1]', 'exit ',
            '"zz" | getline', '(x > y)', '/ 2 /']
    AWK_FRAMES = ['{ print @ > "f" }', '{ x = @ ; print > "f" }', '{ print x, @ | "zz" }', '{ y = @ ; system("zz") }', '{ print (@) }', '@ { print }']
    SED_BITS = ["e zz", "w x", "r x", "p", "s/a/b/", "s/a/b/e", "s/a/b/w x", "s/[/]/e/", "s/[^/]*/w/", "s|/|e|", "y/e/w/", "/x/I", "/[/]/", "\\|e|",
        "1,3", "!", "{", "}", ";", "\n", "# e zz", "a foo", "a\\\nfoo",
            "a e zz\\", ":a", "ba", "s/a\\/e/w/", "s/[]/e]/x/", "s/[a[.].]/]/b/", "s/[\\]/e/", "s/x/[/"]

    def test_awk(self):
        path = implementation("mawk", "^mawk")
        if path is None:
            self.skipTest("mawk is not installed")
        rng, compiled = random.Random(4), 0
        for _ in range(self.ROWS):
            text = rng.choice(self.AWK_FRAMES).replace("@", " ".join(rng.choice(self.AWK_BITS) for _ in range(rng.randint(1, 4))))
            done = run([path, "-W", "dump", "--", text])
            if done.returncode == 0:
                compiled += 1
                code = re.sub(r"\n\d+ \.\s*", ";", done.stdout).replace("\t", " ")
                real = {kind for kind, sign in (("exec", r";system\b|pushint -4;getline|pushint -3;print"), ("read", "pushint -5;getline"),
                    ("write", "pushint -[12];print")) if re.search(sign, code)}
                with self.subTest(text=text):
                    self.assertLessEqual(real, {e.kind for e in options.awk_effects(text)})
        self.assertGreater(compiled, 30)

    def test_sed(self):
        path = implementation("sed", r"GNU sed\) (4\.[89]|[5-9])")
        if path is None:
            self.skipTest("GNU sed 4.8 or later is not installed")
        rng, refused = random.Random(4), 0
        for _ in range(self.ROWS):
            text = "".join(rng.choice(self.SED_BITS) + rng.choice(["", ";", "\n", " "]) for _ in range(rng.randint(1, 4)))
            if "e/r/w commands disabled" in run([path, "--sandbox", "-n", "-e", text, "/dev/null"]).stdout:
                refused += 1
                with self.subTest(text=text):
                    self.assertNotEqual(options.sed_effects(text), [])
        self.assertGreater(refused, 30)


if __name__ == "__main__":
    unittest.main()
