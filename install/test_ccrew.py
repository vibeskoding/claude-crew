"""Tests for ccrew, the command that shows and switches claude-crew's permission mode (E1).

Run from the repository root: python3 -m unittest discover -s install -p 'test_ccrew.py'
"""
import contextlib
import importlib.util
import io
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
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-ccrew"


def load(name: str):
    sys.path.insert(0, str(GUARD_DIR))
    spec = importlib.util.spec_from_file_location(name, GUARD_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ccrew = load("ccrew")
GIT = shutil.which("git")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.config = self.tmp / "config"
        self.proj = self.tmp / "proj"
        self.config.mkdir()
        self.proj.mkdir()
        env = {"CLAUDE_CONFIG_DIR": str(self.config), "HOME": str(self.tmp / "home")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
        cwd = os.getcwd()
        os.chdir(self.proj)
        self.addCleanup(os.chdir, cwd)
        version = mock.patch.object(ccrew, "claude_version", return_value=(2, 1, 332))
        version.start()
        self.addCleanup(version.stop)
        if GIT:  # the scratch folder sits inside this repository: give the project its own work tree
            subprocess.run([GIT, "init", "-q", str(self.proj)], check=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_ccrew(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = ccrew.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def git_init(self):
        if not GIT:
            self.skipTest("git not installed")

    def register_guard(self, where: str = "project", on_failure: str = "block", script=None):
        script = script or (self.proj / ".claude/claude-crew/crew_guard.py")
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("# guard\n")
        hook = {"type": "command", "command": f'python3 "{script}"', "timeout": 10, "onFailure": on_failure}
        path = (self.proj / ".claude/settings.json") if where == "project" else (self.config / "settings.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}}))


class StoredCode(Base):
    """What doctor says about the guard's compiled code. guard_cache.py itself is tested in test_guard_cache.py."""

    def doctor(self, answer="", where="global", has_core=True):
        """(exit code, output, the guard_cache.py commands) of doctor for a hook in the user's or the project's settings."""
        folder = (self.config if where == "global" else self.proj / ".claude") / "claude-crew"
        self.register_guard(where, script=folder / "crew_guard.py")
        mark = self.tmp / "ran"
        for name in ("crew_guard.py", "guard_cache.py", *(["guard_core.py"] if has_core else [])):
            (folder / name).write_text(f"open({str(mark)!r}, 'a').close()\n")
        real, commands = subprocess.run, []

        def run(command, *more, **options):
            if not any(str(word).endswith("guard_cache.py") for word in command):
                return real(command, *more, **options)
            commands.append([str(word) for word in command])
            if isinstance(answer, Exception):
                raise answer
            return subprocess.CompletedProcess(command, 0, answer, "guard_cache.py: FileNotFoundError: x\n")
        with mock.patch.object(ccrew.subprocess, "run", side_effect=run):
            code, out, _ = self.run_ccrew("doctor")
        self.assertFalse(mark.exists())
        return code, out, commands

    def test_each_answer_has_its_own_line(self):
        for state, shown in (("same", "ok   the guard's stored code matches its source"), ("missing", "warn no stored code for the guard"), ("damaged", "warn the guard's stored code is damaged"),
                             ("open", "warn the guard's stored code is not used, because another user"), ("uncompared", "note the guard's stored code belongs to its source by its hash"),
                             ("different", "FAIL the guard's stored code does not match its source")):
            with self.subTest(state=state):
                code, out, commands = self.doctor(f"{state} /x/guard-00.cache\n")
                self.assertIn(shown, out)
                self.assertIn("/x/guard-00.cache", out)
                self.assertEqual(code, 1 if state == "different" else 0)
        for answer in ("", "Traceback", OSError("none"), subprocess.TimeoutExpired("x", 60)):
            with self.subTest(answer=str(answer)):
                self.assertIn("warn the guard's stored code could not be checked", self.doctor(answer)[1])

    def test_only_the_script_next_to_ccrew_runs_and_the_folder_is_an_argument(self):
        folder = str((self.config / "claude-crew").resolve())
        self.assertEqual(self.doctor("same x\n")[2], [[sys.executable, "-I", str(GUARD_DIR / "guard_cache.py"), "check", folder, folder]])

    def test_a_projects_hook_is_not_checked_and_doctor_says_so(self):
        code, out, commands = self.doctor(where="project")
        self.assertEqual((code, commands), (0, []))
        self.assertIn("note project hook: the stored code of a project's guard is not checked", out)

    def test_an_older_guard_has_nothing_to_check(self):
        code, out, commands = self.doctor(has_core=False)
        self.assertEqual((commands, "stored code" in out), ([], False))

    def test_ccrew_loads_the_guard_from_its_source(self):
        self.assertNotIn("CREW_GUARD_SOURCE", os.environ)
        code = "import os, sys\nassert os.environ['CREW_GUARD_SOURCE'] == '1'\nprint('seen')\nsys.exit(0)\n"
        folder = self.tmp / "copy"
        folder.mkdir()
        shutil.copy(str(GUARD_DIR / "ccrew.py"), str(folder / "ccrew.py"))
        (folder / "crew_guard.py").write_text(code)
        done = subprocess.run([sys.executable, "-I", "-B", str(folder / "ccrew.py"), "mode"], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout.strip(), done.stderr), ("seen", ""))


class Mode(Base):
    def test_default_is_strict_without_any_file(self):
        code, out, _ = self.run_ccrew("mode")
        self.assertEqual(code, 0)
        self.assertIn("Confirmation: ask (no mode file, so the default)", out)

    def test_set_local_writes_the_file_and_wins_over_global(self):
        code, out, _ = self.run_ccrew("mode", "yolo", "--global")
        self.assertEqual(json.loads((self.config / "claude-crew/mode.json").read_text())["mode"], "yolo")
        code, out, _ = self.run_ccrew("mode", "strict", "--local")
        self.assertEqual(code, 0)
        data = json.loads((self.proj / ".claude/claude-crew.local.json").read_text())
        self.assertEqual((data["mode"], data["set_by"]), ("strict", "ccrew"))
        self.assertRegex(data["set_at"], r"[+-]\d{2}:\d{2}$")  # local time with its offset
        code, out, _ = self.run_ccrew("mode")
        self.assertIn("Confirmation: strict (this project", out)

    def test_setting_global_under_a_local_mode_says_which_one_applies(self):
        self.run_ccrew("mode", "ask", "--local")
        code, out, _ = self.run_ccrew("mode", "yolo", "--global")
        self.assertEqual(code, 0)
        self.assertIn("This project still uses ask", out)
        self.assertIn("Other projects use yolo where nothing else says otherwise.", out)

    def test_local_beats_global_in_both_directions(self):
        for local, global_, expected in (("yolo", "strict", "yolo"), ("strict", "yolo", "strict"), ("ask", "yolo", "ask")):
            with self.subTest(local=local, global_=global_):
                self.run_ccrew("mode", global_, "--global")
                self.run_ccrew("mode", local, "--local")
                code, out, _ = self.run_ccrew("mode")
                self.assertIn(f"Confirmation: {expected} (this project", out)

    def mode_json(self) -> dict:
        return json.loads((self.config / "claude-crew/mode.json").read_text())

    def test_a_looser_or_equal_local_mode_is_kept_in_your_config_not_in_the_project(self):
        for mode in ("strict", "ask", "yolo"):
            with self.subTest(mode=mode):
                shutil.rmtree(self.config / "claude-crew", ignore_errors=True)
                (self.config / "claude-crew").mkdir(parents=True)
                (self.config / "claude-crew/mode.json").write_text(json.dumps({"mode": "strict"}))
                code, out, _ = self.run_ccrew("mode", mode, "--local")
                self.assertEqual(code, 0)
                self.assertFalse((self.proj / ".claude/claude-crew.local.json").exists())
                entry = self.mode_json()["projects"][os.path.realpath(self.proj)]
                self.assertEqual((entry["mode"], entry["set_by"]), (mode, "ccrew"))
                self.assertIn("in your config", out)
                self.assertIn(f"Confirmation: {mode} (this project: {self.config / 'claude-crew/mode.json'})", self.run_ccrew("mode")[1])

    def test_a_stricter_local_mode_still_goes_to_the_project_file(self):
        self.run_ccrew("mode", "yolo", "--global")
        for mode in ("ask", "strict"):
            code, out, _ = self.run_ccrew("mode", mode, "--local")
            self.assertEqual(json.loads((self.proj / ".claude/claude-crew.local.json").read_text())["mode"], mode)
            self.assertIn(f"Confirmation: {mode} (this project: {self.proj / '.claude/claude-crew.local.json'})", self.run_ccrew("mode")[1])
        self.assertNotIn("projects", self.mode_json())

    def test_global_and_project_settings_keep_each_other(self):
        self.run_ccrew("mode", "yolo", "--local")
        self.run_ccrew("mode", "ask", "--global")
        data = self.mode_json()
        self.assertEqual((data["mode"], data["projects"][os.path.realpath(self.proj)]["mode"]), ("ask", "yolo"))
        self.run_ccrew("mode", "strict", "--local")  # stricter than the yolo entry that applies here: the project file
        self.assertEqual(json.loads((self.proj / ".claude/claude-crew.local.json").read_text())["mode"], "strict")
        self.assertEqual(self.mode_json()["projects"][os.path.realpath(self.proj)]["mode"], "yolo")  # the entry stays

    def test_other_projects_do_not_inherit_a_project_entry(self):
        self.run_ccrew("mode", "yolo", "--local")
        other = self.tmp / "other"
        other.mkdir()
        subprocess.run([GIT, "init", "-q", str(other)], check=True)
        os.chdir(other)
        self.assertIn("Confirmation: ask (no mode file, so the default)", self.run_ccrew("mode")[1])

    def test_a_looser_project_file_is_ignored_and_the_status_says_so(self):
        path = self.proj / ".claude/claude-crew.local.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"mode": "yolo"}))  # what a cloned repository can ship
        for argv in (("mode",), ("status",)):
            with self.subTest(argv=argv):
                code, out, _ = self.run_ccrew(*argv)
                self.assertIn("Confirmation: ask (no mode file, so the default)", out)
                self.assertIn("says yolo, which is looser than the ask your config sets here, so it is ignored", out)
                self.assertIn("ccrew mode yolo --local", out)
        self.run_ccrew("mode", "yolo", "--local")  # the user's own decision, kept in the config
        self.assertIn("Confirmation: yolo (this project", self.run_ccrew("mode")[1])

    def test_doctor_shows_an_ignored_project_file(self):
        self.register_guard()
        path = self.proj / ".claude/claude-crew.local.json"
        path.write_text(json.dumps({"mode": "yolo"}))
        code, out, _ = self.run_ccrew("doctor")
        self.assertIn("is looser than", out)

    def test_scope_is_required_and_exclusive(self):
        for argv in (("mode", "ask"), ("mode", "ask", "--local", "--global"), ("mode", "--local")):
            with self.subTest(argv=argv):
                code, _, err = self.run_ccrew(*argv)
                self.assertEqual(code, 2)
                self.assertFalse((self.proj / ".claude/claude-crew.local.json").exists())

    def test_unknown_mode_is_refused(self):
        code, _, _ = self.run_ccrew("mode", "permissive", "--local")
        self.assertEqual(code, 2)

    def test_local_file_is_excluded_from_git_once(self):
        self.git_init()
        self.run_ccrew("mode", "ask", "--global")
        self.run_ccrew("mode", "strict", "--local")
        self.run_ccrew("mode", "strict", "--local")
        exclude = (self.proj / ".git/info/exclude").read_text()
        self.assertEqual(exclude.count(".claude/claude-crew.local.json"), 1)
        ignored = subprocess.run([GIT, "-C", str(self.proj), "check-ignore", "-q", ".claude/claude-crew.local.json"])
        self.assertEqual(ignored.returncode, 0)

    def test_project_root_is_the_git_top_level(self):
        self.git_init()
        sub = self.proj / "a/b"
        sub.mkdir(parents=True)
        os.chdir(sub)
        self.run_ccrew("mode", "ask", "--global")
        self.run_ccrew("mode", "strict", "--local")
        self.assertTrue((self.proj / ".claude/claude-crew.local.json").is_file())
        self.assertFalse((sub / ".claude").exists())
        self.run_ccrew("mode", "yolo", "--local")  # looser: kept in your config, keyed by the same project root
        data = json.loads((self.config / "claude-crew/mode.json").read_text())
        self.assertEqual(list(data["projects"]), [os.path.realpath(self.proj)])

    def test_warns_when_the_guard_is_not_registered(self):
        code, out, _ = self.run_ccrew("mode", "ask", "--local")
        self.assertIn("WARNING: crew-guard is not registered", out)
        self.register_guard()
        code, out, _ = self.run_ccrew("mode", "ask", "--local")
        self.assertNotIn("WARNING", out)

    def test_lists_the_users_own_deny_and_ask_rules(self):
        (self.config / "settings.json").write_text(json.dumps({"permissions": {"deny": ["Bash(curl *)"], "ask": ["Bash(make deploy)"], "allow": ["Bash(ls)"]}}))
        code, out, _ = self.run_ccrew("mode", "yolo", "--local")
        self.assertIn("deny rules always apply; your ask rules apply except", out)
        self.assertIn("deny  Bash(curl *)", out)
        self.assertIn("ask   Bash(make deploy)", out)
        self.assertNotIn("Bash(ls)", out)

    def test_corrupt_local_file_reports_strict_with_a_warning(self):
        path = self.proj / ".claude/claude-crew.local.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        self.run_ccrew("mode", "yolo", "--global")
        code, out, _ = self.run_ccrew("mode")
        self.assertIn("Confirmation: strict (this project", out)
        self.assertIn("Warning:", out)


class Detect(Base):
    def make_bin(self, *names):
        folder = self.tmp / "bin"
        folder.mkdir(exist_ok=True)
        for name in names:
            tool = folder / name
            tool.write_text("#!/bin/sh\n")
            tool.chmod(0o755)
        return folder

    def test_finds_catalog_clis_on_path_only(self):
        folder = self.make_bin("kubectl", "gcloud", "op", "vault", "not-a-cli")
        with mock.patch.dict(os.environ, {"PATH": str(folder)}):
            code, out, _ = self.run_ccrew("detect", "--json")
        data = json.loads(out)
        self.assertEqual({k: [h["program"] for h in v] for k, v in data.items()},
                         {"kubectl": ["kubectl"], "gcloud": ["gcloud"], "op": ["op"], "vault": ["vault"]})

    def test_nothing_found(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.tmp / "empty")}):
            code, out, _ = self.run_ccrew("detect", "--json")
        self.assertEqual(json.loads(out), {})


class Doctor(Base):
    def test_fails_when_the_guard_is_not_registered(self):
        code, out, _ = self.run_ccrew("doctor")
        self.assertEqual(code, 1)
        self.assertIn("FAIL crew-guard is not registered", out)

    def test_passes_when_registered_fail_closed(self):
        self.register_guard()
        code, out, _ = self.run_ccrew("doctor")
        self.assertEqual(code, 0, out)
        self.assertIn("ok   classifies `kubectl delete pod x` as destroy", out)

    def test_fails_without_on_failure_block(self):
        self.register_guard(on_failure="continue")
        code, out, _ = self.run_ccrew("doctor")
        self.assertEqual(code, 1)
        self.assertIn("lacks onFailure", out)

    def test_fails_when_the_hook_points_to_a_missing_file(self):
        self.register_guard()
        (self.proj / ".claude/claude-crew/crew_guard.py").unlink()
        code, out, _ = self.run_ccrew("doctor")
        self.assertEqual(code, 1)
        self.assertIn("points to a missing file", out)

    def test_old_claude_code_is_reported(self):
        self.register_guard()
        with mock.patch.object(ccrew, "claude_version", return_value=(2, 1, 294)):
            code, out, _ = self.run_ccrew("doctor")
        self.assertEqual(code, 1)
        self.assertIn("older than 2.1.295", out)


class Progress(Base):
    def test_pass_through_runs_progress_with_options_first(self):
        (self.proj / "plan").mkdir()
        (self.proj / "plan" / "README.md").write_text("| ID | Name | Status |\n|---|---|---|\n| M1.T1 | a | Done |\n"
                                                     "| M1.T2 | b | Todo |\n", encoding="utf-8")
        code, out, _ = self.run_ccrew("progress", "--json", "--dir", str(self.proj))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["totals"]["percent"], 50)
        code, out, _ = self.run_ccrew("progress", "M1", "--dir", str(self.proj))
        self.assertEqual(code, 0)
        self.assertIn("1 of 2 items done (50%)", out)

    def test_exit_codes_pass_through(self):
        self.assertEqual(self.run_ccrew("progress")[0], 3)  # no plan in the project folder
        self.assertEqual(self.run_ccrew("progress", "--bogus")[0], 2)
        self.assertEqual(self.run_ccrew("progress", "--help")[0], 0)


class Sessions(Base):
    def make_session(self, sid: str):
        enc = "".join(ch if ch.isalnum() else "-" for ch in str(self.proj))
        folder = self.config / "projects" / enc
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{sid}.jsonl").write_text(json.dumps({"type": "user", "cwd": str(self.proj), "sessionId": sid,
                                                         "message": {"role": "user", "content": "hello"}}) + "\n")
        return folder / f"{sid}.jsonl"

    def test_pass_through_lists_sessions(self):
        self.make_session("11111111-1111-1111-1111-111111111111")
        code, out, _ = self.run_ccrew("sessions", "list", "--dir", str(self.proj))
        self.assertEqual(code, 0)
        self.assertIn("11111111-1111-1111-1111-111111111111", out)

    def test_delete_keeps_a_backup_and_purge_keeps_nothing(self):
        sid1, sid2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
        first, second = self.make_session(sid1), self.make_session(sid2)
        code, out, _ = self.run_ccrew("sessions", "delete", sid1, "--from", str(self.proj))
        self.assertEqual(code, 0, out)
        self.assertFalse(first.exists())
        self.assertTrue(any((self.config / "trash").rglob(f"{sid1}.jsonl")))
        self.assertTrue(any((self.config / "backups").glob("sessions-*.tar.gz")))
        backups_before = set((self.config / "backups").glob("sessions-*.tar.gz"))
        code, out, _ = self.run_ccrew("sessions", "delete", sid2, "--from", str(self.proj), "--purge")
        self.assertEqual(code, 0, out)
        self.assertFalse(second.exists())
        self.assertFalse(any((self.config / "trash").rglob(f"{sid2}.jsonl")))
        self.assertEqual(set((self.config / "backups").glob("sessions-*.tar.gz")), backups_before)

    def test_purge_only_with_a_real_delete(self):
        for argv in (("sessions", "move", "x", "--from", "a", "--to", "b", "--purge"),
                     ("sessions", "delete", "x", "--from", "a", "--dry-run", "--purge")):
            with self.subTest(argv=argv):
                code, _, _ = self.run_ccrew(*argv)
                self.assertEqual(code, 2)


class Prefs(Base):
    """`ccrew profile|delegate|delete` reach prefs.py (its own tests: test_prefs); here the command as a user types it."""

    @property
    def prefs_file(self) -> Path:
        return self.config / "claude-crew" / "prefs.json"

    def test_profile_applies_to_the_settings_and_the_prefs_together(self):
        code, out, err = self.run_ccrew("profile", "deep", "--global")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Main session effortLevel", out)
        self.assertEqual(json.loads(self.prefs_file.read_text())["profile"], "deep")
        self.assertEqual(json.loads((self.config / "settings.json").read_text()), {"effortLevel": "xhigh"})

    def test_profile_with_an_invalid_settings_file_stores_nothing(self):
        (self.config / "settings.json").write_text("{oops")
        code, _, err = self.run_ccrew("profile", "deep", "--global")
        self.assertEqual(code, 1)
        self.assertIn("not valid JSON", err)
        self.assertFalse(self.prefs_file.exists())
        self.assertFalse((self.config / "claude-crew" / "prefs.log").exists())
        self.assertIn("Agent-profile: fast (default)", self.run_ccrew("profile")[1])

    def test_profile_refuses_a_linked_settings_file_and_says_so(self):
        target = self.tmp / "target.json"
        target.write_text("{}")
        (self.proj / ".claude").mkdir()
        (self.proj / ".claude" / "settings.local.json").symlink_to(target)
        code, _, err = self.run_ccrew("profile", "deep", "--local")
        self.assertEqual(code, 1)
        self.assertIn("symbolic link", err)
        self.assertEqual(target.read_text(), "{}")

    def test_a_failed_delete_switch_logs_nothing(self):
        self.prefs_file.parent.mkdir(parents=True)
        self.prefs_file.write_text("{broken")
        self.assertEqual(self.run_ccrew("delete", "permanent", "--global")[0], 1)
        self.assertFalse((self.config / "claude-crew" / "prefs.log").exists())

    def test_status_does_not_call_a_switched_off_variable_shadowing(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "0"}):
            self.assertNotIn("shadowed", self.run_ccrew("status")[1])
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"}):
            self.assertIn("agent-profile shadowed by CLAUDE_CODE_SUBAGENT_MODEL_FORCE", self.run_ccrew("status")[1])


class LiveProgress(Base):
    """`ccrew todo` reaches todo.py (its own tests: test_todo), `status` shows the interval, and `doctor` names a status
    line that cannot show the progress."""

    def status_line(self, command: str) -> None:
        path = self.config / "settings.json"
        data = json.loads(path.read_text())
        data["statusLine"] = {"type": "command", "command": command}
        path.write_text(json.dumps(data))

    def band(self, enabled: bool) -> None:
        path = self.config / "settings.json"
        data = json.loads(path.read_text())
        data["enabledPlugins"] = {"ccrew-progress@claude-crew": enabled}
        path.write_text(json.dumps(data))

    def warned(self) -> bool:
        return "warn live progress is on" in self.run_ccrew("doctor")[1]

    def every(self, value: int, scope: str) -> None:
        prefs = ccrew.prefs_module()
        prefs.set_value(prefs.SETTINGS["todo_every"], value, scope, ccrew.session_env(self.proj), str(self.proj))

    def test_todo_and_every_argument_go_to_todo_py(self):
        stub = mock.Mock()
        stub.main.return_value = 7
        with mock.patch.dict(sys.modules, {"todo": stub}):
            self.assertEqual(self.run_ccrew("todo", "every", "--json")[0], 7)
            stub.main.assert_called_once_with(["every", "--json"])
            self.assertEqual(self.run_ccrew("--bogus", "todo")[0], 2)
        stub.main.assert_called_once()

    def test_status_shows_the_interval_in_text_and_json(self):
        self.assertIn("Progress updates: on, every 1m (default)", self.run_ccrew("status")[1])
        self.assertEqual(json.loads(self.run_ccrew("status", "--json")[1])["prefs"]["todo_every"],
                         {"value": 60, "source": "default"})
        self.every(0, "local")
        self.assertIn("Progress updates: off (this project)", self.run_ccrew("status")[1])

    def test_status_shows_the_progress_view_next_to_the_interval(self):
        lines = self.run_ccrew("status")[1].splitlines()
        every = next(i for i, line in enumerate(lines) if "Progress updates:" in line)
        self.assertIn("Progress view: table (default)", lines[every + 1])
        self.assertIn("Progress sentence: on (default)", lines[every + 2])
        prefs = ccrew.prefs_module()
        prefs.set_value(prefs.SETTINGS["todo_view"], "band", "global", ccrew.session_env(self.proj), str(self.proj))
        prefs.set_value(prefs.SETTINGS["todo_note"], "off", "local", ccrew.session_env(self.proj), str(self.proj))
        out = self.run_ccrew("status")[1]
        self.assertIn("Progress view: band (global)", out)
        self.assertIn("Progress sentence: off (this project)", out)

    def test_there_is_no_ccrew_todo_every_subcommand_of_the_setting_itself(self):
        self.assertEqual(self.run_ccrew("todo_every", "30", "--global")[0], 2)
        self.assertFalse((self.config / "claude-crew" / "prefs.json").exists())

    def test_doctor_warns_when_a_global_install_has_no_place_to_show_progress(self):
        self.register_guard("global")
        self.assertTrue(self.warned())  # no band, no status line
        self.band(False)
        self.assertTrue(self.warned())
        self.band(True)
        self.assertFalse(self.warned())
        self.band(False)
        self.status_line("my-status.sh")
        self.assertTrue(self.warned())
        self.assertIn("! ccrew todo every on --global", self.run_ccrew("doctor")[1])
        self.status_line(f'"/usr/bin/python3" -I "{self.config}/claude-crew/todo.py" line')
        self.assertFalse(self.warned())

    def test_doctor_does_not_warn_while_the_updates_are_off(self):
        self.register_guard("global")
        self.every(0, "global")
        self.assertFalse(self.warned())

    def test_doctor_does_not_warn_for_a_project_install(self):
        self.register_guard("project")
        self.assertFalse(self.warned())


class Shim(Base):
    def test_writes_an_executable_shim_and_refuses_a_foreign_file(self):
        folder = self.tmp / "bin"
        code, out, _ = self.run_ccrew("install-shim", "--bin", str(folder))
        self.assertEqual(code, 0)
        shim = folder / "ccrew"
        self.assertTrue(os.access(shim, os.X_OK))
        self.assertIn(ccrew.prefs_module().SHIM_MARK, shim.read_text())
        self.assertTrue(ccrew.prefs_module().runs_todo(shim))  # the progress rule can name `ccrew todo`
        code, out, _ = self.run_ccrew("install-shim", "--bin", str(folder))  # its own shim: rewritten
        self.assertEqual(code, 0)
        shim.write_text("#!/bin/sh\necho mine\n")
        code, _, err = self.run_ccrew("install-shim", "--bin", str(folder))
        self.assertEqual(code, 1)
        self.assertEqual(shim.read_text(), "#!/bin/sh\necho mine\n")


if __name__ == "__main__":
    unittest.main()
