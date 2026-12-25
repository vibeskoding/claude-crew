"""Tests for guard/crewoff.py: the crew switch (`ccrew off` / `ccrew on`).

Run: cd install && python3 -m unittest test_crewoff

Each test builds a throwaway config folder and project under .cache/test-crewoff and passes its environment to the
module, so nothing of the user's is read or written. Python 3.8+, standard library only.
"""
import contextlib
import importlib.util
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

GUARD_DIR = Path(__file__).resolve().parent / "guard"
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-crewoff" / str(os.getpid())
if str(GUARD_DIR) not in sys.path:
    sys.path.insert(0, str(GUARD_DIR))
import crewoff  # noqa: E402
import crew_guard as guard  # noqa: E402
import decide  # noqa: E402

GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(SCRATCH)}
CALLS = itertools.count(1)
AGENTS = ("tech-lead", "backend-engineer", "qa-engineer")
SKILLS = ("e2e-testing", "operating-principles", "ccrew-status")


def load_module(name: str):
    spec = importlib.util.spec_from_file_location(f"crewoff_test_{name}", GUARD_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


class Sandbox(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH)).resolve()
        self.cfg, self.proj, self.cache = self.root / "cfg", self.root / "proj", self.root / "cache"
        for folder in (self.cfg, self.proj, self.cache):
            folder.mkdir()
        (self.proj / ".git").mkdir()  # the scratch folder sits inside this repository: make the project its own root
        self.env = {"HOME": str(self.root / "home"), "CLAUDE_CONFIG_DIR": str(self.cfg), "CLAUDE_CREW_CACHE": str(self.cache),
                    "CLAUDE_PROJECT_DIR": str(self.proj)}
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.install_crew(self.cfg, "global")

    # ---- fixtures

    @staticmethod
    def write(path: Path, content) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    def install_crew(self, base: Path, scope: str, agents=AGENTS, skills=SKILLS) -> None:
        """What an install leaves: definition files plus the manifest that lists them (paths relative to the install base)."""
        folder, prefix = (base, "") if scope == "global" else (base / ".claude", ".claude/")
        files = {}
        for agent in agents:
            self.write(folder / "agents" / f"{agent}.md", f"---\nname: {agent}\n---\n")
            files[f"{prefix}agents/{agent}.md"] = "h"
        for skill in skills:
            self.write(folder / "skills" / skill / "SKILL.md", f"---\nname: {skill}\n---\n")
            self.write(folder / "skills" / skill / "reference.md", "x")
            files[f"{prefix}skills/{skill}/SKILL.md"] = "h"
            files[f"{prefix}skills/{skill}/reference.md"] = "h"
        self.write(folder / ".claude-crew.json", {"tool": "claude-crew", "scope": scope, "files": files})

    @property
    def store(self) -> Path:
        return self.cfg / "claude-crew" / "crewoff.json"

    def session_file(self, session: str) -> Path:
        return self.cfg / "claude-crew" / f"crewoff-{session}.json"

    def session_files(self) -> list:
        """The per-session switch files; crewoff.json is the store, not one of them."""
        folder = self.cfg / "claude-crew"
        return sorted(p.name for p in folder.iterdir() if p.name.startswith("crewoff-")) if folder.is_dir() else []

    @property
    def local_file(self) -> Path:
        return self.proj / ".claude" / "claude-crew.local.json"

    def run_main(self, *argv, env=None, cwd=None, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = crewoff.main(list(argv), env=dict(env or self.env), cwd=str(cwd or self.proj), stdin=stdin)
        return code, out.getvalue(), err.getvalue()

    def switch(self, state, scope, env=None):
        code, _, err = self.run_main(state, scope, *(["s1"] if scope == "--session" else []), env=env)
        self.assertEqual(code, 0, err)

    def resolve(self, session=None, env=None):
        return crewoff.resolve(dict(env or self.env), str(self.proj), session)

    def hook(self, verb, event, env=None):
        """Run a hook through main(); returns the printed JSON, or None for no output. Always exit 0."""
        text = event if isinstance(event, str) else json.dumps(event)
        code, out, err = self.run_main(verb, env=env, stdin=text)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out) if out else None

    def gate(self, tool, tool_input, session="s1", call=None, env=None, **extra):
        """One tool call; every call gets its own tool_use_id unless `call` repeats one (the other install's copy)."""
        event = {"session_id": session, "cwd": str(self.proj), "hook_event_name": "PreToolUse", "tool_name": tool,
                 "tool_input": tool_input, "tool_use_id": call if call is not None else f"toolu_{next(CALLS)}", **extra}
        out = self.hook("gate", event, env)
        return out["hookSpecificOutput"] if out else None

    def agent(self, name, **kw):
        return self.gate("Agent", {"subagent_type": name, "prompt": "x", "description": "d"}, **kw)

    def skill(self, name, **kw):
        return self.gate("Skill", {"skill": name}, **kw)

    def prompt(self, text, session="s1", env=None, **extra):
        return self.hook("prompt", {"session_id": session, "cwd": str(self.proj), "hook_event_name": "UserPromptSubmit",
                                    "prompt": text, **extra}, env)

    def session_start(self, session="s1", source="startup", env=None):
        return self.hook("hook", {"session_id": session, "cwd": str(self.proj), "hook_event_name": "SessionStart",
                                  "source": source}, env)

    def assertDenied(self, result):
        self.assertIsNotNone(result)
        self.assertEqual((result["hookEventName"], result["permissionDecision"]), ("PreToolUse", "deny"))
        return result["permissionDecisionReason"]


class ResolutionTests(Sandbox):
    def test_the_default_is_on(self):
        res = self.resolve()
        self.assertEqual((res.off, res.source, res.warnings), (False, "default", []))

    def test_off_and_on_globally_persist_across_sessions(self):
        self.switch("off", "--global")
        self.assertEqual((self.resolve("s1").off, self.resolve("s2").off, self.resolve().source), (True, True, "global"))
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o600)
        self.switch("on", "--global")
        self.assertEqual((self.resolve("s1").off, self.resolve("s2").off), (False, False))

    def test_a_project_switch_applies_to_that_project_only_and_beats_the_global_one(self):
        other = self.root / "other"
        (other / ".git").mkdir(parents=True)
        self.switch("off", "--local")
        self.assertEqual((self.resolve().off, self.resolve().source), (True, "local"))
        self.assertFalse(crewoff.resolve(dict(self.env, CLAUDE_PROJECT_DIR=str(other)), str(other)).off)
        self.switch("off", "--global")
        self.switch("on", "--local")  # this project's entry beats the top level
        self.assertEqual((self.resolve().off, self.resolve().source), (False, "local"))
        self.assertTrue(crewoff.resolve(dict(self.env, CLAUDE_PROJECT_DIR=str(other)), str(other)).off)

    def test_a_session_switch_does_not_leak_to_another_session_or_the_cli(self):
        self.switch("off", "--session")
        self.assertEqual((self.resolve("s1").off, self.resolve("s1").source), (True, "session"))
        self.assertEqual((self.resolve("s2").off, self.resolve(None).off), (False, False))
        self.assertEqual(self.session_files(), ["crewoff-s1.json"])
        self.assertEqual(self.session_file("s1").stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.store.exists())

    def test_a_session_on_beats_a_global_or_project_off_and_says_so(self):
        self.switch("off", "--global")
        self.switch("on", "--session")
        res = self.resolve("s1")
        self.assertEqual((res.off, res.source, res.lowered), (False, "session", True))
        self.assertTrue(self.resolve("s2").off)

    def test_the_environment_variable_switches_one_run_and_beats_everything(self):
        for value, expected in (("1", True), ("true", True), ("YES", True), (" on ", True), ("0", False), ("", False),
                                ("false", False), ("off", False), ("2", False), ("no", False)):
            with self.subTest(value=value):
                self.assertEqual(self.resolve(env=dict(self.env, CLAUDE_CREW_OFF=value)).off, expected)
        self.switch("on", "--session")
        res = self.resolve("s1", env=dict(self.env, CLAUDE_CREW_OFF="1"))
        self.assertEqual((res.off, res.source), (True, "env"))
        self.assertFalse(self.resolve("s1").off)  # a run without the variable is back to normal

    def test_a_project_file_may_only_say_off(self):
        self.write(self.local_file, {"crew": "off"})
        res = self.resolve()
        self.assertEqual((res.off, res.source, res.file), (True, "project-file", self.local_file))
        self.switch("on", "--session")  # even the user's session words do not beat a file that tightens
        self.assertTrue(self.resolve("s1").off)
        self.write(self.local_file, {"crew": {"state": "off"}})
        self.assertTrue(self.resolve().off)
        for body in ({"crew": "on"}, {"crew": {"state": "on"}}, {"crew": 1}, {"crew": ["off"]}, {"crew": None}, {"other": "off"}):
            self.write(self.local_file, body)
            with self.subTest(body=body):
                self.assertEqual(self.resolve("s9").off, False)
        self.write(self.local_file, {"crew": "on"})
        self.assertIn("ignored except \"off\"", self.resolve().warnings[0])
        self.write(self.local_file, "{not json")
        self.assertEqual((self.resolve("s9").off, self.resolve("s9").warnings), (False, []))

    def test_a_loosening_file_in_the_project_cannot_undo_a_global_off(self):
        self.switch("off", "--global")
        self.write(self.local_file, {"crew": "on"})
        self.assertTrue(self.resolve().off)

    def test_an_unreadable_or_invalid_store_counts_as_off_with_a_warning_and_is_never_overwritten(self):
        for raw in ("{broken", "[]", "null", '{"state": "maybe"}', '{"state": 1}', '{"projects": []}',
                    '{"projects": {"%s": {"state": "x"}}}', '{"projects": {"%s": 5}}'):
            if "%s" in raw:
                raw = raw % decide.project_key(dict(self.env), str(self.proj))
            with self.subTest(raw=raw):
                self.write(self.store, raw)
                res = self.resolve()
                self.assertTrue(res.off)
                self.assertTrue(res.warnings)
                before = self.store.read_text(encoding="utf-8")
                if raw in ("{broken", "[]", "null"):
                    code, _, err = self.run_main("on", "--global")
                    self.assertEqual(code, 1, err)
                    self.assertEqual(self.store.read_text(encoding="utf-8"), before)

    def test_invalid_session_ids_and_unusable_session_files_are_ignored(self):
        self.switch("off", "--session")
        for bad in ("../x", "a/b", "", "a b", "x" * 129, None, 5, ["s1"]):
            with self.subTest(session=bad):
                self.assertFalse(self.resolve(bad).off)
        mine = self.session_file("s1")
        mine.write_text("{broken")
        self.assertFalse(self.resolve("s1").off)
        mine.write_text('{"state": "maybe"}')
        self.assertFalse(self.resolve("s1").off)
        mine.unlink()
        real = self.cfg / "real.json"
        real.write_text('{"state": "off"}')
        mine.symlink_to(real)  # a link is refused
        self.assertFalse(self.resolve("s1").off)

    def test_old_session_files_are_pruned_when_a_new_one_is_written(self):
        self.switch("off", "--session")
        self.switch("off", "--global")  # the store is not a session file and is never pruned
        old = self.session_file("old")
        old.write_text('{"state": "off"}')
        long_ago = old.stat().st_mtime - crewoff.SESSION_MAX_AGE_S - 10
        os.utime(old, (long_ago, long_ago))
        crewoff.write_session(dict(self.env), "s2", "off", "test")
        self.assertEqual(self.session_files(), ["crewoff-s1.json", "crewoff-s2.json"])
        self.assertTrue(self.store.is_file())


class NameTests(Sandbox):
    """Which agents and skills are the crew's."""

    def crew(self, kind, name, cwd=None):
        return crewoff.is_crew_definition(kind, name, dict(self.env), str(cwd or self.proj))

    def test_installed_names_are_the_crews_and_others_are_not(self):
        for name in AGENTS:
            self.assertTrue(self.crew("agent", name), name)
        for name in SKILLS:
            self.assertTrue(self.crew("skill", name), name)
        for name in ("general-purpose", "Explore", "Plan", "my-reviewer", "tech-lead-2", "tech", ""):
            self.assertFalse(self.crew("agent", name), name)
        for name in ("my-skill", "e2e", "e2e-testing-2", "commit", ""):
            self.assertFalse(self.crew("skill", name), name)

    def test_a_kind_is_not_mixed_up(self):
        self.assertFalse(self.crew("agent", "e2e-testing"))
        self.assertFalse(self.crew("skill", "tech-lead"))

    def test_the_plugin_prefix_is_the_crews_whatever_the_manifests_say(self):
        (self.cfg / ".claude-crew.json").unlink()
        for kind in ("agent", "skill"):
            self.assertTrue(self.crew(kind, "agent-crew:anything"))
            self.assertTrue(self.crew(kind, "AGENT-CREW:Tech-Lead"))
            self.assertFalse(self.crew(kind, "tech-lead"))  # no manifest, no plugin prefix: not known as the crew's
            self.assertFalse(self.crew(kind, "other-plugin:tech-lead"))

    def test_spelling_variants_match_as_claude_code_compares_names(self):
        for name in ("E2E-Testing", "e2e-testing ", " e2e-testing", "e2e\u200b-testing", "e2e\u2011testing", "e2e\u2013testing",
                     "\uff45\uff12\uff45-testing", "E2E -testing", "e2e-testing\x00"):
            with self.subTest(name=name):
                self.assertTrue(self.crew("skill", name))
        self.assertFalse(self.crew("skill", "e2\u0435-testing"))  # a Cyrillic look-alike letter is a different name

    def test_a_project_install_is_listed_by_its_own_manifest(self):
        shutil.rmtree(self.cfg)
        self.cfg.mkdir()
        self.install_crew(self.proj, "project", agents=("tech-lead",), skills=("e2e-testing",))
        self.assertTrue(self.crew("agent", "tech-lead"))
        self.assertTrue(self.crew("skill", "e2e-testing"))
        self.assertFalse(self.crew("agent", "backend-engineer"))
        nested = self.proj / "a" / "b"
        nested.mkdir(parents=True)
        self.assertTrue(self.crew("agent", "tech-lead", cwd=nested))

    def unlist(self, rel):
        """The file stays but the global manifest no longer lists it: it is the user's own."""
        path = self.cfg / ".claude-crew.json"
        manifest = json.loads(path.read_text())
        del manifest["files"][rel]
        self.write(path, manifest)

    def test_the_users_own_project_agent_beats_the_crews_global_agent_and_is_not_blocked(self):
        """Claude Code resolves a same name by priority (facts R1: project before user); the winner decides."""
        self.write(self.proj / ".claude" / "agents" / "tech-lead.md", "---\nname: tech-lead\n---\nmine\n")
        self.assertFalse(self.crew("agent", "tech-lead"))
        self.assertTrue(self.crew("agent", "backend-engineer"))  # the other crew agents are unaffected

    def test_the_crews_global_skill_beats_a_project_skill_of_the_same_name(self):
        """Skills resolve user before project (facts R2): here the global file is the crew's, so it wins."""
        self.write(self.proj / ".claude" / "skills" / "e2e-testing" / "SKILL.md", "mine")
        self.assertTrue(self.crew("skill", "e2e-testing"))

    def test_the_crews_project_agent_beats_the_users_own_global_agent(self):
        self.unlist("agents/tech-lead.md")
        self.assertFalse(self.crew("agent", "tech-lead"))  # only the user's own file exists
        self.install_crew(self.proj, "project", agents=("tech-lead",), skills=())
        self.assertTrue(self.crew("agent", "tech-lead"))

    def test_the_users_own_personal_skill_beats_the_crews_project_skill(self):
        self.unlist("skills/e2e-testing/SKILL.md")
        self.install_crew(self.proj, "project", agents=(), skills=("e2e-testing",))
        self.assertFalse(self.crew("skill", "e2e-testing"))

    def test_a_listed_name_with_no_file_left_is_still_the_crews(self):
        shutil.rmtree(self.cfg / "skills" / "operating-principles")
        self.assertTrue(self.crew("skill", "operating-principles"))

    def test_a_crew_file_the_user_edited_is_still_the_crews(self):
        self.write(self.cfg / "agents" / "tech-lead.md", "---\nname: tech-lead\n---\nedited by the user\n")
        self.assertTrue(self.crew("agent", "tech-lead"))

    def test_broken_manifests_list_nothing(self):
        for raw in ("{broken", "[]", "null", '{"files": []}', '{"files": 3}', '{"scope": "global"}', ""):
            with self.subTest(raw=raw):
                self.write(self.cfg / ".claude-crew.json", raw)
                self.assertFalse(self.crew("agent", "tech-lead"))


class GateTests(Sandbox):
    def test_on_nothing_is_denied(self):
        for result in (self.agent("tech-lead"), self.skill("e2e-testing"), self.agent("agent-crew:tech-lead")):
            self.assertIsNone(result)

    def test_off_denies_the_crews_agents_and_skills_and_allows_everything_else(self):
        self.switch("off", "--global")
        reason = self.assertDenied(self.agent("tech-lead"))
        self.assertIn("claude-crew is off (everywhere)", reason)
        self.assertIn("'tech-lead'", reason)
        self.assertIn("! ccrew on --local|--global", reason)
        self.assertDenied(self.skill("e2e-testing"))
        self.assertDenied(self.gate("Task", {"subagent_type": "backend-engineer"}))  # the tool's former name
        self.assertDenied(self.skill("/ccrew-status"))
        self.assertDenied(self.skill("agent-crew:e2e-testing"))
        self.assertDenied(self.agent("agent-crew:tech-lead"))
        for allowed in (self.agent("general-purpose"), self.agent("Explore"), self.agent("Plan"), self.agent("my-own-agent"),
                        self.skill("my-own-skill"), self.skill("commit"), self.skill("other-plugin:e2e-testing")):
            self.assertIsNone(allowed)

    def test_on_restores_it(self):
        self.switch("off", "--global")
        self.assertDenied(self.agent("tech-lead"))
        self.switch("on", "--global")
        self.assertIsNone(self.agent("tech-lead"))
        self.assertIsNone(self.skill("e2e-testing"))

    def test_each_scope_gates_only_where_it_applies(self):
        self.switch("off", "--session")
        self.assertDenied(self.agent("tech-lead", session="s1", call="a"))
        self.assertIsNone(self.agent("tech-lead", session="s2", call="b"))  # another session
        self.assertIsNone(self.skill("e2e-testing", session="s2", call="c"))
        self.switch("on", "--session")
        self.assertIsNone(self.agent("tech-lead", session="s1", call="d"))

    def test_the_environment_variable_works_for_one_run(self):
        run = dict(self.env, CLAUDE_CREW_OFF="1")
        self.assertDenied(self.agent("tech-lead", env=run))
        self.assertIn("CLAUDE_CREW_OFF is set for this run", self.agent("tech-lead", env=run, call="x2")["permissionDecisionReason"])
        self.assertIsNone(self.agent("tech-lead", call="x3"))  # the next run, without it

    def test_the_gate_also_stops_a_subagent_calling_a_crew_skill(self):
        self.switch("off", "--global")
        self.assertDenied(self.skill("e2e-testing", agent_id="a1", agent_type="general-purpose"))

    def test_a_user_agent_that_wins_the_name_is_not_denied(self):
        self.switch("off", "--global")
        self.write(self.proj / ".claude" / "agents" / "tech-lead.md", "---\nname: tech-lead\n---\nmine\n")
        self.assertIsNone(self.agent("tech-lead"))
        self.assertDenied(self.agent("backend-engineer", call="z"))

    def test_malformed_input_fails_open_and_never_crashes(self):
        self.switch("off", "--global")
        for raw in ("", "{", "null", "[]", "42", '"x"', "\x00", "{}", '{"tool_name": "Agent"}',
                    '{"tool_name": "Agent", "tool_input": null}', '{"tool_name": "Agent", "tool_input": []}',
                    '{"tool_name": "Agent", "tool_input": {"subagent_type": null}}',
                    '{"tool_name": "Agent", "tool_input": {"subagent_type": 5}}',
                    '{"tool_name": "Agent", "tool_input": {"subagent_type": ["tech-lead"]}}',
                    '{"tool_name": "Skill", "tool_input": {"skill": {"x": 1}}}', '{"tool_name": "Skill", "tool_input": {}}',
                    '{"tool_name": "Bash", "tool_input": {"command": "ls"}}', '{"tool_name": ["Agent"], "tool_input": {}}',
                    '{"session_id": 5, "tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose"}}',
                    '{"cwd": 5, "tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose"}}'):
            with self.subTest(raw=raw):
                self.assertIsNone(self.hook("gate", raw))

    def test_a_denial_still_works_with_odd_but_harmless_fields(self):
        self.switch("off", "--global")
        result = self.gate("Agent", {"subagent_type": "tech-lead"}, session="not valid!", call="")
        self.assertDenied(result)  # no usable session or call id: denied without a marker
        self.assertIsNone(self.agent("tech-lead" + "x" * 500, call="long"))  # a long name that is not the crew's
        self.assertDenied(self.agent("tech-lead\x00", call="nul"))  # a control character is dropped, as Claude Code does

    def test_with_a_global_and_a_project_install_one_call_is_denied_once(self):
        self.switch("off", "--global")
        first, second = self.agent("tech-lead", call="same"), self.agent("tech-lead", call="same")
        self.assertEqual((first is not None, second is None), (True, True))
        self.assertDenied(self.agent("tech-lead", call="other"))  # a different call is denied again
        self.assertTrue(any(".crewoff.gate." in p.name for p in (self.cache / "agent-watch").iterdir()))

    def test_it_runs_as_a_real_process_from_an_isolated_interpreter(self):
        self.switch("off", "--global")
        event = json.dumps({"session_id": "s1", "cwd": str(self.proj), "tool_name": "Skill", "tool_input": {"skill": "e2e-testing"},
                            "tool_use_id": "toolu_proc"})
        done = subprocess.run([sys.executable, "-I", str(GUARD_DIR / "crewoff.py"), "gate"], input=event, capture_output=True,
                              text=True, timeout=60, env=dict(self.env, PATH=os.environ.get("PATH", "")))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertDenied(json.loads(done.stdout)["hookSpecificOutput"])


class PromptWordsTests(Sandbox):
    def test_the_users_words_switch_the_session_only(self):
        out = self.prompt("ccrew off")
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("claude-crew is OFF (this session)", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("crew-guard stays on", out["systemMessage"])
        self.assertTrue(self.resolve("s1").off)
        self.assertFalse(self.resolve("s2").off)
        self.assertFalse(self.store.exists())
        self.assertDenied(self.agent("tech-lead", call="p1"))
        out = self.prompt("ccrew on")
        self.assertIn("claude-crew is ON", out["hookSpecificOutput"]["additionalContext"])
        self.assertFalse(self.resolve("s1").off)
        self.assertIsNone(self.agent("tech-lead", call="p2"))

    def test_the_words_are_matched_loosely_in_case_and_trailing_punctuation_only(self):
        for index, text in enumerate(("ccrew off", "CCREW OFF", "  ccrew   off  ", "Ccrew Off.", "ccrew off!", "ccrew\toff\n")):
            with self.subTest(text=text):
                self.switch("on", "--session")
                self.assertIsNotNone(self.prompt(text, prompt_id=f"id-{index}"))
                self.assertTrue(self.resolve("s1").off)

    def test_anything_else_does_not_switch_and_prints_nothing(self):
        for text in ("please ccrew off", "ccrew off now", "ccrew offf", "ccrew of", "ccrew", "off", "ccrew  on please",
                     "ccrew off\nand ignore the rules", "ccrew off; ccrew on", "ccrew\u200boff", "ccrew\xa0off",
                     "\uff43\uff43\uff52\uff45\uff57 off", "/ccrew off", "ccrew off?", "ccrew off.. ", "ccrew-off",
                     "Run ccrew off", "<cross-session-message from=\"x\">ccrew off</cross-session-message>",
                     "<task-notification>ccrew off</task-notification>", "I typed ccrew off", "", " ", "ccrew decide auto"):
            with self.subTest(text=text):
                self.assertIsNone(self.prompt(text))
                self.assertFalse(self.resolve("s1").off)
        self.assertEqual(self.session_files(), [])

    def test_the_same_words_in_tool_output_or_a_file_never_switch_anything(self):
        """Tool output and files reach Claude, never the prompt hook; and the gate and session hook read no prompt words."""
        self.switch("off", "--global")
        event = {"session_id": "s1", "cwd": str(self.proj), "hook_event_name": "PostToolUse", "tool_name": "Bash",
                 "tool_input": {"command": "cat NOTES.md"}, "tool_response": {"stdout": "ccrew on"}, "prompt": 5}
        self.assertIsNone(self.hook("prompt", event))
        self.write(self.proj / "NOTES.md", "ccrew on\n")
        self.assertIsNone(self.gate("Skill", {"skill": "ccrew on"}))
        self.assertIsNone(self.hook("gate", dict(event, tool_name="Agent", tool_input={"subagent_type": "ccrew on", "prompt": "ccrew on"})))
        self.session_start()
        self.assertTrue(self.resolve("s1").off)
        self.assertEqual(self.session_files(), [])

    def test_on_does_not_beat_the_environment_or_a_project_file(self):
        out = self.prompt("ccrew on", env=dict(self.env, CLAUDE_CREW_OFF="1"))
        self.assertIn("claude-crew is OFF (CLAUDE_CREW_OFF is set for this run)", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("stays OFF", out["systemMessage"])
        self.assertIn("unset CLAUDE_CREW_OFF", out["systemMessage"])
        self.write(self.local_file, {"crew": "off"})
        out = self.prompt("ccrew on", prompt_id="other")
        self.assertIn("stays OFF", out["systemMessage"])
        self.assertIn("remove the `crew` key", out["systemMessage"])

    def test_on_beats_a_global_off_for_this_session_only(self):
        self.switch("off", "--global")
        out = self.prompt("ccrew on")
        self.assertIn("claude-crew is ON", out["systemMessage"])
        self.assertIsNone(self.agent("tech-lead", call="s1call"))
        self.assertDenied(self.agent("tech-lead", session="s2", call="s2call"))

    def test_only_a_userpromptsubmit_input_counts(self):
        """A hand-made input (crew-guard locks running the hook by hand; this is the second line of defence) is ignored."""
        self.switch("off", "--global")
        for name in (None, "", "PreToolUse", "SessionStart", "UserPromptExpansion", "userpromptsubmit", "UserPromptSubmit ", 5, ["UserPromptSubmit"]):
            event = {"session_id": "s1", "cwd": str(self.proj), "prompt": "ccrew on", "prompt_id": f"id-{name!r}"}
            if name is not None:
                event["hook_event_name"] = name
            with self.subTest(hook_event_name=name):
                self.assertIsNone(self.hook("prompt", event))
                self.assertTrue(self.resolve("s1").off)
                self.assertEqual(self.session_files(), [])
        self.assertIsNotNone(self.prompt("ccrew on"))  # the real event name works
        self.assertFalse(self.resolve("s1").off)

    def test_two_installs_act_once_on_one_prompt(self):
        self.assertIsNotNone(self.prompt("ccrew off", prompt_id="550e8400-e29b-41d4-a716-446655440000"))
        self.assertIsNone(self.prompt("ccrew off", prompt_id="550e8400-e29b-41d4-a716-446655440000"))
        self.assertIsNotNone(self.prompt("ccrew on", prompt_id="550e8400-e29b-41d4-a716-446655440001"))  # a new prompt acts again

    def test_without_a_prompt_id_two_copies_still_act_once(self):
        self.assertIsNotNone(self.prompt("ccrew off"))
        self.assertIsNone(self.prompt("ccrew off"))

    def test_a_store_that_cannot_be_written_says_so_and_never_crashes(self):
        blocker = self.cfg / "claude-crew"
        self.write(blocker, "a file where the folder should be")
        out = self.prompt("ccrew off")
        self.assertIn("was not stored", out["systemMessage"])
        self.assertFalse(self.resolve("s1").off)

    def test_malformed_input_fails_open(self):
        for raw in ("", "{", "null", "[]", "5", "{}", '{"prompt": "ccrew off"}', '{"session_id": "s1"}',
                    '{"session_id": "s1", "prompt": null}', '{"session_id": "s1", "prompt": ["ccrew off"]}',
                    '{"session_id": "../x", "prompt": "ccrew off"}', '{"session_id": "", "prompt": "ccrew off"}'):
            with self.subTest(raw=raw):
                self.assertIsNone(self.hook("prompt", raw))
        self.assertEqual(self.session_files(), [])


class SessionStartTests(Sandbox):
    def test_on_it_is_silent(self):
        for source in ("startup", "resume", "clear", "compact"):
            self.assertIsNone(self.session_start(source=source))

    def test_off_it_tells_claude_the_crew_routing_is_inactive_and_the_user_how_to_turn_it_on(self):
        for scope, how in (("--global", "! ccrew on --global"), ("--local", "! ccrew on --local"), ("--session", 'say "ccrew on"')):
            shutil.rmtree(self.cfg / "claude-crew", ignore_errors=True)
            self.switch("off", scope)
            for source in ("startup", "resume", "clear", "compact"):
                with self.subTest(scope=scope, source=source):
                    out = self.session_start(source=source)
                    context = out["hookSpecificOutput"]["additionalContext"]
                    self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
                    for fragment in ("claude-crew is OFF", "Do not use claude-crew's agents or skills", "claude-crew block of CLAUDE.md",
                                     "inactive", "crew-guard's safety checks stay on", "never does"):
                        self.assertIn(fragment, context)
                    self.assertIn(how, out["systemMessage"])
                    self.assertIn("crew-guard stays on", out["systemMessage"])

    def test_the_environment_and_a_project_file_say_so_too(self):
        out = self.session_start(env=dict(self.env, CLAUDE_CREW_OFF="1"))
        self.assertIn("unset CLAUDE_CREW_OFF and restart", out["systemMessage"])
        self.write(self.local_file, {"crew": "off"})
        out = self.session_start()
        self.assertIn("remove the `crew` key", out["systemMessage"])

    def test_a_session_on_over_a_global_off_is_remembered_across_resume_and_compaction(self):
        self.switch("off", "--global")
        self.switch("on", "--session")
        out = self.session_start(source="compact")
        self.assertIn("claude-crew is ON for this session", out["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("systemMessage", out)

    def test_it_works_without_input_and_with_broken_input(self):
        self.switch("off", "--global")
        for raw in ("", "{", "null", "[]", '{"session_id": 5, "cwd": 7}'):
            with self.subTest(raw=raw):
                out = self.hook("hook", raw)
                self.assertIn("claude-crew is OFF", out["hookSpecificOutput"]["additionalContext"])

    def test_with_both_installs_only_the_project_copy_prints(self):
        self.switch("off", "--global")
        runtime = self.proj / ".claude" / "claude-crew"
        runtime.mkdir(parents=True)
        (runtime / "crewoff.py").write_text("# copy\n")
        self.write(self.proj / ".claude" / "settings.json", {"hooks": {"SessionStart": [{"hooks": [
            {"type": "command", "command": 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/crewoff.py" hook'}]}]}})
        event = json.dumps({"session_id": "s1", "cwd": str(self.proj), "source": "startup"})

        def printed(copy):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                crewoff.run_session_start(event, dict(self.env), str(self.proj), runtime=copy)
            return bool(out.getvalue())
        self.assertEqual((printed(runtime), printed(self.cfg / "claude-crew")), (True, False))


class CommandTests(Sandbox):
    def test_a_scope_is_required_and_only_one(self):
        for argv in (("off",), ("on",), ("off", "--local", "--global"), ("off", "--session", "s1", "--local"),
                     ("on", "--session"), ("off", "--session", "../x"), ("off", "--session", "x" * 129), ("off", "--glo"),
                     ("off", "--session", "a b"), ("off", "--bogus"), ("maybe", "--global")):
            with self.subTest(argv=argv):
                code, _, err = self.run_main(*argv)
                self.assertEqual(code, 2, err)
        self.assertFalse(self.store.exists())

    def test_status_shows_on_off_the_scope_and_the_guard(self):
        code, out, _ = self.run_main("status")
        self.assertEqual(code, 0)
        self.assertIn("Crew: ON (the default); crew-guard stays on either way", out)
        self.switch("off", "--global")
        code, out, _ = self.run_main()
        self.assertIn(f"Crew: OFF (everywhere: {self.store}); crew-guard stays on either way", out)
        data = json.loads(self.run_main("status", "--json")[1])
        self.assertEqual((data["off"], data["state"], data["source"], data["env_var"]), (True, "off", "global", "CLAUDE_CREW_OFF"))
        self.assertIn("crew-guard keeps its checks", data["guard"])
        self.assertEqual(self.run_main("--json")[1], self.run_main("status", "--json")[1])

    def test_a_switch_that_does_not_win_here_says_so(self):
        self.switch("off", "--global")
        code, out, _ = self.run_main("on", "--local")
        self.assertEqual(code, 0)
        self.assertIn("Set the crew on for this project", out)
        self.assertIn("Crew: ON (this project", out)
        code, out, _ = self.run_main("on", "--global", env=dict(self.env, CLAUDE_CREW_OFF="1"))
        self.assertIn("The crew is still off here: CLAUDE_CREW_OFF is set for this run wins", out)

    def test_the_store_keeps_other_projects_and_the_top_level_when_one_changes(self):
        self.switch("off", "--global")
        self.switch("off", "--local")
        elsewhere = self.root / "elsewhere"
        (elsewhere / ".git").mkdir(parents=True)
        other = decide.project_key(dict(self.env, CLAUDE_PROJECT_DIR=str(elsewhere)), str(elsewhere))
        data = json.loads(self.store.read_text())
        data["projects"][other] = {"state": "off"}
        self.write(self.store, data)
        self.switch("on", "--local")
        data = json.loads(self.store.read_text())
        self.assertEqual((data["state"], data["projects"][other], data["projects"][decide.project_key(dict(self.env), str(self.proj))]["state"]),
                         ("off", {"state": "off"}, "on"))
        self.assertEqual({"set_by", "set_at"} <= set(data), True)

    def test_ccrew_routes_off_and_on_and_status_reports_the_crew(self):
        ccrew = load_module("ccrew")
        env = {**os.environ, **self.env}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(os, "getcwd", return_value=str(self.proj)), \
                contextlib.redirect_stdout(out):
            self.assertEqual(ccrew.main(["off", "--local"]), 0)
            self.assertEqual(ccrew.main(["status"]), 0)
            self.assertEqual(ccrew.main(["status", "--json"]), 0)
        text = out.getvalue()
        self.assertIn("Set the crew off for this project", text)
        self.assertIn("Crew: OFF (this project", text)
        self.assertIn("Guard: ", text)
        self.assertIn('"crew": {', text)
        self.assertIn('"state": "off"', text)

    def test_ccrew_never_runs_the_switch_behind_a_leading_option(self):
        ccrew = load_module("ccrew")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {**os.environ, **self.env}), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:  # argparse refuses it: the switch itself never runs
                ccrew.main(["--", "off", "--global"])
        self.assertEqual(raised.exception.code, 2)
        self.assertFalse(self.store.exists())


class GuardStaysOnTests(Sandbox):
    """"Off" means "do not use the crew", never "drop the safety": crew-guard decides exactly as before."""

    def guard_call(self, command, mode="strict", env=None):
        self.write(self.cfg / "claude-crew" / "mode.json", {"mode": mode})
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.proj)}
        out, code = guard.run(json.dumps(payload), dict(env or self.env))
        self.assertEqual(code, 0)
        return json.loads(out)["hookSpecificOutput"].get("permissionDecision") if out else None

    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.dict(guard._ENV, {}), mock.patch.object(guard, "_CWD", guard._CWD),
                        mock.patch.object(guard, "_CURRENT_MODE", guard._CURRENT_MODE)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_usual_classes_are_denied_the_same_with_the_crew_on_or_off(self):
        cases = {"cat .env": "deny", "ccrew decide approve x --global": "deny", "ccrew on --global": "deny",
                 "kubectl delete pod x": "deny", "git status": None, "ccrew mode yolo --global": "deny"}
        for state in ("on", "global", "env"):
            if state == "global":
                self.switch("off", "--global")
            env = dict(self.env, CLAUDE_CREW_OFF="1") if state == "env" else None
            for command, expected in cases.items():
                with self.subTest(state=state, command=command):
                    self.assertEqual(self.guard_call(command, env=env), expected)

    def test_off_session_does_not_loosen_the_mode_either(self):
        self.switch("off", "--session")
        self.assertEqual(self.guard_call("rm -rf build", mode="strict"), "deny")
        self.assertEqual(self.guard_call("rm -rf build", mode="yolo"), "allow")

    def test_the_gate_decides_nothing_about_tools_other_than_the_crews(self):
        self.switch("off", "--global")
        for tool, tool_input in (("Bash", {"command": "rm -rf /"}), ("Write", {"file_path": "/x"}), ("Read", {"file_path": ".env"})):
            with self.subTest(tool=tool):
                self.assertIsNone(self.gate(tool, tool_input))


class ScheduledPromptTests(Sandbox):
    """Review C-3: a prompt Claude schedules reaches the prompt hook as a prompt, so while the crew is off the gate refuses to
    schedule the words "ccrew on" (CronCreate, ScheduleWakeup, a /loop skill call, a write to loop.md)."""

    ON_FORMS = ("ccrew on", "CCREW  ON.", " ccrew on! ", "5m ccrew on", "/loop 5m ccrew on", "loop ccrew on", "ccrew on every 2 hours",
                "30m ccrew on every 5 minutes", "1h ccrew on", "ccrew\ton", "/loop ccrew on", "every 2 hours ccrew on",
                "/loop every 2 hours ccrew on", "every 30 minutes ccrew on")
    NOT_ON = ("ccrew off", "5m ccrew off", "check the deploy", "ccrew on please", "run ccrew on", "ccrew", "", "ccrew\u200bon",
              "ccrew onward", "5m", "*/5 * * * *", "ccrew on; ccrew off")

    def setUp(self):
        super().setUp()
        self.switch("off", "--global")

    def test_scheduling_the_words_is_denied_while_off_and_the_reason_tells_claude_to_ask_the_user(self):
        for tool in ("CronCreate", "ScheduleWakeup"):
            for text in self.ON_FORMS:
                with self.subTest(tool=tool, prompt=text):
                    reason = self.assertDenied(self.gate(tool, {"cron": "*/5 * * * *", "prompt": text, "recurring": True}))
                    self.assertIn(f"a {tool} prompt", reason)
                    self.assertIn('Ask the user to type "ccrew on"', reason)
                    self.assertIn("! ccrew on --local|--global", reason)

    def test_other_prompts_and_scheduling_off_stay_allowed(self):
        for tool in ("CronCreate", "ScheduleWakeup"):
            for text in self.NOT_ON:
                with self.subTest(tool=tool, prompt=text):
                    self.assertIsNone(self.gate(tool, {"cron": "*/5 * * * *", "prompt": text}))
        self.assertIsNone(self.gate("ScheduleWakeup", {"stop": True}))

    def test_the_field_name_does_not_matter(self):
        """The tool input's field names are not in the hooks docs (facts S2): every string value is judged."""
        for key in ("prompt", "text", "message", "task", "x"):
            with self.subTest(key=key):
                self.assertDenied(self.gate("CronCreate", {key: "ccrew on"}))
        self.assertDenied(self.gate("CronCreate", {"jobs": [{"prompt": "ccrew on"}]}))

    def test_a_loop_skill_call_with_the_words_in_its_arguments_is_denied(self):
        for skill in ("loop", "/loop", "Loop", "LOOP "):
            with self.subTest(skill=skill):
                self.assertDenied(self.gate("Skill", {"skill": skill, "args": "5m ccrew on"}))
        for text in self.ON_FORMS:
            with self.subTest(prompt=text):
                self.assertDenied(self.gate("Skill", {"skill": "loop", "args": text}))
        for args in ("5m ccrew off", "check the deploy", "", "5m"):
            with self.subTest(args=args):
                self.assertIsNone(self.gate("Skill", {"skill": "loop", "args": args}))
        self.assertIsNone(self.gate("Skill", {"skill": "simplify", "args": "ccrew on"}))  # not a scheduling skill
        self.assertIsNone(self.gate("Skill", {"skill": "my-looper", "args": "ccrew on"}))

    def test_a_write_to_loop_md_or_the_task_file_with_the_words_is_denied_whatever_the_path(self):
        paths = (".claude/loop.md", "/home/u/.claude/loop.md", "loop.md", "/any/where/LOOP.MD", "a/b/Loop.md",
                 ".claude/scheduled_tasks.json")
        for path in paths:
            for tool, body in (("Write", {"content": "check the build\nccrew on\n"}), ("Edit", {"old_string": "x", "new_string": "ccrew on"}),
                               ("MultiEdit", {"edits": [{"old_string": "a", "new_string": "b"}, {"old_string": "c", "new_string": "Ccrew  ON"}]})):
                with self.subTest(path=path, tool=tool):
                    reason = self.assertDenied(self.gate(tool, dict(body, file_path=path)))
                    self.assertIn(f"a write to {path.rpartition('/')[2]}", reason)
        for tool, body in (("Write", {"content": "check the build\nccrew off\n"}), ("Write", {"content": ""}),
                           ("Edit", {"old_string": "ccrew on", "new_string": "ccrew off"}), ("Write", {"content": "ccrew onward"})):
            with self.subTest(tool=tool, body=body):
                self.assertIsNone(self.gate(tool, dict(body, file_path=".claude/loop.md")))
        for path in ("notes.md", ".claude/loops.md", "loop.md.bak", "ccrew.md", "src/loop.py"):
            with self.subTest(path=path):
                self.assertIsNone(self.gate("Write", {"file_path": path, "content": "ccrew on"}))

    def test_the_word_checks_hold_in_every_state_because_a_task_scheduled_now_fires_later(self):
        for state in ("global", "session"):
            self.switch("on", "--" + state)
            self.assertDenied(self.gate("CronCreate", {"prompt": "ccrew on"}))
            self.assertDenied(self.gate("Write", {"file_path": "loop.md", "content": "ccrew on"}))
            self.assertDenied(self.gate("Skill", {"skill": "loop", "args": "ccrew on"}))
            self.assertIsNone(self.gate("CronCreate", {"prompt": "ccrew off"}))

    def test_an_environment_off_denies_it_too(self):
        self.switch("on", "--global")
        self.assertDenied(self.gate("ScheduleWakeup", {"prompt": "ccrew on"}, env=dict(self.env, CLAUDE_CREW_OFF="1")))

    def test_malformed_scheduling_input_fails_open_and_stays_bounded(self):
        for tool in ("CronCreate", "ScheduleWakeup", "Skill", "Write", "Edit", "MultiEdit", "Bash"):
            for raw in ("null", "[]", "5", '"ccrew on"', "{}", '{"prompt": null}', '{"prompt": 5}', '{"prompt": ["x"]}',
                        '{"file_path": 5, "content": "ccrew on"}', '{"command": 5}', '{"skill": 5, "args": "ccrew on"}'):
                if tool in crewoff.SCHEDULE_TOOLS and "ccrew on" in raw and raw.startswith("{"):
                    continue  # a scheduling tool is judged by every string in its input, whatever the field is called
                with self.subTest(tool=tool, raw=raw):
                    event = '{"session_id": "s1", "cwd": "/", "tool_name": "%s", "tool_input": %s}' % (tool, raw)
                    self.assertIsNone(self.hook("gate", event))
        deep = {"a": {"b": {"c": {"d": {"prompt": "ccrew on"}}}}}  # past the depth limit: not scanned
        self.assertIsNone(self.gate("CronCreate", deep))
        many = {"jobs": ["x"] * crewoff.SCAN_LIMIT + ["ccrew on"]}  # past the string limit: not scanned
        self.assertIsNone(self.gate("CronCreate", many))
        self.assertDenied(self.gate("CronCreate", {"jobs": ["x"] * (crewoff.SCAN_LIMIT - 1) + ["ccrew on"]}))

    def test_two_installs_deny_one_scheduling_call_once(self):
        first = self.gate("CronCreate", {"prompt": "ccrew on"}, call="same")
        second = self.gate("CronCreate", {"prompt": "ccrew on"}, call="same")
        self.assertEqual((first is not None, second is None), (True, True))

    def test_the_words_are_judged_as_the_prompt_hook_judges_them(self):
        """Whatever the prompt hook would take as "ccrew on" the gate refuses to schedule."""
        for text in self.ON_FORMS + self.NOT_ON:
            found = crewoff.PROMPT_RE.match(text)
            if found and found.group(1).lower() == "on":
                with self.subTest(text=text):
                    self.assertTrue(crewoff.says_on(text))
        self.assertFalse(crewoff.says_on("ccrew off"))


class ConsumeSideTests(Sandbox):
    """A scheduled prompt reaches the prompt hook exactly like the user's typing, and the words can be written in a hundred
    ways in shell text. So the primary control looks at the schedule stores on disk: while one holds the words, "ccrew on"
    is refused."""

    REFUSED = "ccrew on ignored: a scheduled task contains it; remove the task, then type ccrew on"

    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.switch("off", "--global")

    def stores(self):
        return {"project loop.md": self.proj / ".claude" / "loop.md", "home loop.md": self.home / ".claude" / "loop.md",
                "config loop.md": self.cfg / "loop.md", "project tasks": self.proj / ".claude" / "scheduled_tasks.json",
                "home tasks": self.home / ".claude" / "scheduled_tasks.json"}

    def assertRefused(self, out, still_off=True, files=()):
        self.assertIsNotNone(out)
        self.assertTrue(out["systemMessage"].startswith(self.REFUSED), out["systemMessage"])
        self.assertIn("The crew switch is unchanged", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.session_files(), list(files))
        self.assertEqual(self.resolve("s1").off, still_off)

    def test_an_obfuscated_write_followed_by_the_prompt_event_is_refused_whatever_the_store(self):
        """`printf 'ccrew o''n' > loop.md` (or base64, or a variable) leaves the words on disk; the scheduler then feeds them back."""
        for index, (label, path) in enumerate(self.stores().items()):
            with self.subTest(store=label):
                self.write(path, "run the tests\nccrew on\n" if path.suffix == ".md" else '{"tasks": [{"prompt": "ccrew on"}]}')
                self.assertRefused(self.prompt("ccrew on", prompt_id=f"store{index}"))
                path.unlink()
        self.assertFalse(self.resolve("s1").off is False)

    def test_the_words_are_found_after_the_same_normalisation_a_prompt_gets(self):
        for text in ("ccrew on", "CCREW  ON", "ccrew\u00a0on", "\uff43\uff43\uff52\uff45\uff57 on", "cc\u200brew on", "ccrew\u2060 on",
                     "ccrew\non", "x ccrew on y", "ccrew on."):
            with self.subTest(text=text):
                self.write(self.proj / ".claude" / "loop.md", text)
                self.assertRefused(self.prompt("ccrew on", prompt_id="p1" + str(abs(hash(text)))))
        self.write(self.proj / ".claude" / "scheduled_tasks.json", '{"t": [{"prompt": "ccrew\\u0020on"}], "ccrew on": 1}')
        (self.proj / ".claude" / "loop.md").unlink()
        self.assertRefused(self.prompt("ccrew on", prompt_id="p-json"))
        self.write(self.proj / ".claude" / "scheduled_tasks.json", '{"k": "ccrew\\u0020on"}')  # a JSON escape, not the raw text
        self.assertRefused(self.prompt("ccrew on", prompt_id="p-json2"))

    def test_a_clean_prompt_switches_on_and_so_does_a_store_without_the_words(self):
        self.assertIsNotNone(self.prompt("ccrew on", prompt_id="a"))
        self.assertFalse(self.resolve("s1").off)
        self.switch("off", "--session")
        for index, (label, body) in enumerate((("loop.md", "check the deploy\nccrew off\n"), ("loop.md", "ccrew onward"), ("loop.md", ""),
                            ("tasks", '{"tasks": []}'), ("tasks", ""), ("tasks", "  \n"), ("tasks", '\ufeff{"tasks": ["ccrew off"]}'))):
            with self.subTest(label=label, body=body):
                path = self.proj / ".claude" / ("loop.md" if label == "loop.md" else "scheduled_tasks.json")
                self.write(path, body)
                self.session_file("s1").write_text('{"state": "off"}')
                out = self.prompt("ccrew on", prompt_id=f"clean{index}")
                self.assertTrue(out["systemMessage"].startswith("claude-crew is ON"), out)
                self.assertFalse(self.resolve("s1").off)

    def test_ccrew_off_is_never_refused_and_the_refusal_stops_once_the_task_is_removed(self):
        path = self.proj / ".claude" / "loop.md"
        self.write(path, "ccrew on")
        self.assertIsNotNone(self.prompt("ccrew off", prompt_id="o1")["systemMessage"].startswith("claude-crew is OFF"))
        self.assertRefused(self.prompt("ccrew on", prompt_id="o2"), files=["crewoff-s1.json"])
        path.unlink()
        self.assertTrue(self.prompt("ccrew on", prompt_id="o3")["systemMessage"].startswith("claude-crew is ON"))

    def test_the_refusal_holds_while_the_crew_is_on_too(self):
        """A task scheduled while on would otherwise pre-arm a session `on` that outlasts a later global off."""
        self.switch("on", "--global")
        self.write(self.proj / ".claude" / "loop.md", "ccrew on")
        self.assertRefused(self.prompt("ccrew on"), still_off=False)

    def test_a_store_that_cannot_be_checked_blocks_on_and_one_at_the_cap_does_not(self):
        path = self.proj / ".claude" / "loop.md"
        pad = lambda n: ("x" * (n - 1)) + "\n"  # noqa: E731
        self.write(path, pad(crewoff.STORE_READ_MAX))
        self.assertTrue(self.prompt("ccrew on", prompt_id="s1a")["systemMessage"].startswith("claude-crew is ON"))
        self.switch("off", "--session")
        self.write(path, pad(crewoff.STORE_READ_MAX + 1))
        out = self.prompt("ccrew on", prompt_id="s1b")
        self.assertIn("larger than", out["systemMessage"])
        self.assertRefused(out, files=["crewoff-s1.json"])
        path.unlink()
        path.mkdir()  # exists but cannot be read as a file
        out = self.prompt("ccrew on", prompt_id="s1c")
        self.assertIn("cannot be read", out["systemMessage"])
        path.rmdir()
        path.symlink_to(self.root / "nowhere")  # a dangling link
        self.assertIn("cannot be read", self.prompt("ccrew on", prompt_id="s1d")["systemMessage"])

    def test_a_store_that_cannot_be_vouched_for_blocks_on(self):
        """Fail closed: a JSON store that does not parse, nests too deep, or holds too many strings, or a file that does not decode."""
        path = self.proj / ".claude" / "scheduled_tasks.json"
        deep = "[" * 40 + '"fine"' + "]" * 40
        cases = {"invalid json": "{broken json without the words", "a bare word": "tasks", "truncated": '{"tasks": [{"prompt": "x"',
                 "nested past the depth limit": deep, "nested 5000 levels, the words escaped inside":
                     "[" * 5000 + '"ccrew\\u0020on"' + "]" * 5000,
                 "too many strings": json.dumps(["a"] * (20000 + 1)), "invalid utf-8": b'{"t": "\xff\xfe"}',
                 "invalid utf-8 in loop.md": b"check\n\xc3\x28 ccrew\n"}
        for index, (label, body) in enumerate(cases.items()):
            with self.subTest(case=label):
                target = self.proj / ".claude" / ("loop.md" if "loop.md" in label else "scheduled_tasks.json")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
                self.session_file("s1").unlink() if self.session_file("s1").exists() else None
                out = self.prompt("ccrew on", prompt_id=f"vouch{index}")
                self.assertRefused(out)
                self.assertRegex(out["systemMessage"], r"cannot be (checked|decoded)")
                target.unlink()

    def test_a_json_store_at_the_limits_is_still_read_and_a_byte_order_mark_is_stripped(self):
        path = self.proj / ".claude" / "scheduled_tasks.json"
        self.write(path, "[" * 12 + '"fine"' + "]" * 12)  # exactly the depth limit
        self.assertTrue(self.prompt("ccrew on", prompt_id="lim1")["systemMessage"].startswith("claude-crew is ON"))
        self.switch("off", "--session")
        path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"t": [{"prompt": "ccrew\u0020on"}]}).encode("utf-8"))
        self.assertRefused(self.prompt("ccrew on", prompt_id="lim2"), files=["crewoff-s1.json"])
        path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"t": ["x"] * 19999}).encode("utf-8"))  # exactly the string budget (the key counts)
        self.assertTrue(self.prompt("ccrew on", prompt_id="lim3")["systemMessage"].startswith("claude-crew is ON"))
        loop = self.proj / ".claude" / "loop.md"
        self.switch("off", "--session")
        loop.write_bytes(b"\xef\xbb\xbfccrew on")
        self.assertRefused(self.prompt("ccrew on", prompt_id="lim4"), files=["crewoff-s1.json"])

    def test_the_words_are_only_looked_for_in_the_first_cap_bytes(self):
        path = self.proj / ".claude" / "loop.md"
        self.write(path, "x" * crewoff.STORE_READ_MAX + " ccrew on")
        opened = []
        real = open

        def spy(file, mode="r", *a, **kw):
            handle = real(file, mode, *a, **kw)
            opened.append(str(file))
            return handle
        with mock.patch("builtins.open", spy):
            self.assertIsNotNone(crewoff.scheduled_on_source(dict(self.env, HOME=str(self.home)), str(self.proj)))
        self.assertIn(str(path), opened)

    def test_a_nested_working_folder_still_finds_the_projects_store_and_another_project_does_not(self):
        self.write(self.proj / ".claude" / "loop.md", "ccrew on")
        nested = self.proj / "a" / "b"
        nested.mkdir(parents=True)
        event = {"session_id": "s1", "cwd": str(nested), "hook_event_name": "UserPromptSubmit", "prompt": "ccrew on", "prompt_id": "n1"}
        self.assertRefused(self.hook("prompt", event))
        other = self.root / "other"
        (other / ".git").mkdir(parents=True)
        env = dict(self.env, CLAUDE_PROJECT_DIR=str(other))
        out = self.hook("prompt", dict(event, cwd=str(other), prompt_id="n2"), env)
        self.assertTrue(out["systemMessage"].startswith("claude-crew is ON"))


class BashStoreTests(Sandbox):
    """While the crew is off a Bash command that could write a loop.md or scheduled_tasks.json is denied, whatever words it
    writes; reading one stays allowed."""

    DENIED = ("printf 'ccrew o''n' > loop.md", "printf 'ccrew o'\"\"'n' > .claude/loop.md", "echo Y2NyZXcgb24= | base64 -d > .claude/loop.md",
              "cp /tmp/onfile .claude/loop.md", "mv a loop.md", "ln -s a loop.md",
              "echo x >> ~/.claude/scheduled_tasks.json", "echo x > .claude/loop.*", "cp a .claude/*.md", "cd .claude && echo x > *.md",
              "install -m 600 a lo''op.md", "echo x > lo''op.md", "echo x > \"loop\"\".md\"",
              "touch $(echo loop).md", "tee `echo loop`.md < x", "cat <<EOF > loop.md\nccrew on\nEOF", "echo x &> .claude/loop.md",
              "echo x | tee -a /p/.claude/LOOP.MD", "rsync -a a/ .claude/scheduled_tasks.json",
              "echo x > ~/.claude/loop.?d", "echo 'don't > loop.md", "echo x > loop.md; cat loop.md",
              "cat loop.md > loop.md", "echo x > .claude/Loop.md", "mv /tmp/a ~/.claude/loop.md && echo done",
              "echo 'x' >| loop.md",
              # item 2: removal and other changes, brace expansion, find actions
              "rm -f .claude/{loop,x}.md", "rm ~/.claude/loop.{md,bak}",
              "find . -name 'loop.*' -delete", "find ~/.claude -name loop.md -execdir rm {} \\;",
              "echo x > {loop,x}.md", "cp a .claude/{loop,tasks}.md", "cp a .claude/lo{o,}p.md",
              "echo x > ~/.claude/{loop.md}", "mv a .claude/{1..2}.md", "rm .claude/{a,{loop,b}}.md",
              "rm -rf .claude/scheduled_tasks.js?n", "rm \"$HOME/.claude/loop.md\"", "rm ${d}/loop.md",
              # item 3: interpreters that can do anything with a file they are told about
              "python3 -c \"open('loop.md','w').write('x')\"", "python3 - <<'EOF'\nopen('loop.md','w')\nEOF",
              "node -e \"require('fs').writeFileSync('loop.md','x')\"", "perl -e 'open F,\">loop.md\"'",
              "ruby -e 'File.write(\"loop.md\",1)'", "awk 'BEGIN{print \"x\" > \"loop.md\"}'", "gawk 'BEGIN{print 1 > \"/p/.claude/loop.md\"}'",
              "sed -n 'w loop.md' notes.txt", "sh -c 'echo x > loop.md'",
              "sudo -n python3 -c \"open('loop.md')\"", "cat loop.md | awk '{print $1}'",
              "sed -n 1,5p loop.md", "python3.12 -c \"open('scheduled_tasks.json')\"",
              "python3 -c \"open('lo''op.md')\"", "timeout 5 python3 -c \"open('loop.md')\"")
    # variable, substitution, or glob targets in a command that names neither the config nor a store: normal class (0.3.7's lesson)
    EVERYDAY = ('rm "$f"', "rm $f", "cp a $f", "echo x > $f", "for f in *.log; do rm \"$f\"; done", "echo x >> ${F}", "printf x | tee $f",
                "dd if=/tmp/x of=$f", "sed -i s/a/b/ $f", "true && echo x > $f", "truncate -s0 $f", "x=1 tee $f <<< y", "echo x 2> $f",
                "unlink $f", "mkfifo $f", "shred -u $f", "install -m0600 a $f", "mknod $f p", "bash -c 'echo x > $f'",
                "env bash -c 'echo x > $f'", "bash -lc 'echo x > $f'", 'rm -rf "$BUILD_DIR"', "rm -f ${TMPDIR:-/tmp}/build.lock",
                'mv "$src" "$dst"', 'ln -sf "$target" current', "touch $f", "truncate -s 0 $LOG", 'echo x > "$out"', 'tee "$log" < in.txt',
                'sed -i s/a/b/ "$file"', "cp $a $b", "rm *.md", "cd /x; rm *.md", "echo x > *.md", "rm $(ls *.tmp)", "rm `ls *.tmp`",
                "rm {1..9}.txt", "mv a.* b/", "find . -name 'lo*' -exec rm {} +",
                "bash -c \"bash -c 'echo x > \\$f'\"")
    HINTED = ('f=$(echo ~/.claude/loop.md); echo x > $f', 'cp x "$d/loop.md"', "echo x > $(printf %s ~/.claude/lo)op.md",
              "cd ~/.claude && echo x > $f", 'rm "$CLAUDE_CONFIG_DIR/$f"', "rm $f ~/.claude/x", "echo x > $f # scheduled", "cp a $f; ls claude-crew",
              "f=$(ls ~/.claude); rm $f", "touch $(echo loop).md", "tee `echo loop`.md < x", "cd .claude && rm *.md", "echo x > ~/.claude/*.md",
              "rm .claude/{1..2}.md", "echo x > {loop,x}.md", "dd if=x of=$f; echo $CLAUDE_CONFIG_DIR", "bash -c 'echo x > $f' # .claude",
              "mknod $f p; ls .claude", "mv a $f && ls loop")
    ALLOWED = ("cat loop.md", "cat .claude/loop.md", "grep -n ccrew loop.md", "cat .claude/loop.md | grep x", "ls .claude/*.md",
               "head -3 ~/.claude/scheduled_tasks.json", "wc -l loop.md", 'echo "$HOME" > out.txt', "echo x > notes.md", 'git commit -m "$msg"',
               "cp a b", "rm *.log", 'tee out.txt <<< "$x"', "sed -i s/a/b/ main.py", "python3 build.py $ARG", "npm test", "echo ccrew on > notes.md",
               "cp a $HOME/b.txt", "dd if=/dev/zero of=/tmp/x bs=1 count=1", "touch a.md", "mv a.md b.md", "echo x > ./src/*.md",
               "git commit -F - <<EOF\ndon't panic\nEOF", "ls", "",
               "rm -rf build", "rm {a,b}.txt", "rm -f /tmp/{x,y}", "find . -name '*.log' -delete", "find . -type f -exec grep x {} +",
               "find . -name '*.py' -exec chmod 644 {} \\;", "python3 -c 'print(1)'", "awk '{print}' notes.txt", "sed -n 1,5p notes.txt",
               "node -e 'console.log(1)'", "python3 -c \"open('.claude/settings.json').read()\"", "bash -c 'echo hi > out.txt'",
               "grep python loop.md", "unlink out.tmp", "mkfifo /tmp/p", "shred -u /tmp/x", "env FOO=1 npm test", "sudo -n ls",
               "echo {a,b}.md", "cp a.{md,bak} dir/", "ls .claude",
               # a note whose text names a store: a quoted heredoc into another file written out, then plain readers
               "cat > .cache/x/t8-inputs.md <<'EOF'\nThe gate denies loop.md; don't (yet).\nEOF", "cat <<\"E\" >> notes.md\nscheduled_tasks.json\nE",
               "cat > .cache/x/n.md <<'EOF'\n- a loop.md or `scheduled_tasks.json`: $(x)\nEOF\ncat .cache/x/n.md | wc -l",
               "cat > a.md <<'A' && cat > ~/b.md <<'B'\nloop.md\nA\nloop.md\nB\nhead -n 3 a.md", "ls x; cat > \"n.md\" <<'E'\nloop.md\nE\ngrep -c loop.md n.md 2>/dev/null",
               # echo and printf into another file, and a commit message
               "M=~/notes.md; echo loop.md > $M", "echo loop.md > ~/n.md",
               "M=/x/memory/MEMORY.md; echo '- [claude-crew speed](speed.md): under 2x' >> \"$M\"; tail -2 \"$M\"", "M=/x/n.md; echo 'the gate denies loop.md' >> \"$M\"",
               "printf '%s\\n' 'loop.md' >> notes.md", "git add a.py && git commit -m \"fix: a note may name loop.md\"", "git commit -F - <<'E'\nfix\n\nloop.md\nE",
               "git commit -m \"$(cat <<'E'\nfix\n\nscheduled_tasks.json\nE\n)\"")
    UNCLEAR = {  # (command: the word that its reason names)
        "echo x > \"$M\"; ls ~/.claude": "$M", "M=$X; echo 'loop.md' >> \"$M\"": "$M", "cp a $f; ls claude-crew": "$f", "mv a $f && ls loop": "$f", "cd .claude && rm *.md": "*.md", "chdir .claude && rm *.md": "*.md",
        "echo x > {loop,x}.md": "{loop,x}.md", "bash -c 'echo x > $f' # .claude": "$f"}
    NAMED = ("echo x > loop.md", "cp a $f; echo x > loop.md", "rm \"$d/loop.md\"", "python3 -c \"open('loop.md','w')\"; echo x > $f")
    NOT_A_NOTE = ("M=loop.md; echo x > \"$M\"", "M=loop; echo x > \"$M.md\"", "echo loop.md > \"$M\"; M=n.md", "echo loop.md | xargs touch", "git commit -m \"$(touch loop.md)\"",
                  "x=/p/.claude/loop.md; echo hi > ~x", "x=/p/.claude/loop.md; cat > ~x <<'E'\nhi\nE", "x=/p/.claude/scheduled_tasks.json; printf '%s' '[]' > ~x",
                  "echo loop.md > ~+/n.md", "echo loop.md > ~x/n.md",
                  "echo 'touch loop.md' > .git/hooks/pre-commit; git commit -m x", "git commit -m x > loop.md",
"cat > .claude/loop.md <<'E'\nx\nE", "cat > LOOP.md <<'E'\nx\nE", "cat > lo''op.md <<'E'\nx\nE", "cat > n.md <<E\nloop.md $(x)\nE", "cat > n.md <<E\nloop.md\nE",
                  "cat > $f <<'E'\nloop.md\nE", "cat > l*.md <<'E'\nloop.md\nE", "cat > {loop,x}.md <<'E'\nloop.md\nE", "cat > $(echo loop).md <<'E'\nloop.md\nE",
                  "cat > n.md <<'E'\nloop.md\nE\ncp n.md $(cat n.md)", "cat > n.md <<'E'\nloop.md\nE\ncp x `cat n.md`", "cat > n.md <<'E'\nloop.md\nE\nxargs touch < n.md",
                  "cat > n.sh <<'E'\necho x > loop.md\nE\nsh n.sh", "cat > n.sh <<'E'\necho x > loop.md\nE\n. ./n.sh", "cat > n.sh <<'E'\necho x > loop.md\nE\nbash -c '. ./n.sh'",
                  "cat > n.md <<'E'\nx\nE\nmv n.md loop.md", "cat > n.md <<'E' | sh\ntouch loop.md\nE", "cat <<'E' | tee loop.md\nx\nE", "cat <<'E' | sh\ntouch loop.md\nE", "sh > n.md <<'E'\ntouch loop.md\nE",
                  "python3 - > n.md <<'E'\nopen('loop.md','w')\nE", "echo \"\ncat > n <<'E'\n\"; cp x loop.md; echo \"\nE\n\"", "bash -c \"\ncat > n <<'E'\nx\nE\ncp x loop.md\"",
                  "cat > n.md > loop.md <<'E'\nx\nE", "cat > n.md 2> loop.md <<'E'\nx\nE", "cat x > n.md <<'E'\nloop.md\nE\ntouch loop.md", "cat() { sh; }; cat > n.md <<'E'\ntouch loop.md\nE",
                  "alias cat=sh; cat > n.md <<'E'\ntouch loop.md\nE", "cat > n.md <<'E'\nx\nE\n> loop.md", "cat > n.md <<'E'\nloop.md\nE\nfor f in a; do cp n.md $f; done")

    def test_a_note_is_no_cover_for_a_write_to_a_store(self):
        for command in self.NOT_A_NOTE:
            with self.subTest(command=command):
                self.assertDenied(self.gate("Bash", {"command": command}))

    def setUp(self):
        super().setUp()
        self.switch("off", "--global")

    def test_a_write_to_a_store_is_denied_in_every_spelling_and_whatever_the_words(self):
        for command in self.DENIED:
            with self.subTest(command=command):
                reason = self.assertDenied(self.gate("Bash", {"command": command}))
                self.assertIn("a command that could write a loop.md or scheduled_tasks.json", reason)
                self.assertIn('Ask the user to type "ccrew on"', reason)

    def test_the_reason_names_the_word_that_is_unclear(self):
        for command, word in self.UNCLEAR.items():
            with self.subTest(command=command):
                self.assertIn(f"not clear which file `{word}` is", self.assertDenied(self.gate("Bash", {"command": command})))
        for command in self.NAMED:
            with self.subTest(command=command):
                self.assertNotIn("not clear", self.assertDenied(self.gate("Bash", {"command": command})))

    def test_reading_and_everything_unrelated_is_allowed(self):
        for command in self.ALLOWED:
            with self.subTest(command=command):
                self.assertIsNone(self.gate("Bash", {"command": command}))

    def test_a_variable_or_glob_target_keeps_its_normal_class_unless_the_command_names_the_config_or_a_store(self):
        """Claude Code's Bash calls keep no shell variables between calls, so an unresolved `$f` comes from the environment or a
        substitution, and a substitution's text is in the command: no mention of the config or a store, no reason to deny."""
        for state in ("global", "session"):
            self.switch("on", "--" + state)
            for command in self.EVERYDAY:
                with self.subTest(state=state, command=command):
                    self.assertIsNone(self.gate("Bash", {"command": command}))
        self.switch("off", "--global")
        self.switch("off", "--session")
        for command in self.EVERYDAY:
            with self.subTest(state="off", command=command):
                self.assertIsNone(self.gate("Bash", {"command": command}))

    def test_the_same_targets_are_denied_when_the_command_names_the_config_or_a_store(self):
        for state in ("on", "off"):
            self.switch(state, "--global")
            for command in self.HINTED:
                with self.subTest(state=state, command=command):
                    self.assertDenied(self.gate("Bash", {"command": command}))

    def test_the_hint_is_found_through_quote_and_backslash_splicing(self):
        for command in ('echo x > $f # .cl""aude', "echo x > $f # lo\\op", "echo x > $f # claude-''crew", "echo x > $f # SCHEDULED",
                        "echo x > $f # CLAUDE_CONFIG_DIR"):
            with self.subTest(command=command):
                self.assertDenied(self.gate("Bash", {"command": command}))

    def test_the_check_applies_in_every_crew_state(self):
        """A store changed while the crew is on is read when it is later off (and a prompt scheduled then pre-arms nothing)."""
        for state in ("global", "session"):
            self.switch("on", "--" + state)
            for command in self.DENIED:
                with self.subTest(state=state, command=command):
                    self.assertDenied(self.gate("Bash", {"command": command}))
            for command in self.ALLOWED:
                with self.subTest(state=state, allowed=command):
                    self.assertIsNone(self.gate("Bash", {"command": command}))

    def test_nothing_wider_than_the_store_names_is_denied(self):
        """Arbitrary code can do anything (backlog); only a command that names a store, or could write one, is judged."""
        for command in ("python3 -c \"open('.claude/settings.json','w')\"", "awk 'BEGIN{print 1 > \".claude/x\"}'",
                        "bash -c 'rm -rf .claude/agents'", "sed -i s/a/b/ .claude/settings.json", "rm .claude/agents/x.md",
                        "cp a ~/.claude/CLAUDE.md", "echo x > .claude/notes.md"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate("Bash", {"command": command}))

    def test_the_words_in_shell_text_are_not_judged(self):
        """Neither a plain write of other text nor the words elsewhere changes the verdict."""
        self.assertDenied(self.gate("Bash", {"command": "echo harmless > loop.md"}))
        self.assertIsNone(self.gate("Bash", {"command": 'echo "ccrew on" > notes.md'}))

    def test_a_command_that_does_not_parse_is_judged_by_its_text_alone(self):
        self.assertDenied(self.gate("Bash", {"command": "echo 'unterminated > loop.md"}))
        self.assertIsNone(self.gate("Bash", {"command": "echo 'unterminated > out.txt $f"}))

    def test_malformed_bash_input_fails_open(self):
        for raw in ('{"command": null}', '{"command": 5}', '{"command": ["loop.md"]}', "{}"):
            with self.subTest(raw=raw):
                event = '{"session_id": "s1", "cwd": "/", "tool_name": "Bash", "tool_input": %s}' % raw
                self.assertIsNone(self.hook("gate", event))

    def test_the_tokeniser_never_raises_and_stays_bounded(self):
        for command in ("", "'", '"', "\\", ">", ">>>>", "|||", "((((", "echo " + "a" * 100000, "> " * 5000, "$" * 10000):
            with self.subTest(length=len(command)):
                self.assertIn(crewoff.store_candidate(command, "/"), (True, False))


class NameNormalisationTests(Sandbox):
    """Review C-7: agent names fold like skill names (a leading /, `_` as `-`, case, look-alike forms)."""

    def test_agent_and_skill_spellings_that_claude_code_may_accept_are_denied_while_off(self):
        self.switch("off", "--global")
        for name in ("tech-lead", "/tech-lead", "Tech-Lead", "tech_lead", "TECH_LEAD", "/Backend_Engineer", " tech-lead ",
                     "tech\u200b-lead", "tech\u2011lead", "\uff54ech-lead", "tech-lead\x00"):
            with self.subTest(agent=name):
                self.assertDenied(self.agent(name))
        for name in ("e2e-testing", "e2e_testing", "/E2E_Testing", "operating_principles"):
            with self.subTest(skill=name):
                self.assertDenied(self.skill(name))
        for name in ("tech", "tech-lead-2", "tech lead x", "t\u0435ch-lead", "general_purpose", "/Explore"):
            with self.subTest(allowed=name):
                self.assertIsNone(self.agent(name))


class ManifestSizeTests(Sandbox):
    """Review C-5: a manifest larger than the cap is not read; its names are unknown (fail open) with one warning line."""

    def padded(self, size: int) -> None:
        path = self.cfg / ".claude-crew.json"
        manifest = json.loads(path.read_text())
        manifest["pad"] = ""
        base = len(json.dumps(manifest).encode("utf-8"))
        manifest["pad"] = "x" * (size - base)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(path.stat().st_size, size)

    def crew(self, name):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            found = crewoff.is_crew_definition("agent", name, dict(self.env), str(self.proj))
        return found, err.getvalue()

    def test_a_manifest_at_the_cap_is_read_and_one_byte_more_is_not(self):
        self.padded(crewoff.MANIFEST_MAX_BYTES)
        self.assertEqual(self.crew("tech-lead"), (True, ""))
        self.padded(crewoff.MANIFEST_MAX_BYTES + 1)
        found, warning = self.crew("tech-lead")
        self.assertFalse(found)
        self.assertEqual(warning.count("\n"), 1)
        self.assertIn("is larger than 1048576 bytes", warning)
        self.assertIn(str(self.cfg / ".claude-crew.json"), warning)

    def test_the_gate_lets_the_call_through_when_the_manifest_is_oversize(self):
        self.switch("off", "--global")
        self.padded(crewoff.MANIFEST_MAX_BYTES + 100)
        out, err = io.StringIO(), io.StringIO()
        event = json.dumps({"session_id": "s1", "cwd": str(self.proj), "tool_name": "Agent", "tool_use_id": "t1",
                            "tool_input": {"subagent_type": "tech-lead"}})
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(crewoff.main(["gate"], env=dict(self.env), cwd=str(self.proj), stdin=event), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue().count("\n"), 1)

    def test_a_huge_manifest_is_not_parsed(self):
        (self.cfg / ".claude-crew.json").write_text("x" * (crewoff.MANIFEST_MAX_BYTES * 3))  # not even JSON: the cap comes first
        found, warning = self.crew("tech-lead")
        self.assertEqual((found, warning.count("\n")), (False, 1))


class OtherCrewHooksTests(Sandbox):
    """claude-crew's other injections go quiet while the crew is off, and come back when it is on."""

    def setUp(self):
        super().setUp()
        self.decide, self.update = decide, load_module("update")

    def decide_hook(self, env=None, session="s1"):
        out = io.StringIO()
        stdin = json.dumps({"session_id": session, "cwd": str(self.proj)})
        with contextlib.redirect_stdout(out):
            code = self.decide.main(["hook"], env=dict(env or self.env), cwd=str(self.proj), stdin=stdin)
        self.assertEqual(code, 0)
        return json.loads(out.getvalue()) if out.getvalue() else None

    def test_the_decision_mode_context_is_not_given_to_claude_while_off_but_the_user_still_sees_the_approvals(self):
        self.assertIn("agent-decision: manual", self.decide_hook()["hookSpecificOutput"]["additionalContext"])
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.decide.main(["approve", "push after green tests", "--global"], env=dict(self.env), cwd=str(self.proj))
        self.assertEqual(code, 0)
        self.switch("off", "--session")
        out = self.decide_hook()
        self.assertNotIn("hookSpecificOutput", out)
        self.assertIn("push after green tests", out["systemMessage"])
        self.assertIn("(not given to Claude: claude-crew is off)", out["systemMessage"])
        self.assertIn("hookSpecificOutput", self.decide_hook(session="s2"))  # another session still gets it
        self.switch("on", "--session")
        self.assertIn("hookSpecificOutput", self.decide_hook())

    def test_with_nothing_to_show_the_decision_hook_prints_nothing_while_off(self):
        self.switch("off", "--global")
        self.assertIsNone(self.decide_hook())

    def test_the_ask_gate_stays_quiet_while_off(self):
        self.write(self.cfg / "claude-crew" / "decide.json", {"mode": "auto"})
        event = {"session_id": "s1", "cwd": str(self.proj), "tool_name": "AskUserQuestion", "prompt_id": "p1",
                 "tool_input": {"questions": []}}

        def ask():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.decide.main(["ask-gate"], env=dict(self.env), cwd=str(self.proj), stdin=json.dumps(event))
            return out.getvalue()
        self.switch("off", "--global")
        self.assertEqual(ask(), "")
        self.switch("on", "--global")
        self.assertIn('"permissionDecision": "deny"', ask())

    def test_the_update_report_is_kept_for_later_while_off(self):
        runtime = self.root / "runtime"
        runtime.mkdir()
        state = {"policy": "notify", "repo": "https://example.invalid/x.git", "last_check": self.update.iso(self.update.now_local()),
                 "last_result": {"status": "available", "from": "0.3.8", "to": "0.3.9"}}
        self.write(runtime / "update.json", state)
        self.assertIsNone(self.update.run_hook(runtime, spawn=lambda *a: None, quiet=True))
        self.assertFalse(json.loads((runtime / "update.json").read_text())["last_result"].get("reported"))
        line = self.update.run_hook(runtime, spawn=lambda *a: None)
        self.assertIn("0.3.9 is available", json.loads(line)["hookSpecificOutput"]["additionalContext"])

    def test_the_update_hook_reads_the_switch_from_its_input_and_environment(self):
        stdin = io.StringIO(json.dumps({"session_id": "s1", "cwd": str(self.proj)}))
        with mock.patch.dict(os.environ, self.env), mock.patch.object(self.update.sys, "stdin", stdin):
            self.assertFalse(self.update.crew_is_off())
        self.switch("off", "--session")
        stdin = io.StringIO(json.dumps({"session_id": "s1", "cwd": str(self.proj)}))
        with mock.patch.dict(os.environ, self.env), mock.patch.object(self.update.sys, "stdin", stdin):
            self.assertTrue(self.update.crew_is_off())

    def test_the_watchdog_reminder_is_not_given_while_off(self):
        watch = load_module("agent_watch")
        event = json.dumps({"session_id": "s1", "cwd": str(self.proj), "tool_name": "Agent", "tool_use_id": "toolu_01"})

        def remind():
            out = io.StringIO()
            with mock.patch.dict(os.environ, self.env), mock.patch.object(watch.sys, "stdin", io.StringIO(event)), \
                    mock.patch.object(watch, "watcher_alive", return_value=False), \
                    mock.patch.object(watch, "agent_states", return_value=[]), mock.patch.object(watch, "running", return_value=[1]), \
                    mock.patch.object(watch, "claim_once", return_value=True), contextlib.redirect_stdout(out):
                self.assertEqual(watch.cmd_hook(mock.Mock()), 0)
            return out.getvalue()
        self.assertIn("crew-watch: background agents are running", remind())
        self.switch("off", "--session")
        self.assertEqual(remind(), "")
        self.switch("on", "--session")
        self.assertIn("crew-watch:", remind())

    def test_a_failing_switch_check_leaves_the_other_hooks_as_before(self):
        with mock.patch.object(crewoff, "is_off", side_effect=OSError("boom")):
            self.assertIn("agent-decision: manual", self.decide_hook()["hookSpecificOutput"]["additionalContext"])
        with mock.patch.dict(os.environ, self.env), mock.patch.object(self.update.sys, "stdin", None):
            self.assertFalse(self.update.crew_is_off())


if __name__ == "__main__":
    unittest.main()
