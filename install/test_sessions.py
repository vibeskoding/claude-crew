"""Tests for guard/sessions.py: moving and deleting Claude Code sessions.

Run: cd install && python3 -m unittest test_sessions

Every test builds a fake config directory under .cache/test-sessions (CLAUDE_CONFIG_DIR points at it); the real
~/.claude is never read or written. Python 3.8+, standard library only.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parent / "guard" / "sessions.py"
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-sessions"
SPEC = importlib.util.spec_from_file_location("sessions", MODULE_PATH)
sessions = importlib.util.module_from_spec(SPEC)
sys.modules["sessions"] = sessions
SPEC.loader.exec_module(sessions)

CURRENT_ID = "ffffffff-0000-4000-8000-000000000000"
HAS_PROC = Path("/proc/self/stat").exists()

# A stand-in for a live Claude Code process: optional child, optional SIGTERM-ignoring, reports "ready <pid> <kid>".
FAKE_SESSION = """
import signal, subprocess, sys, time
if "ignore-term" in sys.argv:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
kid = subprocess.Popen(["sleep", "60"]).pid if "with-child" in sys.argv else 0
tmp = sys.argv[1] + ".tmp"
open(tmp, "w").write(f"ready {__import__('os').getpid()} {kid}")
__import__("os").replace(tmp, sys.argv[1])
time.sleep(60)
"""
# A stand-in for Claude Code's background terminal host: its command line carries the bg-pty-host mark.
FAKE_HOST = """
import subprocess, sys, time
if "extra-host-child" in sys.argv:
    subprocess.Popen(["sleep", "60"])  # a host that serves something else too must not be stopped
subprocess.Popen([sys.executable, "-c", sys.argv[2]] + sys.argv[3:]).wait()
time.sleep(60)
"""


def sid(n, tail="1111-4222-8333-444455556666"):
    return f"{n:08x}-{tail}"


def jl(obj, ascii_only=False):
    return (json.dumps(obj, separators=(",", ":"), ensure_ascii=ascii_only) + "\n").encode("utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=SCRATCH)).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.config = self.tmp / "config"
        self.config.mkdir()
        self.work = self.tmp / "work"
        self.src = self.folder("a/b")
        self.dst = self.folder("dst")
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config),
                                               "CLAUDE_CODE_SESSION_ID": CURRENT_ID})
        patcher.start()
        self.addCleanup(patcher.stop)

    # fixtures
    def folder(self, name):
        path = self.work / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def proj(self, folder):
        return self.config / "projects" / sessions.encode_folder(str(folder))

    def transcript(self, old, session, prompt, titles=True):
        """Realistic transcript lines; index meaning is used by the move tests."""
        old = str(old)
        lines = [
            jl({"type": "user", "message": {"role": "user", "content": prompt + " in " + old + "/src"},
                "cwd": old, "sessionId": session, "timestamp": "2026-11-29T01:00:00.000Z"}),
            jl({"type": "attachment", "cwd": old + "/sub", "sessionId": session,
                "attachment": {"type": "environment", "snapshot": {"workingDirectory": old + "/sub", "note": old}}}),
            jl({"type": "user", "cwd": old, "sessionId": session, "message": {"role": "user", "content": []},
                "serverClassifierContext": {"request": "r1", "context": {
                    "git_state": {"cwd": old, "branch": "main"}, "live_cwd": old, "note": old}}}),
            jl({"type": "file-history-snapshot", "messageId": "m1", "snapshot": {
                "messageId": "m1", "trackedFileBackups": {old + "/a.py": {"backupFileName": "h@v1"},
                                                          "/other/x.py": {"backupFileName": "h2@v1"}}}}),
            jl({"type": "file-history-delta", "messageId": "m1", "trackingPath": old + "/src/a.py",
                "backup": {"backupFileName": "h3@v1"}}),
            jl({"type": "assistant", "cwd": old, "message": {"role": "assistant", "content": [
                {"type": "text", "text": "I edited " + old + "/a.py"}]}}),
            jl({"type": "user", "cwd": old + "c", "message": {"role": "user", "content": "sibling"}}),
            jl({"type": "user", "cwd": "/elsewhere/project", "message": {"role": "user", "content": "other"}}),
            b'{"type":"user","cwd":"' + old.encode() + b'" BROKEN\n',
            b"\xff\xfe not utf-8 " + old.encode() + b"\n",
        ]
        if titles:
            lines.append(jl({"type": "ai-title", "aiTitle": "Generated title"}))
            lines.append(jl({"type": "custom-title", "customTitle": "Renamed in transcript"}))
        return lines

    def add_session(self, folder, session, prompt="hello", mtime=1_700_000_000, custom_json=None, titles=True,
                    no_final_newline=False, queue=True):
        old = str(folder)
        project = self.proj(folder)
        project.mkdir(parents=True, exist_ok=True)
        lines = self.transcript(old, session, prompt, titles)
        if no_final_newline:
            lines[-1] = lines[-1].rstrip(b"\n")
        (project / f"{session}.jsonl").write_bytes(b"".join(lines))
        os.utime(project / f"{session}.jsonl", (mtime, mtime))
        sub = project / session / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-1.jsonl").write_bytes(jl({"type": "user", "cwd": old, "isSidechain": True}) +
                                            jl({"type": "user", "cwd": old + "c"}))
        (sub / "agent-1.meta.json").write_text(json.dumps({"agentType": "x", "note": old}))
        (project / session / "tool-results").mkdir()
        (project / session / "tool-results" / "out.txt").write_text("path " + old + "/f\n")
        if custom_json:
            (project / session / "custom-title.json").write_text(json.dumps({"customTitle": custom_json}))
        for store, name in (("file-history", "h@v1"), ("session-env", "env"), ("tasks", "1.json")):
            (self.config / store / session).mkdir(parents=True, exist_ok=True)
            (self.config / store / session / name).write_text("keyed by id " + session)
        (self.config / "security").mkdir(exist_ok=True)
        (self.config / "security" / f"security_warnings_state_{session}.json").write_text("{}")
        with open(self.config / "history.jsonl", "ab") as hist:
            hist.write(jl({"display": "typed", "timestamp": 1, "project": old, "sessionId": session}))
        if queue:
            memory = project / "memory"
            memory.mkdir(exist_ok=True)
            with open(memory / ".pending-context-update", "a") as pending:
                pending.write(str(project / f"{session}.jsonl") + "\n")
        return session

    def add_job(self, folder, session):
        job = self.config / "jobs" / session[:8]
        job.mkdir(parents=True, exist_ok=True)
        state = {"state": "done", "sessionId": session, "cwd": str(folder) + "/sub",
                 "linkScanPath": str(self.proj(folder) / f"{session}.jsonl"), "name": "job"}
        (job / "state.json").write_text(json.dumps(state, indent=2) + "\n")
        (job / "timeline.jsonl").write_text('{"t":1}\n')

    def add_live(self, session, pid, proc_start="auto", pid_domain="auto"):
        """Record pid as session's process, as Claude Code does (procStart, pidDomain)."""
        (self.config / "sessions").mkdir(exist_ok=True)
        record = {"pid": pid, "sessionId": session, "cwd": str(self.src)}
        if proc_start == "auto":
            proc_start = sessions.start_time(pid) if HAS_PROC else None
        if proc_start is not None:
            record["procStart"] = proc_start
        if pid_domain == "auto":
            pid_domain = sessions.own_pid_domain()
        if pid_domain is not None:
            record["pidDomain"] = pid_domain
        (self.config / "sessions" / f"{pid}.json").write_text(json.dumps(record))

    def spawn_live(self, session, *flags, **record):
        """Start a fake live session process and record it; returns (popen, session pid, child pid)."""
        ready = self.tmp / f"ready-{len(list(self.tmp.glob('ready-*')))}"
        if "under-host" in flags:
            argv = [sys.executable, "-c", FAKE_HOST, "bg-pty-host", FAKE_SESSION, str(ready), *flags]
        else:
            argv = [sys.executable, "-c", FAKE_SESSION, str(ready), *flags]
        proc = subprocess.Popen(argv)
        self.addCleanup(self._reap, proc)
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        _, pid, kid = ready.read_text().split()
        self.add_live(session, int(pid), **record)
        return proc, int(pid), int(kid)

    @staticmethod
    def _reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    @staticmethod
    def gone(pid, seconds=5.0):
        deadline = time.monotonic() + seconds
        while sessions._pid_running(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        return not sessions._pid_running(pid)

    # helpers
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sessions.main([str(a) for a in argv])
        return code, out.getvalue(), err.getvalue()

    def move(self, *ids, **kw):
        extra = list(kw.get("extra", []))
        return self.run_cli("move", *ids, "--from", kw.get("src", self.src), "--to", kw.get("dst", self.dst), *extra)

    def snapshot(self, root=None, skip=(), dirs=False):
        root = root or self.tmp
        result = {}
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if any(rel == s or rel.startswith(s + "/") for s in skip):
                continue
            if path.is_symlink():
                result[rel] = ("link", os.readlink(path))
            elif path.is_dir():
                if dirs:
                    result[rel] = ("dir",)
            else:
                result[rel] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
        return result

    def state(self):
        """Config tree without the backup and trash directories (what a restore must reproduce)."""
        return self.snapshot(self.config, skip=("backups", "trash"))

    def backups(self):
        folder = self.config / "backups"
        return sorted(folder.glob("*.tar.gz"), key=lambda p: p.stat().st_mtime_ns) if folder.exists() else []

    def read_lines(self, path):
        return Path(path).read_bytes().split(b"\n")


class EncodingTests(unittest.TestCase):
    def test_encode_folder_table(self):
        rows = [
            ("/home/u/a_b.c", "-home-u-a-b-c"),
            ("/x/proj a", "-x-proj-a"),
            ("/x/a.b_c d", "-x-a-b-c-d"),
            ("/x/é", "-x--"),
            ("/x/日本", "-x---"),
            ("/x/😀", "-x---"),  # JavaScript counts a surrogate pair as two units
            ("/x/Mixed123", "-x-Mixed123"),
            ("", ""),
        ]
        for raw, want in rows:
            with self.subTest(raw=raw):
                self.assertEqual(sessions.encode_folder(raw), want)

    def test_rewrite_prefix_boundaries(self):
        rows = [
            ("/a/b", "/a/b", "/n", "/n"),               # equal to the prefix
            ("/a/b/c.py", "/a/b", "/n", "/n/c.py"),     # child
            ("/a/bc", "/a/b", "/n", None),              # sibling sharing a string prefix
            ("/a/bc/d", "/a/b", "/n", None),
            ("/a", "/a/b", "/n", None),                 # parent
            ("/x/a/b", "/a/b", "/n", None),             # not anchored at the start
            ("", "/a/b", "/n", None),
            ("/a/b/", "/a/b", "/n", "/n/"),
            ("/a/b/é", "/a/b", "/n", "/n/é"),
        ]
        for value, old, new, want in rows:
            with self.subTest(value=value):
                self.assertEqual(sessions.rewrite_prefix(value, old, new), want)


class ListTests(Base):
    def test_list_shows_fields_and_orders_by_activity(self):
        self.add_session(self.src, sid(1), prompt="first   prompt\twith   spaces", mtime=1_700_000_000)
        self.add_session(self.src, sid(2), mtime=1_700_100_000, titles=False)
        code, out, _ = self.run_cli("list", "--dir", self.src)
        self.assertEqual(code, 0)
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith(sid(2)))
        self.assertIn("Renamed in transcript", lines[1])
        self.assertIn('"first prompt with spaces in', lines[1])
        self.assertRegex(lines[1], r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}  ")

    def test_title_precedence_custom_json_then_transcript_custom_then_generated(self):
        self.add_session(self.src, sid(1), custom_json="From custom-title.json")
        self.add_session(self.src, sid(2))
        project = self.proj(self.src)
        with open(project / f"{sid(3)}.jsonl", "wb") as fh:
            fh.write(jl({"type": "ai-title", "aiTitle": "Only generated"}))
        data = json.loads(self.run_cli("list", "--dir", self.src, "--json")[1])
        titles = {s["id"]: s["title"] for s in data["sessions"]}
        self.assertEqual(titles[sid(1)], "From custom-title.json")
        self.assertEqual(titles[sid(2)], "Renamed in transcript")
        self.assertEqual(titles[sid(3)], "Only generated")

    def test_long_prompt_is_trimmed_and_wrappers_skipped(self):
        project = self.proj(self.src)
        project.mkdir(parents=True)
        with open(project / f"{sid(1)}.jsonl", "wb") as fh:
            fh.write(jl({"type": "user", "message": {"content": "<command-name>/x</command-name>"}}))
            fh.write(jl({"type": "user", "message": {"content": [{"type": "text", "text": "w" * 200}]}}))
        row = json.loads(self.run_cli("list", "--dir", self.src, "--json")[1])["sessions"][0]
        self.assertEqual(len(row["first_prompt"]), sessions.PROMPT_WIDTH)
        self.assertTrue(row["first_prompt"].endswith("..."))

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_status_marks_current_and_live(self):
        self.add_session(self.src, CURRENT_ID)
        self.add_session(self.src, sid(1))
        self.add_session(self.src, sid(2))
        self.add_session(self.src, sid(3))
        self.spawn_live(sid(1))
        self.add_live(sid(3), os.getpid())  # this process: the session running the command counts as current
        rows = {s["id"]: s["status"] for s in json.loads(self.run_cli("list", "--dir", self.src, "--json")[1])["sessions"]}
        self.assertEqual(rows, {CURRENT_ID: "current", sid(1): "live", sid(2): "", sid(3): "current"})

    def test_zero_sessions(self):
        code, out, _ = self.run_cli("list", "--dir", self.src)
        self.assertEqual((code, "No sessions" in out), (0, True))
        self.proj(self.src).mkdir(parents=True)
        self.assertEqual(self.run_cli("list", "--dir", self.src, "--json")[0], 0)

    def test_folder_with_spaces_dots_underscores_unicode(self):
        weird = self.folder("my proj.v2_é 日本")
        self.add_session(weird, sid(1))
        self.assertTrue(self.proj(weird).name.startswith("-"))
        self.assertNotRegex(self.proj(weird).name, r"[^A-Za-z0-9-]")
        code, out, _ = self.run_cli("list", "--dir", weird)
        self.assertIn(sid(1), out)

    def test_times_are_shown_local_without_a_zone_and_stored_with_one(self):
        old_tz = os.environ.get("TZ")
        self.addCleanup(lambda: (os.environ.__setitem__("TZ", old_tz) if old_tz is not None
                                 else os.environ.pop("TZ", None), time.tzset()))
        for tz, shown, stored in (("WIB-7", "2023-11-15 05:13", "2023-11-15T05:13:20+07:00"),
                                  ("UTC0", "2023-11-14 22:13", "2023-11-14T22:13:20+00:00"),
                                  ("NST3:30", "2023-11-14 18:43", "2023-11-14T18:43:20-03:30"),
                                  ("IST-5:30", "2023-11-15 03:43", "2023-11-15T03:43:20+05:30")):
            with self.subTest(tz=tz):
                os.environ["TZ"] = tz
                time.tzset()
                self.assertEqual(sessions.local_time(1_700_000_000), shown)
                self.assertEqual(sessions.iso_time(1_700_000_000), stored)
        os.environ["TZ"] = "WIB-7"
        time.tzset()
        self.add_session(self.src, sid(1), mtime=1_700_000_000)
        out = self.run_cli("list", "--dir", self.src)[1]
        self.assertIn("2023-11-15 05:13  ", out)
        self.assertNotIn("+07", out)
        row = json.loads(self.run_cli("list", "--dir", self.src, "--json")[1])["sessions"][0]
        self.assertEqual(row["last_activity"], "2023-11-15T05:13:20+07:00")


class MoveTests(Base):
    def setUp(self):
        super().setUp()
        self.s1, self.s2 = self.add_session(self.src, sid(1)), self.add_session(self.src, sid(2))
        self.original = self.read_lines(self.proj(self.src) / f"{self.s1}.jsonl")

    def moved(self, session=None):
        return self.proj(self.dst) / f"{session or self.s1}.jsonl"

    def test_map_sends_a_moved_subfolder_to_its_own_target_longest_prefix_first(self):
        old, new = str(self.src), str(self.dst)
        app = self.folder("apps/app")
        self.add_job(self.src, self.s1)  # job cwd is <old>/sub
        code, out, err = self.move(self.s1, extra=["--map", f"{old}/sub={app}", "--map", "/elsewhere/project=/x/p"])
        self.assertEqual(code, 0, err)
        self.assertIn(f"map      {old}/sub -> {app}", out)
        lines = self.read_lines(self.moved())
        self.assertEqual(json.loads(lines[0])["cwd"], new)                        # the root goes to --to
        attach = json.loads(lines[1])
        self.assertEqual((attach["cwd"], attach["attachment"]["snapshot"]["workingDirectory"]), (str(app), str(app)))
        self.assertEqual(json.loads(lines[6])["cwd"], old + "c")                  # sibling never touched
        self.assertEqual(json.loads(lines[7])["cwd"], "/x/p")                     # a map outside the root works too
        self.assertEqual(sorted(json.loads(lines[3])["snapshot"]["trackedFileBackups"]),
                         sorted([new + "/a.py", "/other/x.py"]))
        state = json.loads((self.config / "jobs" / self.s1[:8] / "state.json").read_text())
        self.assertEqual(state["cwd"], str(app))
        history = [json.loads(l) for l in (self.config / "history.jsonl").read_text().splitlines()]
        self.assertEqual({h["project"] for h in history if h["sessionId"] == self.s1}, {new})

    def test_a_background_session_gets_the_cd_note(self):
        self.add_job(self.src, self.s1)
        code, out, _ = self.move(self.s1)
        self.assertEqual(code, 0)
        self.assertIn(f"run /cd {self.dst} in it once", out)
        plain = json.loads(self.move(self.s2, extra=["--json"])[1])
        self.assertEqual(plain["notes"], [])

    def test_map_round_trip_restores_the_original_paths(self):
        old, new = str(self.src), str(self.dst)
        wrong = self.folder("wrong")
        self.assertEqual(self.move(self.s1)[0], 0)                                # plain move: <old>/sub -> <new>/sub
        code, _, err = self.run_cli("move", self.s1, "--from", self.dst, "--to", self.src)
        self.assertEqual(code, 0, err)                                            # moving back is the exact inverse
        self.assertEqual(self.read_lines(self.proj(self.src) / f"{self.s1}.jsonl"), self.original)
        code, _, err = self.move(self.s1, extra=["--map", f"{old}/sub={wrong}"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(self.read_lines(self.moved())[1])["cwd"], str(wrong))

    def test_map_usage_errors_change_nothing(self):
        old = str(self.src)
        before = self.state()
        for bad in ("nosep", "=/x", "/x=", f"{old}={self.dst}", "/a=/a", "/=/x"):
            with self.subTest(bad=bad):
                code, _, err = self.move(self.s1, extra=["--map", bad])
                self.assertEqual(code, 2, err)
        code, _, err = self.move(self.s1, extra=["--map", "/a=/b", "--map", "/a/=/c"])
        self.assertEqual(code, 2)
        self.assertIn("given twice", err)
        self.assertEqual((self.state(), self.backups()), (before, []))

    def test_map_expands_home_and_shows_in_json(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.work)}):
            plan = json.loads(self.move(self.s1, extra=["--map", "~/a/b/sub=~/dst/s", "--dry-run", "--json"])[1])
        self.assertEqual(plan["maps"], [[str(self.src) + "/sub", str(self.dst) + "/s"]])

    def test_map_never_merges_two_backup_keys_into_one(self):
        rules = sessions.TRANSCRIPT_RULES
        obj = {"snapshot": {"trackedFileBackups": {"/p/app/a.py": 1, "/p/a.py": 2, "/p/b.py": 3}}}
        self.assertTrue(sessions._apply_rules(obj, rules, sessions.path_mapper([("/p", "/n"), ("/p/app", "/n")])))
        keys = obj["snapshot"]["trackedFileBackups"]
        self.assertEqual(sorted(keys.values()), [1, 2, 3])                       # nothing lost
        self.assertEqual(keys["/n/a.py"], 1)
        self.assertEqual((keys["/p/a.py"], keys["/n/b.py"]), (2, 3))             # the colliding key stays as is

    def test_a_map_on_a_parent_of_the_source_never_beats_the_root(self):
        parent = str(self.src.parent)
        replace = sessions.path_mapper([(str(self.src), "/n"), (parent, "/x")])
        self.assertEqual(replace(str(self.src) + "/f"), "/n/f")
        self.assertEqual(replace(parent + "/other"), "/x/other")

    def test_map_reaches_non_ascii_paths_in_both_json_spellings(self):
        weird = "/elsewhere/ünï"
        path = self.proj(self.src) / f"{self.s1}.jsonl"
        with open(path, "ab") as out:
            out.write(jl({"type": "user", "cwd": weird}) + jl({"type": "user", "cwd": weird + "/x"}, ascii_only=True))
        code, _, err = self.move(self.s1, extra=["--map", f"{weird}=/x/u"])
        self.assertEqual(code, 0, err)
        tail = [json.loads(l)["cwd"] for l in self.read_lines(self.moved())[-3:-1]]  # last item: after the final newline
        self.assertEqual(tail, ["/x/u", "/x/u/x"])

    def test_map_follows_a_symlinked_old_folder(self):
        (self.src / "sub").mkdir()
        link = self.work / "lnk"
        link.symlink_to(self.src / "sub")
        app = self.folder("apps/app")
        code, _, err = self.move(self.s1, extra=["--map", f"{link}={app}"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(self.read_lines(self.moved())[1])["cwd"], str(app))

    def test_map_more_usage_errors(self):
        for bad in (f"{self.src}/=/x", " /x=/y", "/x= /y"):
            with self.subTest(bad=bad):
                self.assertEqual(self.move(self.s1, extra=["--map", bad])[0], 2)

    def test_map_that_matches_nothing_or_points_nowhere_is_reported(self):
        code, out, _ = self.move(self.s1, extra=["--map", "/nowhere=/x/missing", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("map      /nowhere -> /x/missing (matches nothing)", out)
        self.assertIn("--map target /x/missing does not exist yet", out)
        plan = json.loads(self.move(self.s1, extra=["--map", "/nowhere=/x/missing", "--dry-run", "--json"])[1])
        self.assertEqual(plan["unused_maps"], ["/nowhere"])

    def test_map_dry_run_matches_the_real_run_and_leaves_link_scan_path_to_the_project(self):
        self.add_job(self.src, self.s1)
        extra = ["--map", f"{self.src}/sub={self.folder('apps/app')}"]
        plan = json.loads(self.move(self.s1, extra=extra + ["--dry-run", "--json"])[1])
        real = json.loads(self.move(self.s1, extra=extra + ["--json"])[1])
        self.assertEqual(plan["steps"], real["steps"])
        self.assertEqual((plan["unused_maps"], real["unused_maps"]), ([], []))
        state = json.loads((self.config / "jobs" / self.s1[:8] / "state.json").read_text())
        self.assertEqual(state["linkScanPath"], str(self.proj(self.dst) / f"{self.s1}.jsonl"))

    def test_path_mapper_prefers_the_longest_prefix_and_respects_boundaries(self):
        replace = sessions.path_mapper([("/p", "/n"), ("/p/app", "/apps/app")])
        self.assertEqual(replace("/p/app/x"), "/apps/app/x")
        self.assertEqual(replace("/p/app"), "/apps/app")
        self.assertEqual(replace("/p/apps"), "/n/apps")
        self.assertEqual(replace("/p"), "/n")
        self.assertIsNone(replace("/pq"))
        self.assertIsNone(replace("/q/p"))

    def test_move_rewrites_exactly_the_path_fields(self):
        code, out, _ = self.move(self.s1)
        self.assertEqual(code, 0, out)
        old, new = str(self.src), str(self.dst)
        lines = self.read_lines(self.moved())
        self.assertEqual(len(lines), len(self.original))
        user = json.loads(lines[0])
        self.assertEqual(user["cwd"], new)                                         # path equal to the prefix
        self.assertIn(old + "/src", user["message"]["content"])                    # free text is never touched
        attach = json.loads(lines[1])
        self.assertEqual(attach["attachment"]["snapshot"]["workingDirectory"], new + "/sub")
        self.assertEqual(attach["attachment"]["snapshot"]["note"], old)            # not a path field
        self.assertEqual(attach["cwd"], new + "/sub")
        ctx = json.loads(lines[2])["serverClassifierContext"]["context"]
        self.assertEqual((ctx["live_cwd"], ctx["git_state"]["cwd"], ctx["note"]), (new, new, old))
        backups = json.loads(lines[3])["snapshot"]["trackedFileBackups"]
        self.assertEqual(sorted(backups), sorted([new + "/a.py", "/other/x.py"]))
        self.assertEqual(backups[new + "/a.py"], {"backupFileName": "h@v1"})
        self.assertEqual(json.loads(lines[4])["trackingPath"], new + "/src/a.py")

    def test_lookalike_and_unparseable_lines_stay_byte_identical(self):
        self.move(self.s1)
        lines = self.read_lines(self.moved())
        for index, why in ((6, "/a/bc sibling"), (7, "unrelated"),
                           (8, "unparseable json"), (9, "invalid utf-8")):
            with self.subTest(why=why):
                self.assertEqual(lines[index], self.original[index])
        self.assertEqual(lines[10:], self.original[10:])                           # titles untouched
        assistant = json.loads(lines[5])                                           # only its cwd field changes
        self.assertEqual(assistant["cwd"], str(self.dst))
        self.assertEqual(assistant["message"], json.loads(self.original[5])["message"])

    def test_missing_final_newline_is_preserved(self):
        solo = self.add_session(self.src, sid(9), no_final_newline=True)
        original = (self.proj(self.src) / f"{solo}.jsonl").read_bytes()
        self.assertFalse(original.endswith(b"\n"))
        self.move(solo)
        data = self.moved(solo).read_bytes()
        self.assertFalse(data.endswith(b"\n"))
        self.assertEqual(data.count(b"\n"), original.count(b"\n"))

    def test_unicode_path_in_escaped_form_is_rewritten(self):
        src, dst = self.folder("café ü"), self.folder("日本 x")
        session = sid(5)
        project = self.proj(src)
        project.mkdir(parents=True)
        (project / f"{session}.jsonl").write_bytes(jl({"type": "user", "cwd": str(src) + "/é"}, ascii_only=True))
        self.assertEqual(self.move(session, src=src, dst=dst)[0], 0)
        moved = json.loads((self.proj(dst) / f"{session}.jsonl").read_bytes())
        self.assertEqual(moved["cwd"], str(dst) + "/é")

    def test_session_directory_and_subagent_files(self):
        self.move(self.s1)
        new, old = str(self.dst), str(self.src)
        folder = self.proj(self.dst) / self.s1
        agent = [json.loads(line) for line in (folder / "subagents" / "agent-1.jsonl").read_text().splitlines()]
        self.assertEqual([a["cwd"] for a in agent], [new, old + "c"])
        self.assertEqual(json.loads((folder / "subagents" / "agent-1.meta.json").read_text())["note"], old)
        self.assertEqual((folder / "tool-results" / "out.txt").read_text(), f"path {old}/f\n")
        self.assertFalse((self.proj(self.src) / self.s1).exists())
        self.assertFalse((self.proj(self.src) / f"{self.s1}.jsonl").exists())

    def test_custom_title_json_moves_with_the_session(self):
        session = self.add_session(self.src, sid(7), custom_json="Keep me")
        self.move(session)
        data = json.loads(self.run_cli("list", "--dir", self.dst, "--json")[1])
        self.assertEqual(data["sessions"][0]["title"], "Keep me")

    def test_other_sessions_stay(self):
        self.move(self.s1)
        self.assertTrue((self.proj(self.src) / f"{self.s2}.jsonl").exists())
        self.assertEqual(self.read_lines(self.proj(self.src) / f"{self.s2}.jsonl")[0],
                         self.transcript(self.src, self.s2, "hello")[0].rstrip(b"\n"))

    def test_history_rewritten_only_for_the_moved_session(self):
        self.move(self.s1)
        rows = [json.loads(line) for line in (self.config / "history.jsonl").read_text().splitlines()]
        by_id = {r["sessionId"]: r["project"] for r in rows}
        self.assertEqual(by_id, {self.s1: str(self.dst), self.s2: str(self.src)})

    def test_history_without_matching_lines_is_not_rewritten(self):
        third = self.add_session(self.folder("third"), sid(9), queue=False)
        history = self.config / "history.jsonl"
        history.write_bytes(jl({"display": "x", "project": "/elsewhere", "sessionId": "unrelated-0001"}))
        os.utime(history, ns=(5, 5))
        before = history.read_bytes()
        code, out, _ = self.run_cli("move", third, "--from", self.work / "third", "--to", self.dst)
        self.assertEqual(code, 0, out)
        self.assertEqual((history.read_bytes(), history.stat().st_mtime_ns), (before, 5))
        self.assertNotIn("history.jsonl", out)

    def test_job_state_rewritten_in_place_with_formatting(self):
        self.add_job(self.src, self.s1)
        self.move(self.s1)
        text = (self.config / "jobs" / self.s1[:8] / "state.json").read_text()
        state = json.loads(text)
        self.assertEqual(state["cwd"], str(self.dst) + "/sub")
        self.assertEqual(state["linkScanPath"], str(self.proj(self.dst) / f"{self.s1}.jsonl"))
        self.assertTrue(text.startswith("{\n  \"state\"") and text.endswith("}\n"))
        self.assertEqual((self.config / "jobs" / self.s1[:8] / "timeline.jsonl").read_text(), '{"t":1}\n')

    def test_job_state_of_another_session_with_the_same_short_id_is_untouched(self):
        twin = sid(1, "9999-4222-8333-444455556666")
        self.add_job(self.src, twin)
        before = (self.config / "jobs" / self.s1[:8] / "state.json").read_bytes()
        self.move(self.s1)
        self.assertEqual((self.config / "jobs" / self.s1[:8] / "state.json").read_bytes(), before)

    def test_session_keyed_stores_stay_in_place(self):
        before = {k: v for k, v in self.state().items()
                  if k.startswith(("file-history/", "session-env/", "tasks/", "security/"))}
        self.move(self.s1, self.s2)
        after = {k: v for k, v in self.state().items()
                 if k.startswith(("file-history/", "session-env/", "tasks/", "security/"))}
        self.assertEqual(before, after)
        self.assertTrue(before)

    def test_pending_queue_follows_the_transcript(self):
        self.move(self.s1)
        queue = (self.proj(self.src) / "memory" / ".pending-context-update").read_text().splitlines()
        self.assertEqual(sorted(queue), sorted([str(self.moved()), str(self.proj(self.src) / f"{self.s2}.jsonl")]))
        self.assertTrue((self.proj(self.src) / "memory").is_dir())

    def test_memory_directory_never_moves(self):
        (self.proj(self.src) / "memory" / "note.md").write_text("keep")
        self.move(self.s1, self.s2)
        self.assertEqual((self.proj(self.src) / "memory" / "note.md").read_text(), "keep")
        self.assertFalse((self.proj(self.dst) / "memory").exists())

    def test_mtime_of_the_transcript_is_preserved(self):
        self.move(self.s1)
        self.assertEqual(int(self.moved().stat().st_mtime), 1_700_000_000)

    def test_summary_reports_backup_restore_command_and_resume_hint(self):
        code, out, _ = self.move(self.s1)
        self.assertRegex(out, r"Backup:\s+\S+sessions-\d{8}-\d{6}[+-]\d{4}\.tar\.gz")
        self.assertIn("Restore: python3", out)
        self.assertEqual(len(self.backups()), 1)

    def test_all_moves_every_session_and_skips_only_the_one_running_the_command(self):
        cur = self.add_session(self.src, CURRENT_ID)
        own = self.add_session(self.src, sid(3))
        self.add_live(own, os.getpid())  # this test process: the session that runs the command
        code, out, _ = self.run_cli("move", "--all", "--from", self.src, "--to", self.dst)
        self.assertEqual(code, 0, out)
        moved = {p.stem for p in self.proj(self.dst).glob("*.jsonl")}
        self.assertEqual(moved, {self.s1, self.s2})
        self.assertIn("skipped", out)
        self.assertTrue((self.proj(self.src) / f"{cur}.jsonl").exists())
        self.assertTrue((self.proj(self.src) / f"{own}.jsonl").exists())

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_all_stops_live_sessions_and_moves_them(self):
        live = self.add_session(self.src, sid(3))
        _, pid, _ = self.spawn_live(live)
        code, out, _ = self.run_cli("move", "--all", "--from", self.src, "--to", self.dst)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.gone(pid))
        self.assertEqual({p.stem for p in self.proj(self.dst).glob("*.jsonl")}, {self.s1, self.s2, live})
        self.assertIn(f"stopped  {live}: live session (pid {pid})", out)

    def test_many_sessions(self):
        ids = [self.add_session(self.src, sid(100 + n), queue=False) for n in range(40)]
        self.assertEqual(self.run_cli("move", "--all", "--from", self.src, "--to", self.dst)[0], 0)
        self.assertEqual({p.stem for p in self.proj(self.dst).glob("*.jsonl")}, set(ids) | {self.s1, self.s2})

    def test_all_with_zero_sessions_is_a_no_op(self):
        empty = self.folder("empty")
        before = self.state()
        code, out, _ = self.run_cli("move", "--all", "--from", empty, "--to", self.dst)
        self.assertEqual(code, 0)
        self.assertIn("Nothing to do", out)
        self.assertEqual((self.state(), self.backups()), (before, []))

    def test_rerun_is_a_no_op(self):
        self.assertEqual(self.move(self.s1)[0], 0)
        after = self.state()
        code, out, _ = self.move(self.s1)
        self.assertEqual(code, 0)
        self.assertIn("already in the target", out)
        self.assertEqual((self.state(), len(self.backups())), (after, 1))

    def test_dry_run_prints_the_plan_and_writes_nothing(self):
        self.add_job(self.src, self.s1)
        before = self.snapshot(dirs=True)
        mtimes = {p: p.stat().st_mtime_ns for p in self.tmp.rglob("*")}
        code, out, _ = self.move(self.s1, extra=["--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(dirs=True), before)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.tmp.rglob("*")}, mtimes)
        self.assertFalse((self.config / "backups").exists())
        self.assertFalse((self.config / "trash").exists())
        self.assertIn("Plan (dry run)", out)
        self.assertRegex(out, r"rewrite\s+projects/\S+/%s\.jsonl: 6 of 12 line\(s\) rewritten" % self.s1)
        self.assertIn("move     projects/", out)
        self.assertIn("jobs/", out)
        self.assertIn("history.jsonl", out)

    def test_dry_run_json_matches_the_real_run(self):
        plan = json.loads(self.move(self.s1, extra=["--dry-run", "--json"])[1])
        real = json.loads(self.move(self.s1, extra=["--json"])[1])
        self.assertTrue(plan["dry_run"] and not real["dry_run"])
        self.assertEqual(plan["steps"], real["steps"])
        self.assertIsNone(plan["backup"])
        self.assertTrue(Path(real["backup"]).exists())

    def test_current_session_is_refused_even_when_listed(self):
        self.add_session(self.src, CURRENT_ID)
        before = self.state()
        code, _, err = self.move(CURRENT_ID, self.s1)
        self.assertEqual(code, 3)
        self.assertIn("running this command", err)
        self.assertIn("/cd", err)
        self.assertEqual((self.state(), self.backups()), (before, []))

    def test_a_live_session_whose_process_runs_this_command_is_refused_not_killed(self):
        self.add_live(self.s1, os.getpid())  # killing it would kill this very command
        before = self.state()
        code, _, err = self.move(self.s1, self.s2)
        self.assertEqual(code, 3)
        self.assertIn("running this command", err)
        self.assertEqual(self.state(), before)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_live_session_is_stopped_with_its_children_then_moved(self):
        proc, pid, kid = self.spawn_live(self.s1, "with-child")
        code, out, err = self.move(self.s1, self.s2)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.gone(pid) and self.gone(kid))
        self.assertEqual(proc.wait(timeout=5), -15)  # SIGTERM first
        self.assertTrue((self.proj(self.dst) / f"{self.s1}.jsonl").exists())
        self.assertIn(f"stopped  {self.s1}: live session (pid {pid})", out)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_background_pty_host_is_stopped_too(self):
        host, pid, _ = self.spawn_live(self.s1, "under-host")
        self.assertEqual(self.move(self.s1)[0], 0)
        self.assertTrue(self.gone(pid))
        self.assertIsNotNone(host.wait(timeout=10))

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_a_session_ignoring_sigterm_gets_sigkill(self):
        proc, pid, _ = self.spawn_live(self.s1, "ignore-term")
        with mock.patch.object(sessions, "STOP_GRACE_S", 0.3), mock.patch.object(sessions, "STOP_KILL_WAIT_S", 0.3):
            code, _, err = self.move(self.s1)
        self.assertEqual(code, 0, err)
        self.assertEqual(proc.wait(timeout=5), -9)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_a_session_that_does_not_stop_is_refused_and_nothing_changes(self):
        _, pid, _ = self.spawn_live(self.s1)
        before = self.state()
        with mock.patch.object(sessions, "_signal", lambda pids, sig: None), \
                mock.patch.object(sessions, "STOP_GRACE_S", 0.2), mock.patch.object(sessions, "STOP_KILL_WAIT_S", 0.2):
            code, _, err = self.move(self.s1)
        self.assertEqual(code, 3)
        self.assertIn("did not stop", err)
        self.assertTrue(sessions._pid_running(pid))
        self.assertEqual((self.state(), self.backups()), (before, []))

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_dry_run_lists_the_stop_and_kills_nothing(self):
        _, pid, _ = self.spawn_live(self.s1)
        before = self.state()
        code, out, _ = self.move(self.s1, extra=["--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn(f"stop     {self.s1}: live session (pid {pid})", out)
        self.assertTrue(sessions._pid_running(pid))
        self.assertEqual(self.state(), before)
        plan = json.loads(self.move(self.s1, extra=["--dry-run", "--json"])[1])
        self.assertEqual(plan["stop"], {self.s1: pid})

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_a_reused_pid_is_not_live_and_is_never_killed(self):
        proc = subprocess.Popen(["sleep", "60"])
        self.addCleanup(self._reap, proc)
        self.add_live(self.s1, proc.pid, proc_start="1")  # recorded start time differs: another process
        self.assertEqual(self.move(self.s1)[0], 0)
        self.assertIsNone(proc.poll())

    def assert_refused_and_alive(self, proc, *extra):
        before = self.state()
        code, _, err = self.move(self.s1, *extra)
        self.assertEqual(code, 3, err)
        self.assertIn("cannot be verified", err)
        self.assertIsNone(proc.poll())
        self.assertEqual((self.state(), self.backups()), (before, []))

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_without_proc_start_a_live_session_is_refused_not_killed(self):
        proc, _, _ = self.spawn_live(self.s1, proc_start=None)
        self.assert_refused_and_alive(proc)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_a_record_from_another_pid_namespace_is_refused_not_killed(self):
        proc, _, _ = self.spawn_live(self.s1, pid_domain="linux:0000:pid:[1]")
        self.assert_refused_and_alive(proc)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_without_proc_like_macos_or_windows_a_live_session_is_refused_not_killed(self):
        proc, _, _ = self.spawn_live(self.s1)
        with mock.patch.object(sessions, "start_time", return_value=None):
            self.assert_refused_and_alive(proc)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_all_skips_an_unverifiable_live_session(self):
        proc, _, _ = self.spawn_live(self.s1, proc_start=None)
        code, out, _ = self.run_cli("move", "--all", "--from", self.src, "--to", self.dst)
        self.assertEqual(code, 0, out)
        self.assertIn(f"skipped  {self.s1}", out)
        self.assertIsNone(proc.poll())
        self.assertTrue((self.proj(self.src) / f"{self.s1}.jsonl").exists())

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_a_pty_host_that_serves_another_process_is_left_alone(self):
        host, pid, _ = self.spawn_live(self.s1, "under-host", "extra-host-child")
        self.assertEqual(self.move(self.s1)[0], 0)
        self.assertTrue(self.gone(pid))
        time.sleep(0.2)
        self.assertIsNone(host.poll())

    def test_a_failed_stop_names_the_sessions_already_stopped(self):
        store = sessions.Store(self.config)
        calls = []

        def fake_stop(sid_, pid, record, mine):
            calls.append(sid_)
            if len(calls) == 2:
                raise sessions.SessionsError(f"refused: session {sid_} (pid {pid}) did not stop", 3)

        with mock.patch.object(sessions, "stop_session", fake_stop):
            with self.assertRaises(sessions.SessionsError) as ctx:
                sessions.stop_live(store, {self.s1: 11, self.s2: 22})
        self.assertIn(f"already stopped: {self.s1}", str(ctx.exception))
        self.assertIn("no session files were changed", str(ctx.exception))

    def test_stale_session_file_with_a_dead_pid_is_not_live(self):
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        self.add_live(self.s1, proc.pid)
        self.assertEqual(self.move(self.s1)[0], 0)

    def test_missing_id_lists_valid_ids_and_changes_nothing(self):
        before = self.state()
        code, _, err = self.move(self.s1, "nope-0000")
        self.assertEqual(code, 4)
        self.assertIn("nope-0000", err)
        self.assertIn(self.s1, err)
        self.assertIn(self.s2, err)
        self.assertEqual(self.state(), before)

    def test_same_source_and_target_is_a_usage_error(self):
        code, _, err = self.move(self.s1, dst=self.src)
        self.assertEqual(code, 2)
        self.assertIn("same", err)

    def test_different_folders_with_the_same_encoding_are_the_same_project(self):
        one, two = self.folder("x_y"), self.folder("x.y")
        self.assertEqual(sessions.encode_folder(str(one)), sessions.encode_folder(str(two)))
        self.add_session(one, sid(4))
        self.assertEqual(self.move(sid(4), src=one, dst=two)[0], 2)

    def test_missing_target_folder(self):
        code, _, err = self.move(self.s1, dst=self.work / "does-not-exist")
        self.assertEqual(code, 4)
        self.assertIn("target folder does not exist", err)
        self.assertFalse(self.proj(self.work / "does-not-exist").exists())

    def test_relative_and_symlinked_folders_are_resolved(self):
        link = self.work / "link-to-dst"
        os.symlink(self.dst, link)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.work)
        code, out, _ = self.run_cli("move", self.s1, "--from", "a/b", "--to", "link-to-dst")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(self.moved().read_bytes().split(b"\n")[0])["cwd"], str(self.dst))

    def test_target_already_holding_the_id_is_refused(self):
        self.add_session(self.dst, self.s1)
        before = self.state()
        code, _, err = self.move(self.s1, self.s2)
        self.assertEqual(code, 3)
        self.assertIn("already present", err)
        self.assertEqual(self.state(), before)

    def test_usage_errors(self):
        for argv in (["move", "--from", self.src, "--to", self.dst],
                     ["move", self.s1, "--all", "--from", self.src, "--to", self.dst],
                     ["move", self.s1, "--from", self.src],
                     ["delete", "--from", self.src],
                     ["move", "../escape", "--from", self.src, "--to", self.dst],
                     ["move", "a/b", "--from", self.src, "--to", self.dst],
                     ["move", self.s1, "--from", "/", "--to", self.dst],
                     ["bogus"], [], ["restore"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_cli(*argv)[0], 2)

    def test_io_error_rolls_back_from_the_backup(self):
        self.add_job(self.src, self.s1)
        before = self.state()
        real = sessions.transform_file
        calls = {"n": 0}

        def flaky(path, fn, write, park):
            if write and path.name == "history.jsonl":
                raise OSError("disk full")
            calls["n"] += 1
            return real(path, fn, write, park)

        with mock.patch.object(sessions, "transform_file", flaky):
            code, _, err = self.move(self.s1, self.s2)
        self.assertEqual(code, 5)
        self.assertIn("rolled back", err)
        self.assertGreater(calls["n"], 0)
        self.assertEqual(self.state(), before)
        self.assertEqual(len(self.backups()), 1)

    def test_large_transcript_has_every_line_rewritten(self):
        project = self.proj(self.src)
        big = sid(50)
        old = str(self.src)
        with open(project / f"{big}.jsonl", "wb") as fh:
            for n in range(3000):
                fh.write(jl({"type": "user", "cwd": old, "n": n, "pad": "x" * 200}))
        self.assertEqual(self.move(big)[0], 0)
        lines = self.moved(big).read_bytes().splitlines()
        self.assertEqual(len(lines), 3000)
        self.assertTrue(all(json.loads(line)["cwd"] == str(self.dst) for line in lines))


class DeleteTests(Base):
    def setUp(self):
        super().setUp()
        self.s1, self.s2 = self.add_session(self.src, sid(1)), self.add_session(self.src, sid(2))
        self.add_job(self.src, self.s1)

    def delete(self, *ids, extra=()):
        return self.run_cli("delete", *ids, "--from", self.src, *extra)

    def test_delete_moves_every_artifact_to_the_trash_and_removes_nothing(self):
        before = self.snapshot(self.config, skip=("backups", "trash"))
        with mock.patch.object(os, "remove", side_effect=AssertionError("os.remove")), \
                mock.patch.object(os, "unlink", side_effect=AssertionError("os.unlink")), \
                mock.patch.object(shutil, "rmtree", side_effect=AssertionError("rmtree")):
            code, out, _ = self.delete(self.s1)
        self.assertEqual(code, 0, out)
        trash = sorted((self.config / "trash").iterdir())
        self.assertEqual(len(trash), 1)
        self.assertRegex(trash[0].name, r"^\d{8}-\d{6}[+-]\d{4}$")
        batch = self.snapshot(trash[0])
        for rel in (f"projects/{self.proj(self.src).name}/{self.s1}.jsonl",
                    f"projects/{self.proj(self.src).name}/{self.s1}/subagents/agent-1.jsonl",
                    f"file-history/{self.s1}/h@v1", f"session-env/{self.s1}/env", f"tasks/{self.s1}/1.json",
                    f"security/security_warnings_state_{self.s1}.json", f"jobs/{self.s1[:8]}/state.json"):
            self.assertIn(rel, batch)
            self.assertEqual(batch[rel], before[rel])                  # same bytes, moved, not copied and lost
            self.assertNotIn(rel, self.state())
        self.assertTrue((self.proj(self.src) / f"{self.s2}.jsonl").exists())
        self.assertIn(f"file-history/{self.s2}/h@v1", self.state())

    def test_history_and_queue_lines_of_the_session_are_dropped(self):
        self.delete(self.s1)
        rows = [json.loads(line) for line in (self.config / "history.jsonl").read_text().splitlines()]
        self.assertEqual([r["sessionId"] for r in rows], [self.s2])
        queue = (self.proj(self.src) / "memory" / ".pending-context-update").read_text().splitlines()
        self.assertEqual(queue, [str(self.proj(self.src) / f"{self.s2}.jsonl")])

    def test_job_dir_of_another_session_is_left_alone(self):
        twin = sid(1, "9999-4222-8333-444455556666")
        self.add_session(self.src, twin)
        self.delete(twin)
        self.assertTrue((self.config / "jobs" / self.s1[:8] / "state.json").exists())

    def test_delete_backup_restores_byte_identical(self):
        before = self.state()
        self.delete(self.s1, self.s2)
        self.assertNotEqual(self.state(), before)
        backup = self.backups()[0]
        code, out, _ = self.run_cli("restore", backup)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.state(), before)

    def test_dry_run_changes_nothing(self):
        before = self.snapshot(dirs=True)
        code, out, _ = self.delete(self.s1, extra=["--dry-run"])
        self.assertEqual((code, self.snapshot(dirs=True)), (0, before))
        self.assertEqual(out.count("  trash    "), 7)
        self.assertIn("Dry run", out)

    def test_rerun_is_a_no_op(self):
        self.delete(self.s1)
        after = self.state()
        code, out, _ = self.delete(self.s1)
        self.assertEqual(code, 0)
        self.assertIn("already deleted", out)
        self.assertEqual((self.state(), len(self.backups()), len(list((self.config / "trash").iterdir()))),
                         (after, 1, 1))

    def test_unknown_id(self):
        code, _, err = self.delete(self.s1, sid(77))
        self.assertEqual(code, 4)
        self.assertIn(sid(77), err)
        self.assertTrue((self.proj(self.src) / f"{self.s1}.jsonl").exists())

    def test_current_is_refused(self):
        self.add_session(self.src, CURRENT_ID)
        self.add_live(self.s2, os.getpid())
        before = self.state()
        self.assertEqual(self.delete(CURRENT_ID)[0], 3)
        self.assertEqual(self.delete(self.s2)[0], 3)
        self.assertEqual(self.state(), before)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_live_session_is_stopped_then_deleted(self):
        proc, pid, _ = self.spawn_live(self.s2)
        code, out, err = self.delete(self.s2)
        self.assertEqual(code, 0, err)
        self.assertEqual(proc.wait(timeout=5), -15)
        self.assertFalse((self.proj(self.src) / f"{self.s2}.jsonl").exists())

    def test_io_error_rolls_back(self):
        before = self.state()
        real = os.replace
        seen = {"n": 0}

        def flaky(src, dst):
            if "trash" in str(dst):
                seen["n"] += 1
                if seen["n"] == 3:
                    raise OSError("boom")
            return real(src, dst)

        with mock.patch.object(os, "replace", flaky):
            code, _, err = self.delete(self.s1)
        self.assertEqual(code, 5)
        self.assertIn("rolled back", err)
        self.assertEqual(self.state(), before)

    def test_module_never_deletes(self):
        source = MODULE_PATH.read_text()
        code_only = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith(("#", '"""')))
        for forbidden in ("os.remove", "os.unlink", ".unlink(", "rmtree", "os.rmdir", "os.system", "shell=True",
                          "Popen", "check_output", "check_call"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, code_only)
        calls = re.findall(r"subprocess\.run\((\[[^\]]*\])", code_only)
        self.assertTrue(calls)
        self.assertTrue(all(c.startswith('["ps", ') for c in calls), calls)  # only `ps`, to read the process table


class RestoreTests(Base):
    def setUp(self):
        super().setUp()
        self.s1 = self.add_session(self.src, sid(1))
        self.add_job(self.src, self.s1)
        self.before = self.state()

    def test_move_backup_round_trips_byte_identical(self):
        self.move(self.s1)
        moved = self.state()
        self.assertNotEqual(moved, self.before)
        backup = self.backups()[0]
        code, out, _ = self.run_cli("restore", backup)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.state(), self.before)
        self.assertFalse((self.proj(self.dst) / f"{self.s1}.jsonl").exists())
        self.assertTrue(any((self.config / "trash").rglob(f"{self.s1}.jsonl")))   # the moved copy is kept in trash

    def test_restore_can_be_undone(self):
        self.move(self.s1)
        moved = self.state()
        self.run_cli("restore", self.backups()[0])
        undo = self.backups()[-1]
        self.assertEqual(len(self.backups()), 2)
        self.assertEqual(self.run_cli("restore", undo)[0], 0)
        self.assertEqual(self.state(), moved)

    def test_restore_dry_run_writes_nothing(self):
        self.move(self.s1)
        backup = self.backups()[0]
        before = self.snapshot(dirs=True)
        code, out, _ = self.run_cli("restore", backup, "--dry-run")
        self.assertEqual((code, self.snapshot(dirs=True)), (0, before))
        self.assertIn("Dry run", out)
        self.assertIn("restore  projects/", out)

    def test_restore_refuses_when_the_session_runs_the_command(self):
        self.move(self.s1)
        backup = self.backups()[0]
        self.add_live(self.s1, os.getpid())
        self.assertEqual(self.run_cli("restore", backup)[0], 3)

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_restore_checks_the_archive_before_stopping_anything(self):
        self.move(self.s1)
        proc, _, _ = self.spawn_live(self.s1)
        bad = self.tmp / "bad.tar.gz"
        with tarfile.open(bad, "w:gz") as tar:
            body = json.dumps({"version": 1, "op": "move", "config": str(self.config), "sessions": [self.s1],
                               "files": ["../escape"], "created": []}).encode()
            info = tarfile.TarInfo("MANIFEST.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        self.assertEqual(self.run_cli("restore", bad)[0], 2)
        self.assertIsNone(proc.poll())

    @unittest.skipUnless(HAS_PROC, "needs /proc")
    def test_restore_stops_a_live_session_first(self):
        self.move(self.s1)
        backup = self.backups()[0]
        proc, _, _ = self.spawn_live(self.s1)
        code, _, err = self.run_cli("restore", backup)
        self.assertEqual(code, 0, err)
        self.assertEqual(proc.wait(timeout=5), -15)
        self.assertTrue((self.proj(self.src) / f"{self.s1}.jsonl").exists())

    def test_restore_errors(self):
        self.assertEqual(self.run_cli("restore", self.tmp / "missing.tar.gz")[0], 4)
        junk = self.tmp / "junk.tar.gz"
        junk.write_bytes(b"not a tarball")
        self.assertEqual(self.run_cli("restore", junk)[0], 2)
        other = self.tmp / "other.tar.gz"
        with tarfile.open(other, "w:gz") as tar:
            body = json.dumps({"version": 1, "config": "/somewhere/else", "files": [], "created": []}).encode()
            info = tarfile.TarInfo("MANIFEST.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        code, _, err = self.run_cli("restore", other)
        self.assertEqual(code, 2)
        self.assertIn("config dir", err)

    def test_restore_rejects_paths_that_escape_the_config_dir(self):
        evil = self.tmp / "evil.tar.gz"
        body = json.dumps({"version": 1, "config": str(self.config), "files": ["../outside.txt"],
                           "created": [], "sessions": []}).encode()
        with tarfile.open(evil, "w:gz") as tar:
            info = tarfile.TarInfo("MANIFEST.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
            payload = b"pwned"
            member = tarfile.TarInfo("files/../outside.txt")
            member.size = len(payload)
            tar.addfile(member, io.BytesIO(payload))
        code, _, err = self.run_cli("restore", evil)
        self.assertEqual(code, 2)
        self.assertFalse((self.tmp / "outside.txt").exists())

    def test_backup_file_is_private_and_named_with_local_time_and_offset(self):
        self.move(self.s1)
        backup = self.backups()[0]
        self.assertRegex(backup.name, r"^sessions-\d{8}-\d{6}[+-]\d{4}\.tar\.gz$")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        manifest = sessions.read_manifest(backup)
        self.assertEqual((manifest["op"], manifest["sessions"], manifest["config"]),
                         ("move", [self.s1], str(self.config)))
        self.assertTrue(all(not name.startswith("/") for name in manifest["files"] + manifest["created"]))

    def test_two_operations_in_one_second_get_distinct_backups(self):
        self.add_session(self.src, sid(2))
        with mock.patch.object(sessions, "file_stamp", return_value="20261129-120000+0700"):
            self.move(self.s1)
            self.move(sid(2))
        self.assertEqual(len(self.backups()), 2)


class DeleteModeTests(Base):
    """`ccrew delete trash|permanent`: sessions.py asks prefs.py (the real <config>/claude-crew/prefs.json, here under the
    fake config) and removes for good only in permanent mode; any lookup problem means trash."""

    def setUp(self):
        super().setUp()
        self.s1, self.s2 = self.add_session(self.src, sid(1)), self.add_session(self.src, sid(2))
        self.add_job(self.src, self.s1)
        self.prefs = sessions.prefs_module()

    def set_prefs(self, data):
        path = self.config / "claude-crew" / "prefs.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def permanent(self):
        self.set_prefs({"delete": "permanent"})

    def delete(self, *ids, extra=()):
        return self.run_cli("delete", *ids, "--from", self.src, *extra)

    def batches(self):
        folder = self.config / "trash"
        return sorted(folder.iterdir()) if folder.exists() else []

    def traces(self, session):
        """Every path under the sandbox (config, work folders, trash, backups) that still carries the session id."""
        return [p for p in self.tmp.rglob("*") if session in p.name]

    def failing_discard(self, fail_on):
        """prefs.discard that raises for the n-th call (1-based) and works otherwise."""
        real, calls = self.prefs.discard, {"n": 0}

        def discard(path):
            calls["n"] += 1
            if calls["n"] in fail_on:
                raise PermissionError(13, "denied", str(path))
            return real(path)
        return mock.patch.object(self.prefs, "discard", discard)

    # delete
    def test_permanent_delete_removes_every_artifact_and_keeps_no_trash_and_no_backup(self):
        self.permanent()
        code, out, err = self.delete(self.s1)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.traces(self.s1), [])                   # nothing of it anywhere, not even moved aside
        self.assertFalse((self.config / "jobs" / self.s1[:8]).exists())
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.batches(), [])
        self.assertIn("no backup and no trash batch were kept", out)
        self.assertNotIn("Backup:", out)
        self.assertTrue((self.proj(self.src) / f"{self.s2}.jsonl").exists())     # the other session is untouched
        self.assertIn(f"file-history/{self.s2}/h@v1", self.state())
        rows = [json.loads(line) for line in (self.config / "history.jsonl").read_text().splitlines()]
        self.assertEqual([r["sessionId"] for r in rows], [self.s2])

    def test_permanent_delete_json_has_no_backup_and_no_trash(self):
        self.permanent()
        code, out, _ = self.delete(self.s1, extra=["--json"])
        data = json.loads(out)
        self.assertEqual((code, data["backup"], data["restore_command"], data["trash"]), (0, None, None, None))
        self.assertTrue(any("permanent" in note for note in data["notes"]))

    def test_permanent_dry_run_writes_and_removes_nothing(self):
        self.permanent()
        before = self.snapshot(dirs=True)
        code, out, _ = self.delete(self.s1, extra=["--dry-run"])
        self.assertEqual((code, self.snapshot(dirs=True)), (0, before))
        self.assertIn("Dry run", out)

    def test_permanent_delete_leaves_earlier_backups_and_trash_alone(self):
        self.delete(self.s2)                                          # trash mode: a backup and a batch
        backups, batches = self.backups(), self.batches()
        self.permanent()
        self.assertEqual(self.delete(self.s1)[0], 0)
        self.assertEqual((self.backups(), self.batches()), (backups, batches))
        self.assertTrue(any(batches[0].rglob(f"{self.s2}.jsonl")))

    def test_permanent_rerun_finds_nothing_to_delete(self):
        self.permanent()
        self.delete(self.s1)
        code, _, err = self.delete(self.s1)
        self.assertEqual(code, 4)                                     # gone for good: no trash batch to recognise it by
        self.assertIn(self.s1, err)

    def test_permanent_delete_that_fails_rolls_back_and_keeps_its_backup(self):
        self.permanent()
        before = self.state()
        real, seen = os.replace, {"n": 0}

        def flaky(src, dst):
            if "trash" in str(dst):
                seen["n"] += 1
                if seen["n"] == 3:
                    raise OSError("boom")
            return real(src, dst)

        with mock.patch.object(os, "replace", flaky):
            code, _, err = self.delete(self.s1)
        self.assertEqual((code, self.state()), (5, before))
        self.assertIn("rolled back", err)
        self.assertEqual(len(self.backups()), 1)                      # still there: nothing was removed for good

    def test_a_removal_that_fails_keeps_the_backup_and_the_batch_and_says_so(self):
        self.permanent()
        with self.failing_discard({1}):
            code, out, _ = self.delete(self.s1)
        self.assertEqual((code, len(self.backups()), len(self.batches())), (0, 1, 1))
        self.assertIn("failed", out)
        self.assertIn("Restore:", out)
        self.assertEqual(self.run_cli("restore", self.backups()[0])[0], 0)       # and it is still restorable
        self.assertTrue((self.proj(self.src) / f"{self.s1}.jsonl").exists())

    def test_the_backup_stays_when_only_its_own_removal_fails(self):
        self.permanent()
        with self.failing_discard({2}):
            code, out, _ = self.delete(self.s1)
        self.assertEqual((code, len(self.backups()), self.batches()), (0, 1, []))
        self.assertIn("Backup:", out)

    # move
    def test_permanent_move_keeps_the_backup_during_the_move_and_removes_it_after_verifying(self):
        self.permanent()
        seen = {}
        real = sessions.finish_permanent

        def spy(plan, backup, trash):
            seen["backups"] = list(self.backups())                    # the safety backup exists until the move is checked
            seen["intact"] = sessions.moved_intact(plan)
            return real(plan, backup, trash)

        with mock.patch.object(sessions, "finish_permanent", spy):
            code, out, err = self.move(self.s1)
        self.assertEqual(code, 0, err)
        self.assertEqual((len(seen["backups"]), seen["intact"]), (1, True))
        self.assertEqual((self.backups(), self.batches()), ([], []))
        self.assertTrue((self.proj(self.dst) / f"{self.s1}.jsonl").exists())
        self.assertFalse((self.proj(self.src) / f"{self.s1}.jsonl").exists())
        self.assertIn(str(self.dst).encode(), (self.proj(self.dst) / f"{self.s1}.jsonl").read_bytes())  # rewritten too
        self.assertNotIn("Backup:", out)

    def test_permanent_move_keeps_its_backup_when_the_move_cannot_be_verified(self):
        self.permanent()
        with mock.patch.object(sessions, "moved_intact", return_value=False):
            code, out, _ = self.move(self.s1)
        self.assertEqual((code, len(self.backups())), (0, 1))
        self.assertIn("could not be verified", out)
        self.assertEqual(self.run_cli("restore", self.backups()[0])[0], 0)
        self.assertTrue((self.proj(self.src) / f"{self.s1}.jsonl").exists())

    def test_moved_intact_is_true_only_when_every_file_is_at_its_destination_and_gone_from_the_source(self):
        plan = sessions.plan_move(sessions.Store(self.config), [self.s1], False, str(self.src), str(self.dst), [])
        sessions.execute(plan, "20261222-000000+0700")
        self.assertTrue(sessions.moved_intact(plan))
        step = next(s for s in plan.steps if s.kind == sessions.MOVE and s.path.suffix == ".jsonl")
        step.path.write_text("a copy is back at the source")
        self.assertFalse(sessions.moved_intact(plan))                 # still at the source: not moved
        step.path.unlink()
        self.assertTrue(sessions.moved_intact(plan))
        step.dest.unlink()
        self.assertFalse(sessions.moved_intact(plan))                 # gone from both places: lost, never "verified"

    def test_permanent_move_that_fails_rolls_back_and_keeps_its_backup(self):
        self.permanent()
        before = self.state()
        real = sessions.transform_file

        def flaky(path, fn, write, park):
            if write and path.name == "history.jsonl":
                raise OSError("disk full")
            return real(path, fn, write, park)

        with mock.patch.object(sessions, "transform_file", flaky):
            code, _, err = self.move(self.s1, self.s2)
        self.assertEqual((code, self.state(), len(self.backups())), (5, before, 1))
        self.assertIn("rolled back", err)

    # restore
    def test_permanent_restore_keeps_no_undo_backup_and_no_trash_batch(self):
        self.move(self.s1)                                            # trash mode: the backup to restore
        backup = self.backups()[0]
        self.permanent()
        batches = self.batches()
        code, out, err = self.run_cli("restore", backup)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.backups(), [backup])                    # no undo backup, the archive itself is the user's
        self.assertEqual(self.batches(), batches)                     # this restore added none
        self.assertIn("no undo backup and no trash batch were kept", out)
        self.assertTrue((self.proj(self.src) / f"{self.s1}.jsonl").exists())
        self.assertFalse((self.proj(self.dst) / f"{self.s1}.jsonl").exists())
        self.assertFalse(any(self.tmp.rglob(f"trash/**/{self.s1}.jsonl")))      # the moved copy is gone for good

    def test_trash_restore_still_keeps_the_undo_backup(self):
        self.move(self.s1)
        code, out, _ = self.run_cli("restore", self.backups()[0])
        self.assertEqual((code, len(self.backups())), (0, 2))
        self.assertIn("Undo this restore", out)

    def test_a_failed_removal_after_a_restore_names_the_undo_command(self):
        self.move(self.s1)
        self.permanent()
        with self.failing_discard({1}):
            code, out, _ = self.run_cli("restore", self.backups()[0])
        self.assertEqual((code, len(self.backups())), (0, 2))
        self.assertIn("failed", out)
        self.assertIn("restore", out.split("failed", 1)[1])

    # fallback: any problem with the lookup means trash
    def assert_trash_behaviour(self):
        code, out, err = self.delete(self.s1)
        self.assertEqual(code, 0, err)
        self.assertEqual((len(self.backups()), len(self.batches())), (1, 1))
        self.assertTrue(any(self.batches()[0].rglob(f"{self.s1}.jsonl")))
        self.assertIn("Backup:", out)

    def test_no_prefs_file_means_trash(self):
        self.assert_trash_behaviour()

    def test_an_explicit_trash_value_is_the_same_as_the_default(self):
        self.set_prefs({"delete": "trash"})
        self.assert_trash_behaviour()

    def test_a_corrupt_prefs_file_means_trash(self):
        for raw in ("{ not json", "", "[]", '"permanent"', "\x00\x01"):
            with self.subTest(raw=raw):
                self.set_prefs(raw)
                self.assertEqual(sessions.delete_mode(), "trash")
        self.set_prefs("{ not json")
        self.assert_trash_behaviour()

    def test_an_invalid_value_means_trash(self):
        for value in ("shred", "PERMANENT", "", None, True, 1, ["permanent"]):
            with self.subTest(value=value):
                self.set_prefs({"delete": value})
                self.assertEqual(sessions.delete_mode(), "trash")

    def test_an_unreadable_prefs_file_means_trash(self):
        self.set_prefs({"delete": "permanent"})
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            self.assertEqual(sessions.delete_mode(), "trash")

    def test_a_missing_or_broken_prefs_module_means_trash(self):
        self.permanent()
        with mock.patch.dict(sys.modules, {"prefs": None}):          # `import prefs` raises ImportError
            self.assertIsNone(sessions.prefs_module())
            self.assertEqual(sessions.delete_mode(), "trash")
            self.assert_trash_behaviour()

    def test_a_lookup_that_raises_means_trash(self):
        self.permanent()
        with mock.patch.object(self.prefs, "resolve", side_effect=RuntimeError("boom")):
            self.assertEqual(sessions.delete_mode(), "trash")

    # scope: local wins over global
    def test_the_project_value_beats_the_global_one(self):
        key = self.prefs.decide.project_key(dict(os.environ), os.getcwd())
        self.set_prefs({"delete": "trash", "projects": {key: {"delete": "permanent"}}})
        self.assertEqual(sessions.delete_mode(), "permanent")
        self.set_prefs({"delete": "permanent", "projects": {key: {"delete": "trash"}}})
        self.assertEqual(sessions.delete_mode(), "trash")
        self.set_prefs({"delete": "permanent", "projects": {"/another/project": {"delete": "trash"}}})
        self.assertEqual(sessions.delete_mode(), "permanent")

    def test_a_permanent_operation_never_empties_a_projects_trash(self):
        # `ccrew cleanup --trash` runs only on the user's go after a dry run: no sessions operation may start it
        project = self.folder("proj-with-trash")
        kept = project / "trash" / "20261222-010101+0700" / "f.txt"
        kept.parent.mkdir(parents=True)
        kept.write_text("x")
        self.permanent()
        cwd = os.getcwd()
        os.chdir(project)
        self.addCleanup(os.chdir, cwd)
        self.assertEqual(self.delete(self.s1)[0], 0)
        self.assertEqual(self.move(self.s2)[0], 0)
        self.assertEqual(kept.read_text(), "x")
        source = MODULE_PATH.read_text()
        self.assertTrue(all(word not in source for word in ("cleanup", "--trash")))

    # through a real process (isolated mode: prefs.py must be found next to sessions.py)
    def test_a_real_process_honours_the_mode(self):
        self.permanent()
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.config))
        done = subprocess.run([sys.executable, "-I", str(MODULE_PATH), "delete", self.s1, "--from", str(self.src)],
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.traces(self.s1), self.backups(), self.batches()), ([], [], []))


class CliProcessTests(Base):
    def test_exit_codes_and_output_through_a_real_process(self):
        session = self.add_session(self.src, sid(1))
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.config))

        def run(*argv):
            return subprocess.run([sys.executable, "-I", str(MODULE_PATH), *map(str, argv)], env=env,
                                  capture_output=True, text=True, timeout=60)

        listed = run("list", "--dir", self.src)
        self.assertEqual((listed.returncode, session in listed.stdout), (0, True))
        self.assertEqual(run("move", session, "--from", self.src, "--to", self.dst, "--dry-run").returncode, 0)
        self.assertEqual(run("move", "nope", "--from", self.src, "--to", self.dst).returncode, 4)
        self.assertEqual(run("move", session, "--from", self.src).returncode, 2)
        done = run("move", session, "--from", self.src, "--to", self.dst)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("restore", done.stdout)
        self.assertTrue((self.proj(self.dst) / f"{session}.jsonl").exists())
        self.assertEqual(run().returncode, 2)
        self.assertEqual(run("--help").returncode, 0)


if __name__ == "__main__":
    unittest.main()
