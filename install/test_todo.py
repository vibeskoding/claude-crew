"""Tests for guard/todo.py and todo_core.py: the live progress list, its hooks, its status line, and `every`.

Run: python3 -m unittest discover -s install -p test_todo.py

Each test builds a throwaway config folder, cache, and project under .cache/test-todo and passes its environment
explicitly; the clock is fixed and the time zone is UTC unless a test sets another. Python 3.8+, standard library only.
"""
import ast
import calendar
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
GUARD_DIR = ROOT / "install" / "guard"
SCRIPT, CORE = GUARD_DIR / "todo.py", GUARD_DIR / "todo_core.py"
SCRATCH = ROOT / ".cache" / "test-todo" / str(os.getpid())
sys.path.insert(0, str(GUARD_DIR))
import todo  # noqa: E402
import todo_core as core  # noqa: E402
import prefs  # noqa: E402
import decide  # noqa: E402

SESSION = "sess-1"
T0 = calendar.timegm((2027, 1, 1, 14, 0, 0))
WAIT_S = 10
BACKGROUND_RUNNING = [{"id": "t", "type": "subagent", "status": "running"}]
TABLE_HEAD = "| # | | | | |\n|---|---|---|---|---|"
DONE, RUN, WAIT, PAUSE = "\u2705", "\U0001f504", "\u23f3", "\U0001f4a4"


def head(done: int, total: int, rest: str) -> str:
    """Row 1 of an open list in the band view: `1/5 \u00b7 20% \u00b7 <rest>`."""
    return f"{done}/{total} \u00b7 {100 * done // total}% \u00b7 {rest}"


def left(time_left: str, end: str) -> str:
    return f"{time_left} \u2192 {end}"


def finished(total: int, active: str) -> str:
    return f"{DONE} {total}/{total} \u00b7 {active}"


def chain(*steps: str) -> list:
    """The steps, each after the one before it."""
    return [step if number == 1 else f"{step} after {number - 1}" for number, step in enumerate(steps, 1)]


def copy_runtime(folder: Path) -> None:
    for source in (SCRIPT, CORE):
        shutil.copy(source, folder / source.name)


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


def wait_for(condition) -> bool:
    end = time.monotonic() + WAIT_S
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def group_gone(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return True
    return False


class Sandbox(unittest.TestCase):
    STORED_VIEW = "band"  # most tests read the short view; None leaves the default

    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH)).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.cfg, self.proj, self.cache = self.root / "cfg", self.root / "proj", self.root / "cache"
        for folder in (self.cfg, self.proj / ".git"):
            folder.mkdir(parents=True)
        if self.STORED_VIEW:
            (self.cfg / "claude-crew").mkdir()
            (self.cfg / "claude-crew" / "prefs.json").write_text(json.dumps({"todo_view": self.STORED_VIEW}))
        self.env = {"HOME": str(self.root / "home"), "CLAUDE_CONFIG_DIR": str(self.cfg),
                    "CLAUDE_CREW_CACHE": str(self.cache), "CLAUDE_CODE_SESSION_ID": SESSION, "PATH": ""}
        self.clock = float(T0)
        self.zone("UTC")
        clock = mock.patch.object(core, "now", lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)

    def zone(self, name: str) -> None:
        patcher = mock.patch.dict(os.environ, {"TZ": name})
        patcher.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(patcher.stop)

    @property
    def state_file(self) -> Path:
        return self.cache / "todo" / f"{SESSION}.json"

    def state(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def states(self) -> list:
        return [step["state"] for step in self.state()["steps"]]

    def run_todo(self, *argv, stdin=None, **env):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = todo.main(list(argv), env=dict(self.env, **env), cwd=str(self.proj), stdin=stdin)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv, **env) -> str:
        code, out, err = self.run_todo(*argv, **env)
        self.assertEqual(code, 0, err)
        return out.rstrip("\n")

    def fails(self, code: int, *argv) -> str:
        got, out, err = self.run_todo(*argv)
        self.assertEqual((got, out), (code, ""), err)
        self.assertEqual(err.count("\n"), 1, err)
        return err

    def hook(self, verb: str, env=None, **event):
        """The hook's JSON output, or None when it prints nothing; it always exits 0."""
        event = dict({"session_id": SESSION, "cwd": str(self.proj)}, **event)
        code, out, err = self.run_todo(verb, stdin=json.dumps(event), **(env or {}))
        self.assertEqual((code, err), (0, ""))
        return json.loads(out) if out else None

    def message(self, **event):
        return (self.hook("tick", **event) or {}).get("systemMessage")

    def context(self, verb: str = "tick", **event):
        return (self.hook(verb, **event) or {}).get("hookSpecificOutput", {}).get("additionalContext")

    def calls(self, *names) -> list:
        return [{"tool_name": name, "tool_input": {}} for name in names]

    def later(self, seconds: float) -> None:
        self.clock += seconds

    def rows(self, width: int = 120, colour: bool = False) -> list:
        return core.status_rows(self.state(), self.clock, width, colour)

    def example(self) -> None:
        """Eight steps at 12:08: three done, two running, three waiting in a chain."""
        self.clock = float(calendar.timegm((2027, 1, 1, 12, 4, 0)))
        self.ok("set", "Spesifikasi=1m", "Skill + docs=1m", "Riset=1m", "Modul todo.py + tes=8m",
                "Setting, guard, installer + tes=8m", "Gabung + tes terkait=5m after 4,5",
                "Perbaikan + rilis=6m after 6", "Catat=8m after 7")
        self.ok("done", "1", "2", "3")
        self.later(4 * 60)


class ListTests(Sandbox):
    def test_without_a_list(self):
        self.assertEqual(self.ok(), "no list")
        self.assertEqual(self.ok("show"), "no list")
        self.assertEqual(self.ok("--json"), "no list")
        for argv in (("done",), ("add", "a=1m"), ("drop", "1"), ("eta", "1", "1m"), ("after", "2", "1")):
            with self.subTest(argv=argv):
                self.assertIn("no list", self.fails(2, *argv))
        self.assertFalse(self.state_file.exists())

    def test_one_and_twenty_steps_are_taken_and_none_and_twenty_one_are_not(self):
        self.assertEqual(self.ok("set", "only=2m"), head(0, 1, left("~2m", "14:02")))
        self.ok("set", *[f"step {n}=1m" for n in range(20)])
        self.assertEqual(self.states(), ["running"] * 20)
        before = self.state_file.read_text()
        self.fails(2, "set", *[f"step {n}=1m" for n in range(21)])
        self.fails(2, "set")
        self.fails(2, "add", "one too many=1m")
        self.assertEqual(self.state_file.read_text(), before)

    def test_bad_estimates_are_refused(self):
        for step in ("a", "a=", "a=0m", "a=-1m", "a=3x", "a=3", "a=25h", "a=86401s", "a=1.5m", "a=3M", "=3m", "  =3m",
                     "a=\u0663m", "a=9999999s", "\x1b[0m=3m", "a=3m soon"):
            with self.subTest(step=step):
                self.fails(2, "set", "good=1m", step)
        self.assertFalse(self.state_file.exists())

    def test_estimate_limits_and_the_last_equals_sign(self):
        self.ok("set", "a=b=3m", "c=24h", "d=86400s", "e= 1m ")
        steps = self.state()["steps"]
        self.assertEqual([(s["text"], s["est"]) for s in steps], [("a=b", 180), ("c", 86400), ("d", 86400), ("e", 60)])

    def test_escape_sequences_and_control_characters_are_stripped(self):
        self.ok("set", "a\x1b[31mred\x1b[0m\x07\nb\x1b]0;title\x07c\u202e\x9b2J\udcff=3m", "\U0001f469\u200d\U0001f4bb x=1m",
                "long " + "x" * 200 + "=1m")
        texts = [s["text"] for s in self.state()["steps"]]
        self.assertEqual(texts[:2], ["ared bc", "\U0001f469\u200d\U0001f4bb x"])
        self.assertEqual(len(texts[2]), 80)

    def test_done_without_a_number_finishes_the_only_running_step(self):
        self.ok("set", *chain("a=1m", "b=1m", "c=1m"))
        self.ok("done")
        self.assertEqual(self.states(), ["done", "running", "waiting"])
        self.ok("done", "1")
        self.assertEqual(self.states(), ["done", "running", "waiting"])
        self.ok("done")
        self.later(60)
        self.assertEqual(self.ok("done"), finished(3, "1m"))
        self.assertEqual(self.ok("done"), finished(3, "1m"))

    def test_done_without_a_number_is_refused_while_several_run(self):
        self.ok("set", "a=1m", "b=1m")
        self.assertIn("steps 1, 2 run", self.fails(2, "done"))
        self.assertEqual(self.states(), ["running", "running"])

    def test_wrong_arguments_change_nothing(self):
        self.ok("set", *chain("a=1m", "b=1m", "c=1m"))
        self.ok("done")
        before = self.state_file.read_text()
        for argv in (("done", "4"), ("done", "x"), ("done", "--start", "3"), ("drop",), ("drop", "9"),
                     ("eta", "1", "5m"), ("eta", "2"), ("eta", "2", "5x"), ("done", "--global"), ("after", "2"),
                     ("after", "1", "-"), ("after", "9", "1"), ("after", "2", "2"), ("after", "2", "3"),
                     ("after", "3", "0"), ("after", "3", "x"), ("after", "3", "-", "1"), ("nope",), ("show", "x")):
            with self.subTest(argv=argv):
                self.fails(2, *argv)
        self.assertEqual(self.state_file.read_text(), before)

    def test_add_drop_and_eta_keep_numbers_stable(self):
        self.ok("set", "a=1m", "b=1m", "c=1m")
        self.ok("drop", "1")
        self.ok("add", "d=2m")
        self.ok("eta", "3", "5m")
        self.assertEqual([(s["n"], s["state"], s["est"]) for s in self.state()["steps"]],
                         [(2, "running", 60), (3, "running", 300), (4, "running", 120)])
        self.ok("drop", "2", "3", "4")
        self.assertEqual(self.ok(), "no list")

    def test_adding_to_a_finished_list_opens_it_again(self):
        self.ok("set", "a=1m")
        self.later(30)
        self.ok("done")
        self.later(600)
        self.ok("add", "b=1m after 1")
        self.assertEqual(self.states(), ["done", "running"])
        self.later(30)
        self.assertEqual(self.ok("done"), finished(2, "1m"))

    def test_the_verb_is_the_first_argument(self):
        for argv in (("--session", "x", "every", "5m", "--global"), ("--json", "set", "a=1m")):
            with self.subTest(argv=argv):
                self.fails(2, *argv)
        self.assertEqual(prefs.resolve(dict(self.env), str(self.proj))["todo_every"], 60)
        self.assertFalse((self.cfg / "claude-crew" / "prefs.log").exists())
        self.assertFalse(self.state_file.exists())

    def test_the_session_comes_from_the_option_else_the_environment_and_must_be_valid(self):
        self.ok("set", "a=1m", "--session", "other_2")
        self.assertTrue((self.cache / "todo" / "other_2.json").is_file())
        for session in ("../x", "-x", "a" * 129, ""):
            with self.subTest(session=session):
                self.assertEqual(self.run_todo("set", "a=1m", f"--session={session}")[0], 2)
        self.assertEqual(self.run_todo("set", "a=1m", CLAUDE_CODE_SESSION_ID="")[0], 2)
        self.ok("set", "a=1m", "--session", "a" * 128)

    def test_files_are_private(self):
        self.ok("set", "a=1m")
        self.assertEqual(self.state_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.state_file.parent.stat().st_mode & 0o777, 0o700)

    def test_parallel_commands_lose_no_finished_step(self):
        self.ok("set", *[f"s{n}=1m" for n in range(1, 13)])
        processes = [subprocess.Popen([sys.executable, "-I", str(SCRIPT), "done", str(n)], env=self.env,
                                      cwd=str(self.proj), stdout=subprocess.DEVNULL) for n in range(1, 13)]
        self.assertEqual([p.wait(timeout=WAIT_S) for p in processes], [0] * 12)
        self.assertEqual(self.states(), ["done"] * 12)

    def test_a_broken_state_file(self):
        self.ok("set", "a=1m")
        step = ('{"steps": [{"n": 1, "text": "%s", "est": 60, "state": "running", "after": %s, "spent": 0, "since": 0, '
                '"warned": false, "ended_at": 0}]}')
        for broken in ("{", "[]", '{"steps": [{"n": 1}]}', '{"every": "60"}', '{"shown": NaN}', "x" * 300000,
                       step % ("a\\u001b[2J", "[]"), step % ("a", '"1"'), step % ("a", '["1"]')):
            with self.subTest(broken=broken[:80]):
                self.state_file.write_text(broken)
                self.fails(1, "show")
                self.fails(1, "done")
                self.assertIsNone(self.hook("tick"))
                self.assertIsNone(self.hook("stop"))
                self.assertEqual(self.state_file.read_text(), broken)
        self.ok("set", "b=1m")
        self.assertEqual(self.state()["steps"][0]["text"], "b")

    def test_a_symlinked_state_file_is_refused(self):
        self.ok("set", "a=1m")
        target = self.root / "target.json"
        self.state_file.rename(target)
        self.state_file.symlink_to(target)
        before = target.read_text()
        self.fails(1, "show")
        self.fails(1, "done")
        self.fails(1, "set", "b=1m")
        self.assertIsNone(self.hook("tick"))
        self.assertIsNone(self.hook("prompt"))
        self.assertEqual(target.read_text(), before)

    def test_a_symlinked_state_folder_is_refused(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.cache.mkdir()
        (self.cache / "todo").symlink_to(elsewhere)
        self.fails(1, "set", "a=1m")
        self.assertIsNone(self.hook("prompt"))
        self.assertEqual(list(elsewhere.iterdir()), [])


class DependencyTests(Sandbox):
    def left(self) -> int:
        return json.loads(self.ok("--json"))["left_s"]

    def test_a_diamond_starts_in_order_and_takes_the_longest_path(self):
        self.ok("set", "a=1m", "b=2m after 1", "c=5m after 1", "d=1m after 2, 3")
        self.assertEqual(self.states(), ["running", "waiting", "waiting", "waiting"])
        self.assertEqual(self.left(), 7 * 60)
        self.ok("done", "1")
        self.assertEqual(self.states(), ["done", "running", "running", "waiting"])
        self.ok("done", "2")
        self.assertEqual(self.states(), ["done", "done", "running", "waiting"])
        self.ok("done", "3")
        self.assertEqual(self.states(), ["done", "done", "done", "running"])

    def test_the_whole_time_counts_only_the_rest_of_running_steps(self):
        self.ok("set", "a=10m", "b=2m", "c=3m after 2")
        self.assertEqual(self.left(), 600)
        self.later(8 * 60)
        self.assertEqual(self.left(), 180)
        self.later(10 * 60)
        self.assertEqual(self.left(), 180)

    def test_a_circle_or_a_missing_step_is_refused(self):
        for steps in (("a=1m after 1",), ("a=1m after 2", "b=1m after 1"),
                      ("a=1m after 3", "b=1m after 1", "c=1m after 2"), ("a=1m", "b=1m after 0"), ("a=1m", "b=1m after 5"),
                      ("a=1m", "b=1m after x"), ("a=1m", "b=1m after"), ("a=1m", "b=1m after ,"),
                      ("a=1m", "b=1m after one"), ("a=1m", "b=1m after 1 after 1"), ("a=1m", "b=1m before 1")):
            with self.subTest(steps=steps):
                self.fails(2, "set", *steps)
        self.assertFalse(self.state_file.exists())
        self.ok("set", "a=1m")
        self.fails(2, "add", "b=1m after 2")
        self.fails(2, "add", "b=1m after 9")
        self.assertEqual(self.states(), ["running"])

    def test_a_dropped_dependency_counts_as_met(self):
        for numbers in ("1,2", "1, 2", "1 2", "1 and 2", "2,1,1"):
            with self.subTest(numbers=numbers):
                self.ok("set", "a=1m", "b=1m after 1", f"c=1m after {numbers}")
                self.assertEqual(self.state()["steps"][2]["after"], [1, 2])
        self.ok("drop", "1")
        self.assertEqual(self.states(), ["running", "waiting"])
        self.assertEqual([s["after"] for s in self.state()["steps"]], [[], [2]])
        self.ok("drop", "2")
        self.assertEqual(self.states(), ["running"])
        self.fails(2, "add", "d=1m after 2")

    def test_after_stops_a_running_step_and_dash_starts_it_again_from_zero(self):
        self.ok("set", "a=3m", "b=3m")
        self.later(60)
        self.ok("after", "2", "1")
        second = self.state()["steps"][1]
        self.assertEqual((second["state"], second["spent"], second["since"], second["after"]), ("waiting", 0.0, None, [1]))
        self.assertEqual(self.left(), 300)
        self.ok("after", "2", "-")
        self.assertEqual(self.states(), ["running", "running"])
        self.assertEqual(self.left(), 180)

    def test_after_a_finished_step_keeps_it_running(self):
        self.ok("set", "a=1m", "b=1m", "c=1m")
        self.ok("done", "1")
        self.later(30)
        self.ok("after", "3", "1")
        self.assertEqual(self.states(), ["done", "running", "running"])
        self.assertEqual(self.state()["steps"][2]["since"], float(T0))
        self.ok("after", "3", "1", "2")
        self.assertEqual(self.state()["steps"][2]["after"], [1, 2])
        self.assertEqual(self.states(), ["done", "running", "waiting"])

    def reminder(self, *calls) -> str:
        return self.context(tool_calls=list(calls) or self.calls("Read"))

    def parallel_list(self, *steps) -> None:
        self.hook("prompt")
        self.ok("set", *(steps or ("a=30m", "b=30m")))

    def test_work_done_one_by_one_is_mentioned_once_per_prompt(self):
        self.parallel_list()
        for _ in range(3):
            self.assertIsNone(self.reminder())
        self.assertEqual(self.reminder(),
                         "Steps 1, 2 run at the same time, but the last 4 tool calls went one by one. Send independent "
                         "calls in one message, run slow commands in the background, or give a step to an agent; if the "
                         f"order is real, say so: {prefs.todo_command('')} after 2 1.")
        self.assertIsNone(self.reminder())
        self.hook("prompt")
        self.assertIn("one by one", self.reminder())

    def test_a_batch_of_two_calls_starts_the_count_again(self):
        self.parallel_list()
        for _ in range(3):
            self.reminder()
        self.assertIsNone(self.reminder(*self.calls("Read", "Read")))
        for _ in range(3):
            self.assertIsNone(self.reminder())
        self.assertIsNotNone(self.reminder())

    def test_no_reminder_when_work_was_handed_off(self):
        background = {"tool_name": "Bash", "tool_input": {"command": "x", "run_in_background": True}}
        for handed in ({"tool_name": "Agent"}, {"tool_name": "Task"}, background):
            with self.subTest(handed=handed):
                self.parallel_list()
                self.assertIsNone(self.reminder(handed))
                for _ in range(6):
                    self.assertIsNone(self.reminder())

    def test_a_foreground_bash_call_still_counts(self):
        self.parallel_list()
        call = {"tool_name": "Bash", "tool_input": {"command": "x", "run_in_background": False}}
        answers = [self.reminder(call) for _ in range(4)]
        self.assertEqual([bool(answer) for answer in answers], [False, False, False, True])

    def test_no_reminder_with_one_running_step(self):
        self.parallel_list(*chain("a=30m", "b=30m"))
        for _ in range(8):
            self.assertIsNone(self.reminder())


class InsertTests(Sandbox):
    """New work goes where it belongs: `add` with `after` and `before`; numbers go up along the list."""

    def setUp(self):
        super().setUp()
        self.ok("set", *chain("a=1m", "b=1m", "c=1m"))

    def texts(self) -> list:
        return [step["text"] for step in self.state()["steps"]]

    def order(self) -> list:
        return [step["n"] for step in self.state()["steps"]]

    def waits(self) -> list:
        return [step["after"] for step in self.state()["steps"]]

    def refused(self, *argv) -> str:
        before = self.state_file.read_text()
        error = self.fails(2, *argv)
        self.assertEqual(self.state_file.read_text(), before)
        return error

    def test_a_step_put_in_the_middle_takes_its_place_and_the_later_ones_move_up(self):
        self.ok("add", "x=2m before 3")
        self.assertEqual((self.texts(), self.order()), (["a", "b", "x", "c"], [1, 2, 3, 4]))
        self.assertEqual(self.states(), ["running", "waiting", "running", "waiting"])
        self.assertEqual(self.waits(), [[], [1], [], [2, 3]])

    def test_before_a_running_step_puts_it_back_to_waiting_from_zero(self):
        self.later(30)
        self.ok("add", "x=2m before 1")
        self.assertEqual((self.texts(), self.order()), (["x", "a", "b", "c"], [1, 2, 3, 4]))
        self.assertEqual(self.states(), ["running", "waiting", "waiting", "waiting"])
        moved = self.state()["steps"][1]
        self.assertEqual((moved["spent"], moved["since"], moved["after"]), (0.0, None, [1]))

    def test_before_a_finished_step_is_refused(self):
        self.ok("done")
        self.assertIn("step 1 is finished", self.refused("add", "x=1m before 1"))

    def test_after_and_before_together_in_either_order(self):
        for clauses in ("after 1 before 3", "before 3 after 1"):
            with self.subTest(clauses=clauses):
                self.ok("set", *chain("a=1m", "b=1m", "c=1m"))
                self.ok("add", f"x=1m {clauses}")
                self.assertEqual((self.texts(), self.waits()), (["a", "b", "x", "c"], [[], [1], [1], [2, 3]]))

    def test_without_before_behind_what_it_waits_for_and_with_neither_behind_what_runs(self):
        self.ok("add", "x=1m after 2")
        self.assertEqual((self.texts(), self.order()), (["a", "b", "x", "c"], [1, 2, 3, 4]))
        self.ok("add", "y=1m")
        self.assertEqual((self.texts(), self.order()), (["a", "y", "b", "x", "c"], [1, 2, 3, 4, 5]))
        self.assertEqual((self.waits(), self.states()[1]), ([[], [], [1], [3], [3]], "running"))

    def test_steps_of_one_call_may_name_the_numbers_seen_before_it(self):
        self.ok("add", "x=1m before 2", "y=1m before 2")
        self.assertEqual((self.texts(), self.order()), (["a", "x", "y", "b", "c"], [1, 2, 3, 4, 5]))
        self.assertEqual(self.waits()[3], [1, 2, 3])

    def test_a_step_that_stood_before_what_it_waits_for_moves_behind_it_and_is_renumbered(self):
        self.ok("set", "a=1m", "b=1m", "c=1m", "d=1m after 1")
        out = self.ok("after", "1", "3")
        self.assertEqual((self.texts(), self.order()), (["b", "c", "a", "d"], [1, 2, 3, 4]))
        self.assertEqual(self.waits(), [[], [], [2], [3]])
        self.assertIn(f"\n3 {WAIT} a\n", out)

    def test_set_may_wait_for_a_later_step_and_then_prints_the_numbers(self):
        out = self.ok("set", "test=1m after 2", "build=2m")
        self.assertEqual((self.texts(), self.order(), self.waits()), (["build", "test"], [1, 2], [[], [1]]))
        self.assertEqual(out.split("\n")[1:], [f"1 {RUN} build", f"2 {WAIT} test"])
        self.assertNotIn("\n", self.ok("set", "a=1m", "b=1m after 1"))

    def test_a_circle_of_two_or_three_is_refused_and_named(self):
        self.assertIn("steps 2, 4 would wait", self.refused("add", "x=1m after 2 before 2"))
        self.assertIn("steps 2, 3, 4 would wait", self.refused("add", "x=1m after 3 before 2"))
        self.assertIn("circle", self.refused("after", "1", "2"))
        self.assertIn("circle", self.refused("after", "1", "3"))

    def test_an_unknown_number_is_refused(self):
        for argv in (("add", "x=1m before 9"), ("add", "x=1m after 9"), ("add", "x=1m before"), ("after", "9", "1")):
            with self.subTest(argv=argv):
                self.refused(*argv)

    def test_add_prints_the_list_and_drop_leaves_a_gap(self):
        self.assertEqual(self.ok("add", "x=2m before 3").split("\n"),
                         [head(0, 4, left("~3m", "14:03")), f"1 {RUN} a", f"2 {WAIT} b", f"3 {RUN} x", f"4 {WAIT} c"])
        self.ok("drop", "3")
        self.assertEqual(self.order(), [1, 2, 4])
        self.ok("add", "y=1m")
        self.assertEqual((self.texts(), self.order()), (["a", "y", "b", "c"], [1, 2, 4, 5]))

    def test_done_with_the_old_number_of_a_step_that_now_waits_is_refused_and_lists_the_steps(self):
        self.ok("add", "x=1m after 1 before 2")  # b was 2; x is 2 now and waits
        for numbers in (("2",), ("1", "4")):
            with self.subTest(numbers=numbers):
                before = self.state_file.read_text()
                code, out, error = self.run_todo("done", *numbers)
                self.assertEqual((code, error.count("\n")), (2, 1), error)
                self.assertIn("still waiting", error)
                self.assertIn(f"1 {RUN} a\n2 {WAIT} x\n3 {WAIT} b", out)
                self.assertEqual(self.state_file.read_text(), before)

    def test_done_takes_steps_that_start_each_other_in_any_order(self):
        for numbers in (("1", "2", "3"), ("3", "2", "1"), ("2", "1", "1")):
            with self.subTest(numbers=numbers):
                self.ok("set", *chain("a=1m", "b=1m", "c=1m"))
                self.ok("done", *numbers)
                self.assertEqual(self.states().count("done"), len(set(numbers)))

    def test_order_and_times_are_the_same_in_both_views(self):
        self.ok("add", "x=5m after 1 before 3")
        self.assertEqual(self.ok().split("\n"), [
            head(0, 4, left("~7m", "14:07")), f"{RUN} a         ~1m  14:01", f"{WAIT} b         ~1m  14:02",
            f"{WAIT} x, c (2)  ~6m  14:07"])
        self.assertEqual([line.split()[1] for line in self.ok("show", "--all").split("\n")[1:]], ["a", "b", "x", "c"])
        self.ok("view", "table", "--local")
        self.assertEqual(self.ok().split("\n")[2:], [
            f"| 1 | a | ~1m/1m | 14:01 | {RUN} |",
            f"| 2 | b | ~1m/1m | 14:02 | {WAIT} |",
            f"| 3-4 | x, c (2) | ~6m/6m | 14:07 | {WAIT} |",
            f"| | **{RUN} 1 \u00b7 {WAIT} 3 \u00b7 0%** | **~7m/7m** | **14:07** | {RUN} |"])
        self.assertEqual(len(self.ok("show", "--all").split("\n")), 2 + 4 + 1)

    def test_a_full_list_takes_no_more(self):
        self.ok("set", *[f"s{n}=1m after {n + 1}" for n in range(1, 20)], "s20=1m")
        self.assertEqual((self.texts()[0], self.order(), self.states().count("running")), ("s20", list(range(1, 21)), 1))
        self.assertIn("at most 20", self.refused("add", "x=1m"))
        self.ok("drop", "5")
        self.ok("add", "x=1m before 4")
        self.assertEqual((len(self.order()), self.order() == sorted(set(self.order()))), (20, True))

    def test_the_prompt_line_tells_where_new_work_goes(self):
        line = self.context("prompt")
        self.assertIn("If this message adds, changes, or cancels work, update the list now", line)
        self.assertIn(f'{prefs.todo_command("")} add "text=3m after 2 before 4"', line)
        self.assertNotIn("\n", line)


class TableTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.ok("view", "table", "--global")

    def rows_json(self, *argv, **env) -> dict:
        return json.loads(self.ok("rows", "--json", *argv, **env))

    def table_lines(self, *argv, **env) -> list:
        """The step rows of the Markdown table `rows` gives the band, without the summary."""
        return self.rows_json(*argv, **env)["text"].split("\n")[2:-1]

    def summary(self) -> str:
        return self.ok().split("\n")[-1]

    def names(self, lines: list) -> list:
        """(number, step, status) per row."""
        return [tuple(line.split(" | ")[index].strip("| ") for index in (0, 1, 4)) for line in lines]

    def mixed(self) -> None:
        """One step done, two running, two waiting at 12:21."""
        self.clock = float(calendar.timegm((2027, 1, 1, 12, 20, 0)))
        self.ok("set", "Spec=1m", "Module todo.py=4m after 1", "Setting=5m after 1", "Tests=6m after 2",
                "Release=9m after 4")
        self.later(60)
        self.ok("done", "1")

    def test_show_is_a_markdown_table_with_a_summary_and_no_text_above(self):
        self.mixed()
        self.assertEqual(self.ok(), "\n".join([
            TABLE_HEAD,
            f"| 1 | Spec | 0m/1m | 12:21 | {DONE} |",
            f"| 2 | Module todo.py | ~4m/4m | 12:25 | {RUN} |",
            f"| 3 | Setting | ~5m/5m | 12:26 | {RUN} |",
            f"| 4 | Tests | ~6m/6m | 12:31 | {WAIT} |",
            f"| 5 | Release | ~9m/9m | 12:40 | {WAIT} |",
            f"| | **{DONE} 1 \u00b7 {RUN} 2 \u00b7 {WAIT} 2 \u00b7 20%** | **~19m/20m** | **12:40** | {RUN} |",
        ]))
        answer = self.rows_json()
        self.assertEqual((answer["view"], answer["text"]), ("table", self.ok()))
        self.assertEqual(self.ok("rows"), self.ok())

    def test_the_chat_block_and_the_status_line_draw_a_full_grid(self):
        self.mixed()
        grid = self.message().split("\n")
        self.assertEqual(grid[0][0] + grid[-1][0], "\u250c\u2514")
        self.assertEqual(len(grid), 3 + 2 * 6)
        self.assertEqual(len({core.text_width(line) for line in grid}), 1)
        self.assertEqual(self.rows(), grid)
        coloured = self.rows(colour=True)[3::2]
        self.assertEqual([line[:4] for line in coloured if line.startswith("\x1b")],
                         [core.BOLD, core.BOLD, core.DIM, core.DIM, core.BOLD])
        self.assertTrue(coloured[0].startswith("\u2502"))

    def test_column_names_in_another_script_keep_the_grid_straight(self):
        for names in ("\u0428\u0430\u0433,\u041e\u0441\u0442\u0430\u043b\u043e\u0441\u044c,\u041a\u043e\u043d\u0435\u0446,"
                      "\u0421\u0442\u0430\u0442\u0443\u0441", "\u30b9\u30c6\u30c3\u30d7,\u6b8b\u308a,\u7d42\u4e86\u6642\u523b,\u72b6\u614b"):
            with self.subTest(names=names):
                self.ok("set", "--head", names, "\u65e5\u672c\u8a9e\u306e\u4f5c\u696d=1m", "\u0440\u0430\u0431\u043e\u0442\u0430=2m")
                self.assertEqual(self.ok().split("\n")[0], "| # | " + " | ".join(names.split(",")) + " |")
                for width in (50, 120):
                    grid = self.rows(width)
                    self.assertEqual(len({core.text_width(line) for line in grid}), 1, grid)
                    self.assertTrue(all(name in grid[1] for name in names.split(",")))

    def test_the_names_are_kept_for_later_lists_and_head_changes_the_open_one(self):
        self.ok("set", "--head=Langkah,Sisa,Selesai,Status", "a=1m")
        stored = self.cache / "todo" / "head.json"
        self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
        self.ok("set", "b=1m")
        self.assertTrue(self.ok().startswith("| # | Langkah | Sisa | Selesai | Status |\n"))
        self.assertIn("0/1", self.ok("head", "Step, Left, End ,Status"))
        self.assertTrue(self.ok().startswith("| # | Step | Left | End | Status |\n"))
        self.assertEqual(json.loads(stored.read_text()), ["Step", "Left", "End", "Status"])

    def test_the_names_are_four_of_one_to_twenty_characters(self):
        bad = ("a,b,c", "a,b,c,d,e", "a,,c,d", "a,b,c,\x1b[31m", "a,b,c," + "x" * 21, "")
        for names in bad:
            with self.subTest(names=names):
                self.fails(2, "set", "--head", names, "a=1m")
                self.fails(2, "head", names)
        self.assertFalse(self.state_file.exists())
        self.assertFalse((self.cache / "todo" / "head.json").exists())
        self.fails(2, "head")
        self.fails(2, "add", "--head", "a,b,c,d", "x=1m")
        self.ok("set", "--head", "a,b,c," + "x" * 20, "a=1m")
        self.assertIn("x" * 20, self.ok())

    def test_a_missing_broken_or_linked_head_file_gives_empty_names(self):
        stored = self.cache / "todo" / "head.json"
        self.ok("set", "a=1m")
        self.assertTrue(self.ok().startswith(TABLE_HEAD))
        for content in ("{", '["a","b","c"]', '["a","b","c",""]', '["a","b","c",4]', '"abcd"'):
            with self.subTest(content=content):
                stored.write_text(content)
                self.ok("set", "a=1m")
                self.assertTrue(self.ok().startswith(TABLE_HEAD))
        target = self.root / "names.json"
        target.write_text('["a","b","c","d"]')
        stored.unlink()
        stored.symlink_to(target)
        self.ok("set", "a=1m")
        self.assertTrue(self.ok().startswith(TABLE_HEAD))
        code, _, error = self.run_todo("set", "--head", "w,x,y,z", "a=1m")
        self.assertEqual(code, 1)
        self.assertIn("head.json", error)
        self.assertTrue(self.ok().startswith("| # | w | x | y | z |"))
        self.assertEqual(target.read_text(), '["a","b","c","d"]')

    def test_the_names_are_never_pruned_and_no_session_may_take_their_file(self):
        self.ok("set", "--head", "a,b,c,d", "a=1m")
        stored = self.cache / "todo" / "head.json"
        os.utime(stored, (0, 0))
        self.hook("prompt")
        self.assertTrue(stored.exists())
        for session in ("head", "history"):
            self.fails(2, "set", "a=1m", "--session", session)

    def test_one_and_ten_and_eleven_and_twenty_steps(self):
        for total in (1, 10, 11, 20):
            with self.subTest(total=total):
                self.ok("set", *[f"s{n}=1m" for n in range(1, total + 1)])
                self.assertEqual(len(self.table_lines()), total)
                self.assertEqual(len(self.ok().split("\n")), total + 3)
                self.assertEqual(len(self.message().split("\n")), 3 + 2 * (total + 1))
                self.assertEqual(len(self.rows()), 3 + 2 * (min(total, core.LINE_TABLE_ROWS) + 1))

    def test_finished_steps_that_are_neighbours_share_one_row(self):
        for done, row in ((1, f"| 1 | s1 | 0m/1m | 14:00 | {DONE} |"), (2, f"| 1-2 | s1, s2 (2) | 0m/2m | 14:00 | {DONE} |"),
                          (6, f"| 1-6 | s1, s2, s3, s4, s5, s6 (6) | 0m/6m | 14:00 | {DONE} |")):
            with self.subTest(done=done):
                self.ok("set", *[f"s{n}=1m" for n in range(1, done + 2)])
                self.ok("done", *[str(n) for n in range(1, done + 1)])
                self.assertEqual(self.table_lines()[0], row)
                self.assertEqual(len(self.table_lines()), 2)

    def test_the_next_waiting_step_is_alone_and_the_later_ones_share_a_row(self):
        cases = {0: [], 1: [("2", "w1", WAIT)], 2: [("2", "w1", WAIT), ("3", "w2", WAIT)],
                 3: [("2", "w1", WAIT), ("3-4", "w2, w3 (2)", WAIT)]}
        for waiting, rows in cases.items():
            with self.subTest(waiting=waiting):
                self.ok("set", "r=1m", *[f"w{n}=1m after 1" for n in range(1, waiting + 1)])
                self.assertEqual(self.names(self.table_lines()), [("1", "r", RUN), *rows])
        self.assertIn("| ~2m/2m | 14:02 |", self.table_lines()[-1])

    def test_only_neighbours_group_so_the_order_is_kept(self):
        self.ok("set", "a=1m", "b=1m", "c=1m", "d=1m after 2")
        self.ok("done", "1", "3")
        self.assertEqual(self.names(self.table_lines()),
                         [("1", "a", DONE), ("2", "b", RUN), ("3", "c", DONE), ("4", "d", WAIT)])
        self.ok("view", "band", "--local")
        self.assertEqual([line.split()[:2] for line in self.ok().split("\n")[1:]],
                         [[DONE, "a"], [RUN, "b"], [DONE, "c"], [WAIT, "d"]])

    def test_a_group_name_is_as_wide_as_the_widest_single_step_at_least_thirty(self):
        for single, width in (("r", 30), ("r" * 40, 40)):
            with self.subTest(width=width):
                self.ok("set", "\u4e2d\u6587" * 20 + "=1m", "y" * 50 + "=1m", single + "=1m")
                self.ok("done", "1", "2")
                name = self.table_lines()[0].split(" | ")[1]
                self.assertTrue(name.endswith("\u2026 (2)"), name)
                self.assertLessEqual(core.text_width(name), width + 4)
                self.assertGreaterEqual(core.text_width(name), width + 3)

    def test_show_all_gives_every_step_its_own_row(self):
        self.ok("set", "a=1m", "b=1m", "c=1m after 1", "d=1m after 1", "e=1m after 1")
        self.ok("done", "1", "2")
        self.assertEqual(len(self.table_lines()), 4)
        every = self.ok("show", "--all").split("\n")[2:-1]
        self.assertEqual([row[1] for row in self.names(every)], ["a", "b", "c", "d", "e"])
        self.assertEqual(self.ok("--all"), self.ok("show", "--all"))

    def test_rows_that_do_not_fit_the_place_join_and_then_go_finished_first(self):
        self.ok("set", *[f"s{n}=1m" for n in range(1, 4)], *[f"w{n}=1m after 3" for n in range(1, 9)])
        self.ok("done", "1", "2")
        cases = {13: [("1-2", "s1, s2 (2)"), ("3", "s3"), ("4", "w1"), ("5-11", None)],
                 11: [("1-2", "s1, s2 (2)"), ("3", "s3"), ("4-11", None)],
                 9: [("3", "s3"), ("4-11", None)], 7: [("3", "s3")], 5: [], 1: []}
        for lines, rows in cases.items():
            with self.subTest(lines=lines):
                shown = self.names(self.table_lines("--max-rows", str(lines)))
                self.assertEqual([number for number, _, _ in shown], [number for number, _ in rows])
                self.assertTrue(all(name in (None, shown[i][1]) for i, (_, name) in enumerate(rows)))
                text = self.rows_json("--max-rows", str(lines))["text"]
                self.assertTrue(text.split("\n")[-1].startswith("| | **"), text)
                if lines >= 5:
                    self.assertLessEqual(2 * (len(text.split("\n")) - 2) + 3, lines)
        self.assertEqual(len(self.table_lines("--max-rows=x")), 4)
        self.assertEqual(len(self.table_lines("--max-rows")), 4)

    def test_running_steps_that_end_first_join_when_there_are_too_many(self):
        self.ok("set", "a=9m", "b=1m", "c=2m", "d=8m")
        self.assertEqual(self.table_lines("--max-rows", "11"), [
            f"| 1 | a | ~9m/9m | 14:09 | {RUN} |", f"| 2-3 | b, c (2) | ~3m/3m | 14:02 | {RUN} |",
            f"| 4 | d | ~8m/8m | 14:08 | {RUN} |"])
        self.assertEqual(self.names(self.table_lines("--max-rows", "7")), [("1-4", "a, b, c, d (4)", RUN)])

    def test_summary_when_nothing_has_started(self):
        self.ok("set", "a=1m", "b=1m")
        data = self.state()
        for step in data["steps"]:
            step.update(state="waiting", since=None)
        self.state_file.write_text(json.dumps(data))
        self.assertTrue(self.summary().endswith(f"| {WAIT} |"))
        self.assertIn(f"**{WAIT} 2 \u00b7 0%**", self.summary())

    def test_over_the_estimate_and_paused(self):
        self.ok("set", "slow=3m", "rest=4m after 1")
        self.later(5 * 60)
        self.assertEqual(self.ok().split("\n")[2:], [
            f"| 1 | slow | +2m/3m | | {RUN} |", f"| 2 | rest | ~4m/4m | 14:09 | {WAIT} |",
            f"| | **{RUN} 1 \u00b7 {WAIT} 1 \u00b7 0%** | **~4m/9m** | **14:09** | {RUN} |"])
        self.hook("stop")
        self.assertEqual(self.ok().split("\n")[2:], [
            f"| 1 | slow | +2m/3m | | {PAUSE} |", f"| 2 | rest | ~4m/4m | | {WAIT} |",
            f"| | **{PAUSE} 1 \u00b7 {WAIT} 1 \u00b7 0%** | **~4m/9m** | | {PAUSE} |"])

    def test_all_finished_is_the_group_row_and_the_summary(self):
        self.ok("set", *chain("a=1m", "b=1m"))
        self.later(7 * 60)
        self.ok("done")
        self.later(7 * 60)
        self.ok("done")
        self.assertEqual(self.ok().split("\n")[2:], [
            f"| 1-2 | a, b (2) | 0m/2m | 14:14 | {DONE} |",
            f"| | **{DONE} 2 \u00b7 100%** | **0m/14m** | **14:14** | {DONE} |"])

    def test_the_history_correction_is_in_both_times(self):
        folder = self.cache / "todo"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "history.json").write_text(json.dumps([[100, 150]] * 5))
        self.ok("set", "a=1m")
        self.assertIn("| ~2m/2m |", self.table_lines()[0])

    def test_a_narrow_place_gives_the_band_view(self):
        self.mixed()
        self.assertEqual(self.rows_json(COLUMNS="49")["view"], "band")
        self.assertEqual(self.rows_json(COLUMNS="49")["text"], "\n".join(self.rows(49)))
        self.assertEqual(self.rows_json(COLUMNS="50")["view"], "table")
        self.assertNotIn("|", self.ok(COLUMNS="49"))

    def test_wide_characters_and_long_names_are_cut_to_fit_and_pipes_escaped(self):
        self.ok("set", "\u4e2d\u6587" * 40 + "=1m", "a|b \\ c=1m")
        for width in (50, 80, 120):
            with self.subTest(width=width):
                grid = self.rows(width)
                self.assertTrue(all(core.text_width(line) <= width for line in grid), grid)
                self.assertIn("\u2026", grid[3])
        self.assertIn("| a\\|b \\\\ c |", self.ok())
        self.assertIn(" a|b \\ c ", "\n".join(self.rows()))

    def test_markup_in_step_and_column_names_is_escaped(self):
        self.ok("set", "--head", "[a](u),<b>,*c*,`d`", "[here](http://x) <img> **b** _i_ `c`=1m")
        head_line, _, row, _ = self.ok().split("\n")
        self.assertEqual(head_line, "| # | \\[a\\](u) | \\<b\\> | \\*c\\* | \\`d\\` |")
        self.assertIn("| \\[here\\](http://x) \\<img\\> \\*\\*b\\*\\* \\_i\\_ \\`c\\` |", row)
        self.assertIn("[here](http://x)", "\n".join(self.rows()))

    def test_view_applies_to_the_running_session_at_once(self):
        self.mixed()
        self.assertEqual(self.ok("view", "band", "--local"), "Progress view: band, for this project.")
        self.assertEqual(self.state()["view"], "band")
        self.assertNotIn("|", self.ok())
        self.assertEqual(self.rows_json()["view"], "band")
        self.assertEqual(self.ok("view"), "Progress view: band (this project)")
        self.assertIn("This project still uses its own setting: band.", self.ok("view", "table", "--global"))
        self.assertEqual(json.loads(self.ok("view", "--json")), {"value": "band", "source": "local"})
        self.ok("view", "table", "--local")
        self.assertIn(TABLE_HEAD, self.ok())

    def test_view_takes_band_or_table_and_a_scope(self):
        for argv in (("view", "grid", "--global"), ("view", "Table", "--global"), ("view", "table"),
                     ("view", "table", "--local", "--global"), ("view", "--global"), ("view", "band", "table")):
            with self.subTest(argv=argv):
                self.fails(2, *argv)


class DisplayTests(Sandbox):
    def test_the_band_view_groups_finished_and_later_waiting_steps(self):
        self.example()
        self.assertEqual(self.ok().split("\n"), [
            head(3, 8, left("~23m", "12:31")),
            f"{DONE} Spesifikasi, Skill + docs, Ris\u2026 (3)",
            f"{RUN} {'Modul todo.py + tes':35}   ~4m  12:12",
            f"{RUN} {'Setting, guard, installer + tes':35}   ~4m  12:12",
            f"{WAIT} {'Gabung + tes terkait':35}   ~5m  12:17",
            f"{WAIT} {'Perbaikan + rilis, Catat (2)':35}  ~14m  12:31",
        ])
        self.assertEqual(self.rows(), self.ok().split("\n"))
        self.assertEqual(len(self.ok("show", "--all").split("\n")), 1 + 8)

    def test_colours_only_in_the_status_line(self):
        self.example()
        rows = self.rows(colour=True)
        self.assertEqual(rows[:2], self.rows()[:2])
        self.assertTrue(rows[2].startswith(core.BOLD + RUN) and rows[2].endswith(core.PLAIN))
        self.assertTrue(rows[4].startswith(core.DIM + WAIT) and rows[4].endswith(core.PLAIN))
        self.assertNotIn("\x1b", self.ok() + "".join(self.rows()))

    def test_the_band_view_has_at_most_six_rows_and_keeps_the_order(self):
        self.ok("set", *[f"s{n}={10 - n}m" for n in range(1, 9)])
        lines = self.ok().split("\n")
        self.assertEqual(len(lines), 6)
        self.assertEqual([line.split("  ")[0].split(" ", 1)[1] for line in lines[1:]],
                         ["s1", "s2", "s3", "s4", "s5, s6, s7, s8 (4)"])
        answer = json.loads(self.ok("rows", "--json", "--max-rows", "3"))
        self.assertEqual((answer["view"], len(answer["text"].split("\n"))), ("band", 3))

    def test_a_step_over_its_estimate_shows_by_how_much_and_no_end(self):
        self.ok("set", "slow=3m", "rest=4m after 1")
        self.later(5 * 60)
        self.assertEqual(self.ok(), head(0, 2, left("~4m", "14:09")) + f"\n{RUN} slow  +2m\n{WAIT} rest  ~4m  14:09")

    def test_paused_time_is_not_counted_and_no_clock_time_is_shown(self):
        self.ok("set", "a=3m", "b=4m after 1")
        self.hook("prompt")
        self.later(60)
        self.assertIsNone(self.hook("stop"))
        self.later(3600)
        self.assertEqual(self.ok(), head(0, 2, PAUSE) + f"\n{PAUSE} a  ~2m\n{WAIT} b  ~4m")
        self.assertEqual(self.rows(), self.ok().split("\n"))
        self.hook("prompt")
        self.later(60)
        self.assertIn(f"{RUN} a  ~1m  15:03", self.ok())

    def test_a_tool_batch_after_a_stop_runs_the_clock_again(self):
        self.ok("set", "a=3m")
        self.hook("stop")
        self.later(600)
        self.hook("tick")
        self.later(60)
        self.assertIn("~2m", self.ok())

    def test_the_finished_list_shows_the_count_and_the_active_time_only(self):
        self.ok("set", *chain("a=1m", "b=1m"))
        self.later(7 * 60)
        self.ok("done")
        self.hook("stop")
        self.later(3600)
        self.hook("prompt")
        self.later(7 * 60)
        self.assertEqual(self.ok("done"), finished(2, "14m"))
        self.assertEqual(self.ok(), finished(2, "14m"))
        self.assertEqual(self.rows(), [finished(2, "14m")])

    def test_the_percentage_rounds_down_and_row_one_has_no_word(self):
        for total, done, percent in ((8, 0, 0), (8, 3, 37), (20, 1, 5), (20, 19, 95), (3, 2, 66)):
            with self.subTest(total=total, done=done):
                self.ok("set", *[f"s{n}=1m" for n in range(total)])
                if done:
                    self.ok("done", *[str(n) for n in range(1, done + 1)])
                out = self.ok().split("\n")[0]
                self.assertEqual(out, f"{done}/{total} \u00b7 {percent}% \u00b7 ~1m \u2192 14:01")

    def test_end_time_on_another_day_and_in_another_year(self):
        for start, expected in (((2027, 1, 1, 23, 59, 0), "00:02 +1d"), ((2026, 12, 31, 23, 59, 0), "00:02 +1d"),
                                ((2027, 1, 1, 23, 56, 0), "23:59")):
            with self.subTest(start=start):
                self.clock = float(calendar.timegm(start))
                self.assertTrue(self.ok("set", "a=3m").endswith("\u2192 " + expected))
        self.assertTrue(self.ok("set", *chain("a=24h", "b=24h")).endswith("+2d"))

    def test_the_clock_is_local_time(self):
        self.zone("Asia/Jakarta")
        self.assertTrue(self.ok("set", "a=3m").endswith("\u2192 21:03"))

    def test_durations(self):
        cases = {0: "0s", 45: "45s", 59: "59s", 60: "1m", 3599: "59m", 3600: "1h 00m", 3900: "1h 05m"}
        self.assertEqual({s: core.duration(s) for s in cases}, cases)
        self.assertEqual([core.about(s) for s in (59, 89, 90, 3599)], ["~59s", "~1m", "~2m", "~1h 00m"])

    def test_cut_at_the_limit_and_one_either_side(self):
        self.assertEqual([core.cut("abcdef", n) for n in (7, 6, 5)], ["abcdef", "abcdef", "abcd\u2026"])
        wide = "\u4e2d\u6587\u5b57"
        self.assertEqual([core.cut(wide, n) for n in (7, 6, 5, 4)], [wide, wide, "\u4e2d\u6587\u2026", "\u4e2d\u2026"])
        self.assertEqual(core.text_width("e\u0301\u200d" + wide), 7)
        self.assertEqual({core.text_width(mark) for mark in (DONE, RUN, WAIT, PAUSE)}, {2})

    def test_every_row_fits_the_width_and_keeps_its_numbers(self):
        long = "\u4e2d\u6587 a rather long step name number"
        self.ok("set", *[f"{long} {n}=1h" for n in range(1, 7)], *[f"{long} {n}=1h after 5,6" for n in range(7, 13)])
        self.ok("done", "1", "2", "3", "4")
        for width in (40, 60, 80, 120):  # row 1 and the time columns are never cut
            with self.subTest(width=width):
                lines = self.ok(COLUMNS=str(width)).split("\n") + self.rows(width)
                self.assertTrue(all(core.text_width(line) <= width for line in lines), lines)
                self.assertTrue(any(line.endswith("~1h 00m  15:00") for line in lines), lines)
                self.assertTrue(any(" (5)" in line and line.endswith("~5h 00m  16:00") for line in lines), lines)
        self.assertIn("\u2026", "".join(self.rows(40)))

    def test_columns_default_to_120(self):
        self.assertEqual([core.columns({"COLUMNS": v}) for v in ("80", "", "0", "x", "-5")], [80, 120, 120, 120, 120])

    def test_json_has_every_step_with_its_time_left_and_end(self):
        self.example()
        data = json.loads(self.ok("--json"))
        self.assertEqual((data["done"], data["total"], data["left_s"], data["ends_at"]),
                         (3, 8, 1380, "2027-01-01T12:31:00Z"))
        self.assertEqual([(s["left_s"], s["ends_at"][11:16]) for s in data["steps"][3:]],
                         [(240, "12:12"), (240, "12:12"), (300, "12:17"), (360, "12:23"), (480, "12:31")])
        self.assertEqual([s["after"] for s in data["steps"][5:]], [[4, 5], [6], [7]])
        self.assertEqual((data["steps"][0]["left_s"], data["steps"][0]["ends_at"]), (0, "2027-01-01T12:04:00Z"))

    def test_json_over_the_estimate_and_paused(self):
        self.ok("set", "slow=1m", "rest=2m after 1")
        self.later(90)
        data = json.loads(self.ok("--json"))
        first = data["steps"][0]
        self.assertEqual((first["left_s"], first["over_s"], first["ends_at"]), (0, 30, None))
        self.assertEqual((data["left_s"], data["ends_at"]), (120, "2027-01-01T14:03:30Z"))
        self.hook("stop")
        data = json.loads(self.ok("--json"))
        self.assertEqual((data["paused"], data["ends_at"], data["left_s"]), (True, None, 120))
        self.assertEqual({s["ends_at"] for s in data["steps"]}, {None})


class EstimateTests(Sandbox):
    def history(self, *ratios):
        folder = self.cache / "todo"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "history.json").write_text(json.dumps([[100, round(100 * r)] for r in ratios]))
        return self.ok("set", "a=10m")

    def test_the_factor_needs_five_samples(self):
        self.assertIn("~10m", self.history(2, 2, 2, 2))
        self.assertIn("~20m", self.history(2, 2, 2, 2, 2))

    def test_the_factor_is_the_median_and_is_clamped_at_both_ends(self):
        self.assertIn("~15m", self.history(1, 1.5, 1.5, 9, 9, 1))
        self.assertIn("~40m", self.history(9, 9, 9, 9, 9))
        self.assertIn("~3m", self.history(0.01, 0.01, 0.01, 0.01, 0.01))
        self.assertEqual(core.factor([[100, 1]] * 5), 0.25)
        self.assertEqual(core.factor([[100, 900]] * 5), 4.0)

    def test_finished_steps_are_recorded_as_numbers_only_and_at_most_twenty(self):
        self.ok("set", *chain(*[f"secret name {n}=1m" for n in range(20)]))
        for _ in range(20):
            self.later(30)
            self.ok("done")
        self.ok("set", "x=1m", "y=1m")
        self.later(45)
        self.ok("done", "1")
        pairs = json.loads((self.cache / "todo" / "history.json").read_text())
        self.assertEqual((len(pairs), pairs[-1]), (20, [60, 45]))

    def test_a_step_open_while_the_turn_was_over_is_not_learned_from(self):
        self.ok("set", "server=1m", "b=1m after 1")
        self.hook("stop", background_tasks=BACKGROUND_RUNNING)
        self.later(3600)
        self.ok("done", "1")
        self.assertFalse((self.cache / "todo" / "history.json").exists())
        self.later(30)
        self.ok("done", "2")
        self.assertEqual(json.loads((self.cache / "todo" / "history.json").read_text()), [[60, 30]])

    def test_a_step_that_ran_under_a_second_is_not_recorded(self):
        self.ok("set", *chain("a=1m", "b=1m", "c=1m"))
        self.ok("done", "1", "2", "3")
        self.assertFalse((self.cache / "todo" / "history.json").exists())

    def test_a_broken_history_counts_as_none(self):
        (self.cache / "todo").mkdir(parents=True)
        (self.cache / "todo" / "history.json").write_text("{")
        self.assertIn("~10m", self.ok("set", "a=10m"))
        self.later(60)
        self.ok("done")
        self.assertEqual(json.loads((self.cache / "todo" / "history.json").read_text()), [[600, 60]])


class HookTests(Sandbox):
    def test_a_new_list_is_shown_at_once_then_once_per_interval(self):
        self.ok("note", "off", "--global")
        self.hook("prompt")
        self.ok("set", "a=30m")
        self.assertEqual(self.message(), head(0, 1, left("~30m", "14:30")) + f"\n{RUN} a  ~30m  14:30")
        self.assertIsNone(self.hook("tick"))
        self.later(59)
        self.assertIsNone(self.hook("tick"))
        self.later(1)
        self.assertIn("~29m", self.message())
        self.assertIsNone(self.hook("tick"))
        self.later(61)
        self.assertIsNotNone(self.message())

    def test_a_replaced_list_and_a_finished_list_are_shown_at_once(self):
        self.ok("note", "off", "--global")
        self.hook("prompt")
        self.ok("set", "a=1m")
        self.message()
        self.ok("set", "b=1m")
        self.assertIn("b", self.message())
        self.later(5)
        self.ok("done")
        self.assertEqual(self.message(), finished(1, "5s"))
        self.later(600)
        self.assertIsNone(self.hook("tick"))

    def test_the_next_prompt_removes_a_finished_list_and_never_an_open_one(self):
        self.ok("set", "a=1m", "b=1m")
        self.hook("prompt")
        self.assertEqual(len(self.state()["steps"]), 2)
        self.ok("done", "1", "2")
        self.hook("prompt")
        self.assertEqual(self.state()["steps"], [])
        self.assertEqual(self.ok(), "no list")

    def test_the_prompt_line_names_the_command_and_the_open_list(self):
        line = self.context("prompt")
        self.assertIn(f'`{prefs.todo_command("")} set "step=3m" "step=5m after 1" ...`', line)
        self.assertNotIn("\n", line)
        self.ok("set", "Write it=3m", "b=1m")
        line = self.context("prompt")
        self.assertIn('open list 0/2, running 1 "Write it", 2 "b"', line)
        self.assertIn(' set "step=3m"', line)
        self.assertNotIn("\n", line)
        self.ok("set", *[f"{'x' * 80}{n}=1m" for n in range(5)])
        line = self.context("prompt")
        self.assertIn(" +2;", line)
        self.assertLess(len(line), 900)  # with the contract's sentence on placing new work

    def test_turning_the_setting_on_between_two_prompts(self):
        self.ok("every", "off", "--local")
        self.assertIsNone(self.hook("prompt"))
        self.assertIsNone(self.hook("tick", tool_calls=self.calls("Edit")))
        self.ok("every", "on", "--local")
        self.assertIn(' set "step=3m"', self.context("prompt"))

    def test_the_list_reminder_comes_once_after_a_batch_that_changes_something(self):
        for tool in ("Edit", "Write", "NotebookEdit", "Agent"):
            with self.subTest(tool=tool):
                self.hook("prompt")
                self.assertIn(' set "step=3m"', self.context(tool_calls=self.calls("Read", tool)))
                self.assertIsNone(self.hook("tick", tool_calls=self.calls(tool)))

    def test_else_the_list_reminder_comes_after_the_third_batch(self):
        self.hook("prompt")
        for calls in (self.calls("Read"), self.calls("Bash", "Grep")):
            self.assertIsNone(self.hook("tick", tool_calls=calls))
        self.assertIn("no step list", self.context(tool_calls="garbage"))
        self.assertIsNone(self.hook("tick", tool_calls=self.calls("Edit")))
        self.hook("prompt")
        self.assertIsNone(self.hook("tick", tool_calls=self.calls("Read")))

    def test_a_step_over_twice_its_estimate_is_mentioned_once(self):
        self.ok("note", "off", "--global")
        self.hook("prompt")
        self.ok("set", *chain("a=1m", "b=1m"))
        self.later(120)
        self.assertIsNone(self.context())
        self.later(1)
        self.assertIn("step 1 runs over twice", self.context())
        self.later(600)
        self.assertIsNone(self.context())
        self.ok("done")
        self.later(121)
        self.assertIn("step 2 runs over twice", self.context())

    def test_subagents_are_ignored(self):
        self.assertIsNone(self.hook("prompt", agent_id="a1"))
        self.assertFalse(self.state_file.exists())
        self.ok("set", "a=1m")
        before = self.state_file.read_text()
        self.assertIsNone(self.hook("tick", agent_id="a1"))
        self.assertIsNone(self.hook("stop", agent_id="a1"))
        self.assertEqual(self.state_file.read_text(), before)

    def test_without_a_state_the_hooks_create_nothing(self):
        self.assertIsNone(self.hook("tick", tool_calls=self.calls("Edit")))
        self.assertIsNone(self.hook("stop"))
        self.assertFalse(self.cache.exists())

    def test_crew_off_is_silent(self):
        with mock.patch.object(decide, "crew_is_off", return_value=True):
            self.assertIsNone(self.hook("prompt"))
            self.ok("set", "a=1m")
        self.assertIsNone(self.hook("tick"))
        self.assertIsNone(self.hook("stop"))
        self.assertFalse(self.state()["paused"])

    def test_the_setting_off_is_silent_and_every_takes_effect_at_once(self):
        self.hook("prompt")
        self.ok("set", "a=1m")
        self.ok("every", "off", "--local")
        self.assertIsNone(self.hook("tick"))
        self.ok("every", "10s", "--local")
        self.assertIsNotNone(self.message())
        self.later(10)
        self.assertIsNotNone(self.message())

    def test_only_the_owning_copy_acts(self):
        own = self.proj / ".claude" / "claude-crew"
        own.mkdir(parents=True)
        copy_runtime(own)
        command = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/todo.py" prompt || exit 0'
        (self.proj / ".claude" / "settings.json").write_text(
            json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": command}]}]}}))
        self.assertIsNone(self.hook("prompt"))
        self.assertFalse(self.state_file.exists())
        with mock.patch.object(core, "HERE", str(own)):
            self.assertIsNotNone(self.hook("prompt"))
        self.ok("set", "a=1m")
        before = self.state_file.read_text()
        self.assertIsNone(self.hook("tick"))
        self.assertIsNone(self.hook("stop"))
        self.assertEqual(self.state_file.read_text(), before)
        with mock.patch.object(core, "HERE", str(own)):
            self.assertIsNotNone(self.message())

    def test_a_list_set_before_any_prompt_belongs_to_the_acting_copy(self):
        self.ok("set", "a=1m")
        self.assertEqual(self.state()["owner"], str(GUARD_DIR))
        self.assertIsNotNone(self.message())

    def test_stop_pauses_unless_a_background_task_still_runs(self):
        done_task = [{"status": "completed"}, "garbage"]
        cases = (({}, True), ({"background_tasks": []}, True), ({"background_tasks": done_task}, True),
                 ({"background_tasks": "x"}, True), ({"background_tasks": BACKGROUND_RUNNING}, False),
                 ({"background_tasks": done_task + BACKGROUND_RUNNING}, False))
        for event, paused in cases:
            with self.subTest(event=event):
                self.ok("set", "a=5m")
                self.assertIsNone(self.hook("stop", **event))
                self.assertEqual(self.state()["paused"], paused)
                self.later(60)
                self.assertIn(PAUSE if paused else "~4m", self.ok())

    def test_prune_removes_only_files_of_ours(self):
        self.ok("set", "a=1m")
        folder, state = self.cache / "todo", self.state_file.read_text()
        ours = ["old-session.json", "old-session.json.123.tmp", "head.json.7.tmp"]
        others = {"package.json": '{"name": "x"}', "empty.json": "{}", "list.json": "[1]", "broken.json": "{",
                  "notes.tmp": "x", "a.json.bak.tmp": "x", "my file.json": state, "head.json": "[]",
                  "history.json": "[]", "data.txt": "x"}
        for name in ours:
            (folder / name).write_text(state)
        for name, content in others.items():
            (folder / name).write_text(content)
        target = self.root / "linked.json"
        target.write_text(state)
        (folder / "link.json").symlink_to(target)
        for name in [*ours, *others]:
            os.utime(folder / name, (0, 0))
        os.utime(folder / "link.json", (0, 0), follow_symlinks=False)
        self.hook("prompt")
        self.assertEqual([name for name in ours if (folder / name).exists()], [])
        self.assertEqual([name for name in others if not (folder / name).exists()], [])
        self.assertTrue((folder / "link.json").is_symlink() and target.exists())

    def test_a_folder_that_exists_keeps_its_mode_and_a_new_one_is_private(self):
        self.ok("set", "a=1m")
        folder = self.cache / "todo"
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        folder.chmod(0o755)
        self.ok("done")
        self.hook("prompt")
        self.assertEqual(folder.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.state_file.stat().st_mode & 0o777, 0o600)

    def test_old_states_are_pruned_by_prompt(self):
        folder = self.cache / "todo"
        folder.mkdir(parents=True)
        for name, age in (("old.json", 3), ("recent.json", 1), ("history.json", 30)):
            (folder / name).write_text(json.dumps(core.new_state()))
            os.utime(folder / name, (self.clock - age * 86400,) * 2)
        self.hook("prompt")
        self.assertEqual(sorted(p.name for p in folder.glob("*.json")),
                         ["history.json", "recent.json", f"{SESSION}.json"])

    def test_garbage_input_gives_no_output_and_exit_0(self):
        for verb in ("prompt", "tick", "stop", "line"):
            for raw in ("", "x", "[]", "{", "null", '{"session_id": 5}', '{"session_id": "../x"}', "[" * 100000):
                with self.subTest(verb=verb, raw=raw[:20]):
                    done = subprocess.run([sys.executable, "-I", str(SCRIPT), verb], input=raw.encode(), env=self.env,
                                          capture_output=True, timeout=WAIT_S, cwd=str(self.proj))
                    self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))

    def test_tick_and_stop_stay_light(self):
        for path, allowed in ((CORE, {"json", "os", "sys", "time"}), (SCRIPT, {"os", "sys"})):
            body = ast.parse(path.read_text(), feature_version=(3, 8)).body  # the oldest Python supported
            names = {alias.name for node in body if isinstance(node, ast.Import) for alias in node.names}
            self.assertEqual(names, allowed, path.name)
            self.assertLessEqual({node.module for node in body if isinstance(node, ast.ImportFrom)},
                                 {"__future__", "todo_core"}, path.name)
        self.ok("set", "a=1m")
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import todo; "
                "[todo.main([v], stdin=sys.argv[2]) for v in ('tick', 'stop')]; "
                "print([m for m in ('argparse', 'prefs', 'decide', 'subprocess') if m in sys.modules])")
        done = subprocess.run([sys.executable, "-I", "-c", code, str(GUARD_DIR), json.dumps({"session_id": SESSION})],
                              env=self.env, capture_output=True, text=True, timeout=WAIT_S)
        self.assertEqual(done.stdout.split("\n")[-2], "[]", done.stdout + done.stderr)
        self.assertTrue(self.state()["paused"])


class InstalledSandbox(Sandbox):
    """A global install: the runtime in <config>/claude-crew, as the status line runs it."""

    def setUp(self):
        super().setUp()
        self.runtime = self.cfg / "claude-crew"
        self.runtime.mkdir(exist_ok=True)
        copy_runtime(self.runtime)
        self.settings = self.cfg / "settings.json"
        self.store = self.runtime / "statusline.json"

    def read_settings(self) -> dict:
        return json.loads(self.settings.read_text())


class LineTests(InstalledSandbox):
    EVENT = json.dumps({"session_id": SESSION})

    def original(self, command) -> None:
        self.store.write_text(json.dumps({"original": None if command is None else
                                          {"type": "command", "command": command}}))
        self.store.chmod(0o600)

    def test_the_original_runs_only_from_a_private_regular_file_of_the_user(self):
        self.original("echo mine")
        for mode, runs in ((0o600, True), (0o700, True), (0o400, True), (0o644, False), (0o640, False),
                           (0o604, False), (0o660, False), (0o620, False), (0o602, False)):
            with self.subTest(mode=oct(mode)):
                self.store.chmod(mode)
                self.assertEqual(self.line(), b"mine\n" if runs else b"")
        self.store.chmod(0o600)
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.assertEqual(self.line(), b"")
        target = self.root / "elsewhere.json"
        self.store.rename(target)
        self.store.symlink_to(target)
        self.assertEqual(self.line(), b"")
        self.ok("set", "a=1m")
        self.assertEqual(self.line(), self.expected())

    def line(self, raw: str = EVENT, **env) -> bytes:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(core, "HERE", str(self.runtime)), contextlib.redirect_stdout(stream):
            env = dict(self.env, PATH=os.defpath, NO_COLOR="1", **env)
            self.assertEqual(todo.main(["line"], env=env, cwd=str(self.proj), stdin=raw), 0)
        stream.flush()
        return stream.buffer.getvalue()

    def expected(self) -> bytes:
        return ("\n".join(self.rows(116)) + "\n").encode()

    def test_the_original_output_passes_unchanged_and_gets_the_same_stdin(self):
        self.original("cat; printf '\\033[31m\\377\\n'")
        self.assertEqual(self.line(), self.EVENT.encode() + b"\x1b[31m\xff\n")
        self.ok("set", "a=1m")
        self.assertEqual(self.line(), self.EVENT.encode() + b"\x1b[31m\xff\n" + self.expected())

    def test_output_without_a_newline_gets_one_before_the_rows(self):
        self.original("printf abc")
        self.assertEqual(self.line(), b"abc")
        self.ok("set", "a=1m")
        self.assertEqual(self.line(), b"abc\n" + self.expected())

    def test_a_failing_empty_or_missing_original_never_hides_the_rows(self):
        self.ok("set", "a=1m", "b=1m")
        for command in ("exit 3", "true", "/no/such/command", "a\x00b", None, ""):
            with self.subTest(command=command):
                self.original(command)
                self.assertEqual(self.line(), self.expected())
        for broken in ("{", "[]", '{"original": 5}', '{"original": {"command": 5}}'):
            with self.subTest(broken=broken):
                self.store.write_text(broken)
                self.assertEqual(self.line(), self.expected())
        self.store.unlink()
        self.assertEqual(self.line(), self.expected())

    def test_the_original_never_depends_on_the_progress(self):
        self.original("echo mine")
        for raw in ("", "x", json.dumps({"session_id": "../x"})):
            with self.subTest(raw=raw):
                self.assertEqual(self.line(raw), b"mine\n")
        self.ok("set", "a=1m")
        self.state_file.write_text("{")
        self.assertEqual(self.line(), b"mine\n")

    def test_a_slow_original_is_ended_with_its_children(self):
        self.ok("set", "a=1m")
        pid_file = self.root / "pid"
        self.original(f"echo $$ > '{pid_file}'; sleep 30 & sleep 30")
        with mock.patch.object(core, "ORIGINAL_TIMEOUT_S", 0.5):
            self.assertEqual(self.line(), self.expected())
        self.assertTrue(wait_for(lambda: group_gone(int(pid_file.read_text()))))

    def test_a_cancelled_status_line_leaves_no_process(self):
        pid_file = self.root / "pid"
        self.original(f"echo $$ > '{pid_file}'; sleep 30 & sleep 30")
        process = subprocess.Popen([sys.executable, "-I", str(self.runtime / "todo.py"), "line"], env=dict(
            self.env, PATH=os.defpath), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        process.stdin.close()
        self.assertTrue(wait_for(lambda: pid_file.exists() and pid_file.read_text().endswith("\n")))
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=WAIT_S), 0)
        self.assertTrue(wait_for(lambda: group_gone(int(pid_file.read_text()))))

    def test_an_original_that_runs_the_line_again_does_not_loop(self):
        self.original(f"echo outer; '{sys.executable}' -I '{self.runtime / 'todo.py'}' line")
        self.assertEqual(self.line(), b"outer\n")

    def test_only_the_original_when_off_here_or_the_crew_is_off(self):
        self.original("echo mine")
        self.ok("set", "a=1m")
        self.assertIn(b"0/1", self.line())
        with mock.patch.object(decide, "crew_is_off", return_value=True):
            self.assertEqual(self.line(), b"mine\n")
        prefs.set_value(prefs.SETTINGS["todo_every"], 0, "local", dict(self.env), str(self.proj))
        self.assertEqual(self.line(), b"mine\n")

    def test_a_list_of_another_copy_is_shown(self):
        self.ok("set", "a=1m")
        data = self.state()
        data["owner"] = "/somewhere/else"
        self.state_file.write_text(json.dumps(data))
        self.assertIn(b"0/1", self.line())

    def test_the_rows_are_coloured_and_fit_the_columns_less_four(self):
        self.ok("set", "a very long step name " * 3 + "=1m")
        plain = self.line(COLUMNS="50").decode().rstrip("\n").split("\n")
        self.assertEqual(max(map(core.text_width, plain)), 46)
        self.assertIn("\u2026", plain[1])
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(core, "HERE", str(self.runtime)), contextlib.redirect_stdout(stream):
            todo.main(["line"], env=dict(self.env), cwd=str(self.proj), stdin=self.EVENT)
        stream.flush()
        self.assertIn(core.BOLD.encode(), stream.buffer.getvalue())


class RowsTests(Sandbox):
    def rows_command(self, *argv, **env) -> str:
        return self.ok("rows", *argv, **env)

    def test_plain_status_rows_at_the_given_width(self):
        self.ok("set", "a very long step name " * 3 + "=1m", "b=2m after 1")
        out = self.rows_command(COLUMNS="50")
        self.assertEqual(out.split("\n"), self.rows(50))
        self.assertEqual(max(map(core.text_width, out.split("\n"))), 50)
        self.assertNotIn("\x1b", out)
        self.assertEqual(self.rows_command("--session", SESSION, CLAUDE_CODE_SESSION_ID=""), "\n".join(self.rows()))

    def test_nothing_without_an_active_list_or_when_off(self):
        self.assertEqual(self.rows_command(), "")
        self.assertEqual(self.rows_command(CLAUDE_CODE_SESSION_ID=""), "")
        self.assertEqual(self.rows_command("--session", "../x"), "")
        self.ok("set", "a=1m")
        with mock.patch.object(decide, "crew_is_off", return_value=True):
            self.assertEqual(self.rows_command(), "")
        self.state_file.write_text("{")
        self.assertEqual(self.rows_command(), "")
        self.ok("set", "a=1m")
        self.ok("every", "off", "--local")
        self.assertEqual(self.rows_command(), "")

    def test_json_rows_also_give_row_1_and_the_running_steps(self):
        self.ok("set", "Tulis ü-名前=3m", "Tes=2m", "Rilis=1m after 1,2")
        answer = json.loads(self.rows_command("--json"))
        self.assertEqual(sorted(answer), ["line", "running", "text", "view"])
        self.assertEqual(answer["line"], head(0, 3, left("~4m", "14:04")))
        self.assertEqual(answer["running"], ["Tulis ü-名前", "Tes"])
        self.assertEqual(answer["text"].split("\n")[0], answer["line"])
        self.assertNotIn("line", self.rows_command().split("\n")[0])
        self.ok("view", "table", "--local")
        self.assertEqual(json.loads(self.rows_command("--json"))["line"], answer["line"])
        self.hook("stop")
        paused = json.loads(self.rows_command("--json"))
        self.assertEqual((paused["line"], paused["running"]), (head(0, 3, PAUSE), answer["running"]))
        self.ok("done", "1", "2")
        self.later(5)
        self.ok("done")
        done = json.loads(self.rows_command("--json"))
        self.assertEqual((done["line"], done["running"]), (finished(3, "5s"), []))

    def test_the_chat_gets_blocks_only_where_nothing_else_shows_the_progress(self):
        band = {"enabledPlugins": {"ccrew-progress@ccrew": True}}
        off = {"enabledPlugins": {"ccrew-progress@ccrew": False}, "statusLine": {"command": "mine.sh"}}
        line = {"statusLine": {"command": 'python3 -I "/x/claude-crew/todo.py" line'}}
        for settings, chat in ((None, True), ({}, True), (off, True), (band, False), (line, False)):
            with self.subTest(settings=settings):
                if settings is not None:
                    (self.cfg / "settings.json").write_text(json.dumps(settings))
                self.hook("prompt")
                self.ok("set", "a=30m")
                self.assertEqual(self.message() is not None, chat, "at the start")
                self.later(3600)
                self.assertEqual(self.message() is not None, chat, "after the interval")
                self.ok("done")
                self.assertEqual(self.message() is not None, chat, "at the end")

    def test_a_surface_keeps_the_notes_to_claude(self):
        (self.cfg / "settings.json").write_text(json.dumps({"enabledPlugins": {"ccrew-progress@ccrew": True}}))
        self.hook("prompt")
        self.ok("set", "a=1m")
        self.later(121)
        self.assertIn("step 1 runs over twice", self.context())


class WrapTests(InstalledSandbox):
    COMMAND = '"/usr/bin/python3" -I "/home/x/.claude/claude-crew/todo.py" line'

    def test_wrapping_keeps_other_keys_and_twice_changes_nothing(self):
        original = {"type": "command", "command": "~/mine.sh", "padding": 2, "extra": True}
        new, stored = todo.wrapped_statusline(original, self.COMMAND, 60)
        self.assertEqual(new, dict(original, command=self.COMMAND, refreshInterval=60))
        self.assertEqual(stored, original)
        again, keep = todo.wrapped_statusline(new, self.COMMAND, 60, stored)
        self.assertEqual((again, keep), (new, todo.KEEP))

    def test_the_refresh_interval_is_the_smaller_of_the_original_and_the_setting(self):
        for own, seconds, expected in ((None, 60, 60), (5, 60, 5), (600, 60, 60), (True, 60, 60), (0, 60, 60)):
            with self.subTest(own=own, seconds=seconds):
                original = {"command": "x"} if own is None else {"command": "x", "refreshInterval": own}
                self.assertEqual(todo.wrapped_statusline(original, self.COMMAND, seconds)[0]["refreshInterval"], expected)
        wrapped = todo.wrapped_statusline(None, self.COMMAND, 60)[0]
        self.assertEqual(todo.wrapped_statusline(wrapped, self.COMMAND, 300, None)[0]["refreshInterval"], 300)
        self.assertEqual(todo.wrapped_statusline(wrapped, self.COMMAND, 300, todo.KEEP)[0]["refreshInterval"], 300)

    def test_nothing_changes_for_zero_or_another_type(self):
        for current, seconds in (({"command": "x"}, 0), ("text", 60), ([1], 60)):
            with self.subTest(current=current, seconds=seconds):
                self.assertEqual(todo.wrapped_statusline(current, self.COMMAND, seconds), (current, todo.KEEP))

    def test_only_a_claude_crew_line_counts_as_wrapped(self):
        for command, expected in ((self.COMMAND, True), ('python3 -I "C:\\c\\claude-crew\\todo.py" line', True),
                                  ("~/todo.py line", False), ('"x/claude-crew/todo.py" linear', False),
                                  ("echo claude-crew/todo.py", False)):
            with self.subTest(command=command):
                self.assertEqual(core.runs_todo({"command": command}), expected)

    def test_every_global_wraps_and_off_gives_the_exact_original_back(self):
        original = {"type": "command", "command": "~/mine.sh", "padding": 1, "refreshInterval": 600}
        self.settings.write_text(json.dumps({"model": "x", "statusLine": original}))
        self.ok("every", "1m", "--global")
        wrapped = self.read_settings()["statusLine"]
        self.assertTrue(core.runs_todo(wrapped))
        self.assertIn(f'-I "{self.runtime / "todo.py"}" line', wrapped["command"])
        self.assertEqual((wrapped["refreshInterval"], wrapped["padding"]), (60, 1))
        self.assertEqual(json.loads(self.store.read_text()), {"original": original})
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o600)
        self.ok("every", "5m", "--global")
        self.assertEqual(self.read_settings()["statusLine"]["refreshInterval"], 300)
        self.assertEqual(json.loads(self.store.read_text()), {"original": original})
        self.ok("every", "off", "--global")
        self.assertEqual(self.read_settings(), {"model": "x", "statusLine": original})
        self.ok("every", "off", "--global")
        self.assertEqual(self.read_settings()["statusLine"], original)

    def test_without_an_original_the_key_is_removed_again(self):
        self.ok("every", "on", "--global")
        self.assertEqual(self.read_settings()["statusLine"]["refreshInterval"], 60)
        self.ok("every", "5m", "--global")
        self.assertEqual(self.read_settings()["statusLine"]["refreshInterval"], 300)
        self.ok("every", "off", "--global")
        self.assertEqual(self.read_settings(), {})

    def test_with_the_band_the_status_line_stays_the_users_own(self):
        original = {"type": "command", "command": "~/mine.sh"}
        band = {"enabledPlugins": {"ccrew-progress@ccrew": True}}
        self.settings.write_text(json.dumps(dict(band, statusLine=original)))
        self.ok("every", "1m", "--global")
        self.assertEqual(self.read_settings()["statusLine"], original)
        self.assertFalse(self.store.exists())
        self.settings.write_text(json.dumps({"statusLine": original}))
        self.ok("every", "1m", "--global")
        wrapped = self.read_settings()["statusLine"]
        self.settings.write_text(json.dumps(dict(band, statusLine=wrapped)))
        self.assertIn("your own one is back", self.ok("every", "1m", "--global"))
        self.assertEqual(self.read_settings(), dict(band, statusLine=original))

    def test_the_band_is_the_enabled_plugin_and_nothing_else(self):
        for settings, expected in (({"enabledPlugins": {"ccrew-progress@any": True}}, True),
                                   ({"enabledPlugins": {"ccrew-progress@any": False}}, False),
                                   ({"enabledPlugins": {"ccrew-progress-x@any": True}}, False),
                                   ({"enabledPlugins": []}, False), ({}, False), (None, False)):
            with self.subTest(settings=settings):
                self.assertEqual(todo.band_present(settings), expected)

    def test_the_interpreter_of_the_registered_hook_is_used(self):
        command = f'"/opt/py/bin/python3" -I "{self.runtime / "todo.py"}" prompt || exit 0'
        self.settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"command": command}]}]}}))
        self.ok("every", "on", "--global")
        self.assertTrue(self.read_settings()["statusLine"]["command"].startswith('"/opt/py/bin/python3" -I '))

    def test_off_never_touches_a_status_line_the_user_changed(self):
        self.ok("every", "on", "--global")
        self.settings.write_text(json.dumps({"statusLine": {"type": "command", "command": "new.sh"}}))
        self.ok("every", "off", "--global")
        self.assertEqual(self.read_settings()["statusLine"]["command"], "new.sh")
        self.ok("every", "on", "--global")
        self.assertEqual(json.loads(self.store.read_text())["original"]["command"], "new.sh")

    def test_without_the_stored_original_off_changes_nothing_and_says_so(self):
        self.ok("every", "on", "--global")
        self.store.unlink()
        before = self.settings.read_text()
        code, _, err = self.run_todo("every", "off", "--global")
        self.assertEqual(code, 1, err)
        self.assertEqual(self.settings.read_text(), before)

    def test_a_broken_settings_file_is_not_written_and_a_linked_one_is_written_at_its_target(self):
        self.settings.write_text("{")
        self.assertEqual(self.run_todo("every", "on", "--global")[0], 1)
        self.assertEqual(self.settings.read_text(), "{")
        target = self.root / "real.json"
        target.write_text("{}")
        self.settings.unlink()
        self.settings.symlink_to(target)
        original = {"type": "command", "command": "own.sh"}
        target.write_text(json.dumps({"statusLine": original}))
        self.ok("every", "on", "--global")
        self.assertIn("todo.py", json.loads(target.read_text())["statusLine"]["command"])
        self.ok("every", "off", "--global")
        self.assertEqual(json.loads(target.read_text()), {"statusLine": original})
        self.assertTrue(self.settings.is_symlink())

    def test_local_and_a_project_only_install_leave_the_status_line_alone(self):
        self.ok("every", "5m", "--local")
        self.assertFalse(self.settings.exists())
        (self.runtime / "todo.py").unlink()
        self.ok("every", "5m", "--global")
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.store.exists())


class HelpTests(Sandbox):
    def test_help_lists_every_form_for_the_command_and_for_each_verb(self):
        for argv in (("--help",), ("-h",), ("view", "--help"), ("every", "-h"), ("note", "--help")):
            with self.subTest(argv=argv):
                out = self.ok(*argv)
                for form in ("set [--head", "after N M", "view [band|table --local|--global]", "every [30s|1m|5m|45|on|off",
                             "note [on|off --local|--global]", "settings [--session ID] [--json]"):
                    self.assertIn(form, out)
                self.assertNotIn("State:", out)
        self.assertFalse(self.state_file.exists())


class EveryTests(Sandbox):
    def stored(self):
        return prefs.resolve(dict(self.env), str(self.proj))["todo_every"]

    def test_values_and_limits(self):
        for text, seconds in (("10s", 10), ("10", 10), ("45", 45), ("1m", 60), ("60m", 3600), ("1h", 3600),
                              ("on", 60), ("off", 0), ("0", 0), ("3600s", 3600)):
            with self.subTest(text=text):
                self.ok("every", text, "--global")
                self.assertEqual(self.stored(), seconds)
        for text in ("9s", "9", "61m", "3601", "2h", "-1", "1.5m", "x", "", "ON", "\u0663\u0660"):
            with self.subTest(text=text):
                self.fails(2, "every", text, "--global")
        self.assertEqual(self.stored(), 3600)

    def test_a_scope_is_required_and_showing_takes_none(self):
        for argv in (("every", "5m"), ("every", "5m", "--local", "--global"), ("every", "--local"),
                     ("every", "5m", "10m", "--global")):
            with self.subTest(argv=argv):
                self.fails(2, *argv)
        self.assertEqual(self.stored(), 60)

    def test_show_and_local_over_global(self):
        self.assertEqual(self.ok("every"), "Progress updates: on, every 1m (default)")
        self.ok("every", "off", "--local")
        out = self.ok("every", "5m", "--global")
        self.assertIn("This project still uses its own setting: off.", out)
        self.assertEqual(self.ok("every"), "Progress updates: off (this project)")
        self.assertEqual(json.loads(self.ok("every", "--json")), {"value": 0, "source": "local"})

    def test_every_needs_no_session(self):
        self.ok("every", "5m", "--global", CLAUDE_CODE_SESSION_ID="")

    def test_format_interval(self):
        self.assertEqual([todo.format_interval(s) for s in (10, 60, 90, 300, 3600)], ["10s", "1m", "90s", "5m", "1h"])


class DefaultViewTests(Sandbox):
    STORED_VIEW = None

    def test_the_table_is_the_default_everywhere(self):
        self.assertEqual(self.ok("view"), "Progress view: table (default)")
        self.assertEqual(core.new_state()["view"], "table")
        self.ok("set", "a=1m")
        self.assertEqual(self.state()["view"], "table")
        self.assertTrue(self.ok().startswith(TABLE_HEAD))
        self.assertEqual(json.loads(self.ok("rows", "--json"))["view"], "table")

    def test_the_band_view_is_still_chosen_and_an_invalid_stored_value_is_the_table(self):
        self.ok("set", "a=1m")
        self.ok("view", "band", "--local")
        self.assertEqual(json.loads(self.ok("rows", "--json"))["view"], "band")
        (self.cfg / "claude-crew" / "prefs.json").write_text(json.dumps({"todo_view": "grid"}))
        self.assertEqual(json.loads(self.ok("rows", "--json"))["view"], "table")


class NoteTests(Sandbox):
    def test_on_by_default_local_over_global_and_the_list_stays(self):
        self.assertEqual(self.ok("note"), "Progress sentence: on (default)")
        self.assertEqual(json.loads(self.ok("note", "--json")), {"value": "on", "source": "default"})
        self.ok("set", "a=1m")
        steps = self.state()["steps"]
        self.assertEqual(self.ok("note", "off", "--local"), "Progress sentence: off, for this project.")
        self.assertIn("This project still uses its own setting: off.", self.ok("note", "on", "--global"))
        self.assertEqual(self.ok("note"), "Progress sentence: off (this project)")
        self.assertEqual(json.loads(self.ok("note", "--json")), {"value": "off", "source": "local"})
        self.assertEqual((self.state()["steps"], self.state()["note"]), (steps, "off"))
        self.assertFalse((self.cfg / "settings.json").exists())

    def test_it_takes_on_or_off_and_a_scope_and_no_session(self):
        for argv in (("note", "yes", "--global"), ("note", "On", "--global"), ("note", "", "--global"), ("note", "off"),
                     ("note", "off", "--local", "--global"), ("note", "--local"), ("note", "on", "off", "--global")):
            with self.subTest(argv=argv):
                self.fails(2, *argv)
        self.assertEqual(self.ok("note"), "Progress sentence: on (default)")
        self.ok("note", "off", "--global", CLAUDE_CODE_SESSION_ID="")


class SentenceTests(Sandbox):
    """The hook asks Claude for a sentence in the chat once per interval."""
    BAND = {"enabledPlugins": {"ccrew-progress@ccrew": True}}
    TERMINAL = {"CLAUDE_CODE_ENTRYPOINT": "cli"}

    def asked(self, **event) -> bool:
        return "an update is due" in (self.context(**event) or "")

    def test_15_seconds_after_the_prompt_then_once_per_interval_with_or_without_a_list(self):
        for steps in ((), ("a=30m",)):
            with self.subTest(steps=steps):
                self.later(600)
                self.hook("prompt")
                if steps:
                    self.ok("set", *steps)
                self.later(14)
                self.assertFalse(self.asked())
                self.later(1)
                self.assertTrue(self.asked())
                self.later(59)
                self.assertFalse(self.asked())
                self.later(1)
                self.assertTrue(self.asked())

    def test_prompts_that_come_often_neither_starve_nor_repeat_it(self):
        for gap in (10, 20):  # a background report every 10 or 20 s starts a prompt of its own
            with self.subTest(gap=gap):
                self.later(600)
                asked = []
                for _ in range(240 // gap):
                    self.hook("prompt")
                    self.later(gap)
                    asked.append(self.asked())
                self.assertEqual(asked.count(True), 4)

    def test_the_interval_and_the_switches_count_at_once(self):
        self.ok("every", "10s", "--local")
        self.hook("prompt")
        self.later(15)
        self.assertTrue(self.asked())
        self.later(10)
        self.assertTrue(self.asked())
        self.ok("note", "off", "--local")
        self.later(600)
        self.assertFalse(self.asked())
        self.ok("note", "on", "--local")
        self.assertTrue(self.asked())
        self.ok("every", "off", "--local")
        self.later(600)
        self.assertFalse(self.asked())

    def test_never_to_a_subagent(self):
        self.hook("prompt")
        self.later(600)
        self.assertFalse(self.asked(agent_id="a1"))

    def test_in_a_terminal_with_the_panel_its_mod_writes_it_instead(self):
        job, host = dict(self.TERMINAL, CLAUDE_JOB_DIR=str(self.root)), {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode"}
        for settings, env, asked in (({}, self.TERMINAL, True), (self.BAND, self.TERMINAL, False), (self.BAND, job, True),
                                     (self.BAND, host, True), (self.BAND, {}, True)):
            with self.subTest(settings=settings, env=env):
                (self.cfg / "settings.json").write_text(json.dumps(settings))
                self.later(600)
                self.hook("prompt", env=env)
                self.later(600)
                self.assertEqual(self.asked(), asked)

    def test_a_state_from_before_the_update_asks_at_the_next_batch(self):
        self.hook("prompt")
        old = {key: value for key, value in self.state().items() if key not in ("note", "asks", "told")}
        self.state_file.write_text(json.dumps(old))
        self.assertTrue(self.asked())
        self.assertFalse(self.asked())


class SettingsTests(Sandbox):
    def settings(self, *argv, **env) -> dict:
        out = self.ok("settings", "--json", *argv, **env)
        self.assertNotIn("\n", out)
        return json.loads(out)

    def switch_off(self, name: str) -> None:
        (self.cfg / "claude-crew" / name).write_text(json.dumps({"state": "off"}))

    def test_the_defaults_without_a_list_or_a_session(self):
        self.assertEqual(self.settings(), {"every": 60, "sentence": True, "shared": False})
        self.assertEqual(self.settings(CLAUDE_CODE_SESSION_ID=""), {"every": 60, "sentence": True, "shared": False})
        self.assertEqual(self.settings("--session", "../x"), {"every": 60, "sentence": True, "shared": False})
        self.assertFalse(self.cache.exists())

    def test_stored_values_and_local_over_global(self):
        self.ok("every", "5m", "--global")
        self.ok("note", "off", "--global")
        self.assertEqual(self.settings(), {"every": 300, "sentence": False, "shared": False})
        self.ok("every", "off", "--local")
        self.ok("note", "on", "--local")
        self.assertEqual(self.settings(), {"every": 0, "sentence": True, "shared": False})

    def test_invalid_stored_values_give_the_defaults(self):
        (self.cfg / "claude-crew" / "prefs.json").write_text(json.dumps({"todo_every": 5, "todo_note": False}))
        self.assertEqual(self.settings(), {"every": 60, "sentence": True, "shared": False})

    def test_every_is_0_while_the_crew_is_off_for_the_project_or_the_session(self):
        self.switch_off("crewoff-other.json")
        self.assertEqual(self.settings()["every"], 60)
        self.assertEqual(self.settings("--session", "other"), {"every": 0, "sentence": True, "shared": False})
        self.assertEqual(self.settings(CLAUDE_CODE_SESSION_ID="other")["every"], 0)
        self.switch_off("crewoff.json")
        self.assertEqual(self.settings(), {"every": 0, "sentence": True, "shared": False})

    def test_shared_says_whether_claude_is_asked_in_this_session(self):
        (self.cfg / "settings.json").write_text(json.dumps(SentenceTests.BAND))
        self.hook("prompt", env=SentenceTests.TERMINAL)
        self.assertFalse(self.settings()["shared"])
        self.hook("prompt", env=dict(SentenceTests.TERMINAL, CLAUDE_JOB_DIR="/x"))
        self.assertTrue(self.settings()["shared"])

    def test_an_error_prints_nothing_and_exits_0(self):
        with mock.patch.object(prefs, "resolve", side_effect=RuntimeError("x")):
            self.assertEqual(self.run_todo("settings", "--json"), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
