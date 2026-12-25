"""Table-driven tests for crew-guard's runaway check: shells that never end must never start.

Run: python3 -m unittest discover -s install -p 'test_runaway.py'

Every table row runs as its own subTest: true positives (denied), true negatives (allowed), and near misses (look
alike, but end). Python 3.8+, standard library only; fixtures live in throwaway directories.
"""
import json
import time
import unittest
import unittest.mock
import warnings

import test_guard as base

guard = base.guard

# The text a shell's command line holds is the whole command, so a pgrep -f pattern that matches the command
# text finds the shell that runs it.
SELF_MATCH = [
    "pgrep -f vite",
    "pgrep -af vite", "pgrep -fl vite", "pgrep -lf vite", "pgrep -f -l vite", "pgrep -f -a vite", "pgrep --full vite",
    "pgrep -fa 'vite'", 'pgrep -f "vite"', "pgrep -i -f VITE", "pgrep -fi VITE", "pgrep -f vite -a",
    "pgrep -f -n vite", "pgrep -fu root vite", "pgrep -u root -f vite", "pgrep -f -u root vite",
    "pgrep -f -x '.*vite.*'", "pgrep -f -- -x",
    "pkill -f vite", "pkill -9 -f vite", "pkill -KILL -f vite", "pkill -fx '.*vite.*'", "pkill -TERM -f 'node.*server'",
    "pkill --full vite", "sudo pkill -f vite", "sudo -u root pkill -f vite", "nohup pkill -f vite &",
    "pgrep -f ''", "pgrep -f \"\"",
    "pgrep -f 'sérvidor'", 'pkill -f "日本語"', "pgrep -f 'vite.*dev'", "pgrep -f 'vite|webpack'",
    "pgrep -f 'agent-ab12/web.*vite'",
    "echo start\npgrep -f vite", "echo start; pgrep -f vite", "echo a && pkill -f vite", "false || pgrep -f vite",
    "sleep 1 | pgrep -f vite", "x=$(pgrep -f vite)", "echo $(pkill -f vite)", "echo `pgrep -f vite`",
    "echo \"$(pgrep -f vite)\"", "if pgrep -f vite; then echo up; fi", "(pgrep -f vite)", "{ pgrep -f vite; }",
    "bash -c 'pgrep -f vite'", 'sh -c "pkill -f server"', "bash -lc 'pgrep -af vite'", "zsh -c 'pgrep -f vite'",
    "eval 'pgrep -f vite'", "eval pgrep -f vite", "bash -c \"bash -c 'pgrep -f vite'\"",
    "timeout 5 pgrep -f vite",  # a timeout bounds the wait, not the wrong answer
    'until ! pgrep -f "agent-ab12/web.*vite" >/dev/null; do sleep 5; done; echo done',
    "VAR=1 pgrep -f vite",
    # the pattern cannot be read as ERE by Python's re, so it is compared as a literal substring
    "pkill -f 'vite('", "pgrep -f '[[:alpha:]]vite'", "pgrep -f 'vite\\<'", "pgrep -f '(a+)+$'",
]

# Near misses: the pattern does not find the shell, or the call is not a self-matching -f search.
SELF_MATCH_CLEAR = [
    "pgrep -x vite", "pgrep vite", "pgrep -l vite", "pgrep -a vite", "pgrep -u root vite", "pgrep -u root -x vite",
    "pkill vite", "pkill -x vite", "pkill -9 vite", "pkill -KILL vite", "pkill -u root vite", "pkill -HUP -x vite",
    "pgrep -f '[v]ite'", "pkill -f '[v]ite'", "pkill -f '[v]ite' ", "pgrep -f 'vit[eE]'", "pgrep -af '[v]ite'", "pkill -fx '[v]ite'",
    "pgrep -f 'node.*[s]erver'", "pkill -f 'foo[.]sh'", "pgrep -f '[é]tude'", "pgrep -f '[日]本語'",
    "pgrep -f -x vite",  # -x with -f needs the whole command line to equal the pattern
    "pgrep -fx vite",
    "pgrep -f 'vite$'", "pgrep -f '^vite'", "pgrep -f 'vi.e$'",  # anchors: the shell's line neither starts nor ends there
    'pgrep -f vi"te"',  # the text holds vi"te", so the pattern vite is not in it
    "pgrep -f 'v''ite'", "pgrep -f vi\\te",
    "pgrep -fv vite",  # inverted: everything that does not match
    'pgrep -f "$pat"', 'pgrep -f "$(cat pidfile)"', "pgrep -f ${pat}", "pgrep -f `cat pidfile`", "pgrep -f \"$1\"",
    "pgrep -f", "pgrep -f -u root", "pgrep", "pkill",
    "echo 'pgrep -f vite'", "grep -r 'pgrep -f' .", "git commit -m 'use pgrep -f'", "printf 'pkill -f vite\\n'",
    "ssh host 'pkill -f vite'",  # runs on another machine, in another shell
    "cat <<'EOF'\npgrep -f vite\nEOF",
    "pgrep --help",
]

POLL_LOOPS = [
    'until ! pgrep -f "[v]ite" >/dev/null; do sleep 5; done',
    'until grep -q "passed" run.log; do sleep 10; done',
    "while true; do sleep 5; done", "while :; do sleep 5; done", "until false; do sleep 1; done",
    "while ! [ -f /tmp/ready ]; do sleep 2; done", "until [ -f /tmp/ready ]; do sleep 2; done",
    "while true; do curl -s localhost:3000 || true; sleep 2; done",
    "until grep -q 'ünï' f; do sleep 1; done", "until grep -q 'ready' f; do\n  sleep 1\ndone",
    "until grep -q ready f\ndo\n  sleep 1\ndone", "while true\ndo\n  sleep 1\ndone",
    "while true; do\n  echo waiting\n  sleep 1\ndone",
    "while sleep 1; do echo tick; done",  # the condition itself sleeps
    "while true; do sleep 1; done &", "nohup bash -c 'until grep -q ready f; do sleep 1; done' &",
    "bash -c 'until grep -q passed run.log; do sleep 10; done'", 'sh -c "while true; do sleep 1; done"',
    "bash -lc 'while true; do sleep 1; done'", "eval 'until test -f x; do sleep 1; done'",
    "bash -c \"bash -c 'until test -f x; do sleep 1; done'\"",
    "x=$(until test -f x; do sleep 1; done)", "echo `until test -f x; do sleep 1; done`",
    "( until test -f x; do sleep 1; done )", "{ until test -f x; do sleep 1; done; }",
    "if true; then until test -f x; do sleep 1; done; fi",
    "for i in 1 2; do until test -f x; do sleep 1; done; done",  # the for list bounds the outer loop, not the inner
    "while true; do for i in 1 2; do sleep 1; break; done; done",  # that break leaves the for loop only
    "echo start; until test -f x; do sleep 1; done; echo end",
    "timeout 5 echo hi; until test -f x; do sleep 1; done",  # a timeout elsewhere does not bound this loop
    "timeout 0 bash -c 'while true; do sleep 1; done'",  # timeout 0 is no limit
    "sudo bash -c 'until test -f x; do sleep 1; done'", "nice -n 10 bash -c 'until test -f x; do sleep 1; done'",
    "until test -f x; do sleep 1; done > /dev/null 2>&1",
    "until test -f x; do sleep 1; done | cat", "while true; do sleep 1; done 2>&1",
]
BOUNDED_LOOPS = [
    "timeout 600 sh -c 'until grep -q passed run.log; do sleep 5; done'",
    "timeout 600 bash -c 'until test -f x; do sleep 5; done'", "timeout -k 5 600 bash -c 'while true; do sleep 1; done'",
    "timeout --signal=TERM 60 bash -c 'while true; do sleep 1; done'", "timeout 10m bash -c 'while true; do sleep 1; done'",
    "gtimeout 60 bash -c 'while true; do sleep 1; done'", "sudo timeout 60 bash -c 'while true; do sleep 1; done'",
    "timeout 600 bash -lc 'until test -f x; do sleep 1; done'", "timeout 0.5 bash -c 'while true; do sleep 1; done'",
    "nohup timeout 600 bash -c 'until test -f x; do sleep 1; done' &",
    "timeout 600 bash -c \"bash -c 'while true; do sleep 1; done'\"",
    "for i in $(seq 60); do sleep 1; done", "for f in a b c; do sleep 1; done", "for i in {1..10}; do sleep 1; done",
    "for ((i=0; i<60; i++)); do sleep 1; done", "select x in a b; do sleep 1; break; done",
    "while read line; do sleep 1; done < file", "cat f | while read line; do sleep 1; done",
    "while read -r a b; do echo $a; sleep 1; done < <(cat f)",
    "i=0; until test -f x; do sleep 1; i=$((i+1)); [ $i -ge 30 ] && break; done",
    "until test -f x; do sleep 1; [ $n -gt 5 ] && break; done", "until test -f x; do sleep 1; test $n -gt 5 && exit 1; done",
    "while true; do if test -f x; then break; fi; sleep 1; done", "while true; do sleep 1; test -f x && break; done",
    "while true; do sleep 1; test -f x || return 1; done", "while true; do sleep 1; exit 0; done",
    "while [ $i -lt 60 ]; do sleep 1; done", "while [ \"$i\" -le 60 ]; do sleep 1; done",
    "until [ $i -gt 60 ]; do sleep 1; done", "until [ $i -ge 60 ] || test -f x; do sleep 1; done",
    "while (( i < 60 )); do sleep 1; done", "until ((i >= 60)); do sleep 1; done",
    "while [ $SECONDS -lt 60 ]; do sleep 1; done", "until [ \"$SECONDS\" -gt 60 ]; do sleep 1; done",
    "while [ $(date +%s) -lt $end ]; do sleep 1; done",
    'while kill -0 "$pid" 2>/dev/null; do sleep 1; done', "until ! kill -0 $pid; do sleep 1; done",
    "while true; do echo x; done", "until test -f x; do echo waiting; done", "while true; do :; done",  # no sleep
    "sleep 5; echo done", "echo while; sleep 1; echo done", "echo until x; sleep 1",
    "echo 'while true; do sleep 1; done'", 'echo "until test -f x; do sleep 1; done"',
    "grep -r 'while true' .", "git commit -m 'fix while loop; do sleep'",
    "cat <<'EOF'\nwhile true; do sleep 1; done\nEOF", "cat <<EOF\nuntil test -f x; do sleep 1; done\nEOF",
    "echo done", "echo done; echo do",
    "bash run.sh", "sh ./poll.sh", "bash -c 'bash run.sh'",  # a script file is not inspected
    "ssh host 'while true; do sleep 1; done'",  # runs on another machine
    "while true; do for i in 1 2; do sleep 1; done; break; done",  # the break ends the while
]

NEVER_ENDING = [
    "tail -f log", "tail -F log", "tail --follow log", "tail --follow=name log", "tail --follow=descriptor log",
    "tail -fn 20 log", "tail -n 20 -f log", "tail -f -n 20 log", "tail -Fn5 log", "tail -n5f log", "tail -f a b",
    "tail -f log | grep ready", "tail -f log | while read l; do echo $l; done", "tail -f log > out &",
    "tail -f log 2>&1 | tee out", "sudo tail -f /var/log/syslog", "nohup tail -f log &", "bash -c 'tail -f log'",
    "echo a; tail -f log", "tail -f 'my log'", "x=$(tail -f log)",
    "timeout 5 echo; tail -f log",
    "sleep infinity", "sleep inf", "sleep Infinity", "sleep INF", "sudo sleep infinity", "bash -c 'sleep infinity'",
    "sleep infinity &", "nohup sleep infinity &", "echo a; sleep infinity",
    "watch ls", "watch -n 5 ls", "watch -n5 ls -l", "watch 'ps aux | grep x'", "watch ls -e", "sudo watch df",
    "yes", "yes y", "yes > /dev/null", "yes >/dev/null &", "yes; echo done", "nohup yes > /dev/null &",
]
BOUNDED_COMMANDS = [
    "timeout 5 tail -f log", "timeout 60s tail -F log", "timeout -k 1 5 tail -f log", "sudo timeout 5 tail -f log",
    "timeout 5 sleep infinity", "timeout 5 watch ls", "timeout 5 yes", "timeout 5 yes > /dev/null",
    "tail --pid=123 -f log", "tail --pid 123 -f log", "tail -f --pid=123 log",
    "tail -f log | head -n 1", "tail -F log | head", "tail -f log | grep -q ready", "tail -f log | grep -m 1 ready",
    "tail -f log | grep -qi ready", "tail -f log | grep --max-count=1 ready", "tail -f log | grep --quiet ready",
    "tail -n 20 log", "tail log", "tail -n 20 -q log", "tail -c 100 log", "tail -s 2 log", "tail -n +5 log",
    "ls -f", "grep -f patterns.txt log", "head -n 3 log",
    "sleep 5", "sleep 0.5", "sleep 1m", "sleep infinitely-fast", "sleep",
    "watch -g ls", "watch -e ls", "watch --chgexit ls", "watch --errexit ls", "watch --equexit 2 ls",
    "watch -n 5 -g ls", "watch -n5 -e ls",
    "yes | head -n 3", "yes | rm -i x", "yes y | head", "yes | cat", "yes | tee out | head -n 2",
    "docker run --rm img sleep infinity", "kubectl exec pod -- tail -f log", "ssh host 'tail -f log'",
    "echo tail -f", "echo 'sleep infinity'", "man watch", "cat <<'EOF'\ntail -f log\nEOF",
    "ccrew tail -f",
]


class RunawayCase(unittest.TestCase):
    def reason(self, command):
        return guard.runaway_reason("Bash", {"command": command})

    def check_denied(self, commands, fragment="crew-guard:"):
        for command in commands:
            with self.subTest(command=command[:100]):
                reason = self.reason(command)
                self.assertIsNotNone(reason, "expected a runaway deny")
                self.assertIn(fragment, reason)
                self.assertTrue(reason.endswith("every mode, yolo included."))

    def check_clear(self, commands):
        for command in commands:
            with self.subTest(command=command[:100]):
                self.assertIsNone(self.reason(command))


def looped(command):
    """The command as a loop condition, where a self-matching pgrep never lets the loop end."""
    return f"until ! {{ {command}; }}; do sleep 5; done"


IN_LOOP = ("until", "while")
PGREP_IN_LOOP = [
    "while pgrep -f vite; do sleep 1; done", "until ! pgrep -af vite >/dev/null; do sleep 5; done",
    "while true; do pgrep -f vite || break; sleep 1; done",  # in the body: the same wait
    "bash -c 'until ! pgrep -f vite; do sleep 1; done'", 'until [ -z "$(pgrep -f vite)" ]; do sleep 1; done',
    "x=$(until ! pgrep -f vite; do sleep 1; done)", "while ! pgrep -f vite; do\n sleep 1\ndone",
    "if true; then while pgrep -f vite; do sleep 1; done; fi", "for i in 1 2; do while pgrep -f vite; do sleep 1; done; done",
    "while pgrep -fl node; do sleep 1; done", "timeout 600 bash -c 'while pgrep -f vite; do sleep 1; done'",
    "eval 'while pgrep -f vite; do sleep 1; done'",
]
PGREP_ONE_SHOT = [
    "pgrep -af python", "pgrep -fl node", "pgrep -f vite", "pgrep -f vite | head -n 3", "echo $(pgrep -af python)",
    "for i in 1 2 3; do pgrep -af python; done",  # a for loop is bounded: still a one-shot per round
    "pgrep -af python; while true; do sleep 1; break; done", "while true; do sleep 1; break; done; pgrep -f vite",
    "pgrep -f vite; until test -f x; do sleep 1; [ $i -ge 3 ] && break; done", "if pgrep -f vite; then echo up; fi",
    "bash -c 'pgrep -af python'", "x=$(pgrep -f vite); echo $x",
]


class SelfMatchingPgrepTests(RunawayCase):
    def test_a_pattern_the_command_text_matches_is_denied_in_a_loop_and_for_pkill(self):
        self.check_denied([c if "pkill" in c or c.startswith(IN_LOOP) else looped(c) for c in SELF_MATCH])
        self.check_denied([c for c in SELF_MATCH if "pkill" in c or c.startswith(IN_LOOP)])
        self.check_denied(PGREP_IN_LOOP)

    def test_a_one_shot_pgrep_is_allowed(self):
        self.check_clear(PGREP_ONE_SHOT)
        self.check_clear([c for c in SELF_MATCH if "pkill" not in c and not c.startswith(IN_LOOP)])

    def test_a_self_matching_pkill_is_denied_even_alone(self):
        self.check_denied(["pkill -f vite", "pkill -af python", "pkill -fl node", "sudo pkill -f vite", "timeout 5 pkill -f vite"])

    def test_near_misses_pass(self):
        self.check_clear(SELF_MATCH_CLEAR)

    def test_pgrep_reason_names_the_fix(self):
        reason = self.reason("until ! pgrep -f 'agent-1/web.*vite' >/dev/null; do sleep 5; done")
        for part in ('this wait never ends: pgrep -f "agent-1/web.*vite"', "own shell", "kill -0 <pid>",
                     "a file the job writes", "[a]gent-1/web.*vite", "timeout <seconds>"):
            with self.subTest(part=part):
                self.assertIn(part, reason)

    def test_pkill_reason_says_it_would_kill_its_own_shell(self):
        reason = self.reason("pkill -f vite")
        self.assertIn("would kill it", reason)
        self.assertIn("[v]ite", reason)
        self.assertNotIn("never ends", reason)

    def test_the_reason_quotes_an_odd_pattern_safely(self):
        reason = self.reason(looped("pgrep -f 'a\"b'"))
        self.assertIn('"a\\"b"', reason)
        long_reason = self.reason(looped("pgrep -f '" + "v" * 200 + "'"))
        self.assertIn("...", long_reason)
        self.assertLess(len(long_reason), 600)

    def test_a_pattern_in_single_quotes_keeps_its_dollar_literal(self):
        # 'vite$' is an end anchor, so it cannot find the shell; "vite$x" is an expansion the guard cannot see
        self.check_clear(["pgrep -f 'vite$'", 'pgrep -f "vite$x"', "pgrep -f 'vite'\"$x\""])

    def test_a_deny_does_not_depend_on_the_working_directory_or_environment(self):
        with unittest.mock.patch.dict("os.environ", {"HOME": "/nonexistent", "PATH": ""}):
            self.assertIsNotNone(self.reason(looped("pgrep -f vite")))


class PollLoopTests(RunawayCase):
    def test_unbounded_loops_that_sleep_are_denied(self):
        self.check_denied(POLL_LOOPS, "this poll loop has no bound")

    def test_bounded_loops_and_near_misses_pass(self):
        self.check_clear(BOUNDED_LOOPS)

    def test_the_loop_reason_names_the_fix(self):
        reason = self.reason("until grep -q passed run.log; do sleep 10; done")
        for part in ("timeout <seconds>", "timeout 600 bash -c", "break", "kill -0 <pid>"):
            with self.subTest(part=part):
                self.assertIn(part, reason)

    def test_every_loop_in_a_long_chain_is_found(self):
        chain = "for i in 1 2 3; do sleep 1; done; " * 50 + "until test -f x; do sleep 1; done"
        self.assertIn("poll loop", self.reason(chain))


class NeverEndingCommandTests(RunawayCase):
    def test_commands_that_never_end_are_denied(self):
        self.check_denied(NEVER_ENDING)

    def test_bounded_forms_and_near_misses_pass(self):
        self.check_clear(BOUNDED_COMMANDS)

    def test_tail_reason_names_the_fix(self):
        reason = self.reason("tail -f app.log")
        for part in ("tail -f never ends", "timeout <seconds> tail -f", "--pid", "tail -n"):
            with self.subTest(part=part):
                self.assertIn(part, reason)


class PgrepCapTests(RunawayCase):
    """Each pgrep or pkill pattern is matched over the whole command, so their number is capped (fail closed)."""

    LIMIT_S = 10.0

    def calls(self, count, program="pgrep -x a"):
        return "; ".join([program] * count)

    def test_the_cap_is_a_boundary(self):
        self.assertIsNone(self.reason(self.calls(guard.MAX_PGREP_CHECKS)))
        for over in (guard.MAX_PGREP_CHECKS + 1, 200):
            reason = self.reason(self.calls(over))
            with self.subTest(count=over):
                self.assertIn("too complex", reason)
                self.assertIn("split it", reason)
                self.assertTrue(reason.endswith("every mode, yolo included."))

    def test_pkill_and_pgrep_count_together_across_nested_texts(self):
        inner = self.calls(40, "pkill -f '[v]ite'")
        self.assertIsNone(self.reason(inner))
        self.assertIn("too complex", self.reason(f"{self.calls(30, 'pgrep -x a')}; bash -c '{inner}'"))
        self.assertIn("too complex", self.reason(f"echo $({self.calls(33, 'pgrep -x a')}); {self.calls(33, 'pgrep -x b')}"))

    def test_other_commands_are_not_counted(self):
        self.assertIsNone(self.reason(self.calls(5_000, "echo a")))
        self.assertIsNone(self.reason(self.calls(64) + "; " + self.calls(5_000, "ls")))

    def test_thousands_of_calls_in_a_huge_command_are_answered_fast(self):
        command = "pgrep -f '[x]a?b?c?d?q'; " * 7_400
        self.assertGreater(len(command), 180_000)
        started = time.perf_counter()
        reason = self.reason(command)
        self.assertLess(time.perf_counter() - started, self.LIMIT_S)
        self.assertIn("too complex", reason)
        started = time.perf_counter()
        self.assertIn("too complex", self.reason(looped(command[:150_000])))
        self.assertLess(time.perf_counter() - started, self.LIMIT_S)

    def test_the_cap_denies_in_every_mode(self):
        out = guard.run(json.dumps({"tool_name": "Bash", "tool_input": {"command": self.calls(65)}, "cwd": "/"}),
                        {"HOME": "/nonexistent"})[0]
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")


class HelperTests(RunawayCase):
    def test_pattern_matches_table(self):
        rows = [
            # pattern, text, ignore_case, exact, expected
            ("vite", "x vite y", False, False, True), ("[v]ite", "pgrep -f '[v]ite'", False, False, False),
            ("VITE", "vite", False, False, False), ("VITE", "vite", True, False, True),
            ("vite", "vite", False, True, True), ("vite", "a vite", False, True, False),
            ("v.te", "vite", False, True, True), ("v.te", "vitte", False, True, False),
            ("", "anything", False, False, True), ("", "", False, True, True),
            ("é.*e", "é abc e", False, False, True), ("日本", "x 日本 y", False, False, True),
            ("vite|webpack", "run webpack", False, False, False),  # alternation: literal substring, not a regex
            ("vite|webpack", "run vite|webpack", False, False, True),
            ("vite(", "go vite(", False, False, True),  # invalid ERE: literal substring
            ("vite(", "go vite", False, False, False),
            ("(a+)+$", "x(a+)+$", False, False, True),  # a repeated group is never run as a regex
            ("[[:digit:]]x", "go [[:digit:]]x", False, False, True), ("[[:digit:]]x", "go 1x", False, False, False),
            ("\\<vite", "go \\<vite", False, False, True),
            ("a.b", "a\nb", False, False, True),  # like pgrep, . matches a newline
            ("A(", "a(", True, False, True),
        ]
        for pattern, text, ignore_case, exact, expected in rows:
            with self.subTest(pattern=pattern, text=text, ignore_case=ignore_case, exact=exact):
                self.assertEqual(guard.pattern_matches(pattern, text, ignore_case, exact), expected)

    def test_a_nested_set_is_read_literally_and_warns_nobody(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertTrue(guard.pattern_matches("[[a]]b", "x [[a]]b", False, False))
            self.assertFalse(guard.pattern_matches("[[a]]b", "x ab", False, False))
        self.assertEqual([str(w.message) for w in caught], [])

    def test_regex_affordable_table(self):
        rows = [
            ("vite", 10_000, True), ("[v]ite", 190_000, True), ("vite|webpack", 190_000, False), ("a|b", 10, False),
            ("[|]", 10, False), ("(ab)", 100, True), ("(ab)(cd)", 100, False), ("(a.*)", 100, False),
            ("(ab).*c", 100, True), ("(a|b)", 100, False), ("a(b)*", 100, False), ("(a{2})", 100, False),
            ("(a+", 100, False), ("a{1,1000}(b|c)", 100, False),
            ("vit?e", 190_000, True), ("a?b?c?d?e", 190_000, True), ("a?b?c?d?e?f", 190_000, False),
            ("vite.*dev", 4_000, True), ("vite.*dev", 4_001, False), ("a*a*b", 100, False), ("a{2,}", 4_000, True),
            ("(ab)+", 100, False), ("(ab)*c", 100, False), ("(a|b)?c", 100, False), ("(?:a)", 100, False),
            ("(?=a)", 100, False), ("(a)\\1", 100, False), ("[[:alpha:]]", 100, False), ("\\<a", 100, False),
            ("a" * 128, 1_000, True), ("a" * 129, 1_000, False), ("\\d", 100, False), ("[.]", 100, True),
        ]
        for pattern, size, expected in rows:
            with self.subTest(pattern=pattern[:30], size=size):
                self.assertEqual(guard.regex_affordable(pattern, size), expected)

    def test_alternation_and_groups_that_backtrack_are_answered_fast(self):
        text = "x" * 3_000 + "a" * 3_000
        for pattern in ("(a|aa)+b", "(a|b|ab)*c", ".*(x|y)+z", "a{1,1000}(b|c)", "(a|aa)*(a|aa)*b", "x*(y|x)*z"):
            with self.subTest(pattern=pattern):
                self.assertFalse(guard.regex_affordable(pattern, len(text)))
                started = time.perf_counter()
                guard.pattern_matches(pattern, text, False, False)
                self.assertLess(time.perf_counter() - started, 0.05)
                started = time.perf_counter()
                self.assertIsNotNone(self.reason(f"pkill -f '{pattern}'; echo {text}"))
                self.assertLess(time.perf_counter() - started, 0.5)

    def test_the_bracket_trick_is_unchanged(self):
        self.assertTrue(guard.regex_affordable("[v]ite", 190_000))
        self.assertFalse(guard.pattern_matches("[v]ite", "pgrep -f '[v]ite'", False, False))
        self.check_clear(["pgrep -f '[v]ite'", "pkill -f '[v]ite'"])

    def test_pgrep_request_table(self):
        rows = [
            (["-f", "vite"], "vite", True), (["vite", "-f"], "vite", True), (["-af", "vite"], "vite", True),
            (["-u", "root", "-f", "vite"], "vite", True), (["-fu", "root", "vite"], "vite", True),
            (["--uid", "root", "--full", "vite"], "vite", False), (["-x", "vite"], "vite", False),
            (["-9", "-f", "vite"], "vite", True), (["-f", "--", "-x"], "-x", True), (["-f"], None, False),
        ]
        for args, pattern, _ in rows:
            with self.subTest(args=args):
                request = guard.pgrep_request(args)
                self.assertEqual(request[0] if request else None, pattern)

    def test_unwrap_command_table(self):
        rows = [
            (["sudo", "-u", "root", "pkill", "-f", "x"], ["pkill", "-f", "x"], False),
            (["nohup", "sleep", "5"], ["sleep", "5"], False),
            (["timeout", "-k", "5", "600", "sh", "-c", "x"], ["sh", "-c", "x"], True),
            (["timeout", "0", "sh", "-c", "x"], ["sh", "-c", "x"], False),
            (["gtimeout", "60", "yes"], ["yes"], True), (["timeout"], [], False),
            (["env", "-i", "A=b", "tail", "-f", "x"], ["tail", "-f", "x"], False),
            (["A=b", "nice", "-n", "10", "timeout", "5", "tail", "-f", "x"], ["tail", "-f", "x"], True),
            (["then", "!", "pgrep", "x"], ["pgrep", "x"], False), ([], [], False),
        ]
        for words, command, timed in rows:
            with self.subTest(words=words):
                self.assertEqual(guard.unwrap_command(words), (command, timed))

    def test_shell_payloads_table(self):
        rows = [
            (["-c", "echo hi"], ["echo hi"]), (["-lc", "echo hi"], ["echo hi"]), (["-c", "--", "echo hi"], ["echo hi"]),
            (["-oc", "pipefail", "echo hi"], ["pipefail", "echo hi"]),  # zsh reads the first one, bash the second
            (["-c"], []), (["script.sh"], None), ([], None), (["--login", "x"], None), (["-cono_rcs", "echo hi"], ["echo hi"]),
            (["-$X", "echo hi"], []), (["--rcfile=$X", "x"], None), (["$X", "x"], None), (["script.sh", "-c"], None), (["script.sh", "-$X"], None),
        ]
        for args, expected in rows:
            with self.subTest(args=args):
                self.assertEqual(guard.shell_payloads(args), expected)

    def test_unsure_option_table(self):
        rows = [
            ([], None), (["-c", "x"], None), (["-c", "x $Y"], None), (["x", "$Y"], None), (["-x", "x", "-c", "$Y"], None), (["-c", "x", "$Y"], None),
            (["$X", "-c", "x"], 0), (["$X"], 0), (["-c$X", "x"], 0), (["-c", "$X", "x"], 1), (["-o", "$X", "-c", "x"], 1), (["-x", "--rcfile=$X", "x"], 1), (["-c", "-$X", "x"], 1),
        ]
        for args, expected in rows:
            with self.subTest(args=args):
                self.assertEqual(guard.unsure_option(args), expected)


class ParseErrorAndInputTests(RunawayCase):
    def test_a_command_the_lexer_cannot_read_falls_through(self):
        for command in ("pgrep -f 'unterminated", 'pkill -f "unterminated', "echo $(pgrep -f vite", "pgrep -f `vite"):
            with self.subTest(command=command):
                self.assertIsNone(self.reason(command))
                self.assertEqual(guard.classify_bash(command), "destroy")  # the normal classification still decides

    def test_a_lexer_error_inside_the_check_is_not_a_deny(self):
        for error in (guard.ParseError("x"), ValueError("x"), RecursionError()):
            with self.subTest(error=type(error).__name__):
                with unittest.mock.patch.object(guard, "scan_runaway", side_effect=error):
                    self.assertIsNone(self.reason("pgrep -f vite"))

    def test_odd_inputs_are_ignored(self):
        for tool, tool_input in (("Bash", None), ("Bash", {}), ("Bash", {"command": None}), ("Bash", {"command": 5}),
                                 ("Bash", {"command": ["pgrep", "-f", "vite"]}), ("Bash", {"command": ""}),
                                 ("Bash", {"command": "   "}), ("Bash", "pgrep -f vite"), ("Bash", []),
                                 ("Write", {"command": "pgrep -f vite"}), ("Read", {"file_path": "pgrep -f vite"}),
                                 ("mcp__x__run", {"command": "pgrep -f vite"}), (None, {"command": "pgrep -f vite"})):
            with self.subTest(tool=tool, tool_input=str(tool_input)[:40]):
                self.assertIsNone(guard.runaway_reason(tool, tool_input))

    def test_a_command_over_the_size_limit_is_left_to_the_classifier(self):
        command = "pgrep -f vite " + "a" * guard.MAX_COMMAND_CHARS
        self.assertIsNone(self.reason(command))
        self.assertEqual(guard.classify_bash(command), "destroy")

    def test_nul_and_control_characters_do_not_crash(self):
        for command in ("pgrep -f 'a\x00b'", "pgrep -f 'a\x01b'", "pgrep -f '\x05psubst\x05'", "\x00", "pgrep\t-f\tvite"):
            with self.subTest(command=repr(command)):
                self.reason(command)

    def test_shell_internals_in_the_text_do_not_hide_a_match(self):
        # the lexer marks a single-quoted $ with \x01 and substitutions with \x00subst\x00: neither may leak or hide
        self.assertIsNotNone(self.reason(looped("bash -c 'echo $HOME; pgrep -f vite'")))
        self.assertIsNotNone(self.reason("echo $(date) && pkill -f vite"))
        self.assertIsNone(self.reason("echo '$(date)' && pkill -f '[v]ite$'"))


class ComplexityTests(RunawayCase):
    """Time is linear in the command size, with at most RUNAWAY_MAX_DEPTH nested re-lexes; the bound is a generous
    wall-clock limit for a loaded machine, not a benchmark."""

    LIMIT_S = 20.0

    def timed(self, command):
        started = time.perf_counter()
        reason = self.reason(command)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, self.LIMIT_S, f"took {elapsed:.1f}s for {len(command)} characters")
        return reason

    def test_a_very_long_command_is_not_quadratic(self):
        filler = "a" * 150_000
        self.assertIsNone(self.timed(f"echo {filler}; pgrep -f '[v]ite'"))
        self.assertIsNotNone(self.timed(f"echo {filler}; pkill -f vite"))
        self.assertIsNone(self.timed("true; " * 30_000))

    def test_many_loops_and_pipes_stay_linear(self):
        self.assertIsNone(self.timed("while read l; do sleep 1; done < f; " * 4_000))
        self.assertIsNotNone(self.timed("for i in 1; do sleep 1; done; " * 4_000 + "while true; do sleep 1; done"))
        self.assertIsNone(self.timed("tail -n 1 f | head -n 1; " * 4_000))

    def test_a_pattern_that_could_backtrack_forever_is_answered_at_once(self):
        tail = "; echo " + "a" * 100_000
        for pattern in ("(a+)+$", "(a*)*b", "a*a*a*a*a*b", "(a|aa)+c", "a?a?a?a?a?a?a?a?a?a?a?a?aaaaaaaaaaaa",
                        ".*.*.*.*x", "(.*)*x"):
            with self.subTest(pattern=pattern):
                reason = self.timed(f"pkill -f '{pattern}'{tail}")
                self.assertIsNotNone(reason)  # compared literally: the pattern is in the command

    def test_one_open_repeat_on_a_short_text_is_still_read_as_a_regex(self):
        self.assertIsNotNone(self.reason("pkill -f 'vite.*dev' # vite dev"))
        self.assertIsNone(self.reason("pkill -f 'zz.*[v]ite'"))

    def test_nesting_beyond_the_depth_cap_is_not_scanned_and_does_not_fail(self):
        def nest(levels, inner):
            for _ in range(levels):
                inner = "echo $(" + inner + ")"
            return inner

        self.assertIsNotNone(self.reason(nest(guard.RUNAWAY_MAX_DEPTH, "pkill -f vite")))
        deep = nest(guard.RUNAWAY_MAX_DEPTH + 25, "pkill -f vite")
        self.assertIsNone(self.timed(deep))
        self.assertIn(guard.classify_bash(deep), base.SEVERITY)


class HookDecisionTests(base.ModeFixture):
    """The check denies in every mode, and only on a positive match."""

    def call(self, tool, tool_input, **env):
        text, code = guard.run(json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                                           "cwd": str(self.project)}, ensure_ascii=False), self.env(**env))
        self.assertEqual(code, 0)
        return json.loads(text)["hookSpecificOutput"] if text else None

    def test_runaway_commands_are_denied_in_every_mode_including_yolo(self):
        samples = ["pkill -f vite", looped("pgrep -f vite"), "until grep -q x f; do sleep 5; done", "tail -f log", "sleep infinity"]
        for mode in base.MODES:
            self.set_global({"mode": mode})
            for command in samples:
                with self.subTest(mode=mode, command=command):
                    out = self.call("Bash", {"command": command})
                    self.assertEqual(out["permissionDecision"], "deny")
                    self.assertIn("crew-guard:", out["permissionDecisionReason"])
                    self.assertIn("every mode, yolo included", out["permissionDecisionReason"])
                    self.assertNotIn("ccrew mode", out["permissionDecisionReason"])  # the mode is not the way out

    def test_a_local_mode_does_not_switch_it_off(self):
        self.set_global({"mode": "strict"})
        self.set_local({"mode": "yolo"})
        self.assertEqual(self.call("Bash", {"command": "pkill -f vite"})["permissionDecision"], "deny")

    def test_the_decision_for_everything_else_is_unchanged(self):
        matrix = {"strict": {"echo hi": None, "rm -rf x": "deny", "kubectl apply -f x": "deny"},
                  "ask": {"echo hi": None, "rm -rf x": "ask", "kubectl apply -f x": "ask"},
                  "yolo": {"echo hi": "allow", "rm -rf x": "allow", "pgrep -f '[v]ite'": "allow",
                           "timeout 60 bash -c 'until test -f x; do sleep 1; done'": "allow"}}
        for mode, rows in matrix.items():
            self.set_global({"mode": mode})
            for command, expected in rows.items():
                with self.subTest(mode=mode, command=command):
                    out = self.call("Bash", {"command": command})
                    self.assertEqual(out["permissionDecision"] if out else None, expected)

    def test_other_tools_are_not_checked(self):
        self.set_global({"mode": "yolo"})
        for tool, tool_input in (("Write", {"file_path": "notes.txt", "content": "pgrep -f vite"}),
                                 ("Grep", {"pattern": "tail -f"}), ("mcp__srv__get_docs", {"query": "sleep infinity"})):
            with self.subTest(tool=tool):
                out = self.call(tool, tool_input)
                self.assertNotIn("every mode", json.dumps(out))

    def test_the_mode_warning_still_reaches_the_model_with_a_runaway_deny(self):
        self.set_global("{not json")
        out = self.call("Bash", {"command": "pkill -f vite"})
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("unreadable", out["additionalContext"])

    def test_a_command_the_check_cannot_read_gets_the_normal_decision(self):
        self.set_global({"mode": "strict"})
        out = self.call("Bash", {"command": "pgrep -f 'unterminated"})
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertNotIn("never ends", out["permissionDecisionReason"])
        self.assertIn("confirmation strict", out["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
