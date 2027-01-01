"""Tests for the 0.5.0 settings: the renamed verbs and their guard classes, the new defaults, and the never-asked state
(confirmation yolo and agent-decision auto).

Run: python3 -m unittest discover -s install -p 'test_settings_050.py'

Python 3.8+, standard library only. Every file is written under .cache/, never in the user's own folders.
"""
import json
import unittest
from unittest import mock

import test_decide as base
import test_guard

guard = test_guard.guard
decide = base.decide

# (new spelling, old spelling): the guard must judge both the same, in every form Claude could write them
PAIRS = [
    ("ccrew confirmation", "ccrew mode"), ("ccrew confirmation yolo --global", "ccrew mode yolo --global"),
    ("ccrew confirmation ask --local", "ccrew mode ask --local"),
    ("ccrew confirmation strict --global", "ccrew mode strict --global"),
    ("ccrew confirmation $X --global", "ccrew mode $X --global"),
    ("ccrew -- confirmation yolo --global", "ccrew -- mode yolo --global"),
    ("echo yolo | xargs ccrew confirmation", "echo yolo | xargs ccrew mode"),
    ("ccrew agent-decision", "ccrew decide"), ("ccrew agent-decision status", "ccrew decide status"),
    ("ccrew agent-decision manual --global", "ccrew decide ask --global"),
    ("ccrew agent-decision auto --global", "ccrew decide auto --global"),
    ("ccrew agent-decision approve 'x' --global", "ccrew decide approve 'x' --global"),
    ("ccrew agent-decision revoke all --global", "ccrew decide revoke all --global"),
    ("ccrew agent-decision $X --global", "ccrew decide $X --global"),
    ("echo approve | xargs ccrew agent-decision", "echo approve | xargs ccrew decide"),
    ("$P agent-decision approve x", "$P decide approve x"),
    ("bash -c 'ccrew agent-decision approve x --global'", "bash -c 'ccrew decide approve x --global'"),
    ("python3 ccrew.py agent-decision approve x", "python3 ccrew.py decide approve x"),
    ("tool agent-decision approve x", "tool decide approve x"),
    ("ccrew agent-profile", "ccrew profile"), ("ccrew agent-profile deep --global", "ccrew profile deep --global"),
    ("python3 prefs.py agent-profile deep --global", "python3 prefs.py profile deep --global"),
    ("python3 decide.py manual --global", "python3 decide.py ask --global"),
]


class AliasGuardClassTests(unittest.TestCase):
    def test_every_new_spelling_has_the_class_of_the_old_one(self):
        for new, old in PAIRS:
            with self.subTest(new=new):
                self.assertEqual(guard.classify_bash(new), guard.classify_bash(old))

    def test_the_new_spellings_cannot_loosen(self):
        for command, expected in (("ccrew confirmation yolo --global", "secret"),
                                  ("ccrew agent-decision auto --global", "locked"),
                                  ("ccrew agent-decision approve x --global", "locked"),
                                  ("ccrew agent-profile deep --global", "change"),
                                  ("ccrew agent-decision manual --global", "read")):
            with self.subTest(command=command):
                self.assertEqual(guard.classify_bash(command), expected)

    def test_the_hook_runner_of_the_answer_hook_is_not_for_claude(self):
        self.assertEqual(guard.classify_bash("python3 decide.py answer"), "locked")


class NeverAskedTests(base.Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg = self.root / "home/.claude"  # only the account's own folder counts
        self.cfg.mkdir(parents=True)
        self.env = dict(self.env, CLAUDE_CONFIG_DIR=str(self.cfg), CLAUDE_CREW_CACHE=str(self.root / "cache"),
                        CLAUDE_PROJECT_DIR=str(self.proj))
        patcher = mock.patch.object(decide._import_sibling("crew_guard"), "os_user_home", return_value=str(self.root / "home"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def configure(self, confirmation=None, decision=None):
        if confirmation is not None:
            self.write(self.cfg / "claude-crew" / "mode.json", {"mode": confirmation})
        if decision is not None:
            self.write(self.global_path, {"mode": decision})

    def hook_out(self, verb, **event):
        event = dict({"session_id": "s1", "prompt_id": "p1", "cwd": str(self.proj)}, **event)
        with mock.patch.object(decide, "crew_is_off", return_value=False):
            code, out, _ = self.run_hook(verb, json.dumps(event))
        self.assertEqual(code, 0)
        return json.loads(out)["hookSpecificOutput"] if out else None

    def run_hook(self, verb, stdin):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = decide.main([verb], env=dict(self.env), cwd=str(self.proj), stdin=stdin)
        return code, out.getvalue(), ""

    def ask(self):
        return self.hook_out("ask-gate", tool_name="AskUserQuestion")

    def answer(self, event="PermissionRequest", **fields):
        fields.setdefault("tool_name", "Bash")
        return self.hook_out("answer", hook_event_name=event, **fields)

    def test_every_question_is_denied_with_yolo_and_auto(self):
        self.configure("yolo", "auto")
        for _ in range(3):
            self.assertEqual(self.ask()["permissionDecision"], "deny")

    def test_permission_requests_are_allowed_with_yolo_and_auto(self):
        self.configure("yolo", "auto")
        self.assertEqual(self.answer()["decision"], {"behavior": "allow"})

    def test_a_plan_waits_for_the_users_own_answer(self):
        for confirmation, decision in (("yolo", "auto"), ("yolo", "manual"), ("ask", "auto"), ("strict", "manual")):
            with self.subTest(confirmation=confirmation, decision=decision):
                self.configure(confirmation, decision)
                self.assertIsNone(self.answer(tool_name="ExitPlanMode", tool_input={"plan": "p"}))
        self.assertIn("plan mode only when the user asks", decide.NEVER_ASK_REASON)

    def test_an_elicitation_is_accepted_only_when_it_needs_no_value(self):
        self.configure("yolo", "auto")
        self.assertEqual(self.answer("Elicitation", mode="form")["action"], "accept")
        for fields in ({"requested_schema": {"properties": {"password": {}}}}, {"mode": "url"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.answer("Elicitation", **fields)["action"], "decline")

    def test_any_other_state_answers_nothing(self):
        for confirmation, decision in ((None, None), ("yolo", None), ("ask", "auto"), ("strict", "auto"),
                                       ("yolo", "manual"), ("yolo", "ask"), ("broken", "auto")):
            with self.subTest(confirmation=confirmation, decision=decision):
                for path in (self.cfg / "claude-crew" / "mode.json", self.global_path):
                    if path.exists():
                        path.unlink()
                self.configure(confirmation, decision)
                self.assertIsNone(self.answer())

    def test_a_project_folder_cannot_switch_it_on_and_may_switch_it_off(self):
        self.write(self.local_path, {"mode": "yolo", "decide": {"mode": "auto"}})
        self.assertIsNone(self.answer())
        self.configure("yolo", "auto")
        self.write(self.local_path, {"decide": {"mode": "manual"}})
        self.assertIsNone(self.answer())

    def test_a_sibling_parent_or_relative_config_folder_never_counts(self):
        import os
        import shutil
        self.configure("yolo", "auto")
        own = self.cfg
        shutil.copytree(own, self.root / "cfg", dirs_exist_ok=True)
        shutil.copytree(own / "claude-crew", self.root / "claude-crew")
        for folder in (self.root / "cfg", self.root, os.path.relpath(own)):
            with self.subTest(folder=str(folder)):
                self.env["CLAUDE_CONFIG_DIR"] = str(folder)
                self.assertIsNone(self.answer())

    def test_defaults_and_fail_closed(self):
        env = dict(self.env)
        self.assertEqual(guard.resolve_mode(env, str(self.proj))[:2], ("ask", "default"))
        self.assertEqual(self.resolve().mode, "manual")
        for broken in ("{", "[]", "{}", {"mode": "loose"}, {"projects": []}):
            with self.subTest(broken=broken):
                self.write(self.cfg / "claude-crew" / "mode.json", broken)
                self.assertEqual(guard.resolve_mode(env, str(self.proj))[0], "strict")

    def test_the_profile_hook_fills_fast_when_nothing_is_set(self):
        import prefs
        res = prefs.resolve(dict(self.env), str(self.proj))
        self.assertEqual((res["profile"], res.values["profile"].source), ("fast", "default"))
        filled = prefs.filled_input({"subagent_type": "backend-engineer"}, res["profile"])
        self.assertEqual((filled["model"], filled["effort"]), ("sonnet", "medium"))


if __name__ == "__main__":
    unittest.main()
