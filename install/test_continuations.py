"""Tests for line continuations (a backslash and a newline) inside words and operators.

Outside single quotes, comments, and quoted heredocs, bash and dash drop a line continuation before they split operators, so
`>\\<newline>&-` is `>&-`. zsh keeps the two halves apart in most operators. The guard judges both readings and keeps the worse
class. What the shells do was measured on 2026-12-25 with bash 5.3.9, zsh 5.9, and dash, with harmless marker text.

Run: python3 -m unittest discover -s install -p 'test_continuations.py'   (about 5 s)

Every row runs as its own subTest. Strings only: nothing here is executed. Python 3.8+, standard library only.
"""
import time
import unittest

import test_guard as base
import guard_lexer as lexer  # registered in sys.modules by the guard that test_guard loads

guard = base.guard
C = lexer.CONTINUATION
D = "rm -rf ~"
MODE_FILE = "~/.claude/claude-crew/mode.json"

LOCKED = [
    # redirects
    f">{C}&-{D}", f"<{C}&-{D}", f">{C}&{C}-{D}", f"&{C}>f {D}", f"{D} &{C}>f", f"bash <<{C}<'{D}'", f"bash <{C}<<'{D}'", f"bash <{C}<{C}<'{D}'",
    f"echo x >{C}>{MODE_FILE}", f"echo x >{C}|{MODE_FILE}", f"echo x <{C}>{MODE_FILE}", f"echo x &{C}>{MODE_FILE}", f"echo x &>{C}>{MODE_FILE}",
    # lists and case branches
    f"ls &{C}& {D}", f"ls |{C}| {D}", f"ls |{C}& {D}", f"case a in a) ls;{C}; b) {D};; esac", f"case a in a) ls;{C}& b) {D};; esac",
    # parentheses and quotes
    f"({C}( {D} ))", f"(({D}){C})", f"({C}({D}){C})", f"((>{C}&-{D}){C})", f"$({C}({D}))", f"echo $(({D}){C})", f"cat ={C}({D})", f"f({C}) {{ {D}; }}",
    f"eval ${C}'{D}'", f'eval ${C}"{D}"',
    # inside another text that a shell reads
    f"bash -c '>{C}&-{D}'", f"bash <<'X'\n>{C}&-{D}\nX", f"echo `>{C}&-{D}`", f'echo "$(>{C}&-{D})"', f"cat <<X\n$(>{C}&-{D})\nX",
    # `<<-` with the delimiter E for bash, `<<` with the delimiter -E for zsh: what follows either end runs
    f"cat <<{C}-E\n\tE\n{D}", f"cat <<{C}-E\nx\nE\n{D}", f"cat <<{C}-E\nx\n-E\n{D}",
    # words, and the names of variables that a program runs
    f"r{C}m -rf ~", f"rm -rf ~/.cla{C}ude/claude-crew", f": ${{PAG{C}ER:={D}}}; man ls",
    # a value in single quotes keeps the continuation, and the shell that runs it later drops it, but not one in a comment
    f"x='a[${C}({D})]'; (( x ))", f"r{C}m -rf @(.git)",
    f"x='{D}'; EDITOR='${C}{{x}}'; export EDITOR", f"xy='{D}'; EDITOR='$x{C}y'; export EDITOR", f"EDITOR='true # {C}{D}'; export EDITOR",
    f"X=a; f{C}or X in ~; do rm -rf $X; done",
]
DESTROY = [f"x='$({D})'; ({C}( x ))",f"CDP{C}ATH=/; cd home; rm -rf x"]
READ = [
    # no shell reads this text as a command
    f"echo '>{C}&-{D}'", f"cat <<'X'\n>{C}&-{D}\nX", f"echo ${C}'\\x24({D})'",
    # everyday commands over several lines
    f"ls -la {C} | head {C} | wc -l", f"grep -rn foo . {C}  2>/dev/null {C}  || true", f"for f in a {C} b; do {C} echo $f;{C} done", f"echo $((1 + {C} 2))",
    f"x='a {C} b'; echo \"$x\"", f"curl -sS {C}  -H 'Accept: application/json' {C}  https://example.com/api", f"ls 2>&1 {C} | head", f"cat <<{C}E\nx\nE",
]
UNKNOWN = [f"docker run {C} --rm {C} image", f"docker build {C} -t x {C} .", f"git add a.txt {C}  && git commit -m 'x' {C}  && git status",
           f"npm run build -- {C}  --mode production", f"python3 -m unittest {C}  a.b {C}  c.d",
           f"echo x >&{C}2", f"ls 2>&{C}1",  # a write to the file `2` for a shell that keeps the two apart
           f"echo x # >{C}&-{D}"]  # a comment ends at the newline, so the next line is a command, of a program `-rm`


class ClassTests(unittest.TestCase):
    def check(self, commands, expected):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(guard.classify_bash(command), expected)

    def test_a_split_operator_hides_no_home_delete_and_no_locked_write(self):
        self.check(LOCKED, "locked")

    def test_checks_on_the_whole_text_see_through_a_split_word(self):
        self.check(DESTROY, "destroy")

    def test_text_and_everyday_commands_stay_a_read(self):
        self.check(READ, "read")

    def test_everyday_commands_over_several_lines_stay_unknown(self):
        self.check(UNKNOWN, "unknown")

    def test_a_note_with_a_split_operator_is_not_only_a_note(self):
        note = "cat <{}<'E' > notes.md\njobs.md\nE"
        self.assertTrue(guard.only_writes_notes(note.format(""), ("jobs.md",)))
        self.assertFalse(guard.only_writes_notes(note.format(C), ("jobs.md",)))


class ReadingTests(unittest.TestCase):
    def readings(self, command):
        """The words of each segment for bash, and for zsh (None when both read the same)."""
        found = lexer.Lexer(command)
        joined = [seg.words for seg in found.run()[0] if seg.words]
        other = found.as_written()
        return joined, other and [seg.words for seg in other.segments if seg.words]

    def test_both_readings_of_a_heredoc_operator(self):
        self.assertEqual(self.readings(f"cat <<{C}-E\n\tE\nrm x\n-E\nls"), ([["cat"], ["rm", "x"], ["-E"], ["ls"]], [["cat"], ["ls"]]))

    def test_a_continuation_beside_an_operator_needs_one_reading(self):
        for command in (f"ls {C}| head", f"ls |{C} head", f"echo a >{C}x", f"cat <<{C}E\nx\nE", f"a &&{C} b", f"echo '<{C}<'", f"# <{C}<", f"echo \\<{C}<x"):
            with self.subTest(command=command):
                self.assertIsNone(self.readings(command)[1])

    def test_spellings_adds_the_text_without_continuations(self):
        self.assertEqual(lexer.spellings("a b"), ("a b",))
        self.assertEqual(lexer.spellings(f"a{C}b"), (f"a{C}b", "ab"))


class LimitTests(unittest.TestCase):
    def test_more_nested_texts_with_split_operators_than_the_limit_are_a_destroy(self):
        def nested(count):
            text = "ls"
            for level in range(count):
                text = f"cat /dev/null |{C}| bash <<'E{level}'\n{text}\nE{level}"
            return text
        self.assertNotEqual(guard.classify_bash(nested(2)), "destroy")
        started = time.process_time()
        self.assertEqual(guard.classify_bash(nested(40)), "destroy")
        self.assertLess(time.process_time() - started, 5)

    def test_thousands_of_continuations_are_read_in_linear_time(self):
        for unit in (C, f" x {C}", f"<{C}", f">{C}", f"({C}", f"){C}", f";{C}", f"&{C}", f"|{C}", f"${C}", f"<{C}<'x' ", f"$({C}(", f"a >{C}&-b ", f"echo `ls |{C}| ls`;",
                     f"((1){C});", f"bash -c 'ls |{C}| ls';", f": ${{A{C}B:=x}};", f"docker run {C} --rm {C} image;", f"rm {C} x;", f"rm {C} x "):
            text = "echo " + unit * (60_000 // len(unit))
            started = time.process_time()
            guard.classify_bash(text)
            with self.subTest(unit=unit):
                self.assertLess(time.process_time() - started, 6)  # measured: 1.8 s at most, and 13 s when it was quadratic


if __name__ == "__main__":
    unittest.main()
