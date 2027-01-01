"""Tests for guard/progress.py: the read-only roll-up of the project plan with a git cross-check.

Run: cd install && python3 -m unittest test_progress

Each test builds throwaway git repositories under .cache/test-progress (git config isolated from the user's) and
passes a fixed "now" (Thursday 2026-12-03 12:00 local time), so dates and estimates are deterministic.
Python 3.8+, standard library only.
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
import time
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parent / "guard" / "progress.py"
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-progress" / str(os.getpid())
SPEC = importlib.util.spec_from_file_location("progress", MODULE_PATH)
pr = importlib.util.module_from_spec(SPEC)
sys.modules["progress"] = pr
SPEC.loader.exec_module(pr)

NOW = datetime.datetime(2026, 12, 3, 12, 0)  # a Thursday
TODAY = NOW.date()
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(SCRATCH),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid"}

HEADER = "| ID | Name | Status |\n|---|---|---|\n"


def table(*rows):
    """A work-item table: each row is (id, name, status)."""
    return HEADER + "".join(f"| {i} | {n} | {s} |\n" for i, n, s in rows)


def write(path, text="x"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def stamp(days_ago):
    return (NOW - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def git(repo, *args, days_ago=None):
    env = dict(os.environ)
    if days_ago is not None:
        env.update(GIT_AUTHOR_DATE=stamp(days_ago), GIT_COMMITTER_DATE=stamp(days_ago))
    out = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, env=env)
    if out.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {out.stderr}")
    return out.stdout.strip()


def commit(repo, subject, days_ago=0):
    git(repo, "commit", "-q", "--allow-empty", "-m", subject, days_ago=days_ago)


class Base(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = SCRATCH / self.id().rsplit(".", 2)[-2] / self._testMethodName
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        self.tmp.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def repo(self, plans=None, name="repo", branch="main"):
        """A git repository with the plan files (path -> text) committed 30 days ago."""
        repo = self.tmp / name
        repo.mkdir()
        git(repo, "init", "-q", "-b", branch)
        for rel, text in (plans or {}).items():
            write(repo / rel, text)
        write(repo / "README.md", "# demo\n")
        git(repo, "add", "-A")
        commit(repo, "init", days_ago=30)
        return repo

    def report(self, repo, **kwargs):
        return pr.build_report(Path(repo), now=NOW, **kwargs)

    def items(self, report):
        return {i["id"]: i for i in report["items"]}

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr.main(list(argv), now=NOW)
        return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------------------------------- statuses

class StatusTests(unittest.TestCase):
    def check(self, expected, words):
        for word in words:
            with self.subTest(word=word):
                self.assertEqual(pr.normalize_status(word), expected)

    def test_english_words(self):
        self.check("done", ["done", "Done", "DONE", "Completed", "complete", "closed", "Done (2026-12-01)"])
        self.check("running", ["In Progress", "in-progress", "in_progress", "Running", "WIP", "doing", "Partial",
                               "partially done"])
        self.check("review", ["Review", "In review", "in-review"])
        self.check("blocked", ["Blocked", "blocked by X", "Waiting", "waiting on legal"])
        self.check("deferred", ["Deferred", "On hold", "on-hold"])
        self.check("skipped", ["Superseded", "superseded by M2", "abandoned", "Cancelled", "canceled", "Dropped"])
        self.check("todo", ["Todo", "TODO", "To do", "to-do", "Planned", "Not started", "not-started"])

    def test_indonesian_words(self):
        self.check("done", ["selesai", "Selesai 100%"])
        self.check("running", ["berjalan", "Sedang berjalan"])
        self.check("blocked", ["menunggu", "Menunggu persetujuan", "tertahan"])
        self.check("deferred", ["ditunda"])
        self.check("skipped", ["dibatalkan"])
        self.check("todo", ["belum", "Belum mulai"])

    def test_markdown_and_emoji_decoration_is_ignored(self):
        self.check("done", ["**Done**", "`Done`", "✅ Done", "[Done](plan/x.md)", "~~Done~~", "  done  "])
        self.check("blocked", ["⛔ Blocked", "**Blocked**"])

    def test_anything_else_is_unknown_and_matching_is_by_prefix_only(self):
        self.check("unknown", ["", "maybe", "pending", "undone", "Not done", "awaiting", "redone", "tbd", "?"])


# ------------------------------------------------------------------------------------------------ parsing

class ParseTests(unittest.TestCase):
    def ids(self, text):
        return [r.id for r in pr.parse_rows(text, "p.md")]

    def test_hierarchical_ids_are_accepted(self):
        rows = [("M1", "a", "Done"), ("M1.P2", "b", "Done"), ("M1.P2.E3", "c", "Done"), ("M1.P2.E3.T4", "d", "Done"),
                ("m1.p2", "lower", "Done"), ("**M2**", "bold", "Done"), ("`M2.P1`", "code", "Done"),
                ("[M3.P1](m3.md)", "link", "Done"), ("M10.P20.T300", "big", "Done"), ("EPIC1.T2", "long", "Done")]
        self.assertEqual(self.ids(table(*rows)), ["M1", "M1.P2", "M1.P2.E3", "M1.P2.E3.T4", "M1.P2", "M2", "M2.P1",
                                                  "M3.P1", "M10.P20.T300", "EPIC1.T2"])

    def test_cells_that_are_not_ids_are_skipped(self):
        rows = [(c, "x", "Done") for c in ("Total", "1", "M", "M1.", "M1.P", ".M1", "v1.2", "M1 .P2", "M1-P2", "M1..P2",
                                           "1.M2", "-", "")]
        self.assertEqual(self.ids(table(*rows)), [])

    def test_only_tables_with_a_status_column_count(self):
        text = "| ID | Name | State |\n|---|---|---|\n| M1 | a | Done |\n\n" + table(("M2", "b", "Done"))
        self.assertEqual(self.ids(text), ["M2"])
        self.assertEqual(self.ids(table(("M1", "a", "Done")).replace("Status", "STATUS")), ["M1"])
        self.assertEqual(self.ids("| M1 | a | Done |\n"), [])  # no header and separator

    def test_tables_in_code_fences_are_skipped(self):
        text = "```\n" + table(("M1", "a", "Done")) + "```\n\n~~~md\n" + table(("M2", "b", "Done")) + "~~~\n" \
               + table(("M3", "c", "Done"))
        self.assertEqual(self.ids(text), ["M3"])

    def test_name_column_choice(self):
        def name(header, row):
            text = f"| {header} |\n|{'---|' * len(header.split('|'))}\n| {row} |\n"
            return pr.parse_rows(text, "p.md")[0].name
        self.assertEqual(name("ID | Owner | Title | Status", "M1 | owner-a | The title | Done"), "The title")
        self.assertEqual(name("ID | Summary | Status", "M1 | second column | Done"), "second column")
        self.assertEqual(name("ID | Status", "M1 | Done"), "M1")
        self.assertEqual(name("ID | Epic | Task | Status", "M1 | the epic | the task | Done"), "the epic")
        self.assertEqual(name("ID | Owner | Name | Status", "M1 | owner-a | Pipe \\| name | Done"), "Pipe | name")
        self.assertEqual(name("ID | ITEM | status", "M1 | cased | Done"), "cased")

    def test_optional_columns(self):
        text = ("| ID | Name | Owner | Estimate | Target | Done | Status |\n|---|---|---|---|---|---|---|\n"
                "| M1.T1 | a | owner-a | 3d | 2026-12-31 | 2026-12-01 | Done |\n"
                "| M1.T2 | b | | | | not a date | Todo |\n| M1.T3 | short |\n")
        first, second, third = pr.parse_rows(text, "p.md")
        self.assertEqual((first.owner, first.estimate, first.due, first.done, first.raw_status),
                         ("owner-a", "3d", "2026-12-31", datetime.date(2026, 12, 1), "Done"))
        self.assertIsNone(second.done)
        self.assertEqual(third.raw_status, "")  # a short row does not fail

    def test_impossible_date_is_ignored(self):
        text = "| ID | Name | Status | Done |\n|---|---|---|---|\n| M1 | a | Done | 2026-13-45 |\n"
        self.assertIsNone(pr.parse_rows(text, "p.md")[0].done)


# --------------------------------------------------------------------------------------------------- roll-up

class RollupTests(unittest.TestCase):
    def nodes(self, *rows):
        nodes, notes = pr.load_nodes(pr.parse_rows(table(*rows), "p.md"))
        pr.rollup(nodes)
        return nodes

    def test_nested_roll_up(self):
        nodes = self.nodes(("M1", "m", "Running"), ("M1.P1", "p1", "Running"), ("M1.P1.T1", "a", "Done"),
                           ("M1.P1.T2", "b", "Todo"), ("M1.P2", "p2", "Done"), ("M1.P2.T3", "c", "Done"),
                           ("M1.P2.T4", "d", "Done"))
        self.assertEqual((nodes["M1"].done, nodes["M1"].leaves, nodes["M1"].percent), (3, 4, 75))
        self.assertEqual((nodes["M1.P1"].done, nodes["M1.P1"].leaves, nodes["M1.P1"].percent), (1, 2, 50))
        self.assertEqual((nodes["M1.P2"].status, nodes["M1.P2"].percent), ("done", 100))
        self.assertEqual(nodes["M1"].status, "running")

    def test_a_parent_missing_its_own_row_is_made_from_its_children(self):
        nodes = self.nodes(("M1.P1.T1", "a", "Done"))
        self.assertEqual(sorted(nodes), ["M1", "M1.P1", "M1.P1.T1"])
        self.assertFalse(nodes["M1"].explicit)
        self.assertEqual((nodes["M1"].name, nodes["M1"].depth, nodes["M1.P1"].parent), ("M1", 1, "M1"))
        self.assertEqual(nodes["M1"].status, "done")

    def test_a_row_without_child_rows_is_a_leaf(self):
        nodes = self.nodes(("M1", "m", "Running"), ("M1.P1", "done program", "Done"), ("M1.P2", "open program", "Todo"))
        self.assertEqual((nodes["M1"].done, nodes["M1"].leaves), (1, 2))
        self.assertEqual(nodes["M1.P1"].status, "done")

    def test_a_parent_row_status_does_not_override_its_children(self):
        nodes = self.nodes(("M1", "m", "Done"), ("M1.T1", "a", "Todo"))
        self.assertEqual((nodes["M1"].status, nodes["M1"].percent), ("todo", 0))

    def test_superseded_rows_are_not_counted(self):
        nodes = self.nodes(("M1", "m", "Running"), ("M1.T1", "a", "Done"), ("M1.T2", "b", "Superseded"),
                           ("M1.P1", "old program", "Cancelled"), ("M1.P1.T1", "c", "Todo"), ("M1.P1.T2", "d", "Done"))
        self.assertEqual((nodes["M1"].done, nodes["M1"].leaves), (1, 1))
        self.assertTrue(nodes["M1.P1.T1"].excluded and nodes["M1.P1"].excluded)
        self.assertEqual(nodes["M1.P1"].leaves, 0)

    def test_a_node_with_only_superseded_children_has_nothing_to_count(self):
        nodes = self.nodes(("M1", "m", "Running"), ("M1.T1", "a", "Superseded"))
        self.assertEqual((nodes["M1"].leaves, nodes["M1"].percent, nodes["M1"].status), (0, 0, ""))

    def test_unknown_statuses_count_as_open(self):
        nodes = self.nodes(("M1.T1", "a", "Done"), ("M1.T2", "b", "maybe"))
        self.assertEqual((nodes["M1"].leaves, nodes["M1"].done, nodes["M1"].counts["unknown"]), (2, 1, 1))

    def test_percent_never_reaches_100_before_the_last_item(self):
        self.assertEqual([pr.share(n, 3) for n in (0, 1, 2, 3)], ["0/3 · 0%", "1/3 · 33%", "2/3 · 66%", "3/3 · 100%"])
        self.assertEqual(pr.share(4, 11), "4/11 · 36%")
        self.assertEqual(pr.share(999, 1000), "999/1000 · 99%")
        self.assertEqual(pr.share(0, 0), "0/0 · 0%")

    def test_a_node_percent_is_floored(self):
        nodes = self.nodes(("M1.T1", "a", "Done"), ("M1.T2", "b", "Done"), ("M1.T3", "c", "Todo"))
        self.assertEqual(nodes["M1"].percent, 66)
        nodes = self.nodes(*[(f"M1.T{i}", "t", "Done" if i < 200 else "Todo") for i in range(1, 201)])
        self.assertEqual(nodes["M1"].percent, 99)

    def test_derived_status(self):
        def status(**counts):
            return pr.node_status(pr.collections.Counter(counts))
        self.assertEqual(status(), "")
        self.assertEqual(status(done=2), "done")
        self.assertEqual(status(done=1, running=1), "running")
        self.assertEqual(status(todo=1, review=1), "running")      # something is active, something is not
        self.assertEqual(status(review=2), "review")
        self.assertEqual(status(done=1, review=1), "review")
        self.assertEqual(status(blocked=1, todo=1), "blocked")
        self.assertEqual(status(done=1, todo=1), "running")        # started, between tasks
        self.assertEqual(status(todo=3), "todo")
        self.assertEqual(status(deferred=2), "deferred")
        self.assertEqual(status(unknown=1), "unknown")

    def test_duplicate_ids_use_the_later_row_and_say_so(self):
        first = pr.parse_rows(table(("M1.T1", "from the tree", "Todo")), "plan/README.md")
        second = pr.parse_rows(table(("M1.T1", "from the program", "Done")), "plan/m1/p1.md")
        nodes, notes = pr.load_nodes(first + second)
        self.assertEqual((nodes["M1.T1"].name, nodes["M1.T1"].own_status), ("from the program", "done"))
        self.assertEqual(len(notes), 1)
        self.assertIn("plan/README.md:3", notes[0])
        _, quiet = pr.load_nodes(first + pr.parse_rows(table(("M1.T1", "same", "Todo")), "x.md"))
        self.assertEqual(quiet, [])

    def test_children_sort_numerically(self):
        nodes = self.nodes(("M1.T10", "a", "Todo"), ("M1.T2", "b", "Todo"), ("M1.T1", "c", "Todo"))
        self.assertEqual(nodes["M1"].children, ["M1.T1", "M1.T2", "M1.T10"])


# ---------------------------------------------------------------------------------------------------- dates

class DateTests(unittest.TestCase):
    def test_working_days(self):
        monday = datetime.date(2026, 11, 30)
        day = datetime.timedelta(days=1)
        self.assertEqual(pr.working_days(monday, monday + 6 * day), 5)       # Monday to Sunday
        self.assertEqual(pr.working_days(monday + 5 * day, monday + 6 * day), 0)  # Saturday and Sunday
        self.assertEqual(pr.working_days(monday, monday), 1)
        self.assertEqual(pr.working_days(monday + 5 * day, monday + 5 * day), 0)  # one Saturday
        self.assertEqual(pr.working_days(monday, monday - day), 0)             # an empty range
        for offset in range(7):  # any 14 calendar days hold exactly 10 working days
            start = monday + offset * day
            self.assertEqual(pr.working_days(start, start + 13 * day), 10)

    def test_add_working_days(self):
        thursday = datetime.date(2026, 12, 3)
        d = datetime.date
        self.assertEqual(pr.add_working_days(thursday, 1), d(2026, 12, 4))
        self.assertEqual(pr.add_working_days(thursday, 2), d(2026, 12, 7))   # over the weekend
        self.assertEqual(pr.add_working_days(thursday, 5), d(2026, 12, 10))
        self.assertEqual(pr.add_working_days(thursday, 10), d(2026, 12, 17))
        self.assertEqual(pr.add_working_days(thursday, 24), d(2027, 1, 6))
        self.assertEqual(pr.add_working_days(d(2026, 12, 4), 1), d(2026, 12, 7))   # Friday
        self.assertEqual(pr.add_working_days(d(2026, 12, 5), 1), d(2026, 12, 7))   # Saturday
        self.assertEqual(pr.add_working_days(d(2026, 12, 6), 1), d(2026, 12, 7))   # Sunday
        self.assertEqual(pr.add_working_days(d(2026, 12, 5), 5), d(2026, 12, 11))
        self.assertEqual(pr.add_working_days(d(2026, 12, 5), 0), d(2026, 12, 4))
        self.assertIsNone(pr.add_working_days(thursday, 10 ** 9))


# ------------------------------------------------------------------------------------------------------ git

class GitTests(Base):
    PLAN = {"plan/README.md": table(("M1", "Release", "Running"), ("M1.P1", "Core", "Running")),
            "plan/m1.md": table(("M1.P1.T1", "Schema", "Done"), ("M1.P1.T2", "Writer", "Todo"),
                                ("M1.P1.T3", "Reader", "In progress"), ("M1.P1.T4", "Index", "Blocked"),
                                ("M1.P1.T5", "Compactor", "Todo"), ("M1.P1.T6", "Backup", "Todo"),
                                ("M1.P1.T7", "Export", "Todo"), ("M1.P1.T40", "Other", "Todo"))}

    def landed(self, repo):
        return sorted(i["id"] for i in self.report(repo)["items"] if i["landed_in_git"])

    def test_a_cited_leaf_counts_as_done_and_is_listed_as_plan_out_of_date(self):
        repo = self.repo(self.PLAN)
        commit(repo, "feat(M1.P1.T2): writer", days_ago=3)
        report = self.report(repo)
        item = self.items(report)["M1.P1.T2"]
        self.assertEqual((item["status"], item["landed_in_git"]), ("done", True))
        self.assertEqual(report["plan_out_of_date"], [{"id": "M1.P1.T2", "name": "Writer", "plan_status": "Todo",
                                                       "landed": "2026-11-30"}])
        self.assertEqual(self.items(report)["M1.P1"]["done"], 2)

    def test_a_leaf_done_in_the_plan_is_not_out_of_date(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T1 schema", days_ago=3)
        self.assertEqual(self.report(repo)["plan_out_of_date"], [])

    def test_only_exact_upper_case_tokens_match(self):
        repo = self.repo(self.PLAN)
        for subject in ("fix M1.P1.T4x", "XM1.P1.T4", "m1.p1.t4 lower case", "M1.P1.T4.1 deeper", "see M1.P1.T4_2",
                        "M1.P1 only the program", "M1.P1.T40 is a different task"):
            commit(repo, subject)
        self.assertEqual(self.landed(repo), ["M1.P1.T40"])

    def test_tokens_in_ordinary_punctuation_match(self):
        repo = self.repo(self.PLAN)
        for subject in ("feat(M1.P1.T2): x", "[M1.P1.T3] y", "Fix M1.P1.T4.", "M1.P1.T5, M1.P1.T6 and more",
                        "Merge branch 'feat/M1.P1.T7'"):
            commit(repo, subject)
        self.assertEqual(self.landed(repo), ["M1.P1.T2", "M1.P1.T3", "M1.P1.T4", "M1.P1.T5", "M1.P1.T6", "M1.P1.T7"])

    def test_ranges_expand_over_the_last_segment(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T2-T4 batch")
        self.assertEqual(self.landed(repo), ["M1.P1.T2", "M1.P1.T3", "M1.P1.T4"])

    def test_bad_ranges_cite_only_the_first_id(self):
        for number, subject in enumerate(("M1.P1.T4-T2", "M1.P1.T4-E6", "M1.P1.T4-6", "M1.P1.T4-")):
            with self.subTest(subject=subject):
                repo = self.repo(self.PLAN, name=f"r{number}")
                commit(repo, subject)
                self.assertEqual(self.landed(repo), ["M1.P1.T4"])

    def test_ranges_are_capped(self):
        self.assertEqual(len(list(pr.cited_ids("M1.T1-T99999"))), pr.RANGE_LIMIT + 1)
        self.assertEqual(list(pr.cited_ids("M1-M3")), ["M1", "M2", "M3"])
        self.assertEqual(list(pr.cited_ids("nothing here, v1.2, ISO-27001")), [])

    def test_a_branch_other_than_the_default_marks_nothing(self):
        repo = self.repo(self.PLAN)
        git(repo, "checkout", "-q", "-b", "feat/work")
        commit(repo, "M1.P1.T2 on a feature branch")
        self.assertEqual(self.landed(repo), [])          # even while that branch is checked out
        git(repo, "checkout", "-q", "main")
        self.assertEqual(self.landed(repo), [])
        git(repo, "merge", "-q", "--no-ff", "-m", "merge feat", "feat/work")
        self.assertEqual(self.landed(repo), ["M1.P1.T2"])  # on the default branch now

    def test_other_default_branch_names(self):
        repo = self.repo(self.PLAN, branch="master")
        commit(repo, "M1.P1.T2 x")
        report = self.report(repo)
        self.assertEqual(report["default_branch"], "master")
        self.assertEqual(self.landed(repo), ["M1.P1.T2"])

    def test_no_default_branch_or_no_git_still_rolls_up(self):
        repo = self.repo(self.PLAN, branch="work")
        commit(repo, "M1.P1.T2 x")
        report = self.report(repo)
        self.assertFalse(report["git"]["available"])
        self.assertIn("no default branch", report["git"]["reason"])
        self.assertEqual(self.items(report)["M1.P1"]["done"], 1)
        self.assertTrue(any("git cross-check skipped" in n for n in report["notes"]))
        plain = self.tmp / "plain"
        write(plain / "plan/README.md", table(("M1", "a", "Done")))
        report = self.report(plain)
        self.assertEqual((report["git"]["available"], report["git"]["reason"]), (False, "not a git repository"))
        self.assertEqual(report["totals"]["percent"], 100)

    def test_a_superseded_leaf_stays_out_even_when_cited(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "a", "Superseded"), ("M1.T2", "b", "Todo"))})
        commit(repo, "M1.T1 and M1.T2")
        report = self.report(repo)
        self.assertEqual((report["totals"]["leaves"], report["totals"]["done"]), (1, 1))
        self.assertEqual(report["totals"]["not_counted"], 1)

    def test_a_leaf_under_a_superseded_parent_is_not_counted_even_when_cited(self):
        repo = self.repo({"plan/README.md": table(("M1", "m", "Running"), ("M1.P1", "p", "Dropped"),
                                                  ("M1.P1.T1", "a", "Todo"), ("M1.P2", "q", "Todo"))})
        commit(repo, "M1.P1.T1 x")
        report = self.report(repo)
        self.assertEqual((report["totals"]["leaves"], report["totals"]["done"]), (1, 0))
        self.assertEqual(report["plan_out_of_date"], [])

    def test_the_landing_date_is_the_first_citing_commit(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T2 start", days_ago=9)
        commit(repo, "M1.P1.T2 finish", days_ago=2)
        self.assertEqual(self.report(repo)["plan_out_of_date"][0]["landed"], "2026-11-24")


# ----------------------------------------------------------------------------------------------- pace

class PaceTests(Base):
    def plan(self, n_done_recent, n_open=7, extra=""):
        rows = [("M1", "Release", "Running")] + [(f"M1.T{i}", f"t{i}", "Todo") for i in range(1, n_done_recent + n_open + 1)]
        return {"plan/README.md": table(*rows) + extra}

    def land(self, repo, count, days_ago=2):
        for i in range(1, count + 1):
            commit(repo, f"M1.T{i} done", days_ago=days_ago)

    def test_fewer_than_three_points_give_no_estimate(self):
        for landed in (0, 1, 2):
            with self.subTest(landed=landed):
                repo = self.repo(self.plan(landed, 7), name=f"r{landed}")
                self.land(repo, landed)
                report = self.report(repo)
                self.assertFalse(report["pace"]["estimate"])
                self.assertIsNone(self.items(report)["M1"]["estimate_date"])
                if landed:
                    self.assertIn(f"only {landed} of the 3", report["pace"]["reason"])
                else:
                    self.assertIn("no item landed", report["pace"]["reason"])
                self.assertIn("Estimate basis: none", pr.render_text(report))

    def test_estimate_is_remaining_over_pace_in_working_days(self):
        repo = self.repo(self.plan(3, 7))
        self.land(repo, 3)
        report = self.report(repo)
        pace = report["pace"]
        self.assertEqual((pace["landed"], pace["working_days"], pace["per_working_day"], pace["estimate"]),
                         (3, 10, 0.3, True))
        # 7 remaining at 0.3 a working day = ceil(23.3) = 24 working days from Thursday 2026-12-03
        self.assertEqual(self.items(report)["M1"]["estimate_date"], "2027-01-06")
        self.assertIn("3 items landed in the last 14 days (10 working days) = 0.3 per working day",
                      pr.render_text(report))

    def test_exact_division_does_not_round_up(self):
        repo = self.repo(self.plan(5, 5))
        self.land(repo, 5)
        # 5 remaining at 0.5 a working day = 10 working days
        self.assertEqual(self.items(self.report(repo))["M1"]["estimate_date"], "2026-12-17")

    def test_the_window_is_the_last_14_calendar_days(self):
        repo = self.repo(self.plan(0, 10))
        commit(repo, "M1.T1 a", days_ago=13)   # the oldest day inside the window
        commit(repo, "M1.T2 b", days_ago=14)   # one day too old
        commit(repo, "M1.T3 c", days_ago=0)
        self.assertEqual(self.report(repo)["pace"]["landed"], 2)
        self.assertEqual(self.report(repo)["totals"]["done"], 3)   # still done, just not pace

    def test_the_done_column_dates_a_leaf_and_wins_over_git(self):
        plan = ("| ID | Name | Status | Done |\n|---|---|---|---|\n| M1 | r | Running | |\n"
                "| M1.T1 | a | Done | 2026-12-01 |\n| M1.T2 | b | Done | 2026-12-02 |\n"
                "| M1.T3 | c | Done | 2026-11-01 |\n| M1.T4 | d | Todo | 2026-12-02 |\n"
                "| M1.T5 | e | Done | 2026-12-30 |\n| M1.T6 | f | Done | 2026-12-03 |\n| M1.T7 | g | Todo | |\n")
        repo = self.repo({"plan/README.md": plan})
        commit(repo, "M1.T3 again", days_ago=1)  # the plan says done on 2026-11-01: that date wins
        pace = self.report(repo)["pace"]
        self.assertEqual(pace["landed"], 3)  # T1, T2, T6; T3 too old, T4 not done, T5 in the future
        self.assertTrue(pace["estimate"])

    def test_leaves_without_any_date_do_not_count(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "a", "Done"), ("M1.T2", "b", "Done"),
                                                  ("M1.T3", "c", "Done"), ("M1.T4", "d", "Todo"))})
        report = self.report(repo)
        self.assertEqual((report["pace"]["landed"], report["pace"]["estimate"]), (0, False))
        self.assertEqual(report["totals"]["done"], 3)

    def test_a_finished_node_has_no_estimate_and_weekend_landings_count(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "a", "Todo"), ("M1.T2", "b", "Todo"),
                                                  ("M1.T3", "c", "Todo"), ("M2.T1", "d", "Done"))})
        commit(repo, "M1.T1 sat", days_ago=5)   # Saturday 2026-11-28
        commit(repo, "M1.T2 sun", days_ago=4)
        commit(repo, "M1.T3 mon", days_ago=3)
        items = self.items(self.report(repo))
        self.assertEqual((items["M1"]["status"], items["M1"]["estimate_date"]), ("done", None))
        self.assertIsNone(items["M2"]["estimate_date"])


# --------------------------------------------------------------------------------------- cumulative estimates

class CumulativeEstimateTests(Base):
    """Work goes in plan order, so a row finishes when everything before it and itself are done at the pace."""

    def plan(self, *rows):
        """M0 holds three items done inside the window (pace 3 in 10 working days = 0.3 a day); rows are (id, status)."""
        lines = [(f"M0.T{i}", "Done", f"2026-12-0{i}") for i in (1, 2, 3)]
        lines += [(i, s, "") for i, s in rows]
        text = "| ID | Name | Status | Done |\n|---|---|---|---|\n" + "".join(
            f"| {i} | {i.lower()} | {s} | {d} |\n" for i, s, d in lines)
        self.built = getattr(self, "built", 0) + 1
        return self.items(self.report(self.repo({"plan/README.md": text}, name=f"repo{self.built}")))

    SHAPE = [("M1.P1.T1", "Todo"), ("M1.P1.T2", "Todo"), ("M1.P1.T3", "Todo"),
             ("M1.P2.T1", "Done"), ("M1.P2.T2", "Done"),
             ("M1.P3.T1", "Todo"), ("M1.P3.T2", "Todo"),
             ("M2.P1.T1", "Todo"), ("M2.P2.T1", "Todo"), ("M2.P2.T2", "Todo")]

    def test_estimates_accumulate_in_plan_order(self):
        items = self.plan(*self.SHAPE)
        got = {i: items[i]["estimate_date"] for i in ("M1.P1", "M1.P3", "M1", "M2.P1", "M2.P2", "M2")}
        # open items through each node: 3, 5, 5, 6, 8, 8 at 0.3 a working day from Thursday 2026-12-03
        self.assertEqual(got, {"M1.P1": "2026-12-17", "M1.P3": "2026-12-28", "M1": "2026-12-28",
                               "M2.P1": "2026-12-31", "M2.P2": "2027-01-11", "M2": "2027-01-11"})

    def test_a_later_node_never_finishes_before_an_earlier_one_at_its_level(self):
        items = self.plan(*self.SHAPE)
        for depth in (1, 2, 3):
            dates = [i["estimate_date"] for i in items.values() if i["depth"] == depth and i["estimate_date"]]
            with self.subTest(depth=depth):
                self.assertTrue(dates)
                self.assertEqual(dates, sorted(dates))
        self.assertLess(items["M1"]["estimate_date"], items["M2"]["estimate_date"])

    def test_the_last_open_program_ends_with_its_milestone(self):
        items = self.plan(*self.SHAPE)
        self.assertEqual(items["M1.P3"]["estimate_date"], items["M1"]["estimate_date"])
        self.assertEqual(items["M2.P2"]["estimate_date"], items["M2"]["estimate_date"])
        self.assertEqual(items["M2.P2.T2"]["estimate_date"], items["M2"]["estimate_date"])
        # when the last program is done, the milestone ends with the last program that is still open
        shape = [r for r in self.SHAPE if r[0] != "M1.P3.T1" and r[0] != "M1.P3.T2"] + [("M1.P3.T1", "Done")]
        items = self.plan(*shape)
        self.assertIsNone(items["M1.P3"]["estimate_date"])
        self.assertEqual(items["M1"]["estimate_date"], items["M1.P1"]["estimate_date"])

    def test_a_finished_node_in_the_middle_adds_nothing_and_has_no_estimate(self):
        with_done = self.plan(*self.SHAPE)
        without = self.plan(*[r for r in self.SHAPE if not r[0].startswith("M1.P2")])
        self.assertIsNone(with_done["M1.P2"]["estimate_date"])
        self.assertIsNone(with_done["M1.P2.T1"]["estimate_date"])
        for node in ("M1.P1", "M1.P3", "M1", "M2.P1", "M2.P2", "M2"):
            with self.subTest(node=node):
                self.assertEqual(with_done[node]["estimate_date"], without[node]["estimate_date"])

    def test_a_finished_milestone_has_no_estimate_and_the_next_starts_from_zero_of_it(self):
        items = self.plan(("M1.T1", "Done"), ("M2.T1", "Todo"), ("M2.T2", "Todo"))
        self.assertIsNone(items["M1"]["estimate_date"])
        self.assertEqual(items["M2"]["estimate_date"], "2026-12-14")   # 2 open items: ceil(6.7) = 7 working days

    def test_superseded_items_add_nothing(self):
        items = self.plan(("M1.T1", "Superseded"), ("M1.T2", "Todo"), ("M2.T1", "Todo"))
        self.assertEqual((items["M1"]["estimate_date"], items["M2"]["estimate_date"]), ("2026-12-09", "2026-12-14"))
        self.assertIsNone(items["M1.T1"]["estimate_date"])

    def test_plan_order_is_numeric_not_textual(self):
        items = self.plan(("M2.T1", "Todo"), ("M10.T1", "Todo"), ("M3.T1", "Todo"))
        self.assertEqual([items[m]["estimate_date"] for m in ("M2", "M3", "M10")],
                         ["2026-12-09", "2026-12-14", "2026-12-17"])   # 1, 2, 3 open items

    def test_open_before_end_counts_every_open_status(self):
        nodes, _ = pr.load_nodes(pr.parse_rows(table(("M1.T1", "a", "Blocked"), ("M1.T2", "b", "Done"),
                                                     ("M1.T3", "c", "Deferred"), ("M2.T1", "d", "maybe")), "p.md"))
        pr.rollup(nodes)
        self.assertEqual(pr.open_before_end(nodes), {"M1": 2, "M1.T1": 1, "M1.T2": 1, "M1.T3": 2, "M2": 3,
                                                     "M2.T1": 3})


# ------------------------------------------------------------------------------------------ review hardening

class HardeningTests(Base):
    PLAN = {"plan/README.md": table(("M1.P1.T2", "Writer", "Todo"), ("M1.P1.T4", "Index", "Todo"),
                                    ("M1.P1.T6", "Backup", "Todo"), ("M3", "Third", "Todo"))}

    def commit_at(self, repo, subject, date):
        env = dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        out = subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", subject],
                             capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)

    def landed(self, repo):
        return sorted(i["id"] for i in self.report(repo)["items"] if i["landed_in_git"])

    # F1
    def test_a_commit_dated_beyond_year_9999_does_not_crash(self):
        repo = self.repo(self.PLAN)
        self.commit_at(repo, "M1.P1.T2 far future", "@300000000000 +0000")
        code, out, err = self.run_main("--dir", str(repo))
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("None", out)
        report = self.report(repo)
        self.assertEqual(self.landed(repo), ["M1.P1.T2"])      # the commit still lands the item, without a date
        self.assertEqual(report["plan_out_of_date"][0]["landed"], None)
        self.assertIn("landed on an unknown date", pr.render_text(report))
        self.assertEqual(report["pace"]["landed"], 0)

    def test_commits_at_the_edges_of_the_clock(self):
        repo = self.repo(self.PLAN)
        self.commit_at(repo, "M1.P1.T2 epoch", "@0 +0000")
        self.commit_at(repo, "M1.P1.T4 last representable second", "@253402214399 +0000")
        self.assertEqual(self.run_main("--dir", str(repo))[0], 0)
        self.assertEqual(self.landed(repo), ["M1.P1.T2", "M1.P1.T4"])

    def test_absurd_numbers_in_ids_and_subjects_do_not_crash(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "a", "Todo"), ("M" + "9" * 5000 + ".T1", "huge", "Todo"))})
        commit(repo, "M1.T1" + "-T" + "9" * 5000)
        commit(repo, "M" + "9" * 5000 + ".T1 nope")
        self.assertEqual(self.run_main("--dir", str(repo))[0], 0)
        self.assertEqual(self.landed(repo), ["M1.T1"])
        self.assertEqual(self.report(repo)["milestones"], ["M1"])      # the huge ID never became a milestone

    def test_an_undated_commit_does_not_erase_a_date_in_either_order(self):
        for number, (older, newer) in enumerate((("@300000000000 +0000", stamp(2)), (stamp(2), "@300000000000 +0000"))):
            repo = self.repo(self.PLAN, name=f"r{number}")
            self.commit_at(repo, "M1.P1.T2 first", older)
            self.commit_at(repo, "M1.P1.T2 second", newer)
            with self.subTest(older=older):
                [entry] = self.report(repo)["plan_out_of_date"]
                self.assertEqual(entry["landed"], "2026-12-01")

    # F2
    def test_commits_mark_tasks_not_milestones(self):
        repo = self.repo(self.PLAN)
        commit(repo, "docs: draft the M3 plan")
        report = self.report(repo)
        self.assertEqual(self.items(report)["M3"]["status"], "todo")
        self.assertEqual((report["totals"]["done"], report["plan_out_of_date"]), (0, []))

    def test_a_program_row_without_tasks_can_still_land(self):
        repo = self.repo({"plan/README.md": table(("M1", "m", "Running"), ("M1.P1", "program", "Todo"))})
        commit(repo, "M1 and M1.P1 shipped")
        self.assertEqual(self.landed(repo), ["M1.P1"])

    # F3
    def test_a_huge_cell_parses_in_linear_time(self):
        n = 200000
        for name, cell in (("brackets", "[" * n), ("angles", "<" * n), ("pairs", "[a" * (n // 2)),
                           ("images", "![" * (n // 2)), ("plain", "x" * n), ("open link", "[" + "x" * n + "](")):
            for position in ("name", "id", "status"):
                row = {"name": f"| M1.T1 | {cell} | Done |", "id": f"| {cell}M1.T1 | n | Done |",
                       "status": f"| M1.T1 | n | {cell} |"}[position]
                text = HEADER + row + "\n"
                started = time.perf_counter()
                pr.parse_rows(text, "p.md")
                elapsed = time.perf_counter() - started
                with self.subTest(cell=name, position=position):
                    self.assertLess(elapsed, 1.0)

    def test_a_huge_commit_subject_is_scanned_in_linear_time(self):
        started = time.perf_counter()
        for subject in ("A" * 200000, "A1." * 70000 + "x", "A1-" * 70000):
            list(pr.cited_ids(subject))
        self.assertLess(time.perf_counter() - started, 1.0)

    def test_the_cut_cell_keeps_the_start_of_the_name(self):
        row = pr.parse_rows(HEADER + "| M1.T1 | " + "ab" * 50000 + " | Done |\n", "p.md")[0]
        self.assertEqual(row.name, ("ab" * 50000)[:pr.MAX_NAME])

    # F4
    def test_a_revert_commit_does_not_land_an_item(self):
        repo = self.repo(self.PLAN)
        commit(repo, 'Revert "M1.P1.T6 backup"')
        commit(repo, "Revert M1.P1.T4 plain subject")        # only the subject git writes is skipped
        self.assertEqual(self.landed(repo), ["M1.P1.T4"])

    def test_a_revert_un_lands_the_original(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T2 writer", days_ago=5)
        commit(repo, "M1.P1.T4 index", days_ago=4)
        commit(repo, 'Revert "M1.P1.T2 writer"', days_ago=3)
        report = self.report(repo)
        self.assertEqual(self.landed(repo), ["M1.P1.T4"])
        self.assertEqual([o["id"] for o in report["plan_out_of_date"]], ["M1.P1.T4"])
        self.assertEqual(self.items(report)["M1.P1.T2"]["status"], "todo")
        self.assertEqual(report["pace"]["landed"], 1)

    def test_a_revert_of_a_revert_lands_the_item_again(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T2 writer", days_ago=5)
        commit(repo, 'Revert "M1.P1.T2 writer"', days_ago=4)
        self.assertEqual(self.landed(repo), [])
        commit(repo, 'Revert "Revert "M1.P1.T2 writer""', days_ago=3)
        self.assertEqual(self.landed(repo), ["M1.P1.T2"])
        commit(repo, 'Revert "Revert "Revert "M1.P1.T2 writer"""', days_ago=2)      # three levels: reverted again
        self.assertEqual(self.landed(repo), [])

    def test_a_revert_cancels_one_older_citation_not_all(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T2 first", days_ago=6)
        commit(repo, "M1.P1.T2 second", days_ago=5)
        commit(repo, 'Revert "M1.P1.T2 second"', days_ago=4)
        self.assertEqual(self.landed(repo), ["M1.P1.T2"])             # the first citation still stands
        self.assertEqual(self.report(repo)["plan_out_of_date"][0]["landed"], "2026-11-27")

    def test_a_revert_with_no_original_changes_nothing(self):
        repo = self.repo(self.PLAN)
        commit(repo, 'Revert "M1.P1.T2 writer"', days_ago=4)
        commit(repo, "M1.P1.T4 index", days_ago=3)
        commit(repo, 'Revert "M1.P1.T9 unknown id"', days_ago=2)
        self.assertEqual(self.landed(repo), ["M1.P1.T4"])

    def test_a_task_cited_again_after_its_revert_is_landed(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T2 writer", days_ago=6)
        commit(repo, 'Revert "M1.P1.T2 writer"', days_ago=5)
        commit(repo, "M1.P1.T2 writer, take two", days_ago=4)
        self.assertEqual(self.landed(repo), ["M1.P1.T2"])
        self.assertEqual(self.report(repo)["plan_out_of_date"][0]["landed"], "2026-11-29")   # the take-two commit

    def test_reverts_are_matched_per_id_and_ranges_count(self):
        repo = self.repo(self.PLAN)
        commit(repo, "M1.P1.T2-T4 batch", days_ago=6)
        commit(repo, 'Revert "M1.P1.T4 batch"', days_ago=5)
        self.assertEqual(self.landed(repo), ["M1.P1.T2"])             # T3 is not in the plan; T4 is reverted
        self.assertEqual(list(pr.cited_ids("M1.P1.T2-T4")), ["M1.P1.T2", "M1.P1.T3", "M1.P1.T4"])

    def test_a_subject_of_many_nested_reverts_is_scanned_in_linear_time(self):
        nodes, _ = pr.load_nodes(pr.parse_rows(table(("M1.T1", "a", "Todo")), "p.md"))
        started = time.perf_counter()
        pr.mark_landed(nodes, [(0, 'Revert "' * 200001 + "M1.T1"), (0, 'Revert "' * 200000 + "M1.T1")])
        self.assertLess(time.perf_counter() - started, 1.0)
        # newest first: an odd count is a revert, so the even count older than it is cancelled
        self.assertFalse(nodes["M1.T1"].in_git)
        pr.mark_landed(nodes, [(0, 'Revert "' * 200000 + "M1.T1")])
        self.assertTrue(nodes["M1.T1"].in_git)                           # alone, an even count is a citation

    # F5
    def test_the_default_branch_name_is_escaped_in_the_estimate_basis(self):
        repo = self.repo(self.PLAN)
        name = "ev\u202eil\u200b"
        git(repo, "update-ref", f"refs/remotes/origin/{name}", "HEAD")
        git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{name}")
        report = self.report(repo)
        self.assertEqual(report["default_branch"], name)
        text = pr.render_text(report)
        for bad in ("\u202e", "\u200b"):
            self.assertNotIn(bad, text)
        self.assertIn("ev\\u202eil\\u200b", text)
        self.assertIn("commit subjects on ev\\u202eil", text)

    # F6
    def test_a_symlinked_parent_cannot_pull_in_files_from_outside_the_project(self):
        repo = self.repo(self.PLAN)
        outside = self.tmp / "outside"
        write(outside / "plan/leak.md", table(("M9.T1", "leaked", "Done")))
        write(outside / "ROADMAP.md", table(("M9.T2", "leaked", "Done")))
        (repo / "docs").symlink_to(outside, target_is_directory=True)
        report = self.report(repo)
        self.assertNotIn("M9", report["milestones"])
        self.assertTrue(any("docs/plan" in n and "outside the project" in n for n in report["notes"]), report["notes"])

    def test_plan_option_rejects_paths_outside_the_project(self):
        repo = self.repo(self.PLAN)
        outside = self.tmp / "outside"
        write(outside / "p.md", table(("M9.T1", "leaked", "Done")))
        (repo / "link").symlink_to(outside, target_is_directory=True)
        for given in (str(outside / "p.md"), str(outside), "link", "link/p.md", "../outside/p.md"):
            with self.subTest(given=given):
                code, out, err = self.run_main("--dir", str(repo), "--plan", given)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("outside the project", err)
        write(repo / "inside/p.md", table(("M7.T1", "ok", "Done")))
        self.assertEqual(self.run_main("--dir", str(repo), "--plan", str(repo / "inside/p.md"))[0], 0)

    def test_a_project_reached_through_a_symlink_still_works(self):
        repo = self.repo(self.PLAN)
        (self.tmp / "alias").symlink_to(repo, target_is_directory=True)
        self.assertEqual(self.run_main("--dir", str(self.tmp / "alias"))[0], 0)

    def test_exit_3_says_why_when_every_plan_source_was_skipped(self):
        repo = self.repo()
        outside = self.tmp / "outside"
        write(outside / "plan/README.md", table(("M9.T1", "leaked", "Done")))
        (repo / "docs").symlink_to(outside, target_is_directory=True)
        code, out, err = self.run_main("--dir", str(repo))
        self.assertEqual((code, out), (3, ""))
        self.assertIn("no plan files found", err)
        self.assertIn("docs/plan is outside the project folder", err)
        self.assertIn("Status column", err)                 # the layout hint is still there

    def test_exit_3_says_why_when_a_plan_file_was_too_big(self):
        repo = self.repo()
        write(repo / "plan/big.md", "| ID | Name | Status |\n|---|---|---|\n" + "x" * (pr.MAX_PLAN_BYTES + 1))
        code, _, err = self.run_main("--dir", str(repo))
        self.assertEqual(code, 3)
        self.assertIn("plan/big.md is over 2 MiB", err)

    # F7
    def test_rows_without_a_leading_pipe_are_read(self):
        text = ("ID | Name | Status\n--- | --- | ---\nM1.T1 | first | Done\nM1.T2 | second | Todo |\n"
                "| M1.T3 | third | Todo |\n\nM1.T4 | after a blank line | Done\n")
        self.assertEqual([r.id for r in pr.parse_rows(text, "p.md")], ["M1.T1", "M1.T2", "M1.T3"])
        mixed = HEADER + "M2.T1 | no leading pipe | Done\nM2.T2 | short row\nplain prose line\nM2.T3 | x | Done\n"
        self.assertEqual([r.id for r in pr.parse_rows(mixed, "p.md")], ["M2.T1", "M2.T2"])

    def test_prose_with_a_pipe_does_not_start_a_table(self):
        text = "use a | b or --- | --- here\nM1.T1 | x | Done\n"
        self.assertEqual(pr.parse_rows(text, "p.md"), [])

    # F8
    def test_symbols_and_more_words_map_to_statuses(self):
        for word, expected in (("✅", "done"), ("✅ shipped", "done"), ("⛔", "blocked"), ("⛔ stuck", "blocked"),
                               ("✅ Superseded", "skipped"), ("⛔ Done", "done"), ("Ready for review", "review"),
                               ("ready-for-review", "review"), ("Proses", "running"), ("Dalam proses", "running"),
                               ("🚀", "unknown"), ("🚀 Done", "done"), ("✔", "unknown"), ("ready", "unknown"),
                               ("processing", "unknown")):
            with self.subTest(word=word):
                self.assertEqual(pr.normalize_status(word), expected)

    # F10
    def test_ids_glued_to_other_text_do_not_match(self):
        self.assertEqual(list(pr.cited_ids("vM1.P1.T4 and 1.M1.P1.T4 and xM1.P1.T4")), [])
        repo = self.repo(self.PLAN)
        commit(repo, "vM1.P1.T4")
        commit(repo, "1.M1.P1.T4")
        self.assertEqual(self.landed(repo), [])

    def test_commit_messages_in_other_encodings_do_not_crash(self):
        repo = self.repo({"plan/README.md": table(("M1.T2", "a", "Todo"), ("M1.T5", "b", "Todo"))})
        latin1 = subprocess.run(["git", "-C", str(repo), "-c", "i18n.commitEncoding=latin1", "commit", "-q",
                                 "--allow-empty", "-F", "-"], input=b"M1.T2 caf\xff\n", capture_output=True)
        self.assertEqual(latin1.returncode, 0, latin1.stderr)
        self.raw_commit(repo, b"M1.T5 caf\xff\xfe broken bytes\n")
        code, out, err = self.run_main("--dir", str(repo), "--json")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.landed(repo), ["M1.T2", "M1.T5"])

    def raw_commit(self, repo, message):
        """A commit object written byte for byte, which git commit would re-encode: invalid UTF-8 in the message."""
        def plumbing(*args, data=None):
            out = subprocess.run(["git", "-C", str(repo)] + list(args), input=data, capture_output=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            return out.stdout.decode().strip()
        tree, parent = plumbing("rev-parse", "HEAD^{tree}"), plumbing("rev-parse", "HEAD")
        when = int((NOW - datetime.timedelta(days=2)).timestamp())
        who = f"t <t@example.invalid> {when} +0000".encode()
        body = b"tree " + tree.encode() + b"\nparent " + parent.encode() + b"\nauthor " + who + b"\ncommitter " + who \
            + b"\n\n" + message
        sha = plumbing("hash-object", "-t", "commit", "-w", "--stdin", data=body)
        plumbing("update-ref", "refs/heads/main", sha)

    # F12
    def test_without_dir_the_top_of_the_git_repository_is_used(self):
        repo = self.repo(self.PLAN)
        nested = repo / "services" / "api"
        nested.mkdir(parents=True)
        previous = os.getcwd()
        os.chdir(nested)
        self.addCleanup(os.chdir, previous)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr.main(["--json"], now=NOW)
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertEqual(json.loads(out.getvalue())["root"], str(repo))

    def test_without_dir_and_without_git_the_current_folder_is_used(self):
        folder = self.tmp / "plain"
        write(folder / "plan/README.md", table(("M1.T1", "a", "Done")))
        previous = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, previous)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(pr.main(["--json"], now=NOW), 0)
        self.assertEqual(json.loads(out.getvalue())["root"], str(folder))

    # design note
    def test_the_estimate_basis_says_blocked_and_deferred_items_stay_in_the_queue(self):
        plan = ("| ID | Name | Status | Done |\n|---|---|---|---|\n| M0.T1 | a | Done | 2026-12-01 |\n"
                "| M0.T2 | b | Done | 2026-12-02 |\n| M0.T3 | c | Done | 2026-12-03 |\n"
                "| M1.T1 | d | Blocked | |\n| M1.T2 | e | Deferred | |\n")
        report = self.report(self.repo({"plan/README.md": plan}))
        self.assertIn("blocked and deferred items stay in the queue", pr.render_text(report))
        self.assertEqual(self.items(report)["M1"]["estimate_date"], "2026-12-14")     # 2 open items, both counted


# ------------------------------------------------------------------------------------------------ discovery

class DiscoveryTests(Base):
    def found(self, root, overrides=()):
        return sorted(pr.relative(p, root) for p in pr.discover_plans(root, overrides)[0])

    def test_every_documented_location_is_read(self):
        root = self.tmp / "p"
        for rel in ("plan/a.md", "plans/b.md", ".plan/c.md", "docs/plan/d.md", "docs/plans/e.md", "ROADMAP.md",
                    "PLAN.md", "plan/sub/f.md", "docs/plans/sub/g.markdown"):
            write(root / rel)
        self.assertEqual(self.found(root), sorted(["PLAN.md", "ROADMAP.md", ".plan/c.md", "docs/plan/d.md",
                                                   "docs/plans/e.md", "docs/plans/sub/g.markdown", "plan/a.md",
                                                   "plan/sub/f.md", "plans/b.md"]))

    def test_other_places_depth_three_and_other_files_are_not_read(self):
        root = self.tmp / "p"
        for rel in ("plan/a/b/deep.md", "notes/plan.md", "README.md", "docs/ROADMAP.md", "plan/data.csv"):
            write(root / rel)
        self.assertEqual(self.found(root), [])

    def test_symlinks_are_not_followed(self):
        root = self.tmp / "p"
        outside = write(self.tmp / "outside/secret.md", table(("M1", "leak", "Done")))
        (root / "plan").mkdir(parents=True)
        (root / "plan/link.md").symlink_to(outside)
        (root / "plans").symlink_to(outside.parent, target_is_directory=True)
        (root / "ROADMAP.md").symlink_to(outside)
        self.assertEqual(self.found(root), [])

    def test_plan_option_replaces_the_search(self):
        root = self.tmp / "p"
        write(root / "plan/a.md", table(("M1", "a", "Done")))
        write(root / "other/b.md", table(("M2", "b", "Done")))
        write(root / "other/c.txt", "x")
        self.assertEqual(self.found(root, ["other"]), ["other/b.md"])
        self.assertEqual(self.found(root, ["other/b.md", "plan/a.md"]), ["other/b.md", "plan/a.md"])
        self.assertEqual(self.found(root, [str(root / "other/b.md")]), ["other/b.md"])
        for bad in ("other/c.txt", "missing", "missing.md"):
            with self.subTest(bad=bad), self.assertRaises(pr.UsageError):
                pr.discover_plans(root, [bad])

    def test_deeper_files_win_over_the_tree_table(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "tree", "Todo")),
                          "plan/sub/p.md": table(("M1.T1", "detail", "Done"))})
        report = self.report(repo)
        self.assertEqual(self.items(report)["M1.T1"]["name"], "detail")
        self.assertEqual(report["plan_files"], ["plan/README.md", "plan/sub/p.md"])

    def test_crlf_files_with_a_byte_order_mark_are_read(self):
        root = self.tmp / "p"
        path = root / "plan" / "README.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xef\xbb\xbf" + table(("M1.T1", "a", "Done")).replace("\n", "\r\n").encode())
        report = pr.build_report(root, now=NOW)
        self.assertEqual((report["totals"]["done"], report["items"][1]["name"]), (1, "a"))

    def test_big_files_are_skipped_with_a_note(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "a", "Done"))})
        write(repo / "plan/big.md", "| ID | Name | Status |\n|---|---|---|\n" + "x" * (pr.MAX_PLAN_BYTES + 1))
        report = self.report(repo)
        self.assertEqual(report["plan_files"], ["plan/README.md"])
        self.assertTrue(any("plan/big.md is over 2 MiB" in n for n in report["notes"]))


# ------------------------------------------------------------------------------------------------- output

class OutputTests(Base):
    PLAN = {"plan/README.md": table(
        ("M1", "Foundation", "Done"), ("M1.P1", "Core API", "Done"),
        ("M2", "First release", "Running"), ("M2.P1", "Storage", "Running"), ("M2.P2", "Reports", "Todo"),
        ("M3", "Scale", "Planned"), ("M3.P1", "Sharding", "Not started")),
        "plan/m1.md": table(("M1.P1.T1", "a", "Done"), ("M1.P1.T2", "b", "Done")),
        "plan/m2.md": table(("M2.P1.T1", "Schema", "Done"), ("M2.P1.T2", "Writer", "Todo"),
                            ("M2.P1.T3", "Reader", "In progress"), ("M2.P1.T4", "Index", "Blocked"),
                            ("M2.P1.T5", "Compactor", "Todo"), ("M2.P1.T6", "Backup", "Todo"),
                            ("M2.P2.T1", "Chart", "Todo"), ("M2.P2.T2", "Table", "maybe"))}

    def fixture(self):
        repo = self.repo(self.PLAN)
        for i, task in enumerate(("M2.P1.T2", "M2.P1.T5", "M2.P1.T6"), 1):
            commit(repo, f"feat({task}): work", days_ago=i)
        return repo

    def test_text_output_of_the_fixture(self):
        code, out, err = self.run_main("--dir", str(self.fixture()))
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("Plan: 6 of 11 items done (54%)"), lines[0])
        self.assertEqual(lines[2].split(), ["Item", "Progress", "Status", "Estimate"])
        self.assertIn("1 finished milestone (M1)", out)
        # Open items in plan order: M2.P1 has 2, M2.P2 has 2, M3 has 1; at 0.3 a working day from Thursday 2026-12-03:
        # 2 -> ceil(6.7) = 7 days (12-14), 4 -> ceil(13.3) = 14 days (12-23), 5 -> ceil(16.7) = 17 days (12-28)
        self.assertRegex(out, r"First release \(M2\)\s+\d+/\d+ · 50%\s+running\s+est 2026-12-23")
        self.assertRegex(out, r"  └ Storage \(M2\.P1\)\s+\d+/\d+ · 66%\s+running\s+est 2026-12-14")
        self.assertRegex(out, r"  └ Reports \(M2\.P2\)\s+0/\d+ · 0%\s+todo\s+est 2026-12-23")
        self.assertRegex(out, r"Scale \(M3\)\s+0/\d+ · 0%\s+todo\s+est 2026-12-28")
        self.assertNotIn("Sharding", out)            # a later milestone is one row
        self.assertIn("Blocked\n  Index (M2.P1.T4) [blocked]", out)
        self.assertIn("Running\n  Reader (M2.P1.T3) [running]", out)
        self.assertIn("Plan out of date", out)
        self.assertIn("Writer (M2.P1.T2): plan says Todo, landed 2026-12-02", out)
        self.assertIn("Unknown statuses\n  Table (M2.P2.T2): \"maybe\" (plan/m2.md:", out)
        self.assertIn("In flight\n  main: no upstream configured", out)
        self.assertIn("Estimate basis: 3 items landed in the last 14 days (10 working days)", out)
        self.assertLess(out.index("Item"), out.index("In flight"))
        self.assertLess(out.index("In flight"), out.index("Plan out of date"))
        self.assertLess(out.index("Plan out of date"), out.index("Unknown statuses"))
        self.assertLess(out.index("Unknown statuses"), out.index("Estimate basis"))
        self.assertLessEqual(len(lines), 40)         # one screen

    def test_json_has_the_same_data(self):
        code, out, _ = self.run_main("--dir", str(self.fixture()), "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["totals"]["leaves"], 11)
        self.assertEqual(data["totals"]["done"], 6)
        self.assertEqual(data["milestones"], ["M1", "M2", "M3"])
        self.assertEqual(data["running"], ["M2.P1.T3"])
        self.assertEqual(data["blocked"], ["M2.P1.T4"])
        self.assertEqual([o["id"] for o in data["plan_out_of_date"]], ["M2.P1.T2", "M2.P1.T5", "M2.P1.T6"])
        self.assertEqual(data["unknown_statuses"][0]["id"], "M2.P2.T2")
        self.assertEqual(data["default_branch"], "main")
        self.assertEqual(data["pace"]["landed"], 3)
        self.assertEqual(data["in_flight"]["unpushed_default"], None)
        item = {i["id"]: i for i in data["items"]}["M2"]
        self.assertEqual((item["leaves"], item["done"], item["percent"], item["children"]),
                         (8, 4, 50, ["M2.P1", "M2.P2"]))

    def test_finished_milestones_collapse_into_one_row(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "a", "Done"), ("M2.T1", "b", "Done"), ("M3.T1", "c", "Done"),
                                                  ("M4.T1", "d", "Todo"))})
        out = pr.render_text(self.report(repo))
        self.assertIn("3 finished milestones (M1, M2, M3)", out)
        self.assertEqual(out.count("finished milestone"), 1)
        self.assertEqual(out.count("(M1"), 1)

    def test_an_idle_milestone_with_no_progress_shows_no_program_rows(self):
        repo = self.repo({"plan/README.md": table(("M1.P1.T1", "a", "Todo"), ("M1.P2.T1", "b", "Todo"))})
        out = pr.render_text(self.report(repo))
        self.assertNotIn("└", out)

    def test_many_programs_are_cut_to_a_screen(self):
        rows = [("M1.P%d.T1" % i, "t", "Done" if i < 15 else "Todo") for i in range(1, 21)]
        repo = self.repo({"plan/README.md": table(*rows)})
        out = pr.render_text(self.report(repo))
        self.assertEqual(out.count("└"), 6 + 1)  # 5 open programs, plus the line that counts the finished ones
        self.assertIn("14 finished programs not shown", out)
        rows = [("M1.P%d.T1" % i, "t", "Todo") for i in range(1, 21)] + [("M1.P99.T1", "d", "In progress")]
        out = pr.render_text(self.report(self.repo({"plan/README.md": table(*rows)}, name="r2")))
        self.assertEqual(out.count("└"), pr.ROW_LIMIT + 1)
        self.assertIn(f"{21 - pr.ROW_LIMIT} more: ccrew progress M1", out)

    def test_names_cannot_forge_lines_or_inject_control_characters(self):
        name = "evil\u200b\x1b[31m red FAKE| 100% |\u202etxt.exe\x00\x7f"
        text = ("| ID | Name | Status |\n|---|---|---|\n| M1 | Real | Running |\n"
                "| M1.T1 | " + name.replace("|", "\\|") + " | maybe\x1b |\n| M1.T2 | ok | Blocked |\n")
        repo = self.repo({"plan/README.md": text})
        out = pr.render_text(self.report(repo))
        for bad in ("\x1b", "\r", "\u202e", "\x00", "\x7f", "\u200b"):
            self.assertNotIn(bad, out)
        self.assertIn("\\x1b[31m", out)
        self.assertIn("\\u202e", out)
        self.assertIn("\\u200b", out)
        self.assertIn('"maybe\\x1b"', out)
        self.assertFalse(any(line.startswith("FAKE") for line in out.splitlines()))
        data = self.report(repo)
        self.assertTrue({i["id"]: i for i in data["items"]}["M1.T1"]["name"].startswith("evil\u200b\x1b[31m"))  # data intact

    def test_unicode_names_are_kept(self):
        repo = self.repo({"plan/README.md": table(("M1", "Tahap pertama: peluncuran", "Berjalan"),
                                                  ("M1.T1", "Пример задачи", "Selesai"), ("M1.T2", "日本語のタスク", "Belum"),
                                                  ("M1.T3", "emoji 🚀 ok", "Menunggu"))})
        out = pr.render_text(self.report(repo))
        for text in ("Tahap pertama: peluncuran", "Пример задачи", "日本語のタスク", "emoji 🚀 ok"):
            self.assertIn(text, out)
        self.assertEqual(self.report(repo)["totals"]["counts"], {"done": 1, "todo": 1, "blocked": 1})

    def test_long_names_are_cut(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "n" * 300, "Todo"))})
        out = self.run_main("M1", "--dir", str(repo))[1]
        [row] = [line for line in out.splitlines() if "(M1.T1)" in line]
        self.assertLess(len(row), 100)
        self.assertRegex(out, r"n{20,}… \(M1\.T1\)")   # the ID stays visible when the name is cut
        self.assertEqual(self.items(self.report(repo))["M1.T1"]["name"], "n" * pr.MAX_NAME)

    def test_lists_are_capped_with_a_count_of_the_rest(self):
        rows = [("M1", "m", "Running")] + [(f"M1.T{i}", f"task {i}", "In progress") for i in range(1, 9)]
        out = pr.render_text(self.report(self.repo({"plan/README.md": table(*rows)})))
        self.assertEqual(out.count("[running]"), pr.LIST_LIMIT)
        self.assertIn("... and 3 more", out)

    def test_an_id_shows_its_children(self):
        repo = self.fixture()
        code, out, _ = self.run_main("M2", "--dir", str(repo))
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("First release (M2): 4 of 8 items done (50%)"), lines[0])
        self.assertIn("Storage (M2.P1)", out)
        self.assertIn("Reports (M2.P2)", out)
        self.assertNotIn("Foundation", out)
        self.assertNotIn("Scale", out)
        self.assertNotIn("M1.P1", out)

    def test_an_id_whose_children_are_leaves_lists_the_open_ones(self):
        repo = self.fixture()
        code, out, _ = self.run_main("m2.p1", "--dir", str(repo))   # case does not matter
        self.assertEqual(code, 0)
        self.assertIn("Reader (M2.P1.T3)", out)
        self.assertIn("Index (M2.P1.T4)", out)
        table_part = out.split("Plan out of date")[0]
        self.assertNotIn("Schema (M2.P1.T1)", table_part)   # done
        self.assertNotIn("Writer (M2.P1.T2)", table_part)   # landed in git: done
        self.assertIn("4 finished items not shown.", out)
        self.assertNotIn("Chart", out)                   # another program
        self.assertNotIn("Table (M2.P2.T2)", out)        # its unknown status is outside this node
        data = json.loads(self.run_main("M2.P1", "--dir", str(repo), "--json")[1])
        self.assertEqual(data["focus"], "M2.P1")
        self.assertEqual(data["focus_view"]["open"], ["M2.P1.T3", "M2.P1.T4"])
        by_id = {i["id"]: i for i in data["items"]}
        self.assertEqual((by_id["M2.P1.T3"]["estimate_date"], by_id["M2.P1.T4"]["estimate_date"]),
                         ("2026-12-09", "2026-12-14"))   # 1 and 2 open items in plan order
        self.assertIsNone(by_id["M2.P1.T1"]["estimate_date"])                    # done: no estimate
        self.assertEqual(data["focus_view"]["done"], 4)
        self.assertEqual(data["totals"]["leaves"], 6)
        self.assertEqual(data["blocked"], ["M2.P1.T4"])
        self.assertEqual(data["unknown_statuses"], [])

    def test_an_id_that_is_a_leaf_shows_its_row(self):
        repo = self.fixture()
        code, out, _ = self.run_main("M2.P1.T3", "--dir", str(repo))
        self.assertEqual(code, 0)
        self.assertIn("Reader (M2.P1.T3)", out)
        self.assertIn("running", out)

    def test_unknown_or_malformed_ids_are_usage_errors(self):
        repo = self.fixture()
        for argument in ("M9", "M2.P9", "nonsense", "M2.", "../etc"):
            with self.subTest(argument=argument):
                code, out, err = self.run_main(argument, "--dir", str(repo))
                self.assertEqual((code, out), (2, ""))
                self.assertIn("progress.py:", err)
        self.assertIn("top-level IDs: M1, M2, M3", self.run_main("M9", "--dir", str(repo))[2])

    def test_no_plan_exits_3_with_the_expected_layout(self):
        repo = self.repo()
        code, out, err = self.run_main("--dir", str(repo))
        self.assertEqual((code, out), (3, ""))
        self.assertIn("no plan files found", err)
        for hint in ("plan/", "ROADMAP.md", "Status column", "| ID | Name | Owner | Status | Target |", "--plan PATH"):
            self.assertIn(hint, err)

    def test_plan_files_without_work_items_exit_3(self):
        repo = self.repo({"plan/README.md": "# Plan\n\n| ID | Name | State |\n|---|---|---|\n| M1 | a | Done |\n"})
        code, _, err = self.run_main("--dir", str(repo))
        self.assertEqual(code, 3)
        self.assertIn("1 plan file found, but no table with a Status column", err)

    def test_usage_errors(self):
        repo = self.repo(self.PLAN)
        self.assertEqual(self.run_main("--dir", str(self.tmp / "missing"))[0], 2)
        self.assertEqual(self.run_main("--dir", str(repo), "--plan", "nope.md")[0], 2)
        self.assertEqual(self.run_main("--dir", str(repo), "--bogus")[0], 2)
        self.assertEqual(self.run_main("--dir", str(repo), "M1", "M2")[0], 2)
        code, out, _ = self.run_main("--help")
        self.assertEqual(code, 0)
        self.assertIn("--plan", out)

    def test_plan_option_reads_another_file(self):
        repo = self.repo()
        write(repo / "elsewhere/p.md", table(("M7.T1", "x", "Done")))
        code, out, _ = self.run_main("--dir", str(repo), "--plan", "elsewhere/p.md", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["milestones"], ["M7"])

    def test_output_survives_an_ascii_terminal(self):
        repo = self.fixture()
        raw = io.BytesIO()
        ascii_out = io.TextIOWrapper(raw, encoding="ascii", errors="strict")
        with contextlib.redirect_stdout(ascii_out):
            code = pr.main(["--dir", str(repo)], now=NOW)
        ascii_out.flush()
        self.assertEqual(code, 0)
        text = raw.getvalue().decode("ascii")
        self.assertIn("4/8 - 50%", text)
        self.assertIn("` Storage", text)


# ------------------------------------------------------------------------------------------------- in flight

class InFlightTests(Base):
    PLAN = {"plan/README.md": table(("M1.T1", "a", "Todo"))}

    def flight(self, repo):
        return self.report(repo)["in_flight"]

    def clone_with_remote(self):
        remote = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        repo = self.repo(self.PLAN)
        git(repo, "remote", "add", "origin", str(remote))
        git(repo, "push", "-q", "-u", "origin", "main")
        return repo

    def test_unpushed_commits_of_the_default_branch(self):
        repo = self.clone_with_remote()
        flight = self.flight(repo)
        self.assertEqual((flight["unpushed_default"], flight["default_upstream"]), (0, "origin/main"))
        self.assertIn("main: pushed", pr.render_text(self.report(repo)))
        commit(repo, "one")
        commit(repo, "two")
        self.assertEqual(self.flight(repo)["unpushed_default"], 2)
        self.assertIn("main: 2 commits not pushed to origin/main", pr.render_text(self.report(repo)))

    def test_without_an_upstream_the_count_is_unknown_not_zero(self):
        flight = self.flight(self.repo(self.PLAN))
        self.assertIsNone(flight["unpushed_default"])

    def test_commits_on_other_branches_are_counted_apart(self):
        repo = self.clone_with_remote()
        git(repo, "checkout", "-q", "-b", "feat/x")
        git(repo, "push", "-q", "-u", "origin", "feat/x")
        commit(repo, "work")
        flight = self.flight(repo)
        self.assertEqual((flight["unpushed_default"], flight["unpushed_other_branches"]), (0, 1))

    def test_unmerged_branches_are_listed_and_merged_ones_are_not(self):
        repo = self.repo(self.PLAN)
        git(repo, "branch", "merged")
        git(repo, "checkout", "-q", "-b", "wip/one")
        commit(repo, "work")
        git(repo, "checkout", "-q", "main")
        flight = self.flight(repo)
        self.assertEqual(flight["unmerged_branches"], ["wip/one"])
        self.assertIn("1 local branch not merged into main: wip/one", pr.render_text(self.report(repo)))

    def test_worktrees_are_relative_and_those_outside_cache_are_flagged(self):
        repo = self.repo(self.PLAN)
        inside = repo / ".cache" / "20261203_worktrees" / "feat"
        git(repo, "worktree", "add", "-q", str(inside), "-b", "feat/inside")
        outside = self.tmp / "sibling-wt"
        git(repo, "worktree", "add", "-q", str(outside), "-b", "feat/outside")
        loose = repo / ".claude" / "worktrees" / "agent1"
        git(repo, "worktree", "add", "-q", str(loose), "-b", "feat/loose")
        by_path = {w["path"]: w for w in self.flight(repo)["worktrees"]}
        self.assertEqual(sorted(by_path), ["../sibling-wt", ".cache/20261203_worktrees/feat", ".claude/worktrees/agent1"])
        self.assertFalse(by_path[".cache/20261203_worktrees/feat"]["outside_cache"])
        self.assertTrue(by_path["../sibling-wt"]["outside_cache"])
        self.assertTrue(by_path[".claude/worktrees/agent1"]["outside_cache"])
        self.assertEqual(by_path["../sibling-wt"]["branch"], "feat/outside")
        text = pr.render_text(self.report(repo))
        self.assertIn("3 linked worktrees", text)
        self.assertIn("../sibling-wt [feat/outside] (outside .cache/<YYYYMMDD>_worktrees/)", text)
        self.assertNotIn(str(self.tmp), text)           # no absolute paths

    def test_running_inside_a_linked_worktree_reports_paths_from_the_main_checkout(self):
        repo = self.repo({"plan/README.md": table(("M1.T1", "a", "Todo"))})
        inside = repo / ".cache" / "20261203_worktrees" / "feat"
        git(repo, "worktree", "add", "-q", str(inside), "-b", "feat/inside")
        report = pr.build_report(inside, now=NOW)
        self.assertEqual([w["path"] for w in report["in_flight"]["worktrees"]], [".cache/20261203_worktrees/feat"])
        self.assertFalse(report["in_flight"]["worktrees"][0]["outside_cache"])


# ---------------------------------------------------------------------------------------------- read-only

class ReadOnlyTests(Base):
    @staticmethod
    def snapshot(root):
        state = {}
        for current, dirs, files in os.walk(root):
            for name in files + dirs:
                path = Path(current) / name
                st = path.lstat()
                state[str(path.relative_to(root))] = (st.st_size, st.st_mtime_ns)
        return state

    def test_nothing_is_written_not_even_inside_dot_git(self):
        repo = self.repo(OutputTests.PLAN)
        commit(repo, "M2.P1.T2 x")
        git(repo, "worktree", "add", "-q", str(repo / ".cache/20261203_worktrees/w"), "-b", "w")
        git(repo, "status", "-s")   # settle the index and its timestamps first
        before = self.snapshot(self.tmp)
        for argv in (["--dir", str(repo)], ["--dir", str(repo), "--json"], ["M2", "--dir", str(repo)]):
            self.assertEqual(self.run_main(*argv)[0], 0)
        self.assertEqual(self.snapshot(self.tmp), before)

    def test_git_runs_without_optional_locks_and_never_fetches(self):
        repo = self.repo(OutputTests.PLAN)
        calls = []
        real = pr.run

        def spy(argv):
            calls.append(list(argv))
            return real(argv)

        with mock.patch.object(pr, "run", spy):
            self.report(repo)
        self.assertTrue(calls)
        for argv in calls:
            self.assertEqual(argv[0], "git")
            self.assertIn("--no-optional-locks", argv)
            self.assertIn("core.fsmonitor=false", argv)
            self.assertIn(f"core.hooksPath={os.devnull}", argv)
            self.assertFalse({"fetch", "pull", "push", "clone", "remote", "commit", "add", "checkout", "gc"} & set(argv))
        self.assertEqual(sum(1 for argv in calls if "log" in argv), 1)   # one history read


if __name__ == "__main__":
    unittest.main()
