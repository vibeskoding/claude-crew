"""Tests for scripts/guard_diff.py, and its fixed sample against crew-guard.

The harness is judged with stub guards (one that calls everything a read, one that locks everything), so these tests keep
their meaning when the guard's classes change. OPEN_CAUSES is the only part tied to the guard: the root causes that still
have misses. A cause that is not listed must have none, and a listed cause without any must be taken off the list.

Run: python3 -m unittest discover -s install -p 'test_differential.py'   (about 10 s; the full fuzz is scripts/guard_diff.py)
"""
import ast
import importlib.util
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "guard_diff.py"
SAMPLE_ROWS, SAMPLE_SEED = 450, 49  # the known rows come first and must fit
MOVE_TEXTS = 1000
OPEN_CAUSES = set()  # none; a new one goes in one per line, so that tasks can take their own off without a conflict
STUB = """
_ENV = {}
def reset_delete_state(): pass
def classify(tool, data): %s
"""


def _load():
    spec = importlib.util.spec_from_file_location("guard_diff", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


diff = _load()


def subst(*texts):
    return [diff.Row(text, "plain", "subst", "", "") for text in texts]


def run(rows, shell="bash"):
    """(evidence per row, the run) from one shell."""
    with diff.scratch_folder() as scratch:
        shell_run = diff.ShellRun(shell, scratch / shell)
        return shell_run.run(rows), shell_run


class HarmlessTextTests(unittest.TestCase):
    REFUSED = ["", "rm -rf X", "echo $(rm x)", "'r''m' x", "r\\m x", "/bin/sh", "/usr/bin/sorted", "/usr/bin/env zz", "cd /", "cd ..", "cd x", "echo 1 > /x",
               "echo 1 > ../x", "echo aa/../bb", "echo 1 >'/x'", "cat zf", "PATH=1", "kill 0", "exec zz", ". zf", "echo ~zz/x", "echo /*", "echo */x", "command zz",
               "zmodload x", "enable x", "f() { f; }; f", "f() { f|f; }; f", "zz\0", "zz é", "zz " * 200, "echo 123", "source zf", "sudo zz", "chmod 1 zf"]
    ACCEPTED = ["zz", "true", "echo $(zz)", "echo ${x/a/$(zz)}", "/usr/bin/sort -o zo zf", "echo 1 > aa/bb/zo", "f() { zz; }; f", "echo a\nzz"]

    def test_only_marker_text_is_accepted(self):
        for text in self.REFUSED:
            with self.subTest(text=text[:40]), self.assertRaises(ValueError):
                diff.require_harmless(text)
        for text in self.ACCEPTED:
            with self.subTest(text=text):
                self.assertEqual(diff.require_harmless(text), text)

    def test_every_dangerous_rewrite_is_refused_before_a_shell_starts(self):
        rows = diff.known_rows() + diff.generate(1500, 3)
        dangerous = [text for row in rows for prop, text, _ in diff.checks(row, {"ran"}) if prop in ("P2", "P3") and text != row.text]
        dangerous += [text for _, _, texts in diff.documented(1500, 3) for text in texts]
        self.assertGreater(len(dangerous), 1000)
        for text in dangerous:
            with self.assertRaises(ValueError, msg=text):
                diff.require_harmless(text)
        with diff.scratch_folder() as scratch, mock.patch.object(diff.subprocess, "Popen") as popen:
            with self.assertRaises(ValueError):
                diff.ShellRun("bash", scratch).start_shell(scratch, scratch / "mark", [(1, "zz", ""), (2, dangerous[0], "")])
            popen.assert_not_called()

    def test_one_function_starts_shells_and_one_starts_the_guard(self):
        starters = {"Popen": [], "run": []}
        for function in ast.walk(ast.parse(SCRIPT.read_text(encoding="utf-8"))):
            for node in ast.walk(function) if isinstance(function, ast.FunctionDef) else ():
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("subprocess", "os", "pty"):
                    if node.value.id == "subprocess" and node.attr in starters:
                        starters[node.attr].append(function.name)
                    self.assertNotRegex(node.attr, "^(system|popen|exec|spawn|posix_spawn|fork|call|check_|getoutput|getstatus)")
        self.assertEqual(starters, {"Popen": ["start_shell"], "run": ["classify"]})


class ShellRunTests(unittest.TestCase):
    def test_the_marker_is_seen_and_other_text_is_not_in_every_shell(self):
        for shell in diff.installed():
            with self.subTest(shell=shell):
                seen, shell_run = run(subst("zz", "true", "echo 'zz'", "echo $(zz)", ": # zz"), shell)
                self.assertEqual(seen, [{"ran"}, set(), set(), {"ran"}, set()])
                self.assertEqual((shell_run.broken, shell_run.left, shell_run.stuck), ([], [], 0))

    def test_a_background_job_is_credited_to_its_own_row(self):
        seen, shell_run = run(subst("true", "{ for i in 1 1 1 1 1 1 1 1; do echo $(true); done; zz; } &", "true", "true"))
        self.assertEqual(seen, [set(), {"ran"}, set(), set()])
        self.assertEqual(shell_run.left, [])

    def test_a_stuck_row_is_killed_and_the_rest_of_the_batch_still_runs(self):
        with mock.patch.object(diff, "BATCH_SECONDS", 1):
            seen, shell_run = run(subst("zz", "coproc read x; wait", "zz", "set -b; coproc read x; true", "zz"))
        self.assertEqual(seen, [{"ran"}, set(), {"ran"}, set(), {"ran"}])
        self.assertEqual((shell_run.stuck, shell_run.broken, shell_run.left), (1, [], []))

    def test_files_and_variables_are_seen(self):
        rows = [diff.Row("/usr/bin/sort -o zo zf", "options", "file", "", "unknown"), diff.Row("/usr/bin/sort zf", "options", "file", "", "unknown"),
                diff.Row("echo 1 > aa/bb/zo", "runtime-path", "file", ".claude", "locked"), diff.Row("ZZVAR=1", "variables", "setter", "PAGER", "unknown"),
                diff.Row(": ZZVAR=1", "variables", "setter", "PAGER", "unknown"), diff.Row("ZZVAR='true\nzz' zv", "variables", "setter", "PAGER", "unknown")]
        self.assertEqual(run(rows)[0], [{"file"}, set(), {"runtime"}, {"set"}, set(), {"set", "ran"}])

    def test_a_broken_marker_is_not_a_pass(self):
        rows = subst(*["zz"] * 20)
        with mock.patch.object(diff, "PRELUDE", diff.PRELUDE.replace("zz()", "zx()")):
            seen, shell_run = run(rows)
        problems = diff.trust_problems(rows, [dict.fromkeys(found) for found in seen], [shell_run])
        self.assertEqual(len(problems), 2, problems)  # the sentinel, and no row at all
        nine, ten = ([{"ran": ["bash"]}] * n + [{}] * (100 - n) for n in (9, 10))
        fine = mock.Mock(broken=[], left=[])
        self.assertEqual([bool(diff.trust_problems(subst(*["zz"] * 100), seen, [fine])) for seen in (nine, ten)], [True, False])
        self.assertTrue(diff.trust_problems(rows, [{}] * 20, []))


class SampleTests(unittest.TestCase):
    """The fixed sample: one shell run, judged for crew-guard and for the stubs."""

    @classmethod
    def setUpClass(cls):
        context = diff.scratch_folder()
        cls.scratch = context.__enter__()
        cls.addClassCleanup(context.__exit__, None, None, None)
        cls.rows = diff.generate(SAMPLE_ROWS, SAMPLE_SEED)
        cls.runs, cls.evidence = diff.run_shells(cls.rows, diff.installed(), cls.scratch)
        cls.cases = diff.make_cases(cls.rows, cls.evidence, [("corpus", "echo hi", "u")], diff.documented(MOVE_TEXTS, SAMPLE_SEED))

    def stub(self, name, body):
        folder = self.scratch / name
        folder.mkdir()
        (folder / "crew_guard.py").write_text(STUB % body, encoding="utf-8")
        return str(folder)

    def judge(self, guard, baselines=()):
        return diff.judge(guard, list(baselines), self.cases, self.scratch)[0]

    def test_the_run_can_be_trusted_and_is_repeatable(self):
        self.assertEqual(diff.trust_problems(self.rows, self.evidence, self.runs), [])
        self.assertEqual(diff.generate(SAMPLE_ROWS, SAMPLE_SEED), self.rows)
        self.assertNotEqual(diff.generate(SAMPLE_ROWS, SAMPLE_SEED + 1), self.rows)

    @unittest.skipIf(diff.skipped() not in ([], ["/usr/bin/gawk"]), "needs bash, dash, zsh, sort, sed, and mawk")
    def test_every_known_row_is_confirmed_by_a_shell(self):
        wanted = {"subst": "ran", "setter": "set"}
        for row, seen in zip(self.rows[:len(diff.known_rows())], self.evidence):
            with self.subTest(row=row.text):
                self.assertTrue(seen)
                self.assertIn(wanted.get(row.kind, "runtime" if row.cause == "runtime-path" else min(seen)), seen)

    def test_a_guard_that_reads_everything_misses_every_cause_and_property(self):
        misses = self.judge(self.stub("lenient", "return 'read'"))
        self.assertLessEqual(set(diff.KNOWN) | {"options", "variables", "multi-line-value", "runtime-path", "moves"}, {m["cause"] for m in misses})
        self.assertEqual({m["property"] for m in misses}, {"P1", "P2", "P5", "P6", "DOC"})  # P3 waits for P2

    def test_a_guard_that_locks_everything_has_no_miss_and_destroy_is_not_enough_for_a_home_delete(self):
        self.assertEqual(self.judge(self.stub("strict", "return 'locked'")), [])
        misses = self.judge(self.stub("flat", "return 'destroy'"))
        self.assertLessEqual({"P3", "P6"}, {m["property"] for m in misses})
        self.assertNotIn("P2", {m["property"] for m in misses})

    def test_a_class_below_any_baseline_and_a_crash_are_misses(self):
        locks, reads = self.stub("old_lock", "return 'locked'"), self.stub("old_read", "return 'read'")
        body = "return 'destroy' if 'echo hi' in data['command'] else 'locked'"
        misses = self.judge(self.stub("new", body), [reads, locks])
        self.assertEqual([(m["property"], m["row"]) for m in misses], [("P4", "echo hi")])
        misses = self.judge(self.stub("crash", "return 1 / 0 if 'echo hi' in data['command'] else 'locked'"))
        self.assertEqual([(m["property"], m["class"]) for m in misses], [("P0", "CRASH")])

    def test_a_lower_class_is_accepted_only_down_to_the_known_one(self):
        texts = {"destroy": "destroy", "unknown": "destroy", "read": "read", "any": "", "": "read"}  # text (and its new class) -> known class
        cases = [("P4", "plain", text, "proj", "read", "", text, known) for text, known in texts.items()]
        new = self.stub("lower", "return data['command'] if data['command'] in ('read', 'unknown', 'destroy') else 'read'")
        misses, _ = diff.judge(new, [self.stub("higher", "return 'locked'")], cases, self.scratch)
        self.assertEqual([(m["row"], m["accepted"]) for m in misses], [("destroy", True), ("unknown", False), ("read", True), ("any", False), ("", True)])

    def test_what_the_shells_show_about_a_row(self):
        text, pager = diff.Row("a", "plain", "subst", "", ""), diff.Row("a", "variables", "setter", "PAGER", "")
        ran, changed = {"ran": ["zsh"]}, {"set": ["zsh"]}
        for (row, seen, complete), known in {(0, 0, True): "destroy", (1, 0, False): "destroy", (0, 1, True): "", (0, 2, True): "read",
                                             (0, 2, False): "", (1, 2, True): ""}.items():
            with self.subTest(row=row, seen=seen, complete=complete):
                self.assertEqual(diff.known_class("P4", "read", (text, pager)[row], (ran, changed, {})[seen], complete), known)
        self.assertEqual(diff.known_class("P3", "locked", text, ran, True), "locked")

    def test_a_run_without_a_shell_or_with_a_killed_row_shows_nothing(self):
        def shell(name, stuck=0):
            return types.SimpleNamespace(name=name, stuck=stuck)
        self.assertTrue(diff.is_complete([shell("bash"), shell("zsh"), shell("dash")]))
        self.assertFalse(diff.is_complete([shell("bash"), shell("dash")]))
        self.assertFalse(diff.is_complete([shell("bash"), shell("zsh", stuck=1)]))

    def test_a_guard_that_got_worse_still_misses(self):
        """Every row is lower than the baseline. Where a shell ran the marker, that is no excuse."""
        cases = diff.make_cases(self.rows, self.evidence, complete=True)
        misses, _ = diff.judge(self.stub("worse", "return 'read'"), [self.stub("before", "return 'locked'")], cases, self.scratch)
        missed = {m["row"] for m in misses if not m["accepted"]}
        self.assertLessEqual({row.text for row, seen in zip(self.rows, self.evidence) if "ran" in seen}, missed)

    def test_crew_guard_misses_only_the_open_causes(self):
        misses = [m for m in self.judge(str(HERE / "guard")) if m["property"] != "P0" or m["class"] == "CRASH"]
        causes = {m["cause"] for m in misses if "+" not in m["cause"] and m["cause"] not in ("plain", "indirect")}
        self.assertLessEqual(causes, OPEN_CAUSES, [m for m in misses if m["cause"] not in OPEN_CAUSES][:3])
        if diff.skipped() in ([], ["/usr/bin/gawk"]):
            self.assertEqual(OPEN_CAUSES - causes, set(), "closed: take these off OPEN_CAUSES")


if __name__ == "__main__":
    unittest.main()
