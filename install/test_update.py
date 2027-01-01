"""Tests for update.py, claude-crew's self-update (E3).

Run from the install folder: python3 -m unittest test_update

Every remote is a local bare git repository reached by a file:// URL, every installer is a fake script inside the
cloned release, and every runtime, config, and cache folder is a scratch folder: no network, no real ~/.claude,
no real ~/.cache/claude-crew.
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

GUARD_DIR = Path(__file__).resolve().parent / "guard"
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-update"
UPDATE_PY = GUARD_DIR / "update.py"
GIT = shutil.which("git")

spec = importlib.util.spec_from_file_location("update", UPDATE_PY)
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)

TZ = datetime.timezone(datetime.timedelta(hours=7))
NOW = datetime.datetime(2026, 11, 29, 12, 0, 0, tzinfo=TZ)
DAY = datetime.timedelta(hours=24)
SECOND = datetime.timedelta(seconds=1)

FAKE_OK = '''
import json, os, sys
from pathlib import Path
Path(__file__).with_name("argv.json").write_text(json.dumps({"argv": sys.argv[1:], "cfg": os.environ.get("CLAUDE_CONFIG_DIR")}))
print(json.dumps({"version": "0.3.0", "counts": {"create": 2, "update": 3}, "backup": "/backups/b1",
                  "restore": "python3 install.py --restore /backups/b1",
                  "actions": [{"kind": "conflict", "path": ".claude/agents/x.md", "note": ""},
                              {"kind": "update", "path": "CLAUDE.md", "note": ""}]}))
'''
FAKE_NOTES = '''
import json
notes = ["skill session-manager was renamed to ccrew-sessions; your edited copy at skills/session-manager/SKILL.md was kept; "
         "move your changes and delete it.", "two\\nlines\\x1b[31m and\\tcontrol", 5, None, "", "   ", ["nested"], {"a": 1},
         "n3", "n4", "n5", "n6", "n7", "x" * 1000]
print(json.dumps({"version": "0.3.0", "counts": {"update": 1}, "actions": [], "notes": notes}))
'''
FAKE_INTEGRITY = '''
import json, sys
print(json.dumps({"error": "integrity check failed for agents/x.md", "exit_code": 4}))
sys.exit(4)
'''
FAKE_GARBAGE = '''
print("this is not json")
'''
FAKE_ERROR = '''
import json, sys
print(json.dumps({"error": "another install is running", "exit_code": 3}))
sys.exit(3)
'''


def run_git(*args, cwd=None):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
           "-c", "tag.gpgsign=false"] + list(args)
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Remote:
    """A bare repository with two commits: c1 (README) and c2 (README plus install/install.py when given)."""

    def __init__(self, root: Path, installer=None, tags=None) -> None:
        self.bare = root / "remote.git"
        self.work = root / "work"
        run_git("init", "-q", "--bare", str(self.bare))
        run_git("init", "-q", str(self.work))
        (self.work / "README").write_text("one\n")
        run_git("add", "-A", cwd=self.work)
        run_git("commit", "-q", "-m", "c1", cwd=self.work)
        self.c1 = run_git("rev-parse", "HEAD", cwd=self.work)
        (self.work / "README").write_text("two\n")
        if installer is not None:
            (self.work / "install").mkdir()
            (self.work / "install" / "install.py").write_text(installer)
        run_git("add", "-A", cwd=self.work)
        run_git("commit", "-q", "-m", "c2", cwd=self.work)
        self.c2 = run_git("rev-parse", "HEAD", cwd=self.work)
        for name, kind, commit in tags if tags is not None else DEFAULT_TAGS:
            at = self.c1 if commit == 1 else self.c2
            if kind == "annotated":
                run_git("tag", "-a", "-m", "release", name, at, cwd=self.work)
            else:
                run_git("tag", name, at, cwd=self.work)
        run_git("push", "-q", str(self.bare), "HEAD:refs/heads/main", "--tags", cwd=self.work)

    @property
    def url(self) -> str:
        return self.bare.as_uri()


DEFAULT_TAGS = [("v0.2.2", "light", 1), ("v0.3.0", "annotated", 2), ("v0.10.0-rc1", "light", 2),
                ("v1.0.0-rc1", "annotated", 2), ("v1", "light", 2), ("v0.3", "light", 2), ("v0.3.0.1", "light", 2),
                ("vfoo", "light", 2), ("foo/v9.9.9", "light", 2), ("release-9.9.9", "light", 2)]


class Base(unittest.TestCase):
    def setUp(self) -> None:
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cache = self.tmp / "cache"
        switch = mock.patch.object(update, "crew_is_off", return_value=False)  # never read the developer's own crew switch
        switch.start()
        self.addCleanup(switch.stop)

    def make_install(self, remote_url, scope="project", version="0.2.2", policy="auto", last_check=None, last_result=None):
        """A runtime folder with manifest and update.json; returns the runtime path."""
        if scope == "project":
            config = self.tmp / "proj" / ".claude"
        else:
            config = self.tmp / "cfg"
        runtime = config / "claude-crew"
        runtime.mkdir(parents=True)
        (config / ".claude-crew.json").write_text(json.dumps({"tool": "claude-crew", "version": version, "scope": scope}))
        state = {"policy": policy, "repo": remote_url, "last_check": last_check, "last_result": last_result}
        (runtime / "update.json").write_text(json.dumps(state))
        self.runtime = runtime
        return runtime

    def state(self) -> dict:
        return json.loads((self.runtime / "update.json").read_text())


@unittest.skipUnless(GIT, "git is required")
class VersionTests(unittest.TestCase):
    def test_parse_accepts_release_tags(self):
        self.assertEqual(update.parse_version("v0.2.2"), (0, 2, 2))
        self.assertEqual(update.parse_version("v10.20.30"), (10, 20, 30))

    def test_order_numeric_not_lexical(self):
        self.assertGreater(update.parse_version("v0.10.0"), update.parse_version("v0.9.9"))
        self.assertGreater(update.parse_version("v1.0.0"), update.parse_version("v0.99.99"))
        self.assertGreater(update.parse_version("v0.3.10"), update.parse_version("v0.3.9"))
        self.assertEqual(update.parse_version("v0.3.0"), update.parse_version("v0.3.0"))

    def test_rejects_everything_else(self):
        for bad in ("v1.0.0-rc1", "1.0.0", "v1.0", "v1", "v1.0.0.1", "v1.0.0\n", " v1.0.0", "V1.0.0", "v1.0.x", "",
                    "v\u0661.\u0660.\u0660", "foo/v1.0.0", "v1.0.0+build", None, 5, b"v1.0.0"):
            with self.subTest(tag=bad):
                self.assertIsNone(update.parse_version(bad))


@unittest.skipUnless(GIT, "git is required")
class LatestTagTests(Base):
    def test_picks_highest_release_ignoring_prerelease_and_junk(self):
        remote = Remote(self.tmp)
        tag, sha = update.latest_tag(remote.url)
        self.assertEqual(tag, "v0.3.0")  # v0.10.0-rc1, v1.0.0-rc1, v1, v0.3, v0.3.0.1, vfoo, foo/v9.9.9 are ignored
        self.assertEqual(sha, remote.c2)

    def test_annotated_tag_resolves_to_the_commit_not_the_tag_object(self):
        remote = Remote(self.tmp)
        tag_object = run_git("rev-parse", "v0.3.0", cwd=remote.work)
        self.assertNotEqual(tag_object, remote.c2)
        self.assertEqual(update.latest_tag(remote.url), ("v0.3.0", remote.c2))

    def test_lightweight_tag(self):
        remote = Remote(self.tmp, tags=[("v0.2.2", "light", 1)])
        self.assertEqual(update.latest_tag(remote.url), ("v0.2.2", remote.c1))

    def test_numeric_order_across_a_digit_boundary(self):
        remote = Remote(self.tmp, tags=[("v0.9.9", "light", 1), ("v0.10.0", "light", 2), ("v0.2.2", "light", 1)])
        self.assertEqual(update.latest_tag(remote.url), ("v0.10.0", remote.c2))

    def test_only_prereleases_and_junk_gives_none(self):
        remote = Remote(self.tmp, tags=[("v1.0.0-rc1", "light", 2), ("vfoo", "light", 2), ("v1.2", "light", 2)])
        self.assertIsNone(update.latest_tag(remote.url))

    def test_no_tags_gives_none(self):
        self.assertIsNone(update.latest_tag(Remote(self.tmp, tags=[]).url))

    def test_branch_named_like_a_release_is_not_a_tag(self):
        remote = Remote(self.tmp, tags=[("v0.2.2", "light", 1)])
        run_git("push", "-q", str(remote.bare), "HEAD:refs/heads/v9.9.9", cwd=remote.work)
        self.assertEqual(update.latest_tag(remote.url)[0], "v0.2.2")

    def test_offline_or_invalid_remote_gives_none_without_raising(self):
        for repo in (str(self.tmp / "missing.git"), (self.tmp / "missing.git").as_uri(), "https://127.0.0.1:1/x.git",
                     "", "-bad", "has space", "ext::sh -c id", None, 7):
            with self.subTest(repo=repo):
                self.assertIsNone(update.latest_tag(repo, timeout=10))

    def test_missing_git_and_timeout_give_none(self):
        remote = Remote(self.tmp)
        with mock.patch.object(update.subprocess, "run", side_effect=FileNotFoundError("git")):
            self.assertIsNone(update.latest_tag(remote.url))
        with mock.patch.object(update.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 1)):
            self.assertIsNone(update.latest_tag(remote.url))

    def test_cli_prints_tag_and_sha(self):
        remote = Remote(self.tmp)
        out = subprocess.run([sys.executable, str(UPDATE_PY), "latest-tag", remote.url], capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, f"v0.3.0 {remote.c2}"))

    def test_cli_errors_with_exit_1(self):
        out = subprocess.run([sys.executable, str(UPDATE_PY), "latest-tag", str(self.tmp / "missing.git")],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout, "")
        self.assertIn("no release tag", out.stderr)


class ThrottleTests(unittest.TestCase):
    def test_boundaries(self):
        cases = [("exactly 24 h", NOW - DAY, True), ("24 h - 1 s", NOW - DAY + SECOND, False),
                 ("24 h + 1 s", NOW - DAY - SECOND, True), ("just now", NOW, False),
                 ("future (clock skew)", NOW + SECOND, True), ("far future", NOW + 30 * DAY, True)]
        for label, last, expected in cases:
            with self.subTest(label):
                self.assertEqual(update.due({"last_check": update.iso(last)}, NOW), expected)

    def test_missing_or_unreadable_last_check_is_due(self):
        for value in (None, "", "yesterday", 5, [], "2026-13-45T99:00:00"):
            with self.subTest(value=value):
                self.assertTrue(update.due({"last_check": value}, NOW))
        self.assertTrue(update.due({}, NOW))

    def test_time_zones(self):
        utc = (NOW - DAY + SECOND).astimezone(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        self.assertFalse(update.due({"last_check": utc}, NOW))
        naive = (NOW - DAY - SECOND).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
        self.assertTrue(update.due({"last_check": naive}, NOW))


class HookTests(Base):
    def hook(self, runtime, now=NOW):
        calls = []
        line = update.run_hook(runtime, now=now, spawn=lambda rt, check_only: calls.append((rt, check_only)))
        return line, calls

    def test_no_state_file_does_nothing(self):
        runtime = self.tmp / "rt"
        runtime.mkdir()
        self.assertEqual(self.hook(runtime), (None, []))
        self.assertFalse((runtime / "update.json").exists())

    def test_corrupt_state_does_nothing(self):
        runtime = self.tmp / "rt"
        runtime.mkdir()
        (runtime / "update.json").write_text("{not json")
        self.assertEqual(self.hook(runtime), (None, []))

    def test_policy_off_does_nothing_even_with_a_pending_result(self):
        pending = {"status": "updated", "from": "0.2.2", "to": "0.3.0", "reported": False}
        runtime = self.make_install("x", policy="off", last_result=pending)
        before = (runtime / "update.json").read_text()
        self.assertEqual(self.hook(runtime), (None, []))
        self.assertEqual((runtime / "update.json").read_text(), before)

    def test_unknown_policy_counts_as_off(self):
        runtime = self.make_install("x", policy="sometimes")
        self.assertEqual(self.hook(runtime), (None, []))

    def test_auto_due_starts_the_run_and_claims_the_slot(self):
        runtime = self.make_install("x", policy="auto")
        line, calls = self.hook(runtime)
        self.assertIsNone(line)
        self.assertEqual(calls, [(runtime, False)])
        self.assertEqual(self.state()["last_check"], update.iso(NOW))
        self.assertEqual(self.hook(runtime), (None, []))  # a second session right after sees a fresh last_check

    def test_notify_due_starts_a_check_only_run(self):
        runtime = self.make_install("x", policy="notify")
        self.assertEqual(self.hook(runtime)[1], [(runtime, True)])

    def test_not_due_spawns_nothing(self):
        runtime = self.make_install("x", last_check=update.iso(NOW - DAY + SECOND))
        self.assertEqual(self.hook(runtime), (None, []))

    def test_due_at_exactly_24h_and_with_a_future_timestamp(self):
        for last in (NOW - DAY, NOW + DAY):
            with self.subTest(last=last):
                runtime = self.tmp / f"rt{last.day}"
                runtime.mkdir()
                (runtime / "update.json").write_text(json.dumps({"policy": "auto", "last_check": update.iso(last)}))
                self.assertEqual(len(self.hook(runtime)[1]), 1)

    def test_nothing_to_report_prints_nothing(self):
        for result in (None, {"status": "current", "from": "0.3.0", "to": "0.3.0"}, {"status": "unreachable"},
                       {"status": "skipped"}, {"status": "updated", "reported": True}, "garbage", 5):
            with self.subTest(result=result):
                runtime = self.make_install("x", last_check=update.iso(NOW), last_result=result)
                self.assertEqual(self.hook(runtime), (None, []))
                shutil.rmtree(runtime.parent.parent)

    def test_reports_update_once_as_one_valid_json_line(self):
        result = {"status": "updated", "from": "0.2.2", "to": "0.3.0", "reported": False,
                  "conflicts": [".claude/agents/x.md", "CLAUDE.md"]}
        runtime = self.make_install("x", last_check=update.iso(NOW), last_result=result)
        line, calls = self.hook(runtime)
        self.assertEqual(calls, [])
        self.assertNotIn("\n", line)
        message = json.loads(line)["hookSpecificOutput"]
        self.assertEqual(message["hookEventName"], "SessionStart")
        self.assertIn("claude-crew updated 0.2.2 → 0.3.0", message["additionalContext"])
        self.assertIn("2 files kept because you changed them: .claude/agents/x.md, CLAUDE.md", message["additionalContext"])
        self.assertTrue(self.state()["last_result"]["reported"])
        self.assertEqual(self.hook(runtime), (None, []))  # told once

    def test_single_conflict_wording_and_long_lists(self):
        one = update.hook_message({"status": "updated", "from": "0.2.2", "to": "0.3.0", "conflicts": ["a.md"]})
        self.assertIn("1 file kept because", one)
        many = update.hook_message({"status": "updated", "from": "0.2.2", "to": "0.3.0",
                                    "conflicts": [f"f{i}.md" for i in range(8)]})
        self.assertIn("8 files kept", many)
        self.assertIn("f4.md and 3 more", many)
        self.assertNotIn("f5.md", many)

    def test_notes_follow_the_kept_files_and_the_restart_sentence_stays(self):
        notes = ["skill a was renamed to b; your edited copy at x was kept; move your changes and delete it.", "second note"]
        message = update.hook_message({"status": "updated", "from": "0.2.2", "to": "0.3.0", "conflicts": ["a.md"], "notes": notes})
        self.assertEqual(message, "claude-crew updated 0.2.2 → 0.3.0; 1 file kept because you changed them: a.md; notes: "
                                  + " | ".join(notes) + ". Restart running sessions to load it.")

    def test_notes_that_do_not_fit_become_a_count(self):
        long = "n" * 300
        names = [f"{i}" * 60 + ".md" for i in range(3)]  # kept files that use up most of the line
        cases = [
            ([long, long], [], 0, f"{long} | +1 more"), (["short", long, long], [], 0, f"short | {long} | +1 more"),
            (["short"], [], 4, "short | +4 more"), ([], [], 3, "+3 more"), ([], [], 0, None),
            ([long, "short"], names, 0, "+2 more"),
        ]
        for notes, conflicts, more, expect in cases:
            with self.subTest(notes=len(notes), conflicts=len(conflicts), more=more):
                message = update.hook_message({"status": "updated", "from": "a", "to": "b", "conflicts": conflicts,
                                               "notes": notes, "notes_more": more})
                self.assertLessEqual(len(message), update.MESSAGE_MAX_CHARS)
                self.assertTrue(message.endswith(". Restart running sessions to load it."))
                if expect:
                    self.assertIn(f"; notes: {expect}. Restart", message)
                else:
                    self.assertNotIn("notes:", message)

    def test_notes_are_not_shown_for_other_results_and_never_break_the_message(self):
        for result in ({"status": "available", "to": "b", "notes": ["x"]}, {"status": "failed", "to": "b", "notes": ["x"]}):
            self.assertNotIn("notes", update.hook_message(result))
        junk = ["notes", "str", 5, None, {"a": 1}, [None], ["ok\nline", 3, ""]]
        for value in junk:
            for more in (None, "3", -4, True, 1.5, [], 10 ** 12):
                with self.subTest(notes=value, more=more):
                    message = update.hook_message({"status": "updated", "from": "a", "to": "b", "notes": value, "notes_more": more})
                    self.assertNotIn("\n", message)
                    self.assertLessEqual(len(message), update.MESSAGE_MAX_CHARS)

    def test_the_summary_shows_each_note_and_the_hidden_count(self):
        text = update.describe({"status": "updated", "from": "0.2.2", "to": "0.3.0", "counts": {"update": 1},
                                "notes": ["first", "sec\x1bond\nline"], "notes_more": 3})
        lines = text.splitlines()
        self.assertEqual(lines[1:4], ["Note: first", "Note: sec ond line", "+3 more"])
        quiet = update.describe({"status": "updated", "from": "0.2.2", "to": "0.3.0", "counts": {"update": 1}})
        self.assertNotIn("Note:", quiet)
        self.assertNotIn("more", quiet)

    def test_message_is_one_short_line_whatever_the_state_holds(self):
        evil = {"status": "failed", "to": "0.3.0", "error": "line one\nline two\r\n" + "x" * 2000}
        message = update.hook_message(evil)
        self.assertNotIn("\n", message)
        self.assertNotIn("\r", message)
        self.assertLessEqual(len(message), update.MESSAGE_MAX_CHARS)
        names = update.hook_message({"status": "updated", "from": "a", "to": "b", "conflicts": ["x\ny.md"]})
        self.assertNotIn("\n", names)

    def test_available_and_failed_messages(self):
        runtime = self.make_install("x", policy="notify", last_check=update.iso(NOW),
                                    last_result={"status": "available", "from": "0.2.2", "to": "0.3.0", "reported": False})
        message = json.loads(self.hook(runtime)[0])["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(message, "claude-crew 0.3.0 is available (installed 0.2.2); run: ccrew update")
        shutil.rmtree(runtime.parent.parent)
        runtime = self.make_install("x", last_check=update.iso(NOW),
                                    last_result={"status": "failed", "to": "0.3.0", "error": "integrity check failed"})
        message = json.loads(self.hook(runtime)[0])["hookSpecificOutput"]["additionalContext"]
        self.assertIn("update to 0.3.0 failed: integrity check failed", message)

    def test_reports_the_previous_run_and_starts_the_next_in_one_call(self):
        result = {"status": "updated", "from": "0.2.2", "to": "0.3.0", "reported": False}
        runtime = self.make_install("x", last_check=update.iso(NOW - DAY), last_result=result)
        line, calls = self.hook(runtime)
        self.assertIsNotNone(line)
        self.assertEqual(len(calls), 1)

    def test_main_hook_never_fails_and_prints_json_or_nothing(self):
        runtime = self.make_install("x", last_check=update.iso(NOW),
                                    last_result={"status": "available", "from": "0.2.2", "to": "0.3.0"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(update.main(["--hook", "--runtime", str(runtime)]), 0)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["hookEventName"], "SessionStart")
        for runtime_arg in (str(self.tmp / "no-such-dir"), ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(update.main(["--hook", "--runtime", runtime_arg]), 0)
            self.assertEqual(out.getvalue(), "")
        with mock.patch.object(update, "run_hook", side_effect=RuntimeError("boom")):
            self.assertEqual(update.main(["--hook"]), 0)

    def test_main_hook_ignores_a_dangling_runtime_flag(self):
        with mock.patch.object(update, "run_hook", return_value=None) as hook:
            self.assertEqual(update.main(["--hook", "--runtime"]), 0)
        self.assertEqual(hook.call_args[0][0], update.default_runtime())

    def test_spawn_is_detached_with_the_log_as_stdio(self):
        runtime = self.make_install("x")
        with mock.patch.object(update.subprocess, "Popen") as popen:
            update.spawn_background(runtime, False)
        cmd, kwargs = popen.call_args[0][0], popen.call_args[1]
        self.assertEqual(cmd[1:2], ["-I"])
        self.assertEqual(cmd[-1], "now")
        self.assertIn("--runtime", cmd)
        if os.name != "nt":
            self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"].name, str(runtime / "update.log"))
        self.assertIs(kwargs["stderr"], kwargs["stdout"])
        with mock.patch.object(update.subprocess, "Popen") as popen:
            update.spawn_background(runtime, True)
        self.assertEqual(popen.call_args[0][0][-2:], ["now", "--check"])

    def test_spawn_trims_a_large_log_and_appends_otherwise(self):
        runtime = self.make_install("x")
        log = runtime / "update.log"
        log.write_bytes(b"x" * 10)
        with mock.patch.object(update.subprocess, "Popen"):
            update.spawn_background(runtime, False)
        self.assertEqual(log.read_bytes(), b"x" * 10)
        log.write_bytes(b"x" * (update.LOG_MAX_BYTES + 1))
        with mock.patch.object(update.subprocess, "Popen"):
            update.spawn_background(runtime, False)
        self.assertEqual(log.stat().st_size, 0)


@unittest.skipUnless(GIT, "git is required")
class ApplyTests(Base):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CREW_CACHE": str(self.cache)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def apply(self, runtime, **kwargs):
        return update.run_update(runtime, cache=self.cache, now=NOW, **kwargs)

    def clone_dir(self, suffix="") -> Path:
        return self.cache / f"20261129_v0.3.0{suffix}"

    def test_project_update_runs_the_clone_installer_and_records_success(self):
        remote = Remote(self.tmp, installer=FAKE_OK)
        runtime = self.make_install(remote.url)
        result = self.apply(runtime)
        self.assertEqual((result["status"], result["from"], result["to"], result["tag"]), ("updated", "0.2.2", "0.3.0", "v0.3.0"))
        self.assertEqual(result["counts"], {"create": 2, "update": 3})
        self.assertEqual(result["conflicts"], [".claude/agents/x.md"])
        self.assertEqual(result["backup"], "/backups/b1")
        argv = json.loads((self.clone_dir() / "install" / "argv.json").read_text())
        self.assertEqual(argv["argv"], ["--scope", "project", "--target", str(self.tmp / "proj"), "--mode", "combine", "--json"])
        recorded = self.state()
        self.assertEqual(recorded["last_check"], update.iso(NOW))
        self.assertEqual(recorded["last_result"]["status"], "updated")
        self.assertFalse(recorded["last_result"]["reported"])
        self.assertEqual(recorded["policy"], "auto")
        self.assertEqual(run_git("-C", str(self.clone_dir()), "rev-parse", "HEAD"), remote.c2)

    def test_an_update_installs_a_guard_file_the_installed_version_never_had(self):
        """The updater runs the installer of the downloaded release, so that release's own file list decides."""
        repo_root = GUARD_DIR.parent.parent
        remote = Remote(self.tmp, installer=FAKE_OK, tags=[])
        shutil.rmtree(remote.work / "install")
        for part in ("agents", "skills", "templates", "install", ".claude-plugin"):
            shutil.copytree(repo_root / part, remote.work / part, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        run_git("add", "-A", cwd=remote.work)
        run_git("commit", "-q", "-m", "release", cwd=remote.work)
        run_git("tag", "v99.0.0", cwd=remote.work)
        run_git("push", "-q", str(remote.bare), "--tags", cwd=remote.work)
        for scope in ("project", "global"):
            with self.subTest(scope=scope), mock.patch.dict(os.environ, {"HOME": str(self.tmp / "home")}):
                runtime = self.make_install(remote.url, scope=scope)
                manifest = json.loads((runtime.parent / ".claude-crew.json").read_text())
                (runtime.parent / ".claude-crew.json").write_text(json.dumps(dict(manifest, profile="minimal")))
                result = self.apply(runtime)
                self.assertEqual(result["status"], "updated", result)
                for name in ("guard_lexer.py", "crew_guard.py"):
                    self.assertEqual((runtime / name).read_bytes(), (GUARD_DIR / name).read_bytes())

    def test_installer_notes_are_kept_sanitized_and_capped(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_NOTES).url)
        result = self.apply(runtime)
        self.assertEqual(result["status"], "updated")
        self.assertEqual(len(result["notes"]), update.MAX_NOTES)
        self.assertEqual(result["notes"][0].split(";")[0], "skill session-manager was renamed to ccrew-sessions")
        self.assertEqual(result["notes"][1], "two lines [31m and control")
        self.assertEqual(result["notes_more"], 3)  # 8 usable notes (the rest are not strings or are blank): n6, n7, the long one
        for note in result["notes"]:
            self.assertEqual(note, update.one_line(note, update.NOTE_MAX_CHARS))
        self.assertEqual(self.state()["last_result"]["notes"], result["notes"])

    def test_no_notes_from_the_installer_means_an_empty_list(self):
        result = self.apply(self.make_install(Remote(self.tmp, installer=FAKE_OK).url))
        self.assertEqual((result["notes"], result["notes_more"]), ([], 0))

    def test_notes_do_not_change_the_other_fields(self):
        result = self.apply(self.make_install(Remote(self.tmp, installer=FAKE_NOTES).url))
        self.assertEqual((result["counts"], result["conflicts"], result["to"]), ({"update": 1}, [], "0.3.0"))

    def test_global_update_passes_the_config_dir_and_no_target(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url, scope="global")
        self.assertEqual(self.apply(runtime)["status"], "updated")
        argv = json.loads((self.clone_dir() / "install" / "argv.json").read_text())
        self.assertEqual(argv["argv"], ["--scope", "global", "--mode", "combine", "--json"])
        self.assertEqual(argv["cfg"], str(self.tmp / "cfg"))

    def test_existing_clone_folder_gets_a_numeric_suffix_and_is_left_alone(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url)
        self.clone_dir().mkdir(parents=True)
        (self.clone_dir() / "keep.txt").write_text("mine")
        self.assertEqual(self.apply(runtime)["status"], "updated")
        self.assertTrue((self.clone_dir("_2") / "install" / "install.py").is_file())
        self.assertEqual((self.clone_dir() / "keep.txt").read_text(), "mine")
        self.assertFalse(self.clone_dir("_3").exists())

    def test_integrity_failure_is_recorded_and_changes_nothing_else(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_INTEGRITY).url)
        manifest_before = (runtime.parent / ".claude-crew.json").read_text()
        result = self.apply(runtime)
        self.assertEqual(result["status"], "failed")
        self.assertIn("integrity check", result["error"])
        self.assertIn("agents/x.md", result["error"])
        self.assertEqual((runtime.parent / ".claude-crew.json").read_text(), manifest_before)
        self.assertEqual(self.state()["last_result"]["status"], "failed")
        self.assertEqual(self.state()["last_result"]["to"], "0.3.0")

    def test_garbage_installer_output_is_a_recorded_failure(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_GARBAGE).url)
        result = self.apply(runtime)
        self.assertEqual(result["status"], "failed")
        self.assertIn("not JSON", result["error"])
        self.assertEqual(self.state()["last_result"]["status"], "failed")

    def test_other_installer_errors_carry_the_installer_message(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_ERROR).url)
        result = self.apply(runtime)
        self.assertEqual(result["status"], "failed")
        self.assertIn("exited 3: another install is running", result["error"])

    def test_installer_timeout_is_a_recorded_failure(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url)
        with mock.patch.object(update, "INSTALL_TIMEOUT_S", 0.001), \
                mock.patch.object(update, "installer_command", return_value=[sys.executable, "-c", "import time; time.sleep(5)"]):
            result = self.apply(runtime)
        self.assertEqual(result["status"], "failed")
        self.assertIn("did not finish", result["error"])

    def test_release_without_an_installer_is_refused(self):
        runtime = self.make_install(Remote(self.tmp, installer=None).url)
        result = self.apply(runtime)
        self.assertEqual(result["status"], "failed")
        self.assertIn("no install/install.py", result["error"])

    def test_sha_mismatch_is_refused_and_the_installer_never_runs(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url)
        with mock.patch.object(update, "latest_tag", return_value=("v0.3.0", "0" * 40)):
            result = self.apply(runtime)
        self.assertEqual(result["status"], "failed")
        self.assertIn("refused", result["error"])
        self.assertFalse((self.clone_dir() / "install" / "argv.json").exists())

    def test_branch_with_the_tags_name_cannot_substitute_other_code(self):
        remote = Remote(self.tmp, installer=FAKE_OK)
        run_git("push", "-q", str(remote.bare), f"{remote.c1}:refs/heads/v0.3.0", cwd=remote.work)
        runtime = self.make_install(remote.url)
        result = self.apply(runtime)
        # git may prefer the branch (then HEAD differs and the run is refused) or the tag (then it is the tagged commit)
        if result["status"] == "failed":
            self.assertIn("refused", result["error"])
        else:
            self.assertEqual(run_git("-C", str(self.clone_dir()), "rev-parse", "HEAD"), remote.c2)

    def test_up_to_date_does_not_clone(self):
        remote = Remote(self.tmp, installer=FAKE_OK)
        for version in ("0.3.0", "0.10.0"):
            with self.subTest(version=version):
                runtime = self.make_install(remote.url, version=version)
                self.assertEqual(self.apply(runtime)["status"], "current")
                self.assertFalse(self.cache.exists())
                shutil.rmtree(runtime.parent.parent)

    def test_newer_release_across_a_digit_boundary_updates(self):
        remote = Remote(self.tmp, installer=FAKE_OK, tags=[("v0.10.0", "light", 2), ("v0.9.9", "light", 1)])
        runtime = self.make_install(remote.url, version="0.9.9")
        result = self.apply(runtime)
        self.assertEqual((result["status"], result["tag"]), ("updated", "v0.10.0"))

    def test_check_only_reports_available_without_cloning(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url, policy="notify")
        result = self.apply(runtime, apply=False)
        self.assertEqual((result["status"], result["to"]), ("available", "0.3.0"))
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.state()["last_result"]["status"], "available")

    def test_repeated_available_result_is_not_reported_twice(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url, policy="notify")
        self.apply(runtime, apply=False)
        update.run_hook(runtime, now=NOW + SECOND, spawn=lambda *a: None)  # tells the user
        self.apply(runtime, apply=False)  # next day's check finds the same release
        self.assertTrue(self.state()["last_result"]["reported"])
        self.assertIsNone(update.run_hook(runtime, now=NOW + 2 * SECOND, spawn=lambda *a: None))

    def test_offline_is_unreachable_and_quiet(self):
        runtime = self.make_install(str(self.tmp / "gone.git"))
        result = self.apply(runtime)
        self.assertEqual(result["status"], "unreachable")
        self.assertEqual(self.state()["last_check"], update.iso(NOW))
        self.assertIsNone(update.hook_message(result))

    def test_quiet_result_never_hides_an_unreported_update(self):
        pending = {"status": "updated", "from": "0.2.2", "to": "0.3.0", "tag": "v0.3.0", "reported": False}
        runtime = self.make_install(str(self.tmp / "gone.git"), last_result=pending)
        self.apply(runtime)
        self.assertEqual(self.state()["last_result"]["status"], "updated")
        self.assertEqual(self.state()["last_check"], update.iso(NOW))

    def test_release_that_reports_an_older_version_does_not_loop(self):
        remote = Remote(self.tmp, installer=FAKE_OK)
        last = {"status": "updated", "tag": "v0.3.0", "to": "0.3.0", "reported": True}
        runtime = self.make_install(remote.url, last_result=last)  # manifest still says 0.2.2
        self.assertEqual(self.apply(runtime)["status"], "current")
        self.assertFalse(self.cache.exists())

    def test_missing_manifest_and_unknown_version_do_not_update(self):
        remote = Remote(self.tmp, installer=FAKE_OK)
        runtime = self.make_install(remote.url)
        (runtime.parent / ".claude-crew.json").write_text(json.dumps({"version": "unknown", "scope": "global"}))
        self.assertEqual(self.apply(runtime)["status"], "skipped")
        (runtime.parent / ".claude-crew.json").write_text("[]")
        self.assertEqual(self.apply(runtime)["status"], "failed")
        self.assertFalse(self.cache.exists())

    def test_lock_prevents_a_second_concurrent_apply(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url)
        with update.single_run(runtime) as first:
            self.assertTrue(first)
            with update.single_run(runtime) as second:
                self.assertFalse(second)
            result = self.apply(runtime)
        self.assertEqual(result["status"], "busy")
        self.assertFalse(self.cache.exists())
        self.assertIsNone(self.state()["last_result"])
        self.assertEqual(self.apply(runtime)["status"], "updated")  # released afterwards

    def test_lock_is_held_across_processes(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url)
        code = ("import importlib.util,sys,time\n"
                "s=importlib.util.spec_from_file_location('u',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\n"
                "from pathlib import Path\n"
                "with m.single_run(Path(sys.argv[2])) as h:\n print('held' if h else 'busy',flush=True);time.sleep(30)\n")
        holder = subprocess.Popen([sys.executable, "-c", code, str(UPDATE_PY), str(runtime)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        self.assertEqual(self.apply(runtime)["status"], "busy")

    def test_run_update_never_raises(self):
        runtime = self.make_install("x")
        with mock.patch.object(update, "attempt", side_effect=RuntimeError("boom")):
            result = self.apply(runtime)
        self.assertEqual(result["status"], "failed")
        self.assertIn("RuntimeError: boom", result["error"])

    def test_hook_runs_a_real_detached_update_and_reports_it_next_session(self):
        remote = Remote(self.tmp, installer=FAKE_OK)
        runtime = self.make_install(remote.url, last_check=update.iso(NOW - 2 * DAY))
        started = time.monotonic()
        self.assertIsNone(update.run_hook(runtime, now=NOW))
        self.assertLess(time.monotonic() - started, 2.0)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            result = (update.load_state(runtime) or {}).get("last_result")
            if isinstance(result, dict) and result.get("status"):
                break
            time.sleep(0.2)
        self.assertEqual(result["status"], "updated")
        self.assertTrue((runtime / "update.log").is_file())
        line = update.run_hook(runtime, now=NOW + SECOND)
        self.assertIn("claude-crew updated 0.2.2 → 0.3.0", json.loads(line)["hookSpecificOutput"]["additionalContext"])


@unittest.skipUnless(GIT, "git is required")
class CliTests(Base):
    def run_cli(self, runtime, *args):
        env = dict(os.environ, CLAUDE_CREW_CACHE=str(self.cache))
        return subprocess.run([sys.executable, str(UPDATE_PY), "--runtime", str(runtime)] + list(args),
                              capture_output=True, text=True, env=env)

    def test_policy_creates_and_changes_update_json(self):
        runtime = self.make_install("https://example.invalid/r.git", policy="off")
        out = self.run_cli(runtime, "policy", "notify")
        self.assertEqual(out.returncode, 0)
        self.assertEqual(self.state()["policy"], "notify")
        self.assertEqual(self.state()["repo"], "https://example.invalid/r.git")
        self.assertIn("hook is not registered", out.stdout)
        settings = {"hooks": {"SessionStart": [{"matcher": "startup|resume", "hooks": [
            {"type": "command", "command": '"/usr/bin/python3" -I "/x/claude-crew/update.py" --hook', "timeout": 10}]}]}}
        (runtime.parent / "settings.json").write_text(json.dumps(settings))
        self.assertNotIn("not registered", self.run_cli(runtime, "policy", "auto").stdout)
        self.assertNotIn("not registered", self.run_cli(runtime, "policy", "off").stdout)
        fresh = self.tmp / "fresh" / "claude-crew"
        fresh.mkdir(parents=True)
        self.run_cli(fresh, "policy", "auto")
        self.assertEqual(json.loads((fresh / "update.json").read_text())["repo"], update.DEFAULT_REPO)

    def test_policy_rejects_unknown_values(self):
        runtime = self.make_install("x")
        self.assertEqual(self.run_cli(runtime, "policy", "sometimes").returncode, 2)
        self.assertEqual(self.state()["policy"], "auto")

    def test_now_updates_and_prints_a_summary(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url, policy="off")
        out = self.run_cli(runtime, "now")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Updated claude-crew 0.2.2 → 0.3.0", out.stdout)
        self.assertIn("Kept 1 file(s) you changed: .claude/agents/x.md", out.stdout)
        self.assertIn("Restore: python3 install.py --restore /backups/b1", out.stdout)

    def test_now_prints_the_installers_notes(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_NOTES).url, policy="off")
        out = self.run_cli(runtime, "now")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(len([line for line in out.stdout.splitlines() if line.startswith("Note: ")]), update.MAX_NOTES)
        self.assertIn("Note: skill session-manager was renamed to ccrew-sessions;", out.stdout)
        self.assertIn("+3 more", out.stdout)
        self.assertNotIn("\x1b", out.stdout)

    def test_now_check_and_failure_exit_codes(self):
        runtime = self.make_install(Remote(self.tmp, installer=FAKE_OK).url)
        out = self.run_cli(runtime, "now", "--check")
        self.assertEqual((out.returncode, "is available" in out.stdout), (0, True))
        runtime2 = self.tmp / "other" / ".claude" / "claude-crew"
        runtime2.mkdir(parents=True)
        (runtime2.parent / ".claude-crew.json").write_text(json.dumps({"version": "0.2.2", "scope": "project"}))
        (runtime2 / "update.json").write_text(json.dumps({"policy": "auto", "repo": str(self.tmp / "gone.git")}))
        self.assertEqual(self.run_cli(runtime2, "now").returncode, 1)

    def test_status_prints_policy_and_last_result(self):
        runtime = self.make_install("x", last_result={"status": "available", "from": "0.2.2", "to": "0.3.0"})
        out = self.run_cli(runtime, "status")
        self.assertEqual(out.returncode, 0)
        self.assertIn("installed: 0.2.2 (project)", out.stdout)
        self.assertIn("policy: auto", out.stdout)
        self.assertIn("0.3.0 is available", out.stdout)
        self.assertIn("last check: never", out.stdout)

    def test_status_shows_the_last_check_in_local_time_without_a_zone(self):
        runtime = self.make_install("x", last_check=update.iso(NOW))
        self.assertIn(f"last check: {NOW.astimezone():%Y-%m-%d %H:%M}\n", self.run_cli(runtime, "status").stdout)

    def test_a_stored_time_that_cannot_be_read_never_breaks_the_status(self):
        for stored, shown in (("0001-01-01T00:00:00+14:00", "0001-01-01T00:00:00+14:00"), ("soon", "soon"), (5, "5"),
                              ("a\x1b[31m\nb", "a [31m b"), ("x" * 99, "x" * 24 + "…"), (None, "never")):
            with self.subTest(stored=stored):
                self.assertEqual(update.shown_time(stored), shown)
        for naive in ("0001-01-01T00:00:00", "9999-12-31T23:59:59"):  # at the ends of the range, in any time zone
            with self.subTest(naive=naive):
                self.assertTrue(update.shown_time(naive))
                update.due({"last_check": naive}, NOW)
        runtime = self.make_install("x", last_check="0001-01-01T00:00:00+14:00")
        out = self.run_cli(runtime, "status")
        self.assertEqual((out.returncode, out.stderr), (0, ""))

    def test_hook_cli_exits_zero_with_garbage_state(self):
        runtime = self.make_install("x")
        (runtime / "update.json").write_text("\x00\x01 not json")
        out = subprocess.run([sys.executable, "-I", str(UPDATE_PY), "--hook", "--runtime", str(runtime)],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))


NEW_REPO = "https://github.com/vibeskoding/claude-crew.git"
OLD_FORMS = ("https://github.com/ifundeasy/claude-crew.git", "https://github.com/ifundeasy/claude-crew",
             "https://github.com/ifundeasy/claude-crew/", "https://github.com/ifundeasy/claude-crew.git/",
             "git@github.com:ifundeasy/claude-crew.git", "git@github.com:ifundeasy/claude-crew",
             "https://github.com/IfundEasy/claude-crew.git", "git@github.com:IFUNDEASY/claude-crew.git",
             "https://GitHub.com/ifundeasy/Claude-Crew")
KEPT_FORMS = ("https://github.com/someone/claude-crew.git", "git@github.com:someone/claude-crew.git",
              "https://github.com/ifundeasy/claude-crew-fork.git", "https://github.com/ifundeasy/other.git",
              "https://github.com/ifundeasy/claude-crew.gitx", "https://github.com/ifundeasy/claude-crew//",
              "https://gitlab.com/ifundeasy/claude-crew.git", "https://github.com/ifundeasy/claude-cr\u0435w.git",
              "https://github.com/ifundea\u017fy/claude-crew.git",
              "https://github.com/xifundeasy/claude-crew.git", "https://github.com.evil/ifundeasy/claude-crew.git",
              "https://github.com/ifundeasy/claude-crew.git\n", " https://github.com/ifundeasy/claude-crew.git",
              NEW_REPO, "file:///srv/mirror/claude-crew.git", "")
CURRENT = {"status": "current", "from": "0.4.6", "to": "0.4.6", "tag": "v0.4.6"}


class RepoMoveTests(Base):
    """The one-time rewrite of the pre-move default repository. `attempt` is stubbed: no network, no clone."""

    def run_now(self, runtime):
        seen = []

        def fake_attempt(_runtime, repo, *_args):
            seen.append(repo)
            return dict(CURRENT)

        with mock.patch.object(update, "attempt", side_effect=fake_attempt):
            result = update.run_update(runtime, cache=self.cache, now=NOW, apply=False)
        return result, seen[0] if seen else None

    def fresh_install(self, repo, **kwargs) -> Path:
        if self.tmp.joinpath("proj").exists():
            shutil.rmtree(self.tmp / "proj")
        return self.make_install(repo, **kwargs)

    def test_new_default_is_the_org_repository_in_both_entry_points(self):
        spec_i = importlib.util.spec_from_file_location("claude_crew_installer", GUARD_DIR.parent / "install.py")
        installer = importlib.util.module_from_spec(spec_i)
        spec_i.loader.exec_module(installer)
        self.assertEqual((update.DEFAULT_REPO, installer.DEFAULT_UPDATE_REPO), (NEW_REPO, NEW_REPO))
        self.assertEqual(update.new_state()["repo"], NEW_REPO)

    def test_every_old_form_is_rewritten_saved_and_used(self):
        pending = {"status": "available", "from": "0.4.6", "to": "0.4.7", "reported": True}
        for old in OLD_FORMS:
            with self.subTest(repo=old):
                runtime = self.fresh_install(old, policy="notify", last_result=pending)
                result, used = self.run_now(runtime)
                self.assertEqual(used, NEW_REPO)
                self.assertEqual(result["repo_moved"], {"from": old, "to": NEW_REPO})
                state = self.state()
                self.assertEqual((state["repo"], state["policy"]), (NEW_REPO, "notify"))
                self.assertEqual(state["last_result"]["repo_moved"], {"from": old, "to": NEW_REPO})
                self.assertEqual([p.name for p in runtime.iterdir() if p.name.endswith(".tmp")], [])

    def test_other_urls_are_left_exactly_as_they_are(self):
        for repo in KEPT_FORMS:
            with self.subTest(repo=repo):
                runtime = self.fresh_install(repo)
                result, used = self.run_now(runtime)
                self.assertNotIn("repo_moved", result)
                self.assertEqual(self.state()["repo"], repo)
                self.assertEqual(used, repo if update.valid_repo(repo) else NEW_REPO)

    def test_a_non_string_or_missing_repo_is_left_as_it_is(self):
        for value in (5, None, ["https://github.com/ifundeasy/claude-crew.git"], {"url": "x"}):
            with self.subTest(repo=value):
                runtime = self.fresh_install(value)
                result, used = self.run_now(runtime)
                self.assertNotIn("repo_moved", result)
                self.assertEqual((self.state()["repo"], used), (value, NEW_REPO))
        runtime = self.fresh_install("x")
        state = self.state()
        del state["repo"]
        (runtime / "update.json").write_text(json.dumps(state))
        result, used = self.run_now(runtime)
        self.assertNotIn("repo_moved", result)
        self.assertNotIn("repo", self.state())
        self.assertEqual(used, NEW_REPO)

    def test_the_rewrite_happens_once(self):
        runtime = self.make_install(OLD_FORMS[0])
        first, _ = self.run_now(runtime)
        second, used = self.run_now(runtime)
        self.assertIn("repo_moved", first)
        self.assertNotIn("repo_moved", second)
        self.assertEqual((self.state()["repo"], used), (NEW_REPO, NEW_REPO))

    def test_a_corrupt_or_missing_file_keeps_todays_behaviour(self):
        for content in ("\x00\x01 not json", "[]", '"https://github.com/ifundeasy/claude-crew.git"', None):
            with self.subTest(content=content):
                runtime = self.fresh_install("x")
                if content is None:
                    (runtime / "update.json").unlink()
                else:
                    (runtime / "update.json").write_text(content)
                result, used = self.run_now(runtime)
                self.assertNotIn("repo_moved", result)
                self.assertEqual(used, NEW_REPO)
                self.assertEqual(self.state()["repo"], NEW_REPO)  # record() writes a fresh state, as before

    def test_a_busy_run_does_not_rewrite(self):
        runtime = self.make_install(OLD_FORMS[4])
        with update.single_run(runtime) as held:
            self.assertTrue(held)
            result, used = self.run_now(runtime)
        self.assertEqual((result, used), ({"status": "busy"}, None))
        self.assertEqual(self.state()["repo"], OLD_FORMS[4])

    def test_now_prints_the_move_once(self):
        runtime = self.make_install(OLD_FORMS[0], policy="off")
        outputs = []
        for _ in range(2):
            buffer = io.StringIO()
            with mock.patch.object(update, "attempt", return_value=dict(CURRENT)), contextlib.redirect_stdout(buffer):
                code = update.main(["--runtime", str(runtime), "--cache", str(self.cache), "now", "--check"])
            self.assertEqual(code, 0)
            outputs.append(buffer.getvalue())
        self.assertIn(f"Update source moved: {OLD_FORMS[0]} → {NEW_REPO}", outputs[0])
        self.assertEqual(outputs[0].count("Update source moved"), 1)
        self.assertNotIn("Update source moved", outputs[1])
        self.assertIn("is up to date", outputs[1])

    def test_moved_line_ignores_a_malformed_field(self):
        for value in (None, "x", ["a"], 5):
            with self.subTest(value=value):
                self.assertIsNone(update.moved_line({"repo_moved": value}))
        line = update.moved_line({"repo_moved": {"from": "a\nb", "to": NEW_REPO}})
        self.assertEqual(line, f"Update source moved: a b → {NEW_REPO}")


if __name__ == "__main__":
    unittest.main()
