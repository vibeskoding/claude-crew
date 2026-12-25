"""Tests for the text of a locked deny: it names every cause, each file once as it was written, and a way forward that works.

Run: python3 -m unittest discover -s install -p 'test_deny_reasons.py'

The rows are strings that are only classified. Python 3.8+, standard library only.
"""
import json
import re
import unittest
from unittest import mock

import test_guard as base

guard = base.guard
HOME = "/home/u"
FOLDER = "~/.claude/claude-crew"
FILES, VARIABLE = "may change claude-crew's own files", "Write the value literally"
USER, LIMIT = "only the user can add a standing approval, in every mode", "is a hard limit"
CAUSES = (LIMIT, FILES, VARIABLE, USER)
SHOWN = re.compile(r"own files \((.*?)\), which")

REASONS = [  # (command, the causes its reason names)
    # the decide tool, one of its files, or both in one call
    ("python3 -c \"import decide; print(open('decide.json').read())\"", (FILES, USER)), ("python3 -c \"print(open('decide.json').read())\"", (FILES,)),
    ("python3 -c 'import decide' decide.json", (FILES, USER)), ("python3 -c 'import decide'", (USER,)), ("tool decide.json", (FILES,)),
    ("python3 - <<'E'\nimport decide\nopen('decide.json')\nE", (FILES, USER)), ("python3 - <<'E'\nopen('decide.json')\nE", (FILES,)),
    ("tool $D/decide.py approve", (VARIABLE, USER)), ("cat $D/decide.json", (VARIABLE,)), ("$P decide approve x", (USER,)),
    ("ccrew decide approve x", (USER,)), ("ccrew on --global", (USER,)),
    # a later cause hides no earlier one, in either order
    ("cat $D/decide.json; ccrew decide approve x", (VARIABLE, USER)), ("ccrew decide approve x; cat $D/decide.json", (VARIABLE, USER)),
    ("cp x $D/mode.json; rm -rf ~", (LIMIT, VARIABLE)), (f"touch {FOLDER}/x; rm -rf ~", (LIMIT, FILES)), (f"rm -rf ~; touch {FOLDER}/x", (LIMIT, FILES)),
    (f"touch {FOLDER}/x; cp y $D/mode.json; rm -rf ~; ccrew on --global", CAUSES), ("rm -rf ~", (LIMIT,)), ("cp x $D/mode.json", (VARIABLE,)),
]

SHOWN_FILES = [  # (command, the files its reason shows)
    (f"cp a {FOLDER}/decide.json; cp b {HOME}/.claude/claude-crew/decide.json", f"{FOLDER}/decide.json"),
    (f"cp a {FOLDER}/decide.json; cp b {FOLDER}//decide.json; cp c {FOLDER}/./decide.json", f"{FOLDER}/decide.json"),
    (f"cp a {FOLDER}/mode.json; cp b {FOLDER}/decide.json", f"{FOLDER}/mode.json, {FOLDER}/decide.json"),
    (f"dd of={FOLDER}/mode.json", f"{FOLDER}/mode.json"), (f"tool --out={FOLDER}/mode.json", f"{FOLDER}/mode.json"),
    (f"sed -i s/a/b/ {HOME}/.claude/claude-crew/Mode.json", f"{HOME}/.claude/claude-crew/Mode.json"),
    ("python3 -c \"print(open('decide.json').read())\"", "decide.json"),
    ("cd app && black app/update.py", "app/update.py"), ("cp a my-decide.json", "my-decide.json"), ("cd app && dd if=a of=update.py", "update.py"),
    ("cd app && scp a host:update.py", "update.py"),("git add install/guard/crew_guard.py && git commit -m x", "install/guard/crew_guard.py"),
]
CLONE = "In a clone of claude-crew"
CLONES = ("git add install/guard/crew_guard.py && git commit -m x", "sed -n 5,9p install/guard/crew_guard.py; ls", "cd app && black app/update.py", "cp a /src/claude-crew/install/guard/crew_guard.py")
RUNTIME = (f"cp a {FOLDER}/crew_guard.py", f"cd {FOLDER} && cp a decide.json", f"touch {FOLDER}/x", f"cp a install/guard/crew_guard.py; cp a {FOLDER}/crew_guard.py", "cp x $D/mode.json", "ccrew on --global")
UNKNOWN_TARGETS = {"echo x > (a|b)/c": "a/c, b/c"}  # (command, what its ask names)
DELETES = ("rm -rf /opt/x", "rm $f", "rm -rf /opt/x; echo x > (a|b)/c")
OUTSIDE = "asks before deleting outside the project"


class DenyReasonTests(unittest.TestCase):
    def reason(self, command: str, mode: str = "strict", decision: str = "deny") -> str:
        call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": HOME + "/proj"}
        with mock.patch.object(guard, "resolve_all", return_value=(mode, "global", None, None)):
            text, _ = guard.run(json.dumps(call), {"HOME": HOME, "PATH": "/usr/bin:/bin", "PWD": HOME})
        answer = json.loads(text)["hookSpecificOutput"]
        self.assertEqual(answer["permissionDecision"], decision)
        return answer["permissionDecisionReason"]

    def test_a_file_of_a_clone_gets_steps_that_work(self):
        for command in CLONES:
            with self.subTest(command=command):
                self.assertIn(CLONE, self.reason(command))
        for command in RUNTIME:
            with self.subTest(command=command):
                self.assertNotIn(CLONE, self.reason(command))
        for command in ("cat install/guard/crew_guard.py", "grep -n x install/guard/crew_guard.py", "git add -u", "git add -u && git commit -m x"):
            with self.subTest(command=command):
                self.assertIn(guard.classify_command(command), ("read", "unknown"))
        for tool, expected in (("Read", "read"), ("Edit", "unknown"), ("Write", "unknown")):
            self.assertEqual(guard.classify(tool, {"file_path": "/src/clone/install/guard/crew_guard.py"}), expected)

    def test_an_ask_says_whether_it_is_about_a_delete_or_about_what_is_not_known(self):
        for command, names in UNKNOWN_TARGETS.items():
            with self.subTest(command=command):
                reason = self.reason(command, "ask", "ask")
                self.assertIn(f"cannot know before it runs what it writes to, deletes, or runs ({names})", reason)
                self.assertNotIn(OUTSIDE, reason)
        for command in DELETES:
            with self.subTest(command=command):
                self.assertIn(OUTSIDE, self.reason(command, "ask", "ask"))

    def test_a_lock_without_a_known_cause_does_not_speak_of_approvals(self):
        with mock.patch.object(guard, "classify", return_value="locked"):
            reason = self.reason("ls")
        self.assertIn("blocked in every mode", reason)
        self.assertNotIn("approval", reason)

    def test_the_reason_names_every_cause_and_no_other(self):
        for command, expected in REASONS:
            with self.subTest(command=command):
                reason = self.reason(command)
                self.assertEqual({cause for cause in CAUSES if cause in reason}, set(expected))
                self.assertEqual(f"blocked for {len(expected)} reasons" in reason, len(expected) > 1)

    def test_a_file_is_shown_once_and_as_it_was_written(self):
        for command, expected in SHOWN_FILES:
            with self.subTest(command=command):
                self.assertEqual(SHOWN.search(self.reason(command)).group(1), expected)

    def test_the_causes_of_one_call_do_not_reach_the_next(self):
        self.reason(f"touch {FOLDER}/x; cp y $D/mode.json; rm -rf ~; ccrew on --global")
        self.assertNotIn("reasons:", self.reason("rm -rf ~"))
        self.assertEqual({cause for cause in CAUSES if cause in self.reason("ccrew on --global")}, {USER})

    def test_the_way_forward_that_a_reason_names_is_open(self):
        for command in ("ccrew decide status", f"cat {FOLDER}/decide.json", f"ls {FOLDER}", f"grep x {FOLDER}/mode.json", "cat /tmp/out/decide.json"):
            with self.subTest(command=command):
                self.assertIn(guard.classify_command(command), ("read", "unknown"))

    def test_a_long_call_stays_fast(self):
        names = " ".join(f"{FOLDER}/f{i}" for i in range(4000))
        self.assertIn("and 3997 more", self.reason("touch " + names))


if __name__ == "__main__":
    unittest.main()
