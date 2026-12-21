"""Independent QA tests for guard/cleanup.py: boundaries, odd names, repository shapes, CLI strictness, and the
defects found in review (class DefectTests: each failed before its fix).

Run: cd install && python3 -m unittest test_cleanup_qa
Reuses the fixtures of test_cleanup (throwaway git repositories under .cache/test-cleanup, no real Docker).
"""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cleanup import DAY, HAS_PROC, Base, age, cl, git, write  # noqa: E402

BASE_TIME = 1_800_000_000  # a whole second, so mtime arithmetic is exact


def quiet(argv):
    """cleanup.main(argv) with stdout and stderr captured: (exit code, stdout)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = cl.main(argv)
    return code, out.getvalue()


class CacheBoundaryTests(Base):
    """AC3: the 7-day and 1-day thresholds are inclusive, one second either side behaves."""

    def setUp(self):
        super().setUp()
        self.repo_path = self.repo()
        self.cache = self.repo_path / ".cache"
        self.cache.mkdir()

    def entry(self, name, idle_s):
        path = self.cache / name
        write(path / "f.txt")
        stamp = BASE_TIME - idle_s
        os.utime(path / "f.txt", (stamp, stamp))
        os.utime(path, (stamp, stamp))
        return path

    def verdict(self, name, **options):
        ctx = cl.Context(self.repo_path, cl.Options(sections=("cache",), **options), now=BASE_TIME)
        return {i.target.split("/", 1)[1]: i for i in cl.make_plan(ctx)}[name]

    def test_keep_days_threshold_is_inclusive(self):
        self.entry("20260101_at", 7 * DAY)
        self.entry("20260101_just_under", 7 * DAY - 1)
        self.assertEqual(self.verdict("20260101_at").action, "remove")
        self.assertEqual(self.verdict("20260101_just_under").action, "keep")

    def test_rename_threshold_is_inclusive_and_dated_names_never_move(self):
        self.entry("plain-at", DAY)
        self.entry("plain-under", DAY - 1)
        self.entry("20260101_topic", DAY)
        self.assertEqual(self.verdict("plain-at").action, "move")
        self.assertEqual(self.verdict("plain-under").action, "keep")
        self.assertEqual(self.verdict("20260101_topic").action, "keep")

    def test_keep_days_one_removes_at_one_day_and_wins_over_a_rename(self):
        self.entry("plain-at", DAY)
        self.entry("plain-under", DAY - 1)
        self.assertEqual(self.verdict("plain-at", keep_days=1).action, "remove")
        self.assertEqual(self.verdict("plain-under", keep_days=1).action, "keep")

    def test_a_future_mtime_is_recent_not_negative_age(self):
        self.entry("plain-future", -3 * DAY)
        got = self.verdict("plain-future")
        self.assertEqual(got.action, "keep")
        self.assertIn("0 day(s)", got.reason)


class CacheNamesTests(Base):
    """AC3: spaces and non-ASCII names are renamed into a valid layout and never collide."""

    def setUp(self):
        super().setUp()
        self.repo_path = self.repo()
        self.cache = self.repo_path / ".cache"
        self.cache.mkdir()

    def make(self, name, days, folder=True):
        path = self.cache / name
        write(path / "f.txt" if folder else path)
        age(path, days)

    def test_unusual_names_get_valid_unique_destinations(self):
        for name in ("my notes v2", "Ünï côdé", "日本語", "中文", "20260101_", "20260101_ünï"):
            self.make(name, 2)
        self.make(".hidden", 2, folder=False)
        self.make("a.tar.gz", 2, folder=False)
        ctx = self.ctx(self.repo_path, sections=("cache",), apply=True)
        items = [i for i in cl.make_plan(ctx) if i.action == "move"]
        self.assertEqual(len(items), 8)
        tops = [Path(i.dest).relative_to(self.cache).parts[0] for i in items]
        self.assertEqual(len(set(tops)), 8, "every move gets its own destination")
        for top in set(tops):
            self.assertRegex(top, cl.DATED, top)

    def test_apply_moves_everything_and_a_second_run_has_nothing_to_do(self):
        for name in ("my notes v2", "日本語", "中文"):
            self.make(name, 2)
        ctx = self.ctx(self.repo_path, sections=("cache",), apply=True)
        items = cl.make_plan(ctx)
        cl.apply_plan(ctx, items)
        self.assertEqual({i.status for i in items if i.acts}, {"done"})
        names = sorted(p.name for p in self.cache.iterdir())
        self.assertEqual(len(names), 3)
        self.assertEqual([i for i in cl.make_plan(self.ctx(self.repo_path, sections=("cache",))) if i.acts], [])

    def test_keep_globs_match_unicode_and_spaces(self):
        self.make("my notes v2", 30)
        self.make("日本語", 30)
        write(self.cache / "KEEP", "my notes*\n日本*\n")
        _, items = self.plan(self.repo_path, "cache")
        self.assertEqual({i.action for i in items}, {"keep"})


class RepositoryShapeTests(Base):
    def test_no_commits_and_no_default_branch_do_not_crash_and_do_nothing_risky(self):
        repo = self.tmp / "empty"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        write(repo / "pkg/__pycache__/x.pyc")
        ctx = self.ctx(repo, sections=("worktrees", "branches", "build", "cache"))
        items = cl.make_plan(ctx)
        self.assertEqual([(i.section, i.target) for i in items], [("build", "pkg/__pycache__")])

    def test_master_default_detached_and_slash_branches(self):
        repo = self.tmp / "m"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "master")
        write(repo / "a.txt")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "init")
        home = repo / ".cache" / "20261201_worktrees"
        git(repo, "worktree", "add", "-q", str(home / "slashy"), "-b", "feat/slashy")
        git(repo, "worktree", "add", "-q", "--detach", str(home / "detached"))
        git(repo, "worktree", "add", "-q", str(home / "spaced dir"), "-b", "feat/spaced")
        git(repo, "worktree", "add", "-q", "--detach", str(home / "ahead"))
        write(home / "ahead/new.txt")
        git(home / "ahead", "add", "-A")
        git(home / "ahead", "commit", "-q", "-m", "ahead")
        age(home, 2)  # past the one-day grace for fresh worktrees
        ctx = self.ctx(repo, sections=("worktrees", "branches"), apply=True)
        items = cl.make_plan(ctx)
        self.assertEqual(ctx.default_branch(), "master")
        reasons = {Path(i.target).name: (i.action, i.reason) for i in items if i.section == "worktrees"}
        self.assertEqual(reasons["ahead"], ("keep", "has commits not in master"))
        self.assertEqual(reasons["detached"][0], "remove")
        cl.apply_plan(ctx, items)
        self.assertEqual({i.status for i in items if i.acts}, {"done"})
        self.assertEqual(git(repo, "branch", "--format=%(refname:short)").split(), ["master"])
        self.assertTrue((home / "ahead").is_dir())
        self.assertFalse((home / "spaced dir").exists())

    def test_running_from_a_linked_worktree_plans_for_the_main_checkout(self):
        repo = self.repo()
        home = repo / ".cache" / "20261201_worktrees"
        git(repo, "worktree", "add", "-q", str(home / "a"), "-b", "a")
        git(repo, "worktree", "add", "-q", str(home / "b"), "-b", "b")
        from_main = [(i.target, i.action) for i in cl.make_plan(self.ctx(repo, sections=("worktrees", "cache")))]
        linked = self.ctx(home / "a", sections=("worktrees", "cache"))
        self.assertEqual(linked.root, repo.resolve())
        self.assertEqual([(i.target, i.action) for i in cl.make_plan(linked)], from_main)

    @unittest.skipUnless(HAS_PROC, "Linux /proc")
    def test_a_worktree_with_a_process_inside_is_kept(self):
        repo = self.repo()
        path = repo / ".cache" / "20261201_worktrees" / "busy"
        git(repo, "worktree", "add", "-q", str(path), "-b", "busy")
        proc = subprocess.Popen(["sleep", "30"], cwd=str(path))
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        _, items = self.plan(repo, "worktrees")
        self.assertEqual((items[0].action, items[0].reason), ("keep", f"in use by pid {proc.pid}"))

    def test_non_git_folder_removes_only_unambiguous_caches(self):
        folder = self.tmp / "plain"
        write(folder / "Makefile", "all:\n")  # a project file: build runs, but without git
        write(folder / "pkg/__pycache__/x.pyc")
        write(folder / "dist/app.js")
        write(folder / "build/out.o")
        write(folder / "svc/svc", b"\x7fELF" + b"\0" * 8, mode=0o755)
        items = cl.make_plan(self.ctx(folder, sections=("build", "worktrees", "branches")))
        self.assertEqual([i.target for i in items], ["pkg/__pycache__"])


class CliStrictnessTests(Base):
    def test_abbreviated_apply_is_a_usage_error_and_changes_nothing(self):
        """crew-guard matches `--apply` literally; the tool must not accept `--app` as the same flag."""
        repo = self.repo()
        write(repo / "pkg/__pycache__/x.pyc")
        for flag in ("--app", "--ap", "--a"):
            with self.subTest(flag=flag):
                code, _ = quiet(["--dir", str(repo), "--only", "build", flag])
                self.assertEqual(code, cl.EXIT_USAGE)
        self.assertTrue((repo / "pkg/__pycache__/x.pyc").is_file())

    def test_a_bare_dry_run_never_changes_the_file_tree(self):
        repo = self.repo()
        write(repo / "pkg/__pycache__/x.pyc")
        old = repo / ".cache" / "scratch"
        write(old / "f")
        age(old, 30)
        write(repo / ".cache" / "notes.md")
        age(repo / ".cache" / "notes.md", 3)

        def snapshot():
            return sorted((str(p.relative_to(repo)), p.lstat().st_mtime_ns) for p in repo.rglob("*")
                          if ".git" not in p.relative_to(repo).parts)
        before = snapshot()
        code, _ = quiet(["--dir", str(repo), "--only", "worktrees,branches,build,cache"])
        self.assertEqual((code, snapshot()), (cl.EXIT_OK, before))


class DefectTests(Base):
    """Each test states the specification and fails against the reviewed build; see the report for the defect."""

    def test_a_tag_named_like_a_branch_must_not_hide_unmerged_commits(self):
        # AC1: only a worktree whose BRANCH is merged goes. Tag `v1` at main's tip shadows branch `v1`
        # (git resolves a short name to the tag first), so the branch's own commit looked merged.
        repo = self.repo()
        path = repo / ".cache" / "20261201_worktrees" / "v1"
        git(repo, "worktree", "add", "-q", str(path), "-b", "v1")
        write(path / "work.txt")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "unmerged work")
        git(repo, "tag", "v1", "main")
        ctx = self.ctx(repo, sections=("worktrees", "branches"), apply=True)
        items = cl.make_plan(ctx)
        cl.apply_plan(ctx, items)
        self.assertTrue(path.is_dir(), "the worktree with an unmerged commit was removed")
        self.assertEqual(git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/v1"),
                         git(path, "rev-parse", "HEAD"), "branch v1 and its commit were deleted")

    def test_a_squash_merged_worktree_named_like_a_tracked_folder_is_removed_cleanly(self):
        # AC1: squash-merged (same tree), clean, unlocked, not in use -> removed. Branch `docs` next to a
        # tracked `docs/` made `git diff --quiet docs main` fail as ambiguous, so the removal always failed.
        repo = self.repo()
        write(repo / "docs/a.md", "one\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "docs")
        path = repo / ".cache" / "20261201_worktrees" / "docs"
        git(repo, "worktree", "add", "-q", str(path), "-b", "docs")
        write(path / "docs/a.md", "two\n")
        git(path, "commit", "-q", "-am", "change")
        git(repo, "merge", "-q", "--squash", "docs")
        git(repo, "commit", "-q", "-m", "squash")
        age(path, 2)  # past the one-day grace for fresh worktrees
        ctx = self.ctx(repo, sections=("worktrees", "branches"), apply=True)
        items = cl.make_plan(ctx)
        cl.apply_plan(ctx, items)
        self.assertEqual([(i.status, i.message) for i in items if i.acts], [("done", "")])
        self.assertFalse(path.exists())

    def test_a_dry_run_does_not_touch_a_linked_worktrees_index(self):
        # AC6: no change without --apply. `git status` refreshes the index of each linked worktree.
        repo = self.repo()
        path = repo / ".cache" / "20261201_worktrees" / "w"
        git(repo, "worktree", "add", "-q", str(path), "-b", "w")
        index = Path(git(path, "rev-parse", "--absolute-git-dir")) / "index"
        os.utime(path / "README.md", (BASE_TIME, BASE_TIME))  # stale stat data forces a refresh
        before = (index.read_bytes(), index.stat().st_mtime_ns)
        quiet(["--dir", str(repo), "--only", "worktrees"])
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)


class TrashFlagStrictnessTests(Base):
    """`--trash` is matched literally by crew-guard, so it must behave like `--apply`: exact spelling, no value."""

    def setUp(self):
        super().setUp()
        self.repo_path = self.repo()
        write(self.repo_path / "trash/20261222-010101+0700/f.txt")

    def test_abbreviations_and_values_are_usage_errors_and_change_nothing(self):
        for flag in ("--tras", "--trash=1", "--trash=yes", "--TRASH", "--include-secret", "--include-secrets=1"):
            with self.subTest(flag=flag):
                for argv in (["--dir", str(self.repo_path), flag, "--apply"],
                             ["--dir", str(self.repo_path), "--trash", flag, "--apply"]):
                    self.assertEqual(quiet(argv)[0], cl.EXIT_USAGE)
        self.assertTrue((self.repo_path / "trash/20261222-010101+0700/f.txt").is_file())

    def test_a_bare_trash_run_without_apply_never_changes_the_file_tree(self):
        def snapshot():
            return sorted((str(p.relative_to(self.repo_path)), p.lstat().st_mtime_ns)
                          for p in self.repo_path.rglob("*") if ".git" not in p.relative_to(self.repo_path).parts)
        before = snapshot()
        self.assertEqual((quiet(["--dir", str(self.repo_path), "--trash"])[0], snapshot()), (cl.EXIT_OK, before))

    def test_hidden_empty_and_deeply_nested_entries_are_all_removed(self):
        trash = self.repo_path / "trash"
        write(trash / ".hidden")
        (trash / "empty-batch").mkdir()
        deep = trash / "d"
        for _ in range(40):
            deep /= "n"
        write(deep / "leaf.txt")
        code, _ = quiet(["--dir", str(self.repo_path), "--trash", "--apply"])
        self.assertEqual((code, list(trash.iterdir())), (cl.EXIT_OK, []))

    def test_a_second_apply_finds_nothing_and_still_exits_zero(self):
        argv = ["--dir", str(self.repo_path), "--trash", "--apply"]
        self.assertEqual(quiet(argv)[0], cl.EXIT_OK)
        code, text = quiet(argv)
        self.assertEqual((code, "== trash: nothing to do" in text), (cl.EXIT_OK, True))


if __name__ == "__main__":
    unittest.main()
