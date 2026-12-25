"""crew-guard: a command it cannot read, or not in full, runs in no mode without a question: yolo denies it, ask asks, strict
denies. That holds for a quote that does not close and for each limit on nesting, split operators, readings, and the values
of variables, whatever the text shows. Strings only, nothing runs.
Run: python3 -m unittest discover -s install -p 'test_unreadable.py'
"""
import unittest

import test_guard as base
import test_hard_limits as limits
import test_unsure

guard = base.guard
D = "rm -rf ~"
LONG = "a" * guard.MAX_DECLARED_CHARS
PADDING = "e" + " $a{,b}" * 5_000  # more than MAX_READING_WORK


def split_operators(text: str) -> str:
    """The text below more operators that a line continuation splits than are read twice."""
    for level in range(guard.MAX_SPLIT_TEXTS + 1):
        text = f"ls |\\\n| bash <<'E{level}'\n{text}\nE{level}"
    return text


UNPARSED = [  # with a delete word as typed, split, quoted, escaped, in an ANSI-C string, or with none
    form.format(word) for word in ("rm", "r\\\nm", "rmd\\\nir", "r\\m", "\"rm\"", "$'\\x72m'", "ls", "l\\\ns", "r\\\n m")
    for form in ("{} \"x", "echo $({} x", "echo `{} x")
] + ["'", "$(", "${", "echo <(ls", "ls && echo 'x"]
LIMITS = [
    split_operators("ls x"), split_operators("rm -rf x"), split_operators("r\\m x"),
    "echo " + "$(echo " * 1_000 + "x" + ")" * 1_000, "echo " + "x" * guard.MAX_COMMAND_CHARS,
    # more readings than are checked, in front of a command that is locked without them
    PADDING + "; x=~/.claude/claude-cr; mv $x'ew' z", PADDING, PADDING + "; x=r; $x'm' -r y",
]
VALUES = [  # longer than is read, more of them than are read, and more readings than are kept
    f"export PAGER='{D} #{LONG}'", f"export PAGER='less #{LONG}'", f"PAGER='{D} #{LONG}' man ls",
    "export " + "PAGER=x " * guard.MAX_DECLARED_VALUES + f"PAGER='{D}'", "export " + "PAGER=x " * (guard.MAX_DECLARED_VALUES + 1),
    f"X=a; {'; '.join(f'X+={n}' for n in range(9))}; X='{D}'; export PAGER=$X", f"X=a; {'; '.join(f'X+={n}' for n in range(9))}; export PAGER=$X",
    f"X=a; {'; '.join(f'X+={n}' for n in range(9))}; export PS1='$('$X')'",
]
READABLE = test_unsure.EVERYDAY_UNSURE + [
    "ls -la", "echo 'a \"b\" c'", "git commit -m \"it's done\"", "export PAGER='less -R'", "export " + "PAGER=x " * guard.MAX_DECLARED_VALUES,
    "e" + " $a{,b}" * 5, "ls |\\\n| bash <<'E'\nls x\nE", "echo $(echo $(echo x))",
]


class UnreadableTests(limits.GuardFixture):
    FLOOR_IN_YOLO = False

    def check(self, commands, decisions):
        for mode, decision in decisions.items():
            self.mode(mode)
            for command in commands:
                with self.subTest(mode=mode, command=command[:80] + command[-60:]):
                    found, reason = self.bash(command)
                    self.assertEqual(found, decision)
                    if decision in ("deny", "ask"):
                        self.assertTrue("could not read it" in reason or "blocked in every mode" in reason, reason)

    def test_text_that_does_not_parse(self):
        self.check(UNPARSED, {"yolo": "deny", "ask": "ask", "strict": "deny"})

    def test_text_past_a_limit(self):
        self.check(LIMITS, {"yolo": "deny", "ask": "ask", "strict": "deny"})

    def test_the_values_of_risky_variables_past_a_limit(self):
        self.check(VALUES, {"yolo": "deny", "ask": "ask", "strict": "deny"})

    def test_what_the_guard_can_read_needs_no_question(self):
        self.check(READABLE, {"yolo": "allow", "ask": None, "strict": None})

    def test_without_the_padding_it_is_locked(self):
        self.assertEqual(self.bash("x=~/.claude/claude-cr; mv $x'ew' z")[0], "deny")
        self.mode("ask")
        self.assertEqual(self.bash("e $a{,b}; x=~/.claude/claude-cr; mv $x'ew' z")[0], "deny")

    def test_the_reason_says_what_to_do(self):
        for mode, verb in (("yolo", "blocks this command"), ("ask", "asks before this command"), ("strict", "blocks this command")):
            self.mode(mode)
            reason = self.bash("echo 'x")[1]
            with self.subTest(mode=mode):
                for part in (verb, "could not read it", "Split it into shorter commands", "fix the quote"):
                    self.assertIn(part, reason)

    def test_the_next_call_starts_clean(self):
        self.bash("echo 'x")
        self.assertEqual(self.bash("rm -rf /tmp/x")[0], "allow")


if __name__ == "__main__":
    unittest.main()
