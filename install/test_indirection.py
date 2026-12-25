"""Tests for crew-guard's generic rules on indirection, which fail closed.

A parameter expansion can run or assign to something the guard cannot name, so these are a destroy in any command:
- indirection: bash `${!ref}`, zsh `${(P)ref}`, and the flags that expand a value as shell text (zsh `(e)`, bash `${x@P}`);
- an assignment inside an expansion (`${n=v}`, `${n:=v}`, `${n::=v}`) whose parameter is not a plain identifier
  (`${$x:=1}`, `${${n}:=1}`, `${1:=x}`) or is a command table;
- typeset, declare, or local with -n in any cluster, and `nameref`.
Near misses stay as they were: `${!prefix*}` and `${!array[@]}` only list names and keys, `${FOO:=default}` assigns a
plain name, and single-quoted text is never an expansion.

Run: python3 -m unittest discover -s install -p 'test_indirection.py'

Every row runs as its own subTest. Python 3.8+, standard library only.
"""
import time
import unittest

import test_guard as base
import guard_lexer  # registered in sys.modules by the guard that test_guard loads

guard = base.guard

DESTROY = [
    # bash indirection, in every place the shell expands
    "echo ${!ref}", "x=${!n}", "x=\"${!n}\"", ": ${!n:=rm}", "${!ref:=x}", "echo \"${!ref}\"", "echo ${!arr[0]}", "echo ${!arr}",
    "echo ${!n-default}", "echo ${!n:-x}", "echo ${!n}x", "echo a${!n}b", "echo \"a${!n}b\"", "echo ${x:-${!n}}", "echo ${x:-${y:-${!n}}}",
    "printf '%s' \"${!n}\"", "ls ${!d}", "cat <<EOF\n${!n}\nEOF", "cat <<-EOF\n\t${!n}\nEOF", "eval 'echo ${!n}'",
    "bash -c 'echo ${!n}'", "zsh -c \"echo \\${!n}\"", "echo $(echo ${!n})", "echo `echo ${!n}`", "sudo echo ${!n}", "FOO=${!n} true",
    "echo ${!arr[@]:1}", "echo ${!prefix*}x:${!n}", "if true; then echo ${!n}; fi", "for i in ${!n}; do :; done",
    # zsh (P) and expanding flags
    "echo ${(P)n}", "echo ${(P)n[1]}", ": ${(P)n:=rm}", ": ${(P)n::=rm}", "echo ${(PU)n}", "echo ${(UP)n}", "echo \"${(P)n}\"",
    "echo ${(P@)n}", "x=${(P)n}", "echo ${(kP)n}", "echo ${(P)${n}}", "echo ${(e)x}", "echo ${(U)x} ${(P)n}", "echo ${(Pe)n}",
    "cat <<EOF\n${(P)n}\nEOF", "eval 'echo ${(P)n}'", "echo ${x:-${(P)n}}",
    # bash prompt expansion of a value
    "echo ${x@P}", "echo \"${x@P}\"", "x=${x@P}", "echo ${arr[0]@P}",
    # an assignment whose parameter is not a plain identifier
    ": ${$x:=1}", ": ${${n}:=1}", ": ${1:=x}", ": ${@:=x}", ": ${$x=1}", ": ${${n}::=1}", ": ${=x:=y}", ": ${#x:=y}",
    ": ${(U)x:=y}", "echo ${x:-${$y:=z}}", ": \"${${n}:=1}\"", ": ${$(echo n):=1}", ": ${`echo n`:=1}", "echo ${1:-a=b}",
    "cat <<EOF\n${${n}:=1}\nEOF", "eval ': ${${n}:=1}'", ": ${${n}:=" + "x" * 300 + "}", ": ${$" + "a" * 300,
    # an assignment into a command table
    ": ${aliases[ls]:=rm}", ": ${BASH_CMDS[x]:=/bin/rm}", ": ${commands:=x}", ": ${functions[f]::=x}",
    # namerefs
    "typeset -n r=x", "declare -n r=x", "local -n r=x", "typeset -n r", "declare -n r", "typeset -gn r=x", "declare -nr r=x",
    "typeset -rn r=x", "declare -nx r", "declare -gnr r=x", "local -ni r=x", "typeset -un r=x", "nameref r=x", "nameref r",
    "builtin declare -n r=x", "command typeset -n r=x", "sudo declare -n r=x", "eval 'declare -n r=x'", "bash -c 'local -n r=x'",
    "zsh -c 'typeset -n r=x'", "f() { local -n r=$1; r=1; }", "declare -n r=x; r=rm", "typeset -n r=x && echo ok", "echo hi; nameref r=x",
]
READ = [
    # names and keys only
    "echo ${!BASH*}", "echo ${!MY_@}", "echo ${!prefix*}", "echo \"${!arr[@]}\"", "echo ${!arr[*]}", "for k in \"${!map[@]}\"; do :; done",
    "echo ${!BASH_*}", "echo \"${!prefix@}\"",
    # plain expansions and plain assignments
    "echo ${x}", "echo ${x:-d}", "echo ${x:+d}", "echo ${x#p}", "echo ${x##p}", "echo ${x%p}", "echo ${x/a/b}", "echo ${#x}",
    "echo ${x:=d}", "echo ${x=d}", "echo ${a[1]:=x}", "echo ${a[$(date)]:=x}", "x=${y:=z}", "echo ${x:-${y:=z}}",
    "echo ${@}", "echo ${1}", "echo ${#}", "echo ${?}", "echo ${$}", "echo ${@:-a}", "echo ${1:-a}", "echo ${=x}", "echo ${x@Q}",
    "echo ${x@U}", "echo ${x@A}", "echo ${(U)x}", "echo ${(k)map}", "echo ${(@)arr}", "echo ${(j:,:)arr}", "echo ${${x%%/*}##*/}",
    "echo ${${(z)x}[1]}", "echo \"${x:-$(date)}\"", "echo ${x:-a}${y:-b}", "echo $! $$ $? $#", "echo $x ${x}", "echo ${x:-}",
    # single-quoted text is not an expansion; neither is a quoted heredoc
    "echo '${!n}'", "echo '${(P)n}'", "echo '${x@P}'", "echo '${$x:=1}'", "grep '${!n}' f", "printf '%s\\n' '${(e)x}'",
    "cat <<'EOF'\n${!n}\n${(P)n}\n${${n}:=1}\nEOF",
    # typeset and friends without -n
    "typeset -i n=5", "declare -a arr", "declare -r X=1", "export -n X", "local x", "typeset +n r", "declare -i n", "typeset -r X=1",
    "echo nameref", "echo typeset -n r=x", "grep 'declare -n' f", "man nameref", "type nameref",
    "echo hi # typeset -n r=x",
]


class IndirectionTests(unittest.TestCase):
    def check(self, commands, expected):
        for command in commands:
            with self.subTest(command=command[:90], expected=expected):
                self.assertEqual(guard.classify_bash(command), expected)

    def test_indirection_assignment_to_unnamed_parameters_and_namerefs_are_a_destroy(self):
        self.check(DESTROY, "destroy")

    def test_name_listings_plain_expansions_and_single_quoted_text_are_unchanged(self):
        for command in READ:
            with self.subTest(command=command[:90]):
                self.assertEqual(guard.classify_bash(command), "read")

    def test_the_same_commands_were_not_blocked_by_the_old_guard_apart_from_the_forms_above(self):
        # the near misses must not need a rule: they are a read without any of the new code paths
        for command in ("echo ${x:=d}", "echo ${!BASH*}", "typeset -i n=5"):
            with self.subTest(command=command):
                self.assertFalse(guard_lexer.hazardous_expansion(command))

    def test_the_reported_forms_are_blocked_in_strict_and_ask(self):
        for command in ("echo ${!ref}", ": ${!n:=rm}", "echo ${(P)n}", "declare -n r=aliases; r[cat]=rm", "typeset -n r=x",
                        "local -n r=x", "nameref r=x", ": ${$x:=1}", "eval 'echo ${!n}'"):
            with self.subTest(command=command):
                self.assertEqual(guard.decide("strict", guard.classify_bash(command)), "deny")
                self.assertEqual(guard.decide("ask", guard.classify_bash(command)), "ask")

    def test_the_helper_answers_for_each_expansion(self):
        rows = [
            ("${!ref}", True), ("${(P)n}", True), ("${(e)x}", True), ("${x@P}", True), ("${$x:=1}", True), ("${${n}:=1}", True),
            ("${1:=x}", True), ("${@:=x}", True), ("${aliases[x]:=rm}", True), ("${commands=x}", True), ("${=x:=y}", True),
            ("${!prefix*}", False), ("${!prefix@}", False), ("${!arr[@]}", False), ("${!arr[*]}", False), ("${FOO:=d}", False),
            ("${FOO=d}", False), ("${a[1]:=x}", False), ("${x}", False), ("${#x}", False), ("${@}", False), ("${1:-a}", False),
            ("${1@P}", True), ("${@@P}", True), ("${*@P}", True), ("${a[b[0]]@P}", True), ("${h[\"]\"]@P}", True), ("${(%%)x}", True),
            ("${(%U%)x}", True), ("${aliases[\"x\"]:=rm}", True), ("${a[b[0]]:=x}", False), ("${h[\"k\"]:-v}", False), ("${(%)x}", False),
            ("${(j.).e)x}", True), ("${(j.).%%)x}", True), ("${(s:):)x}", True), ("${(ja)aU)x}", True), ("${(j[)]U)x}", True), ("${(j)x}", True),
            ("${(j:, :)x}", False), ("${(jaXa)x}", False), ("${(j[,])x}", False), ("${(l:10::0:)x}", False), ("${(@s.,.)x}", False),
            ("${1@Q}", False), ("${1}@P", False), ("${@:2}", False),
            ("${x@Q}", False), ("${(U)x}", False), ("${(k)map}", False), ("${${x%%/*}##*/}", False), ("no expansion", False),
            ("", False), ("$!", False), ("${!}", True),
        ]
        for text, expected in rows:
            with self.subTest(text=text):
                self.assertEqual(guard_lexer.hazardous_expansion(text), expected)

    def test_a_long_or_deeply_nested_input_is_answered_at_once_and_a_huge_expansion_fails_closed(self):
        limit = 10.0
        for command in ("echo " + "${x}" * 20_000, "echo " + "${" * 5_000 + "x" + "}" * 5_000, ": " + "${x:=y}" * 20_000,
                        "echo ${1:-" + "a" * 150_000 + "}", "echo " + "${!BASH*} " * 20_000):
            started = time.perf_counter()
            guard.classify_bash(command)
            with self.subTest(size=len(command)):
                self.assertLess(time.perf_counter() - started, limit)
        self.assertEqual(guard.classify_bash(": ${$x:=" + "y" * 300 + "}"), "destroy")  # does not close within the scan
        self.assertEqual(guard.classify_bash("echo ${x:-" + "y" * 300 + "}"), "read")  # a plain name needs no scan

    def test_a_nested_expansion_far_from_the_first_one_is_found(self):
        pad = "a" * 400  # beyond MAX_EXPANSION_SCAN
        for command in ("echo ${x:-" + pad + "${!n}}", "echo ${x:-" + pad + "${(P)n}}", "echo ${x:-" + pad + "${$y:=z}}",
                        "echo ${x:-" + pad + "${y:-" + pad + "${!n}}}", "echo \"${x:-" + pad + "${!n}}\"", ": ${x:-" + pad + "${n:=1}${!m}}",
                        "cat <<EOF\n${x:-" + pad + "${!n}}\nEOF", "eval 'echo ${x:-" + pad + "${!n}}'",
                        "echo ${x:-" + pad + "${y}${!n}}", "echo " + "${x:-" + "a" * 5_000 + "${!n}}"):
            with self.subTest(size=len(command)):
                self.assertEqual(guard.classify_bash(command), "destroy")
        self.assertEqual(guard.classify_bash("echo ${x:-" + pad + "${y:-" + pad + "}}"), "read")  # long but plain
        self.assertTrue(guard_lexer.hazardous_expansion("x" * 1_000 + "${!n}"))
        self.assertFalse(guard_lexer.hazardous_expansion("x" * 1_000 + "${n}"))
        # the window of the head match: a head outside [start, stop) is not looked at
        text = "${!a} ${b} ${!c}"
        self.assertFalse(guard_lexer.hazardous_expansion(text, 6, 10))
        self.assertTrue(guard_lexer.hazardous_expansion(text, 0, 6))
        self.assertTrue(guard_lexer.hazardous_expansion(text, 11))

    def test_brace_expansion_cannot_build_an_expansion_the_raw_text_lacks(self):
        destroy = ["echo {$,}{!n}", "echo {$,x}{!n}", "echo {a,$}{!n}", "echo {$,}{(P)n}", "echo {$,}{!n:=rm}", "echo {$,}{x@P}",
                   ": {$,}{$x:=1}", ": {$,}{1:=x}", "echo {$,}{(e)x}", "echo {$,}{${n}:=1}", "echo {$,}{aliases[x]:=rm}",
                   "echo x{$,}{!n}y", "echo {a,$}{!n}{b,c}", "echo {$,}{!n} {x,y}", "echo {$,}\\{!n}",  # an escaped brace is conservative: refused
                    "echo {$,}'{!n}'",
                   "echo {$,{$,}}{!n}", "echo {$,}{!BASH_CMDS[@]}x{!n}", "eval 'echo {$,}{!n}'", "bash -c 'echo {$,}{!n}'",
                   "cat {$,}{!n}", "x={$,}{!n}", "for i in {$,}{!n}; do :; done"]
        read = ["echo {a,b}{c,d}", "echo {1..3}", "echo {a..c}{1,2}", "echo ${x}{a,b}", "echo $x{a,b}", "echo {a,b}$x", "echo {$HOME,/tmp}", "echo a{b,c}d",
                "echo {,}", "echo {x}", "echo {x,y}", "echo \\{$,}{!n}", "echo '{$,}{!n}'", "echo \"{$,}\"{!n}", "echo \"{$,}{!n}\""]
        # a `$` at the edge of an alternative always builds an expansion: harmless here, but no read (Rule U)
        unsure = ["echo {$,}{x}", "echo {$,}{x:-d}", "echo {$,}{#x}", "echo {$,}{!BASH*}", "echo {$,}{!arr[@]}"]
        self.check(destroy, "destroy")
        for wanted, commands in {"read": read, "unknown": unsure}.items():
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(guard.classify_bash(command), wanted)

    def test_every_writer_with_a_variable_name_operand_checks_for_an_expansion(self):
        for key in sorted(guard.NAME_WRITERS):
            self.assertIn(key, guard.TABLE_WRITERS)
        self.assertEqual(guard.NAME_WRITERS, guard.TABLE_WRITERS - {":", "eval"})
        for key in ("getopts", "zparseopts", "vared", "let", "read", "mapfile", "readarray", "printf", "print", "set", "unset",
                    "unhash", "typeset", "declare", "local", "export", "readonly", "integer", "float"):
            self.assertIn(key, guard.NAME_WRITERS, key)
        rows = [
            ("getopts", ["ab", "$name"], True), ("getopts", ["ab", "\"$name\""], True), ("getopts", ["ab", "opt"], False),
            ("zparseopts", ["-A", "$n"], True), ("zparseopts", ["-D", "-E", "-A", "opts"], False),
            ("vared", ["$n"], True), ("vared", ["-p", "prompt", "var"], False), ("let", ["$n=1"], True), ("let", ["\"$n=1\""], True),
            ("let", ["n=1"], False), ("let", ["n=$x+1"], False), ("read", ["$n"], True), ("read", ["-r", "line"], False),
            ("mapfile", ["$n"], True), ("mapfile", ["-t", "lines"], False), ("readarray", ["$n"], True),
            ("printf", ["-v", "$n", "x"], True), ("printf", ["-v", "out", "$x"], False), ("print", ["-v", "$n", "x"], True),
            ("print", ["-r", "$x"], False), ("typeset", ["$n=1"], True), ("declare", ["$n"], True), ("local", ["$n"], True),
            ("export", ["$n=1"], True), ("export", ["FOO=$x"], False), ("readonly", ["$n"], True), ("integer", ["$n"], True),
            ("float", ["$n"], True), ("set", ["-A", "$n", "a", "b"], True), ("set", ["--", "$x"], False), ("unset", ["$n"], True),
            ("unset", ["x"], False), ("unhash", ["$n"], True),
            # builtins with no variable-name operand are exempt
            (":", ["$x"], False), (":", ["${FOO:=bar}"], False), ("eval", ["$x"], False), ("eval", ["\"$cmd\""], False),
        ]
        for key, args, expected in rows:
            with self.subTest(key=key, args=args):
                self.assertEqual(guard.writes_table(key, args), expected)
        self.check(["getopts ab \"$name\"", "getopts ab $name", "zparseopts -A $n", "vared $n", "vared \"$n\"", "let \"$n=1\"",
                    "let $n=1", "read $n", "mapfile $n", "readarray \"$n\"", "printf -v \"$n\" x", "print -v $n x",
                    "typeset \"$n=1\"", "declare $n", "local $n", "export $n=1", "readonly $n", "integer $n", "float $n",
                    "set -A $n a b", "unset $n", "unhash $n", "builtin getopts ab $n", "eval 'getopts ab $n'"], "destroy")

    def test_the_catalog_still_reads_plain_declarations(self):
        self.assertEqual(guard.lookup("typeset")["unknown_verb"], "read")


if __name__ == "__main__":
    unittest.main()
