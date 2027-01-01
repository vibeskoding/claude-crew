"""Tests for guard/prefs.py: the profile, the delegation threshold, and the delete mode, and where they reach (the agent
hook, decide.py's SessionStart hook, ccrew). sessions.py and cleanup.py --trash: test_sessions, test_cleanup.

Run: cd install && python3 -m unittest test_prefs

Each test builds a throwaway config folder and project under .cache/test-prefs and passes its environment explicitly,
so nothing of the user's is read or written. Python 3.8+, standard library only.
"""
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
GUARD_DIR = ROOT / "install" / "guard"
SCRATCH = ROOT / ".cache" / "test-prefs" / str(os.getpid())
sys.path.insert(0, str(GUARD_DIR))
import prefs  # noqa: E402
import decide  # noqa: E402
import ccrew  # noqa: E402

UTC = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(SCRATCH)}


def value(group: str, profile: str):
    """(model, effort) of a group in a profile, from prefs.PROFILE_TABLE (the values may be recalibrated)."""
    return prefs.PROFILE_TABLE[group][1][profile]


def main_effort(profile: str) -> str:
    return value(prefs.MAIN, profile)[1]


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


class Sandbox(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH)).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.cfg, self.proj, self.other = self.root / "cfg", self.root / "proj", self.root / "other"
        for folder in (self.cfg, self.proj / ".git", self.other / ".git"):
            folder.mkdir(parents=True)
        self.env = {"HOME": str(self.root / "home"), "CLAUDE_CONFIG_DIR": str(self.cfg)}
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    @property
    def file(self) -> Path:
        return self.cfg / "claude-crew" / "prefs.json"

    @property
    def log(self) -> Path:
        return self.cfg / "claude-crew" / "prefs.log"

    def run_prefs(self, *argv, cwd=None, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = prefs.main(list(argv), env=dict(self.env), cwd=str(cwd or self.proj), stdin=stdin)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv, cwd=None):
        code, out, err = self.run_prefs(*argv, cwd=cwd)
        self.assertEqual(code, 0, err)
        return out

    def resolve(self, cwd=None):
        return prefs.resolve(dict(self.env), str(cwd or self.proj))

    def write(self, data) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


class ResolveTests(Sandbox):
    def test_defaults_without_a_file(self):
        res = self.resolve()
        self.assertEqual((res["profile"], res["delegate"], res["delete"]), ("fast", 5, "trash"))
        self.assertEqual({v.source for v in res.values.values()}, {"default"})
        self.assertEqual(res.warnings, [])

    def test_local_beats_global_and_other_projects_keep_the_global_value(self):
        self.ok("delegate", "8", "--global")
        self.ok("delegate", "3", "--local")
        self.assertEqual((self.resolve()["delegate"], self.resolve().values["delegate"].source), (3, "local"))
        self.assertEqual((self.resolve(self.other)["delegate"], self.resolve(self.other).values["delegate"].source), (8, "global"))

    def test_an_invalid_value_is_skipped_with_a_warning_and_the_next_scope_applies(self):
        key = decide.project_key(dict(self.env), str(self.proj))
        for bad in (True, "5", 5.0, 51, -1, None, [5]):
            with self.subTest(bad=bad):
                self.write({"delegate": 7, "profile": "turbo", "projects": {key: {"delegate": bad}}})
                res = self.resolve()
                self.assertEqual((res["delegate"], res["profile"]), (7, "fast"))
                self.assertTrue(any("not valid" in w for w in res.warnings))

    def test_boundaries_zero_and_fifty_are_valid(self):
        for value in (0, 50):
            self.write({"delegate": value})
            self.assertEqual(self.resolve()["delegate"], value)

    def test_an_unreadable_file_gives_the_safe_defaults_and_is_never_overwritten(self):
        self.write("{broken")
        res = self.resolve()
        self.assertEqual((res["delete"], res["profile"], res["delegate"]), ("trash", "fast", 5))
        self.assertTrue(res.warnings)
        code, _, err = self.run_prefs("delete", "permanent", "--global")
        self.assertEqual(code, 1, err)
        self.assertEqual(self.file.read_text(), "{broken")

    def test_a_project_entry_that_is_not_an_object_is_ignored(self):
        self.write({"profile": "deep", "projects": {decide.project_key(dict(self.env), str(self.proj)): "fast"}})
        res = self.resolve()
        self.assertEqual(res["profile"], "deep")
        self.assertTrue(res.warnings)

    def test_delete_mode_helper_is_trash_on_any_error(self):
        with mock.patch.object(prefs, "resolve", side_effect=RuntimeError("x")):
            self.assertEqual(prefs.delete_mode(dict(self.env), str(self.proj)), "trash")

    def test_nothing_in_the_project_folder_is_read(self):
        (self.proj / ".claude").mkdir()
        (self.proj / ".claude" / "claude-crew.local.json").write_text(json.dumps({"delete": "permanent", "profile": "deep"}))
        self.assertEqual((self.resolve()["delete"], self.resolve()["profile"]), ("trash", "fast"))


class CommandTests(Sandbox):
    def test_invalid_values_exit_2_and_write_nothing(self):
        for argv in (("delegate", "51", "--global"), ("delegate", "-1", "--global"), ("delegate", "5.0", "--global"),
                     ("delegate", "\u0665", "--global"), ("delegate", "abc", "--global"), ("delegate", "007", "--global"),
                     ("delegate", "", "--global"), ("profile", "max", "--global"), ("profile", "Deep", "--local"),
                     ("delete", "shred", "--global"), ("delete", "permanent"), ("delete", "permanent", "--local", "--global"),
                     ("delete", "--global"), ("profile", "deep", "--loc")):
            with self.subTest(argv=argv):
                code, _, _ = self.run_prefs(*argv)
                self.assertEqual(code, 2)
                self.assertFalse(self.file.exists())
                self.assertFalse(self.log.exists())

    def test_show_reports_value_and_source(self):
        self.assertIn("Delete mode: trash (default)", self.ok("delete"))
        self.ok("delete", "permanent", "--local")
        self.assertIn("Delete mode: permanent (this project)", self.ok("delete"))
        self.assertEqual(json.loads(self.ok("delete", "--json")), {"value": "permanent", "source": "local"})

    def test_status_json_has_every_setting(self):
        data = json.loads(self.ok("--json"))
        self.assertEqual({data[k]["value"] for k in ("profile", "delegate", "delete")}, {"fast", 5, "trash"})

    def test_writes_keep_other_keys_and_are_private(self):
        self.write({"note": "kept", "projects": {"/x": {"delegate": 2}}})
        self.ok("delegate", "9", "--global")
        data = json.loads(self.file.read_text())
        self.assertEqual((data["note"], data["projects"]["/x"], data["delegate"]), ("kept", {"delegate": 2}, 9))
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_every_change_is_logged_in_utc_once(self):
        self.ok("delete", "permanent", "--global")
        self.ok("delete", "permanent", "--global")  # the same value again: not a change
        self.ok("delete", "trash", "--local")
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([(r["setting"], r["scope"], r["old"], r["new"]) for r in rows],
                         [("delete", "global", None, "permanent"), ("delete", "local", None, "trash")])
        self.assertTrue(all(UTC.match(r["at"]) for r in rows))
        self.assertEqual(rows[1]["project"], decide.project_key(dict(self.env), str(self.proj)))
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)

    def test_last_delete_change_ignores_other_projects(self):
        self.ok("delete", "permanent", "--local", cwd=self.other)
        self.assertIsNone(self.resolve().last_delete_change)
        self.ok("delete", "permanent", "--global")
        self.assertEqual(self.resolve().last_delete_change["scope"], "global")

    def test_switching_to_permanent_offers_emptying_the_trash(self):
        self.assertIn("ccrew cleanup --trash", self.ok("delete", "permanent", "--global"))
        self.assertNotIn("cleanup --trash", self.ok("delete", "trash", "--global"))

    def test_ccrew_routes_the_three_words(self):
        for word in ("profile", "delegate", "delete"):
            with self.subTest(word=word), mock.patch.object(prefs, "main", return_value=0) as main:
                self.assertEqual(ccrew.main([word, "--json"]), 0)
                main.assert_called_once_with([word, "--json"])


class EffortTests(Sandbox):
    def test_profile_global_sets_effort_level_and_keeps_the_rest_byte_for_byte(self):
        settings = self.cfg / "settings.json"
        original = '{\n  "theme": "dark",\n  "permissions": {"allow": ["Bash(ls)"]}\n}\n'
        settings.write_text(original)
        self.ok("profile", "deep", "--global")
        self.assertEqual(settings.read_text(), original.replace('{\n', f'{{\n  "effortLevel": "{main_effort("deep")}",\n', 1))
        self.ok("profile", "fast", "--global")
        self.assertEqual(settings.read_text(), original.replace('{\n', f'{{\n  "effortLevel": "{main_effort("fast")}",\n', 1))

    def test_profile_local_writes_the_project_settings_local_file(self):
        self.ok("profile", "balanced", "--local")
        data = json.loads((self.proj / ".claude" / "settings.local.json").read_text())
        self.assertEqual(data, {"effortLevel": main_effort("balanced")})

    def test_an_empty_object_and_a_compact_file_stay_valid(self):
        for text in ("{}", '{"a":1}', "{ }\n"):
            with self.subTest(text=text):
                path = self.root / "s.json"
                path.write_text(text)
                prefs.plan_effort(path, "high").apply()
                self.assertEqual(json.loads(path.read_text()), dict(json.loads(text), effortLevel="high"))

    def test_invalid_json_is_never_rewritten(self):
        path = self.root / "s.json"
        path.write_text("{oops")
        with self.assertRaises(decide.DecideError):
            prefs.plan_effort(path, "high")
        self.assertEqual(path.read_text(), "{oops")

    def test_max_is_never_written(self):
        self.assertNotIn("max", {v[1] for v in prefs.PROFILE_TABLE[prefs.MAIN][1].values()})
        with self.assertRaises(decide.UsageError):
            prefs.plan_effort(self.root / "s.json", "max")

    def test_a_linked_settings_file_is_never_written_through(self):
        """A repository can ship settings.local.json as a link to a file of claude-crew's own."""
        victim = self.cfg / "claude-crew" / "victim.json"
        victim.parent.mkdir()
        victim.write_text('{"mode": "ask"}')
        for scope, link in (("--local", self.proj / ".claude" / "settings.local.json"), ("--global", self.cfg / "settings.json")):
            with self.subTest(scope=scope):
                link.parent.mkdir(exist_ok=True)
                link.symlink_to(victim)
                code, _, err = self.run_prefs("profile", "deep", scope)
                self.assertEqual(code, 1)
                self.assertIn("symbolic link", err)
                self.assertEqual(victim.read_text(), '{"mode": "ask"}')
                self.assertTrue(link.is_symlink())
                self.assertFalse(self.file.exists())  # nothing half-applied
                link.unlink()

    def test_a_project_claude_folder_that_leaves_the_project_is_refused(self):
        outside = self.root / "elsewhere"
        outside.mkdir()
        (self.proj / ".claude").symlink_to(outside)
        code, _, err = self.run_prefs("profile", "deep", "--local")
        self.assertEqual(code, 1)
        self.assertIn("outside", err)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(self.file.exists())

    def test_a_claude_folder_that_stays_inside_the_project_is_fine(self):
        real = self.proj / "dot-claude"
        real.mkdir()
        (self.proj / ".claude").symlink_to(real)
        self.ok("profile", "deep", "--local")
        self.assertEqual(json.loads((real / "settings.local.json").read_text()), {"effortLevel": main_effort("deep")})

    def test_a_dangling_link_is_refused_too(self):
        (self.cfg / "settings.json").symlink_to(self.root / "missing.json")
        self.assertEqual(self.run_prefs("profile", "deep", "--global")[0], 1)
        self.assertFalse((self.root / "missing.json").exists())

    def test_file_mode_is_kept(self):
        path = self.cfg / "settings.json"
        path.write_text("{}")
        path.chmod(0o644)
        self.ok("profile", "deep", "--global")
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)


class FailedCommandTests(Sandbox):
    """A command that fails changes nothing and logs nothing (tech-lead M2, m1)."""

    def assert_untouched(self, log_existed=False):
        self.assertEqual(self.log.exists(), log_existed)

    def test_a_corrupt_prefs_file_gives_exit_1_and_no_log_line(self):
        self.write("{broken")
        for argv in (("delete", "permanent", "--global"), ("delete", "permanent", "--local"), ("delegate", "9", "--global")):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_prefs(*argv)[0], 1)
                self.assert_untouched()
        self.assertEqual(self.file.read_text(), "{broken")

    def test_a_wrong_shape_gives_exit_1_and_no_log_line(self):
        key = decide.project_key(dict(self.env), str(self.proj))
        for data, scope in (({"projects": []}, "--local"), ({"projects": {key: "x"}}, "--local"),
                            ({"approvals": "x"}, "--global"), ([], "--global")):
            with self.subTest(data=data, scope=scope):
                self.write(data)
                before = self.file.read_text()
                self.assertEqual(self.run_prefs("delete", "permanent", scope)[0], 1)
                self.assert_untouched()
                self.assertEqual(self.file.read_text(), before)

    def test_the_project_limit_gives_exit_2_and_no_log_line(self):
        self.write({"projects": {f"/p{i}": {} for i in range(decide.MAX_PROJECTS)}})
        self.assertEqual(self.run_prefs("delete", "permanent", "--local")[0], 2)
        self.assert_untouched()

    def test_a_log_that_cannot_be_written_changes_nothing(self):
        self.log.parent.mkdir(parents=True)
        self.log.symlink_to(self.root / "elsewhere.log")  # O_NOFOLLOW refuses a dangling link
        self.assertEqual(self.run_prefs("delete", "permanent", "--global")[0], 1)
        self.assertFalse(self.file.exists())

    def test_the_log_line_is_written_for_a_change_that_goes_through(self):
        self.ok("delete", "permanent", "--global")
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_an_invalid_settings_file_stops_profile_before_anything_is_stored(self):
        for scope, path in (("--global", self.cfg / "settings.json"), ("--local", self.proj / ".claude" / "settings.local.json")):
            for bad in ("{oops", "[1]", "null"):
                with self.subTest(scope=scope, bad=bad):
                    path.parent.mkdir(exist_ok=True)
                    path.write_text(bad)
                    self.assertEqual(self.run_prefs("profile", "deep", scope)[0], 1)
                    self.assertFalse(self.file.exists())
                    self.assert_untouched()
                    self.assertEqual(path.read_text(), bad)
                    self.assertEqual(self.resolve()["profile"], "fast")

    def test_a_corrupt_prefs_file_stops_profile_before_the_settings_are_written(self):
        self.write("{broken")
        settings = self.cfg / "settings.json"
        settings.write_text('{"theme": "dark"}')
        self.assertEqual(self.run_prefs("profile", "deep", "--global")[0], 1)
        self.assertEqual(settings.read_text(), '{"theme": "dark"}')
        self.assert_untouched()

    def test_a_late_failure_puts_the_settings_file_back(self):
        settings = self.cfg / "settings.json"
        original = '{\n  "theme": "dark"\n}\n'
        settings.write_text(original)
        with mock.patch.object(prefs, "append_log", side_effect=decide.DecideError("disk full")):
            self.assertEqual(self.run_prefs("profile", "deep", "--global")[0], 1)
        self.assertEqual(settings.read_text(), original)
        self.assertFalse(self.file.exists())

    def test_a_late_failure_removes_a_settings_file_the_command_created(self):
        with mock.patch.object(prefs, "append_log", side_effect=decide.DecideError("disk full")):
            self.assertEqual(self.run_prefs("profile", "deep", "--local")[0], 1)
        self.assertFalse((self.proj / ".claude" / "settings.local.json").exists())

    def test_profile_that_goes_through_writes_both_and_logs_once(self):
        out = self.ok("profile", "deep", "--global")
        self.assertEqual(self.resolve()["profile"], "deep")
        self.assertEqual(json.loads((self.cfg / "settings.json").read_text()), {"effortLevel": main_effort("deep")})
        self.assertIn(f"Main session effortLevel {main_effort('deep')}", out)
        self.assertEqual([json.loads(line)["setting"] for line in self.log.read_text().splitlines()], ["profile"])


class GitIgnoreNoteTests(Sandbox):
    """settings.local.json is private to the user; without an ignore rule it shows up as untracked (tech-lead m8)."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "xdg")})  # not the user's global ignore file
        patcher.start()
        self.addCleanup(patcher.stop)
        shutil.rmtree(self.proj / ".git")
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True, capture_output=True, timeout=60)

    def test_a_note_when_git_does_not_ignore_the_file(self):
        out = self.ok("profile", "deep", "--local")
        self.assertIn("is not ignored by git", out)
        self.assertIn(".gitignore", out)

    def test_no_note_when_the_file_is_ignored(self):
        (self.proj / ".gitignore").write_text(".claude/settings.local.json\n")
        self.assertNotIn("not ignored", self.ok("profile", "deep", "--local"))

    def test_no_note_for_the_global_scope_or_outside_a_repository(self):
        self.assertNotIn("not ignored", self.ok("profile", "deep", "--global"))
        shutil.rmtree(self.proj / ".git")
        self.assertNotIn("not ignored", self.ok("profile", "fast", "--local"))

    def test_git_failing_never_fails_the_command(self):
        with mock.patch.object(prefs.subprocess, "run", side_effect=FileNotFoundError("git")):
            out = self.ok("profile", "deep", "--local")
        self.assertNotIn("not ignored", out)


class FailOpenTests(Sandbox):
    """The agent hook exits 0 with no output whatever is wrong with its files (appsec L1): exit 2 would block a spawn."""

    def copy_runtime(self, *names):
        folder = self.root / "runtime"
        folder.mkdir()
        for name in names:
            shutil.copy(GUARD_DIR / name, folder / name)
        return folder

    def run_script(self, folder, *argv, stdin=""):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.root / "home"), "CLAUDE_CONFIG_DIR": str(self.cfg)}
        return subprocess.run([sys.executable, "-I", str(folder / "prefs.py"), *argv], input=stdin, capture_output=True,
                              text=True, timeout=60, env=env, cwd=str(self.root))

    EVENT = json.dumps({"tool_name": "Agent", "tool_input": {"subagent_type": "tech-lead", "prompt": "p"}})

    def test_the_hook_with_all_its_files_fills_the_input(self):
        folder = self.copy_runtime("prefs.py", "decide.py", "crew_guard.py", "permissions.json", *(p.name for p in GUARD_DIR.glob("guard_*.py")))
        done = self.run_script(folder, "agent", stdin=self.EVENT)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("updatedInput", done.stdout)

    def test_a_missing_sibling_module_exits_0_without_output(self):
        for names in (("prefs.py",), ("prefs.py", "decide.py"),  # decide.py, crew_guard.py, then the guard's own modules missing
                      ("prefs.py", "decide.py", "crew_guard.py")):
            with self.subTest(names=names):
                folder = self.copy_runtime(*names)
                done = self.run_script(folder, "agent", stdin=self.EVENT)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
                shutil.rmtree(folder)

    def test_a_broken_sibling_module_exits_0_without_output(self):
        folder = self.copy_runtime("prefs.py", "crew_guard.py")
        (folder / "decide.py").write_text("def broken(:\n")
        done = self.run_script(folder, "agent", stdin=self.EVENT)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_a_crash_inside_the_hook_exits_0_without_output(self):
        for broken in (mock.patch.object(prefs, "run_agent_hook", side_effect=RuntimeError("x")),
                       mock.patch.object(decide, "read_stdin", side_effect=RuntimeError("x"))):
            with self.subTest(broken=broken), broken:
                self.assertEqual(self.run_prefs("agent", stdin=self.EVENT), (0, "", ""))

    def test_other_commands_still_report_a_missing_module(self):
        folder = self.copy_runtime("prefs.py")
        done = self.run_script(folder, "status")
        self.assertNotEqual(done.returncode, 0)


class OneHookActsTests(Sandbox):
    """A global and a project install both register the agent hook: only the project copy acts (tech-lead m5)."""
    EVENT = {"tool_name": "Agent", "tool_input": {"subagent_type": "tech-lead", "prompt": "p"}}

    def setUp(self):
        super().setUp()
        self.project_runtime = self.proj / ".claude" / "claude-crew"
        self.global_runtime = self.cfg / "claude-crew"
        self.env["CLAUDE_PROJECT_DIR"] = str(self.proj)

    def register(self, event="PreToolUse", script=True, command='python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/prefs.py" agent'):
        self.project_runtime.mkdir(parents=True, exist_ok=True)
        if script:
            (self.project_runtime / "prefs.py").write_text("# copy\n")
        hooks = {"hooks": {event: [{"matcher": "Agent|Task", "hooks": [{"type": "command", "command": command}]}]}}
        (self.proj / ".claude" / "settings.json").write_text(json.dumps(hooks))

    def acts(self, runtime, env=None, cwd=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = prefs.run_agent_hook(json.dumps(self.EVENT), env or dict(self.env), str(cwd or self.proj), runtime=runtime)
        self.assertEqual(code, 0)
        return bool(out.getvalue())

    def test_with_both_installs_only_the_project_copy_acts(self):
        self.register()
        self.assertEqual((self.acts(self.project_runtime), self.acts(self.global_runtime)), (True, False))

    def test_a_global_install_alone_acts(self):
        self.assertTrue(self.acts(self.global_runtime))

    def test_a_project_install_alone_acts(self):
        self.register()
        self.assertTrue(self.acts(self.project_runtime))

    def test_the_global_copy_acts_when_the_projects_copy_cannot_or_will_not(self):
        cases = {"script missing": dict(script=False),
                 "registered on another event": dict(event="SessionStart"),
                 "another script registered": dict(command="python3 other.py agent")}
        for label, kwargs in cases.items():
            with self.subTest(label):
                shutil.rmtree(self.proj / ".claude", ignore_errors=True)
                self.register(**kwargs)
                self.assertTrue(self.acts(self.global_runtime))

    def test_another_project_without_an_install_gets_the_global_copy(self):
        self.register()
        env = dict(self.env, CLAUDE_PROJECT_DIR=str(self.other))
        self.assertTrue(self.acts(self.global_runtime, env=env, cwd=self.other))

    def test_the_events_folder_wins_over_the_process_folder(self):
        self.register()
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_PROJECT_DIR"}
        event = dict(self.EVENT, cwd=str(self.proj))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            prefs.run_agent_hook(json.dumps(event), env, str(self.other), runtime=self.global_runtime)
        self.assertEqual(out.getvalue(), "")


class ShadowEnvTests(Sandbox):
    def test_values_that_mean_off_are_not_shadowing(self):
        for name in prefs.SHADOW_ENV:
            for off in ("", "0", "false", "False", " FALSE ", None):
                with self.subTest(name=name, off=off):
                    self.assertEqual(prefs.shadows({name: off}, [], "balanced"), [])
                    path = self.root / "s.json"
                    path.write_text(json.dumps({"env": {name: off}}))
                    self.assertEqual(prefs.shadows({}, [path], "balanced"), [])

    def test_a_real_value_is_shadowing(self):
        for name in prefs.SHADOW_ENV:
            for on in ("1", "true", "low", 1):
                with self.subTest(name=name, on=on):
                    self.assertEqual(len(prefs.shadows({name: on}, [], "balanced")), 1)
                    path = self.root / "s.json"
                    path.write_text(json.dumps({"env": {name: on}}))
                    self.assertEqual(len(prefs.shadows({}, [path], "balanced")), 1)


class DeleteTextTests(Sandbox):
    """The SessionStart text claims only what crew-guard checks (appsec L6) and keeps trash/ behind a go (tech-lead M3)."""

    def rules(self, mode):
        return prefs.DELETE_RULES[mode]

    def test_permanent_keeps_emptying_an_existing_trash_behind_a_go(self):
        text = self.rules("permanent")
        self.assertIn("existing trash/", text)
        self.assertIn("dry run", text)
        self.assertIn("user's yes", text)
        before_go = text.split("needs the user's go")[0]
        self.assertNotIn("trash/", before_go)  # not on the no-go-needed list

    def test_permanent_names_what_the_guard_checks_and_what_it_does_not(self):
        text = self.rules("permanent")
        for locked in ("only rm, rmdir, unlink, shred, and srm", ".git and any folder that holds one", "project root and every folder above it",
                       "home folder and the config folder", "also ~/.claude", "/, secret folders", "~/.ssh", "~/.aws", "~/.gnupg",
                       "secret files"):
            self.assertIn(locked, text)
        for asked in ("outside the project", "cannot resolve", "may create or move paths"):
            self.assertIn(asked, text)
        for unchecked in ("find -delete", "rsync --delete", "git clean", "mv", "deletes by code", "behind a variable"):
            self.assertIn(unchecked, text)
        self.assertNotIn("still locks", text)  # the old, broader claim

    def test_the_text_reaches_the_session_context(self):
        self.ok("delete", "permanent", "--global")
        lines = prefs.hook_lines(self.resolve())
        self.assertTrue(any("existing trash/" in line for line in lines))

    def test_the_switch_offers_a_dry_run_first_and_asks_for_a_yes(self):
        out = self.ok("delete", "permanent", "--global")
        self.assertIn("ccrew cleanup --trash`", out)
        self.assertIn("only after the user's yes", out)
        self.assertNotIn("--apply", self.ok("delete", "trash", "--global"))

    def test_a_long_invalid_value_is_cut_in_the_warning(self):
        self.write({"delegate": "x" * 500})
        warning = self.resolve().warnings[0]
        self.assertIn("x" * (prefs.VALUE_SHOWN_MAX - 1), warning)  # the repr's opening quote takes one of the characters
        self.assertNotIn("x" * prefs.VALUE_SHOWN_MAX, warning)


class TableTests(unittest.TestCase):
    AGENTS = sorted(p.stem for p in (ROOT / "agents").glob("*.md"))

    def test_every_agent_is_in_exactly_one_group(self):
        listed = [a for group, (agents, _) in prefs.PROFILE_TABLE.items() for a in agents]
        self.assertEqual(sorted(listed), self.AGENTS)
        self.assertEqual(len(listed), len(set(listed)))

    def test_frontmatter_equals_the_balanced_profile(self):
        for agent in self.AGENTS:
            text = (ROOT / "agents" / f"{agent}.md").read_text(encoding="utf-8")
            model = re.search(r"^model: (\S+)$", text, re.M).group(1)
            effort = re.search(r"^effort: (\S+)$", text, re.M).group(1)
            with self.subTest(agent=agent):
                self.assertEqual((model, effort), prefs.PROFILE_TABLE[prefs.AGENT_GROUP[agent]][1]["balanced"])

    def test_the_table_is_complete_and_uses_known_values(self):
        """The values themselves may be recalibrated in PROFILE_TABLE; their shape may not change."""
        table = {g: v for g, (_, v) in prefs.PROFILE_TABLE.items()}
        self.assertTrue(all(set(v) == set(prefs.PROFILES) for v in table.values()))
        self.assertEqual(table[prefs.MAIN]["balanced"][1], "high")  # the main session's default effort
        for group, values in table.items():
            for model, effort in values.values():
                with self.subTest(group=group):
                    self.assertIn(model, (None,) if group == prefs.MAIN else ("haiku", "sonnet", "opus"))
                    self.assertIn(effort, set(prefs.EFFORT_RANK) - {"max"})


class AgentHookTests(Sandbox):
    def hook(self, tool_input, tool="Agent", cwd=None):
        event = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.proj)}
        code, out, err = self.run_prefs("agent", stdin=json.dumps(event))
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)["hookSpecificOutput"] if out else None

    def test_fills_missing_model_and_effort_without_a_decision(self):
        out = self.hook({"subagent_type": "appsec-engineer", "prompt": "p", "description": "d"})
        self.assertEqual(out, {"hookEventName": "PreToolUse", "updatedInput": {
            "subagent_type": "appsec-engineer", "prompt": "p", "description": "d", "model": value("security", "fast")[0], "effort": value("security", "fast")[1]}})

    def test_explicit_values_win(self):
        out = self.hook({"subagent_type": "agent-crew:tech-lead", "prompt": "p", "model": "haiku"})
        self.assertEqual((out["updatedInput"]["model"], out["updatedInput"]["effort"]), ("haiku", value("judge", "fast")[1]))
        self.assertIsNone(self.hook({"subagent_type": "tech-lead", "prompt": "p", "model": "haiku", "effort": "low"}))

    def test_the_project_profile_applies_and_task_is_the_same_tool(self):
        self.ok("profile", "deep", "--local")
        out = self.hook({"subagent_type": "backend-engineer", "prompt": "p"}, tool="Task")
        self.assertEqual((out["updatedInput"]["model"], out["updatedInput"]["effort"]), value("build", "deep"))
        out = self.hook({"subagent_type": "backend-engineer", "prompt": "p"}, cwd=self.other)
        self.assertEqual((out["updatedInput"]["model"], out["updatedInput"]["effort"]), value("build", "fast"))

    def test_other_agents_and_tools_are_untouched(self):
        for name in ("Explore", "Plan", "general-purpose", "fork", "other-plugin:tech-lead", "TECH-LEAD", "", None, 5):
            with self.subTest(name=name):
                self.assertIsNone(self.hook({"subagent_type": name, "prompt": "p"}))
        self.assertIsNone(self.hook({"subagent_type": "tech-lead"}, tool="Bash"))

    def test_fails_open_on_any_input(self):
        for stdin in ("", "garbage", "[]", '{"tool_name": "Agent", "tool_input": "x"}', '{"tool_name": "Agent"}'):
            with self.subTest(stdin=stdin):
                self.assertEqual(self.run_prefs("agent", stdin=stdin), (0, "", ""))
        self.write("{broken")
        self.assertIsNotNone(self.hook({"subagent_type": "tech-lead", "prompt": "p"}))  # defaults still apply


class SessionStartTests(Sandbox):
    def decide_hook(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            decide.main(["hook"], env=dict(self.env), cwd=str(self.proj), stdin="")
        return json.loads(out.getvalue())

    def test_context_states_every_setting_and_its_source(self):
        context = self.decide_hook()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("claude-crew agent-profile: fast (default)", context)
        self.assertIn("claude-crew delegation threshold: 5 tool calls (default).", context)
        self.assertIn("claude-crew delete mode: trash (default): move a file", context)

    def test_defaults_add_nothing_to_the_users_message(self):
        self.assertNotIn("systemMessage", self.decide_hook())

    def test_non_defaults_and_the_last_delete_change_reach_the_user(self):
        self.ok("delete", "permanent", "--global")
        self.ok("delegate", "0", "--local")
        data = self.decide_hook()
        self.assertIn("delete permanent (global)", data["systemMessage"])
        self.assertIn("delegate 0 (local)", data["systemMessage"])
        self.assertRegex(data["systemMessage"], r"delete mode changed \d{4}-\d\d-\d\d \d\d:\d\d: unset -> permanent \(global\)")
        context = data["hookSpecificOutput"]["additionalContext"]
        self.assertIn("delete mode: permanent (global): delete for good", context)
        self.assertIn("claude-crew delete mode changed", context)

    def test_a_broken_prefs_module_keeps_the_decision_mode(self):
        with mock.patch.object(prefs, "resolve", side_effect=RuntimeError("x")):
            context = self.decide_hook()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("claude-crew agent-decision: manual (default).", context)
        self.assertNotIn("profile", context)


class ProgressSettingTests(Sandbox):
    SETTING = prefs.SETTINGS["todo_every"]

    def store(self, seconds: int, scope: str = "global") -> None:
        prefs.set_value(self.SETTING, seconds, scope, dict(self.env), str(self.proj))

    def test_default_is_on_every_minute_and_local_beats_global(self):
        self.assertEqual((self.resolve()["todo_every"], self.resolve().values["todo_every"].source), (60, "default"))
        self.store(300)
        self.store(0, "local")
        self.assertEqual(self.resolve()["todo_every"], 0)
        self.assertEqual(self.resolve(self.other)["todo_every"], 300)
        self.assertIn('"setting": "todo_every"', self.log.read_text())

    def test_valid_intervals_are_off_or_ten_seconds_to_an_hour(self):
        for good in (0, 10, 11, 60, 3599, 3600):
            with self.subTest(good=good):
                self.write({"todo_every": good})
                self.assertEqual(self.resolve()["todo_every"], good)
        for bad in (1, 9, 3601, -10, True, False, "60", 60.0, None, [60]):
            with self.subTest(bad=bad):
                self.write({"todo_every": bad})
                res = self.resolve()
                self.assertEqual(res["todo_every"], 60)
                self.assertTrue(any("todo_every" in w for w in res.warnings))

    def test_interval_text_uses_the_largest_whole_unit(self):
        rows = {10: "10s", 45: "45s", 59: "59s", 60: "1m", 61: "61s", 90: "90s", 120: "2m", 3600: "1h", 5400: "90m"}
        self.assertEqual({k: prefs.interval_text(k) for k in rows}, rows)

    def test_status_and_the_users_line_say_on_or_off(self):
        self.assertIn("Progress updates: on, every 1m (default)", self.ok("status"))
        self.assertIsNone(prefs.user_line(self.resolve()))
        self.store(0)
        self.assertIn("Progress updates: off (global)", self.ok("status"))
        self.assertIn("todo_every off (global)", prefs.user_line(self.resolve()))
        self.assertEqual(json.loads(self.ok("--json"))["todo_every"], {"value": 0, "source": "global"})

    def test_prefs_has_no_subcommand_for_it(self):
        code, _, _ = self.run_prefs("todo_every", "30", "--global")
        self.assertEqual(code, 2)
        self.assertFalse(self.file.exists())

    def test_the_installers_value_is_the_global_one_only(self):
        self.assertEqual(prefs.global_value("todo_every", self.file), 60)
        self.store(0, "local")
        self.assertEqual(prefs.global_value("todo_every", self.file), 60)
        self.store(300)
        self.assertEqual(prefs.global_value("todo_every", self.file), 300)
        self.write("{broken")
        self.assertEqual(prefs.global_value("todo_every", self.file), 60)


class ProgressViewSettingTests(Sandbox):
    SETTING = prefs.SETTINGS["todo_view"]

    def store(self, view: str, scope: str = "global") -> None:
        prefs.set_value(self.SETTING, view, scope, dict(self.env), str(self.proj))

    def test_default_is_the_table_local_beats_global_and_changes_are_logged(self):
        self.assertEqual((self.resolve()["todo_view"], self.resolve().values["todo_view"].source), ("table", "default"))
        self.store("table")
        self.store("band", "local")
        self.assertEqual(self.resolve()["todo_view"], "band")
        self.assertEqual(self.resolve(self.other)["todo_view"], "table")
        self.assertIn('"setting": "todo_view"', self.log.read_text())

    def test_only_band_and_table_are_valid(self):
        for good in ("band", "table"):
            with self.subTest(good=good):
                self.write({"todo_view": good})
                self.assertEqual(self.resolve()["todo_view"], good)
        for bad in ("", "Table", "bands", 0, True, None, ["table"], {}):
            with self.subTest(bad=bad):
                self.write({"todo_view": bad})
                res = self.resolve()
                self.assertEqual(res["todo_view"], "table")
                self.assertTrue(any("todo_view" in w for w in res.warnings))

    def test_status_and_the_users_line_show_it_and_there_is_no_subcommand(self):
        self.assertIn("Progress view: table (default)", self.ok("status"))
        self.store("band")
        self.assertIn("Progress view: band (global)", self.ok("status"))
        self.assertIn("todo_view band (global)", prefs.user_line(self.resolve()))
        self.assertEqual(json.loads(self.ok("--json"))["todo_view"], {"value": "band", "source": "global"})
        self.assertEqual(self.run_prefs("todo_view", "band", "--global")[0], 2)


class ProgressNoteSettingTests(Sandbox):
    SETTING = prefs.SETTINGS["todo_note"]

    def store(self, value: str, scope: str = "global") -> None:
        prefs.set_value(self.SETTING, value, scope, dict(self.env), str(self.proj))

    def test_default_is_on_local_beats_global_and_changes_are_logged(self):
        self.assertEqual((self.resolve()["todo_note"], self.resolve().values["todo_note"].source), ("on", "default"))
        self.store("off")
        self.store("on", "local")
        self.assertEqual(self.resolve()["todo_note"], "on")
        self.assertEqual(self.resolve(self.other)["todo_note"], "off")
        self.assertIn('"setting": "todo_note"', self.log.read_text())

    def test_only_on_and_off_are_valid(self):
        for good in ("on", "off"):
            with self.subTest(good=good):
                self.write({"todo_note": good})
                self.assertEqual(self.resolve()["todo_note"], good)
        for bad in ("", "Off", "no", 0, False, True, None, ["off"]):
            with self.subTest(bad=bad):
                self.write({"todo_note": bad})
                res = self.resolve()
                self.assertEqual(res["todo_note"], "on")
                self.assertTrue(any("todo_note" in w for w in res.warnings))

    def test_status_and_the_users_line_show_it_and_there_is_no_subcommand(self):
        self.assertIn("Progress sentence: on (default)", self.ok("status"))
        self.store("off")
        self.assertIn("Progress sentence: off (global)", self.ok("status"))
        self.assertIn("todo_note off (global)", prefs.user_line(self.resolve()))
        self.assertEqual(json.loads(self.ok("--json"))["todo_note"], {"value": "off", "source": "global"})
        self.assertEqual(self.run_prefs("todo_note", "on", "--global")[0], 2)


class ProgressRuleTests(Sandbox):
    """The SessionStart rule: only while the updates are on, naming a command that works here."""

    def setUp(self):
        super().setUp()
        self.runtime = self.root / "base" / "claude-crew"
        self.bin = self.root / "bin"
        for folder in (self.runtime, self.bin):
            folder.mkdir(parents=True)
        (self.runtime / "todo.py").write_text("# stub\n")
        patcher = mock.patch.object(prefs, "HERE", self.runtime)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env["PATH"] = str(self.bin)

    def rule(self) -> list:
        return [line for line in prefs.hook_lines(self.resolve()) if "live progress" in line]

    def shim(self, text: str) -> None:
        path = self.bin / "ccrew"
        path.write_text(text)
        path.chmod(0o755)

    def own_shim(self, runtime: Path) -> None:
        self.shim(f'#!/bin/sh\n{prefs.SHIM_MARK}\nexec python3 "{runtime / "ccrew.py"}" "$@"\n')

    def absolute(self) -> str:
        return f'python3 "{self.runtime / "todo.py"}"'

    def test_the_rule_names_the_interval_and_the_command(self):
        [line] = self.rule()
        self.assertTrue(line.startswith("claude-crew live progress: on, every 1m. When a prompt asks for work"))
        self.assertIn(f'`{self.absolute()} set "step=3m" "step=5m after 1" ...`', line)
        self.assertIn(f"Run `{self.absolute()} done N` together", line)
        self.assertNotIn("--start", line)
        self.assertIn("the first time, and when the user's language changes, also name the table columns in that language: "
                      '`--head "Step,Left,End,Status"`.', line)
        self.assertIn('New work from the user goes where it belongs, often in the middle (`add "step=3m after 2 before 4"`), '
                      "not at the end by habit; say in one line where it went.", line)
        self.assertIn(f'while a list is open, "progress?" is answered from `{self.absolute()}`', line)
        self.assertIn("Main session only, never a subagent.", line)
        self.assertNotIn("\n", line)

    def test_without_a_surface_a_turn_with_open_steps_ends_with_the_list(self):
        ending = prefs.CHAT_ENDING.format(command=self.absolute())
        for settings in (None, "{", "[1]", "{}", '{"enabledPlugins": {"ccrew-progress@x": false}}',
                         '{"statusLine": {"command": "mine.sh"}}'):
            with self.subTest(settings=settings):
                if settings is not None:
                    (self.cfg / "settings.json").write_text(settings)
                [line] = self.rule()
                self.assertTrue(line.endswith(ending), line)
                self.assertNotIn(prefs.SHOWN_ENDING, line)

    def test_with_a_surface_the_list_stays_out_of_the_answers(self):
        for settings in ({"enabledPlugins": {"ccrew-progress@x": True}},
                         {"statusLine": {"command": 'python3 -I "/x/claude-crew/todo.py" line'}}):
            with self.subTest(settings=settings):
                (self.cfg / "settings.json").write_text(json.dumps(settings))
                [line] = self.rule()
                self.assertTrue(line.endswith(prefs.SHOWN_ENDING), line)
                self.assertNotIn("close your answer", line)
                self.assertIn(f'"progress?" is answered from `{self.absolute()}`', line)

    def test_the_rule_is_no_longer_with_a_surface(self):
        self.assertLessEqual(len(prefs.SHOWN_ENDING), len(prefs.CHAT_ENDING.format(command="ccrew todo")))

    def test_off_adds_nothing(self):
        prefs.set_value(prefs.SETTINGS["todo_every"], 0, "local", dict(self.env), str(self.proj))
        self.assertEqual(self.rule(), [])

    def test_ccrew_todo_only_with_claude_crews_own_working_shim(self):
        self.own_shim(self.runtime)
        self.assertEqual(prefs.todo_command(str(self.bin)), "ccrew todo")
        self.assertIn("run `ccrew todo set", self.rule()[0])
        self.own_shim(self.root / "older")  # a runtime without todo.py
        self.assertEqual(prefs.todo_command(str(self.bin)), self.absolute())
        self.shim("#!/bin/sh\necho someone else's ccrew\n")
        self.assertEqual(prefs.todo_command(str(self.bin)), self.absolute())
        self.assertEqual(prefs.todo_command(""), self.absolute())

    def test_a_project_install_names_the_relative_command_and_a_global_one_the_full_path(self):
        manifest = self.runtime.parent / prefs.MANIFEST_FILE
        manifest.write_text('{"scope": "project"}')
        self.assertEqual(prefs.todo_command(""), "python3 .claude/claude-crew/todo.py")
        manifest.write_text('{"scope": "global"}')
        self.assertEqual(prefs.todo_command(""), self.absolute())


class ParallelRuleTests(Sandbox):
    """Work runs at the same time in every profile, agent decision, and confirmation level, also with progress off; only
    the crew switch silences the rule, with everything else."""

    def context(self) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            decide.main(["hook"], env=dict(self.env), cwd=str(self.proj), stdin="")
        if not out.getvalue():
            return ""
        return json.loads(out.getvalue()).get("hookSpecificOutput", {}).get("additionalContext", "")

    def test_the_rule_is_there_in_every_combination(self):
        (self.cfg / "claude-crew").mkdir()
        for profile in prefs.PROFILES:
            for decision in ("manual", "auto"):
                for confirmation, every in (("strict", 60), ("ask", 0), ("yolo", 0), ("yolo", 60)):
                    with self.subTest(profile=profile, decision=decision, confirmation=confirmation, every=every):
                        self.write({"profile": profile, "todo_every": every})
                        (self.cfg / "claude-crew" / "decide.json").write_text(json.dumps({"mode": decision}))
                        (self.cfg / "claude-crew" / "mode.json").write_text(json.dumps({"mode": confirmation}))
                        context = self.context()
                        self.assertEqual(context.count(prefs.PARALLEL_RULE), 1)
                        self.assertEqual("claude-crew live progress" in context, every > 0)

    def test_the_rule_is_absent_while_the_crew_is_off(self):
        (self.cfg / "claude-crew").mkdir()
        (self.cfg / "claude-crew" / "crewoff.json").write_text(json.dumps({"state": "off"}))
        self.assertNotIn("parallel work", self.context())


class ShadowTests(Sandbox):
    def settings(self, data) -> Path:
        path = self.root / f"s{len(list(self.root.glob('s*.json')))}.json"
        path.write_text(json.dumps(data))
        return path

    def test_nothing_shadows_by_default(self):
        self.assertEqual(prefs.shadows({}, [self.settings({"model": "opus"})], "balanced"), [])

    def test_environment_and_env_blocks(self):
        found = prefs.shadows({"CLAUDE_CODE_EFFORT_LEVEL": "low"},
                              [self.settings({"env": {"CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"}})], "balanced")
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f.startswith("agent-profile shadowed by CLAUDE_CODE_") for f in found))

    def test_model_list_and_effort_cap(self):
        for profile in prefs.PROFILES:
            used = [v[profile] for _, v in prefs.PROFILE_TABLE.values()]
            models = sorted({m for m, _ in used if m})
            top = max(prefs.EFFORT_RANK[e] for _, e in used)
            below = next(e for e, r in prefs.EFFORT_RANK.items() if r == top - 1)
            with self.subTest(profile=profile):
                self.assertEqual(prefs.shadows({}, [self.settings({"availableModels": [f"claude-{m}-5" for m in models]})],
                                               profile), [])
                self.assertEqual(len(prefs.shadows({}, [self.settings({"availableModels": ["haiku"]})], profile)), 1)
                self.assertEqual(len(prefs.shadows({}, [self.settings({"maxEffortLevel": below})], profile)), 1)
                self.assertEqual(prefs.shadows({}, [self.settings({"maxEffortLevel": "max"})], profile), [])
        self.assertEqual(prefs.shadows({}, [self.root / "missing.json", self.settings([1])], "deep"), [])


if __name__ == "__main__":
    unittest.main()
