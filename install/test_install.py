"""Tests for install.py. Run: python3 -m unittest discover -s install -p 'test_*.py'

Every test works in a fresh folder under the repository's .cache/ with a fake home,
so the real ~/.claude is never touched. The machine measurement is mocked
(8 cores, 16 GB) so results do not depend on the test machine. The source is a copy
of the catalog taken once per run, without SHA256SUMS, so the tests depend neither on
the release state nor on edits made to the catalog while they run.
"""
from __future__ import annotations

import codecs
import contextlib
import datetime
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import install

REPO = Path(__file__).resolve().parent.parent
SCRATCH = REPO / ".cache" / "test-install"
POSIX = os.name == "posix"
IS_ROOT = POSIX and os.geteuid() == 0
PLACEHOLDERS = ("{{MEASURED_AT}}", "{{CPU_CORES}}", "{{RAM_GB}}", "{{MAX_AGENTS}}", "{{MAX_HEAVY_JOBS}}")
REAL_MEASURE = install.measure_machine  # captured before any test patches it
REAL_POST_APPLY_NOTES = install.post_apply_notes  # likewise: Base keeps tests off the real process table
SOURCE = SCRATCH / f"source-{os.getpid()}"
CATALOG_PARTS = ("agents", "skills", "templates", "install", ".claude-plugin")
PLUS7 = datetime.datetime(2026, 11, 28, 2, 30, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=7)))     # UTC 2026-11-27
MINUS5 = datetime.datetime(2026, 11, 27, 21, 15, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=-5)))  # UTC 2026-11-28
# The allow rules a project install adds for live progress (class LiveProgress): relative, so the file holds no path.
PROJECT_PROGRESS_RULES = ["Bash(ccrew todo:*)", "Bash(python3 .claude/claude-crew/todo.py:*)"]


def clean_env(**extra) -> dict:
    """The environment for a subprocess that runs a claude-crew script: never the real config, project, or cache folders,
    so a developer's own ~/.claude (CLAUDE_CONFIG_DIR) is never written by a test."""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR", "CLAUDE_CREW_CACHE")}
    env.update(extra)
    return env


def setUpModule():
    # The installer must never reach the real `claude` of this machine; the band tests put their own in its place.
    patcher = mock.patch.object(install, "find_claude", return_value=None)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
    shutil.rmtree(str(SOURCE), ignore_errors=True)
    for rel in CATALOG_PARTS:
        shutil.copytree(str(REPO / rel), str(SOURCE / rel),  # a guard cache left by other test runs is not source
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "guard-*.cache"))


def tearDownModule():
    shutil.rmtree(str(SOURCE), ignore_errors=True)


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), REPO / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_sums(src: Path, extra: str = "") -> None:
    """A complete SHA256SUMS for a source copy, plus `extra` lines."""
    lines = [f"{install.sha256((src / rel).read_bytes())}  {rel}\n" for rel in install.checksum_files(src)]
    (src / "SHA256SUMS").write_text("".join(lines) + extra)


def snapshot(root: Path, skip=("trash",)) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if rel.parts and rel.parts[0] in skip:
            continue
        if p.is_file():
            out[rel.as_posix()] = p.read_bytes()
    return out


def backup_copy(backup, rel: str, archive: str = "backup.zip") -> bytes:
    with zipfile.ZipFile(str(Path(backup) / archive)) as zf:
        return zf.read(rel)


def archive_names(backup, archive: str) -> set:
    with zipfile.ZipFile(str(Path(backup) / archive)) as zf:
        return set(zf.namelist())


def backup_record(backup) -> dict:
    return json.loads((Path(backup) / "MANIFEST.json").read_text(encoding="utf-8"))


def chmod_if_present(path: Path, mode: int) -> None:
    if path.exists():
        os.chmod(str(path), mode)


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def default_mode() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


@contextlib.contextmanager
def failing_replace(suffix: str, error=None):
    """Make os.replace fail for one destination, as a full disk, a permission error, or Ctrl-C would."""
    real = os.replace

    def fake(src, dst, *args, **kwargs):
        if str(dst).endswith(suffix):
            raise error if error is not None else PermissionError(13, "Permission denied (test)", str(dst))
        return real(src, dst, *args, **kwargs)

    with mock.patch.object(install.os, "replace", side_effect=fake):
        yield


class Base(unittest.TestCase):
    def setUp(self) -> None:
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.home = self.tmp / "home"
        self.proj = self.tmp / "proj"
        self.home.mkdir()
        self.proj.mkdir()
        patcher = mock.patch.object(install, "measure_machine", return_value=(8, 16))
        self.measure = patcher.start()
        self.addCleanup(patcher.stop)
        notes = mock.patch.object(install, "post_apply_notes", return_value=[])
        notes.start()
        self.addCleanup(notes.stop)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def argv(self, args, source: Path, scope: str, json_out: bool = True) -> list:
        argv = ["--source", str(source), "--home", str(self.home)] + (["--json"] if json_out else [])
        if scope:
            argv += ["--scope", scope]
        if scope == "project":
            argv += ["--target", str(self.proj)]
        return argv + list(args)

    def run_cli(self, *args, source: Path = SOURCE, scope: str = "project"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = install.main(self.argv(args, source, scope))
        return code, json.loads(buf.getvalue())

    def run_human(self, *args, source: Path = SOURCE, scope: str = "project"):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = install.main(self.argv(args, source, scope, json_out=False))
        return code, out.getvalue(), err.getvalue()

    def restore_cli(self, backup, *extra):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = install.main(["--restore", str(backup), "--json"] + list(extra))
        return code, json.loads(buf.getvalue())

    def write(self, rel: str, text: str, root: Path = None) -> Path:
        path = (root or self.proj) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_bytes(self, rel: str, data: bytes, root: Path = None) -> Path:
        path = (root or self.proj) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def new_project(self, name: str) -> Path:
        self.proj = self.tmp / name
        self.proj.mkdir()
        return self.proj

    def make_source(self) -> Path:
        src = self.tmp / "src"
        for rel in CATALOG_PARTS:
            shutil.copytree(str(SOURCE / rel), str(src / rel))
        return src

    def tmp_files(self, root: Path) -> list:
        return [p for p in root.rglob("*") if p.name.endswith(".claude-crew.tmp")]


class FreshInstall(Base):
    def test_minimal_creates_the_bare_minimum(self):
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(out["mode"], "fresh")
        for rel in ("CLAUDE.md", "CLAUDE.local.md", ".claude/settings.json", ".claude/settings.local.json", ".gitignore"):
            self.assertTrue((self.proj / rel).is_file(), rel)
        for rel in (".cache", "trash"):
            self.assertTrue((self.proj / rel).is_dir(), rel)
        self.assertFalse((self.proj / ".claude/agents").exists())
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertIn(install.BEGIN_MD, md)
        self.assertIn("## Project context", md)
        gi = (self.proj / ".gitignore").read_text()
        for entry in (".cache/", "trash/", "CLAUDE.local.md", ".claude/settings.local.json", ".playwright-mcp/", "playwright-report/", "test-results/"):
            self.assertIn(entry + "\n", gi)
        json.loads((self.proj / ".claude/settings.json").read_text())
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        self.assertEqual(manifest["profile"], "minimal")

    def test_full_installs_selected_agents_with_their_skill_closure(self):
        code, out = self.run_cli("--profile", "full", "--categories", "engineering")
        self.assertEqual(code, 0)
        agents = sorted(p.stem for p in (self.proj / ".claude/agents").glob("*.md"))
        self.assertEqual(agents, sorted(["backend-engineer", "frontend-engineer", "database-engineer", "qa-engineer", "ai-llm-engineer"]))
        skills = {p.name for p in (self.proj / ".claude/skills").iterdir()}
        src = install.Source(SOURCE)
        table = set().union(*(src.skillset(agent) for agent in agents))
        self.assertTrue(table)
        self.assertTrue(table | {"operating-principles", "orchestration"} <= skills)
        self.assertEqual(len(skills), out["skills"])
        # B1: no installed file names the plugin prefix: agents, skills, settings, root CLAUDE.md and CLAUDE.local.md.
        # The one exception is the profile hook's script, which must recognise a plugin-installed agent's name.
        checked = []
        for path in sorted(self.proj.rglob("*")):
            if path.is_file() and path.relative_to(self.proj).parts[0] != "trash":
                if path.relative_to(self.proj).as_posix() != ".claude/claude-crew/prefs.py":
                    self.assertNotIn(b"agent-crew:", path.read_bytes(), path)
                checked.append(path.relative_to(self.proj).as_posix())
        self.assertTrue({"CLAUDE.md", "CLAUDE.local.md", ".gitignore", ".claude/settings.json"} <= set(checked))
        self.assertTrue((self.proj / "CLAUDE.md").read_text().startswith("<!-- claude-crew:begin"))
        routing = (self.proj / ".claude/skills/orchestration/routing.md").read_text()
        self.assertIn("| backend-engineer |", routing)
        self.assertNotIn("| threat-hunter |", routing)
        self.assertNotIn("fully qualified", (self.proj / ".claude/agents/backend-engineer.md").read_text())

    def test_rerun_changes_nothing(self):
        self.run_cli("--profile", "full", "--categories", "product")
        before = snapshot(self.proj, skip=())
        code, out = self.run_cli()  # auto mode, profile and categories from the manifest
        self.assertEqual(code, 0)
        self.assertEqual(out["mode"], "combine")
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertIsNone(out["backup"])
        self.assertEqual(snapshot(self.proj, skip=()), before)

    def test_dry_run_writes_nothing(self):
        code, out = self.run_cli("--profile", "full", "--categories", "all", "--dry-run")
        self.assertEqual(code, 0)
        self.assertGreater(out["counts"]["create"], 100)
        self.assertEqual(list(self.proj.iterdir()), [])


class Detection(Base):
    def test_empty_folder_is_fresh(self):  # true negative: nothing to protect
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual((code, out["mode"]), (0, "fresh"))

    def test_existing_claude_folder_needs_a_decision(self):  # true positive
        self.write(".claude/settings.local.json", "{}")
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, install.EXIT_DECISION)

    def test_claude_md_alone_counts_as_existing(self):  # false-negative trap: no .claude folder
        self.write("CLAUDE.md", "# Our rules\n")
        code, _ = self.run_cli("--profile", "minimal")
        self.assertEqual(code, install.EXIT_DECISION)

    def test_empty_claude_folder_is_fresh(self):  # false-positive trap: folder exists but holds nothing
        (self.proj / ".claude").mkdir()
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual((code, out["mode"]), (0, "fresh"))

    def test_explicit_fresh_over_existing_is_refused(self):
        self.write("CLAUDE.md", "x\n")
        code, _ = self.run_cli("--mode", "fresh", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_DECISION)


class Combine(Base):
    def test_keeps_user_content_and_values(self):
        self.write("CLAUDE.md", "# Team rules\nUse pnpm.\n")
        self.write(".claude/settings.json", json.dumps({
            "$schema": "https://example.test/schema.json",
            "model": "opus",
            "permissions": {"allow": ["Bash(pnpm test)"], "deny": ["Read(./.env)"]},
        }))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertTrue(md.startswith(install.BEGIN_MD))
        self.assertIn("# Team rules\nUse pnpm.\n", md)
        settings = json.loads((self.proj / ".claude/settings.json").read_text())
        self.assertEqual(settings["model"], "opus")
        self.assertEqual(settings["$schema"], "https://example.test/schema.json")
        self.assertEqual(settings["permissions"]["allow"], ["Bash(pnpm test)", *PROJECT_PROGRESS_RULES])
        self.assertEqual(settings["permissions"]["deny"], ["Read(./.env)"])  # the user's own rule; no earlier claude-crew install
        self.assertNotIn("ask", settings["permissions"])
        self.assertEqual(len(guard_entries(settings)), 1)
        self.assertTrue(any("$schema" in n for n in out["notes"]))

    def test_gitignore_without_trailing_newline_is_extended_once(self):
        self.write(".gitignore", "node_modules")
        self.write("CLAUDE.md", "x\n")
        self.run_cli("--mode", "combine", "--profile", "minimal")
        gi = (self.proj / ".gitignore").read_text()
        self.assertTrue(gi.startswith("node_modules\n"))
        self.assertEqual(gi.count(install.BEGIN_GI), 1)
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})

    def test_custom_agent_with_same_name_is_kept_by_default(self):
        custom = "---\nname: tech-lead\ndescription: ours\n---\nCustom.\n"
        self.write(".claude/agents/tech-lead.md", custom)
        code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertEqual(code, 0)
        self.assertEqual((self.proj / ".claude/agents/tech-lead.md").read_text(), custom)
        self.assertEqual(out["counts"]["conflict"], 1)
        code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "leadership", "--on-conflict", "replace")
        self.assertNotEqual((self.proj / ".claude/agents/tech-lead.md").read_text(), custom)
        self.assertEqual(backup_copy(out["backup"], ".claude/agents/tech-lead.md").decode(), custom)

    def test_invalid_settings_json_aborts_without_changes(self):
        self.write(".claude/settings.json", "{ not json")
        before = snapshot(self.proj, skip=())
        code, _ = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_INVALID)
        self.assertEqual(snapshot(self.proj, skip=()), before)


class Replace(Base):
    def test_keeps_memory_personal_files_and_custom_agents(self):
        keep = {
            ".claude/agent-memory/tech-lead/MEMORY.md": "- fact\n",
            ".claude/agent-memory-local/qa-engineer/MEMORY.md": "- local fact\n",
            ".claude/settings.local.json": '{"permissions": {"allow": ["Bash(make)"]}}\n',
            ".claude/agents/my-agent.md": "---\nname: my-agent\ndescription: mine\n---\nMine.\n",
        }
        for rel, text in keep.items():
            self.write(rel, text)
        self.write("CLAUDE.local.md", "My sandbox URL is in 1Password.\n")
        self.write("CLAUDE.md", "# Old rules\n")
        code, out = self.run_cli("--mode", "replace", "--profile", "full", "--categories", "governance")
        self.assertEqual(code, 0)
        for rel, text in keep.items():
            self.assertEqual((self.proj / rel).read_text(), text, rel)
        local = (self.proj / "CLAUDE.local.md").read_text()
        self.assertTrue(local.startswith("My sandbox URL is in 1Password.\n"))
        self.assertIn("overrides the response-language rule", local)
        self.assertNotIn("# Old rules", (self.proj / "CLAUDE.md").read_text())
        self.assertEqual(backup_copy(out["backup"], "CLAUDE.md").decode(), "# Old rules\n")
        self.assertTrue(any("Project context" in n for n in out["notes"]))

    def test_template_scalar_wins_but_lists_merge(self):
        self.write(".claude/settings.json", json.dumps({"$schema": "x", "permissions": {"allow": ["Bash(ls)"]}}))
        self.run_cli("--mode", "replace", "--profile", "minimal")
        settings = json.loads((self.proj / ".claude/settings.json").read_text())
        self.assertEqual(settings["$schema"], "https://json.schemastore.org/claude-code-settings.json")
        self.assertEqual(settings["permissions"]["allow"], ["Bash(ls)", *PROJECT_PROGRESS_RULES])

    def test_narrower_reinstall_removes_only_unmodified_installed_files(self):
        self.run_cli("--profile", "full", "--categories", "product,agent-platform")
        edited = self.proj / ".claude/agents/product-designer.md"
        edited.write_text(edited.read_text() + "\nLocal note.\n")
        code, out = self.run_cli("--mode", "replace", "--profile", "full", "--categories", "agent-platform")
        self.assertEqual(code, 0)
        self.assertFalse((self.proj / ".claude/agents/product-manager.md").exists())
        self.assertTrue(edited.exists())
        self.assertIn(".claude/agents/product-manager.md", archive_names(out["backup"], "backup.zip"))


class Restore(Base):
    def test_restore_returns_the_project_to_its_previous_state(self):
        self.write("CLAUDE.md", "# Team rules\n")
        self.write(".gitignore", "dist/\n")
        self.write(".claude/settings.json", '{"model": "sonnet"}\n')
        before = snapshot(self.proj)
        code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "security")
        self.assertEqual(code, 0)
        self.assertNotEqual(snapshot(self.proj), before)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(install.main(["--restore", out["backup"], "--json"]), 0)
        self.assertEqual(snapshot(self.proj), before)
        self.assertFalse((self.proj / ".cache").exists())
        self.assertFalse((self.proj / ".claude/agents").exists())


class GlobalScope(Base):
    def test_global_writes_only_global_files(self):
        claude = self.home / ".claude"
        self.write("projects/-x/memory/MEMORY.md", "- remembered\n", root=claude)
        self.write(".credentials.json", '{"token": "fake"}\n', root=claude)
        code, out = self.run_cli("--profile", "full", "--categories", "agent-platform", scope="global")
        self.assertEqual(code, 0)
        self.assertEqual(out["mode"], "fresh")
        self.assertTrue((claude / "CLAUDE.md").is_file())
        self.assertNotIn("## Project context", (claude / "CLAUDE.md").read_text())
        self.assertTrue((claude / "agents/agent-platform-engineer.md").is_file())
        for absent in ("CLAUDE.local.md", "settings.local.json", ".gitignore", ".cache", "trash"):
            self.assertFalse((claude / absent).exists(), absent)
        self.assertFalse((self.home / ".gitignore").exists())
        self.assertEqual((claude / "projects/-x/memory/MEMORY.md").read_text(), "- remembered\n")
        self.assertEqual((claude / ".credentials.json").read_text(), '{"token": "fake"}\n')

    def test_global_replace_backs_up_into_claude_backups(self):
        claude = self.home / ".claude"
        self.write("CLAUDE.md", "# Personal\n", root=claude)
        self.write("projects/-x/memory/MEMORY.md", "- remembered\n", root=claude)
        code, out = self.run_cli("--mode", "replace", "--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertTrue(out["backup"].startswith(str(claude / "backups" / "claude-crew-")))
        self.assertEqual((claude / "projects/-x/memory/MEMORY.md").read_text(), "- remembered\n")

    def test_project_scope_on_home_is_refused(self):
        code, out = self.run_cli("--profile", "minimal", "--target", str(self.home))
        self.assertEqual(code, install.EXIT_USAGE)

    # m7: global CLAUDE.md has a personal section outside the block
    def test_global_claude_md_has_personal_rules_outside_the_block(self):
        code, out = self.run_cli("--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        md = (self.home / ".claude/CLAUDE.md").read_text()
        after_block = md.split(install.END_MD, 1)[1]
        self.assertIn("## Personal rules\n<!--", after_block)
        self.assertNotIn("## Personal rules", md.split(install.END_MD, 1)[0])
        self.assertEqual(md, md.split(install.END_MD)[0] + install.END_MD + "\n" + (SOURCE / "templates/global-personal.md").read_text())

    def test_global_replace_note_points_to_personal_rules(self):
        self.write("CLAUDE.md", "# Personal\nAlways answer briefly.\n", root=self.home / ".claude")
        code, out = self.run_cli("--mode", "replace", "--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        notes = " ".join(out["notes"])
        self.assertIn("'Personal rules'", notes)
        self.assertNotIn("Project context", notes)
        self.assertIn("## Personal rules", (self.home / ".claude/CLAUDE.md").read_text())


class Arguments(Base):
    def test_full_without_categories_is_refused(self):
        self.assertEqual(self.run_cli("--profile", "full")[0], install.EXIT_USAGE)

    def test_minimal_with_categories_is_refused(self):
        self.assertEqual(self.run_cli("--profile", "minimal", "--categories", "security")[0], install.EXIT_USAGE)

    def test_unknown_category_is_refused(self):
        self.assertEqual(self.run_cli("--profile", "full", "--categories", "finops")[0], install.EXIT_USAGE)

    def test_missing_scope_is_refused(self):
        self.assertEqual(self.run_cli("--profile", "minimal", scope="")[0], install.EXIT_USAGE)

    def test_agent_teams_only_when_asked(self):
        self.run_cli("--profile", "minimal")
        env = json.loads((self.proj / ".claude/settings.json").read_text()).get("env", {})
        self.assertNotIn("CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS", env)
        self.run_cli("--profile", "minimal", "--agent-teams")
        env = json.loads((self.proj / ".claude/settings.json").read_text())["env"]
        self.assertEqual(env["CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"], "1")

    def test_missing_target_folder_is_refused(self):
        self.proj = self.tmp / "does-not-exist"
        self.assertEqual(self.run_cli("--profile", "minimal")[0], install.EXIT_USAGE)
        self.assertFalse(self.proj.exists())


class Integrity(Base):
    def test_tampered_file_is_rejected(self):
        src = self.make_source()
        target = src / "templates/CLAUDE.md"
        write_sums(src)
        self.assertEqual(self.run_cli("--profile", "minimal", "--dry-run", source=src)[0], 0)
        target.write_text(target.read_text() + "tampered\n")
        self.assertEqual(self.run_cli("--profile", "minimal", "--dry-run", source=src)[0], install.EXIT_INTEGRITY)

    def test_listed_but_missing_file_is_rejected(self):
        src = self.make_source()
        write_sums(src, "0" * 64 + "  templates/missing.md\n")
        self.assertEqual(self.run_cli("--profile", "minimal", "--dry-run", source=src)[0], install.EXIT_INTEGRITY)

    # M7: a CRLF checkout of an LF file still verifies; a real change does not
    def test_crlf_checkout_of_a_text_file_passes(self):
        src = self.make_source()
        target = src / "templates/CLAUDE.md"
        lf = target.read_bytes()
        write_sums(src)
        target.write_bytes(lf.replace(b"\n", b"\r\n"))
        code, out = self.run_cli("--profile", "minimal", source=src)
        self.assertEqual(code, 0)
        self.assertNotIn(b"\r\n", (self.proj / "CLAUDE.md").read_bytes())  # source text is installed with LF

    def test_crlf_checkout_with_another_change_is_rejected(self):
        src = self.make_source()
        target = src / "templates/CLAUDE.md"
        lf = target.read_bytes()
        write_sums(src)
        target.write_bytes((lf + b"tampered\n").replace(b"\n", b"\r\n"))
        self.assertEqual(self.run_cli("--profile", "minimal", "--dry-run", source=src)[0], install.EXIT_INTEGRITY)

    def test_binary_file_is_not_normalised(self):
        src = self.make_source()
        blob = src / "templates/logo.bin"
        lf = b"\x00\x01line\nmore\n"
        blob.write_bytes(lf)
        write_sums(src)
        blob.write_bytes(lf.replace(b"\n", b"\r\n"))
        self.assertEqual(self.run_cli("--profile", "minimal", "--dry-run", source=src)[0], install.EXIT_INTEGRITY)

    def test_malformed_checksum_line_is_rejected(self):
        src = self.make_source()
        (src / "SHA256SUMS").write_text("not-a-digest\n")
        self.assertEqual(self.run_cli("--profile", "minimal", "--dry-run", source=src)[0], install.EXIT_INTEGRITY)

    # Item 5: every file under the checksum folders must be listed
    def test_complete_sums_pass(self):  # true negative
        src = self.make_source()
        write_sums(src)
        code, out = self.run_cli("--profile", "minimal", "--dry-run", source=src)
        self.assertEqual(code, 0)
        self.assertEqual(out["integrity_checked_files"], len(install.checksum_files(src)))

    def test_file_missing_from_sums_is_rejected(self):
        src = self.make_source()
        write_sums(src)
        self.write("skills/operating-principles/extra.md", "added after the release\n", root=src)
        code, out = self.run_cli("--profile", "minimal", "--dry-run", source=src)
        self.assertEqual(code, install.EXIT_INTEGRITY)
        self.assertIn("not listed in SHA256SUMS: skills/operating-principles/extra.md", out["error"])

    def test_pycache_and_pyc_files_need_no_checksum(self):  # false-positive trap
        src = self.make_source()
        write_sums(src)
        self.write_bytes("install/__pycache__/install.cpython-38.pyc", b"\x00compiled", root=src)
        self.write_bytes("skills/orchestration/stray.pyc", b"\x00compiled", root=src)
        self.assertEqual(self.run_cli("--profile", "minimal", "--dry-run", source=src)[0], 0)

    def test_list_categories_runs_after_the_integrity_check(self):
        src = self.make_source()
        write_sums(src)
        self.write("skills/orchestration/extra.md", "unlisted\n", root=src)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = install.main(["--source", str(src), "--list-categories", "--json"])
        self.assertEqual(code, install.EXIT_INTEGRITY)

    def test_release_script_covers_what_the_installer_checks(self):
        release = load_script("release.py")
        self.assertEqual(release.INCLUDE, install.CHECKSUM_FOLDERS)
        self.assertEqual(release.files(SOURCE), install.checksum_files(SOURCE))
        self.assertFalse(any("__pycache__" in rel or rel.endswith(".pyc") for rel in release.files(REPO)))

    def test_gitattributes_forces_lf_and_marks_binaries(self):
        text = (REPO / ".gitattributes").read_text()
        self.assertIn("* text=auto eol=lf\n", text)
        for ext in ("*.png binary", "*.pdf binary", "*.zip binary"):
            self.assertIn(ext, text)

    # n4: a non-UTF-8 source file is a damaged checkout (exit 4), not an invalid target (exit 5)
    def test_non_utf8_source_markdown_is_an_integrity_error(self):
        for rel, args in (("agents/agent-platform-engineer.md", ("--profile", "full", "--categories", "agent-platform")),
                          ("skills/operating-principles/SKILL.md", ("--profile", "full", "--categories", "agent-platform")),
                          ("templates/CLAUDE.md", ("--profile", "minimal"))):
            with self.subTest(rel=rel):
                src = self.make_source()
                path = src / rel
                path.write_bytes(path.read_bytes() + b"\nCaf\xe9\n")
                code, out = self.run_cli(*args, "--dry-run", source=src)
                self.assertEqual(code, install.EXIT_INTEGRITY)
                self.assertIn("not UTF-8", out["error"])
                shutil.rmtree(str(src))

    def test_non_utf8_target_is_still_invalid_input(self):
        self.write_bytes("CLAUDE.md", b"Caf\xe9\n")
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_INVALID)


class BackupFormat(Base):
    def test_backup_folder_holds_only_archives_and_the_manifest(self):
        self.write("CLAUDE.md", "# Team\n")
        self.write(".claude/skills/mine/SKILL.md", "---\nname: mine\n---\nMine.\n")
        self.write(".claude/settings.json", '{"model": "opus"}\n')
        code, out = self.run_cli("--mode", "replace", "--profile", "full", "--categories", "agent-platform")
        self.assertEqual(code, 0)
        backup = Path(out["backup"])
        self.assertEqual(sorted(p.name for p in backup.iterdir()), ["MANIFEST.json", "backup.zip"])
        self.assertEqual(archive_names(backup, "backup.zip"), {"CLAUDE.md", ".claude/settings.json"})
        self.restore_cli(backup)
        names = {p.name for p in backup.rglob("*")}
        self.assertTrue(names <= {"MANIFEST.json", "backup.zip", "parked-1.zip", "pre-restore-1.zip"}, names)
        self.assertFalse(any(n in ("CLAUDE.md", ".claude", "skills", "SKILL.md") for n in names))

    def test_manifest_records_hashes_as_written_and_modes(self):
        p = self.write("CLAUDE.md", "# Team\n")
        os.chmod(str(p), 0o640)
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        record = backup_record(out["backup"])
        self.assertEqual(record["format"], install.BACKUP_FORMAT)
        entries = {e["path"]: e for e in record["files"]}
        self.assertEqual(entries["CLAUDE.md"]["action"], "update")
        self.assertEqual(entries["CLAUDE.md"]["before"]["sha256"], install.sha256(b"# Team\n"))
        if POSIX:
            self.assertEqual(entries["CLAUDE.md"]["before"]["mode"], 0o640)
        for rel, entry in entries.items():
            if entry["action"] in ("create", "update"):
                self.assertEqual(entry["written"], install.sha256((self.proj / rel).read_bytes()), rel)
        self.assertIn(".cache", record["created_dirs"])


class RestoreSafety(Base):
    def install_over(self, text="# Team rules\n"):
        self.write("CLAUDE.md", text)
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        return Path(out["backup"])

    # B1: backed-up files
    def test_backed_up_file_changed_after_install_is_saved_then_restored(self):
        backup = self.install_over()
        md = self.proj / "CLAUDE.md"
        late = md.read_text() + "Late edit.\n"
        md.write_text(late)
        code, res = self.restore_cli(backup)
        self.assertEqual(code, 0)
        self.assertEqual(md.read_text(), "# Team rules\n")
        self.assertEqual(res["saved"], ["CLAUDE.md"])
        self.assertIn("CLAUDE.md", res["restored"])
        self.assertEqual(backup_copy(backup, "CLAUDE.md", "pre-restore-1.zip").decode(), late)

    def test_backed_up_file_unchanged_since_install_is_restored_without_saving(self):
        backup = self.install_over()
        code, res = self.restore_cli(backup)
        self.assertEqual(code, 0)
        self.assertEqual((self.proj / "CLAUDE.md").read_text(), "# Team rules\n")
        self.assertEqual(res["saved"], [])
        self.assertIsNone(res["saved_in"])
        self.assertFalse((backup / "pre-restore-1.zip").exists())

    def test_backed_up_file_already_original_is_not_counted(self):
        backup = self.install_over()
        (self.proj / "CLAUDE.md").write_text("# Team rules\n")  # the user already put it back
        code, res = self.restore_cli(backup)
        self.assertIn("CLAUDE.md", res["unchanged"])
        self.assertNotIn("CLAUDE.md", res["restored"])
        self.assertEqual(res["counts"]["restored"], len(res["restored"]))

    # B1: created files
    def test_created_file_unchanged_is_parked(self):
        code, out = self.run_cli("--profile", "minimal")
        installed = (self.proj / "CLAUDE.md").read_bytes()
        code, res = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertFalse((self.proj / "CLAUDE.md").exists())
        self.assertIn("CLAUDE.md", res["parked"])
        self.assertEqual(backup_copy(out["backup"], "CLAUDE.md", "parked-1.zip"), installed)
        self.assertFalse((self.proj / ".claude").exists())

    def test_created_file_changed_after_install_is_kept_in_place(self):
        code, out = self.run_cli("--profile", "minimal")
        local = self.proj / ".claude/settings.local.json"
        local.write_text('{"permissions": {"allow": ["Bash(make)"]}}\n')
        code, res = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertEqual(local.read_text(), '{"permissions": {"allow": ["Bash(make)"]}}\n')
        self.assertIn(".claude/settings.local.json", res["kept"])
        self.assertNotIn(".claude/settings.local.json", res["parked"])
        self.assertNotIn(".claude/settings.local.json", archive_names(out["backup"], "parked-1.zip"))

    def test_counts_are_actual_moves(self):
        code, out = self.run_cli("--profile", "minimal")
        (self.proj / "CLAUDE.local.md").unlink()  # gone before the restore: nothing to move
        code, res = self.restore_cli(out["backup"])
        self.assertNotIn("CLAUDE.local.md", res["parked"])
        self.assertIn("CLAUDE.local.md", res["unchanged"])
        self.assertEqual(res["counts"]["parked"], len(archive_names(out["backup"], "parked-1.zip")))
        self.assertEqual(res["counts"]["parked"], len(res["parked"]))

    def test_dry_run_restore_changes_nothing(self):
        backup = self.install_over()
        (self.proj / "CLAUDE.md").write_text("edited\n")
        before = snapshot(self.proj, skip=())
        code, res = self.restore_cli(backup, "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(res["dry_run"])
        self.assertEqual(snapshot(self.proj, skip=()), before)
        self.assertIn("CLAUDE.md", res["restored"])
        self.assertIn("CLAUDE.md", res["saved"])
        self.assertIn("CLAUDE.local.md", res["parked"])

    def test_second_restore_keeps_earlier_parked_and_saved_files(self):
        code, out = self.run_cli("--profile", "minimal")
        first = Path(out["backup"])
        self.restore_cli(first)
        parked_1 = (first / "parked-1.zip").read_bytes()
        code, _ = self.run_cli("--profile", "minimal")  # install again over the restored (empty) project
        self.assertEqual(code, 0)
        code, res = self.restore_cli(first)
        self.assertEqual(code, 0)
        self.assertEqual((first / "parked-1.zip").read_bytes(), parked_1)
        self.assertIn("CLAUDE.md", archive_names(first, "parked-2.zip"))
        self.assertEqual([r["n"] for r in backup_record(first)["restores"]], [1, 2])

    def test_unsafe_manifest_paths_are_refused(self):
        for i, (field, bad) in enumerate((("path", "../outside.txt"), ("path", "/etc/hostname"),
                                          ("path", "C:\\Windows\\x.txt"), ("path", "a/../../b"),
                                          ("created_dirs", "../.."))):
            with self.subTest(bad=bad):
                self.new_project(f"p{i}")
                backup = self.install_over()
                record = backup_record(backup)
                if field == "path":
                    record["files"][0]["path"] = bad
                else:
                    record["created_dirs"].append(bad)
                (backup / "MANIFEST.json").write_text(json.dumps(record))
                before = snapshot(self.proj, skip=())
                code, res = self.restore_cli(backup)
                self.assertEqual(code, install.EXIT_INVALID)
                self.assertEqual(snapshot(self.proj, skip=()), before)

    def test_damaged_backup_copy_is_refused(self):
        backup = self.install_over()
        (backup / "backup.zip").unlink()
        install.write_zip(backup / "backup.zip", [("CLAUDE.md", b"not what was backed up\n", 0o644)])
        before = snapshot(self.proj, skip=())
        code, res = self.restore_cli(backup)
        self.assertEqual(code, install.EXIT_INTEGRITY)
        self.assertEqual(snapshot(self.proj, skip=()), before)

    def test_older_backup_format_is_refused(self):
        old = self.proj / "trash/old-backup"
        self.write("trash/old-backup/MANIFEST.json", json.dumps({"base": str(self.proj), "created": [], "backed_up": ["CLAUDE.md"]}))
        self.write("trash/old-backup/CLAUDE.md", "# Old\n")
        code, res = self.restore_cli(old)
        self.assertEqual(code, install.EXIT_INVALID)
        self.assertFalse((self.proj / "CLAUDE.md").exists())

    @unittest.skipUnless(POSIX, "POSIX file modes")
    def test_restore_reapplies_the_recorded_mode(self):
        p = self.write("CLAUDE.md", "# Team\n")
        os.chmod(str(p), 0o640)
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        os.chmod(str(p), 0o644)
        self.restore_cli(out["backup"])
        self.assertEqual(mode_of(p), 0o640)

    @unittest.skipUnless(POSIX, "symlinks")
    def test_regular_file_replaced_by_a_symlink_is_saved_and_restored_as_a_file(self):
        backup = self.install_over()
        other = self.write("OTHER.md", "other\n")
        md = self.proj / "CLAUDE.md"
        md.unlink()
        os.symlink("OTHER.md", str(md))
        code, res = self.restore_cli(backup)
        self.assertEqual(code, 0)
        self.assertFalse(md.is_symlink())
        self.assertEqual(md.read_text(), "# Team rules\n")
        self.assertEqual(other.read_text(), "other\n")
        self.assertEqual(backup_copy(backup, "CLAUDE.md", "pre-restore-1.zip"), b"other\n")

    def test_human_restore_output_lists_every_file_per_group(self):
        code, out = self.run_cli("--profile", "minimal")
        (self.proj / ".claude/settings.local.json").write_text("{}\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(install.main(["--restore", out["backup"]]), 0)
        text = buf.getvalue()
        self.assertIn("Parked installed files, unchanged since install, in", text)
        self.assertIn("Kept, changed after install (1):\n  .claude/settings.local.json", text)
        for rel in ("CLAUDE.md", "CLAUDE.local.md", ".gitignore", ".claude/settings.json"):
            self.assertIn(f"\n  {rel}\n", text + "\n")


@unittest.skipUnless(POSIX, "symlinks")
class Symlinks(Base):
    def test_link_inside_the_base_is_written_through(self):
        agents = self.write("AGENTS.md", "# Shared agent rules\n")
        link = self.proj / "CLAUDE.md"
        os.symlink("AGENTS.md", str(link))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(str(link)), "AGENTS.md")
        text = agents.read_text()
        self.assertTrue(text.startswith(install.BEGIN_MD))
        self.assertIn("# Shared agent rules\n", text)
        self.assertIn("wrote through symlink CLAUDE.md -> AGENTS.md", out["notes"])
        entry = next(e for e in backup_record(out["backup"])["files"] if e["path"] == "CLAUDE.md")
        self.assertEqual(entry["link"]["target"], "AGENTS.md")
        self.assertEqual(backup_copy(out["backup"], "CLAUDE.md"), b"# Shared agent rules\n")
        code, res = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertEqual(agents.read_text(), "# Shared agent rules\n")
        self.assertTrue(link.is_symlink())

    def test_links_outside_the_base_are_written_through(self):
        dot = self.write("dotfiles/claude/settings.json", '{"model": "opus"}\n', root=self.home)
        work = self.write("work/CLAUDE.md", "# Mine\n", root=self.home)
        claude = self.home / ".claude"
        claude.mkdir()
        os.symlink(str(dot), str(claude / "settings.json"))
        os.symlink(str(work), str(claude / "CLAUDE.md"))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertTrue((claude / "settings.json").is_symlink())
        self.assertTrue((claude / "CLAUDE.md").is_symlink())
        data = json.loads(dot.read_text())
        self.assertEqual(data["model"], "opus")
        self.assertIn("hooks", data)  # written through the link: the guard hook landed in the linked file
        self.assertIn(install.BEGIN_MD, work.read_text())
        self.assertIn(f"wrote through symlink settings.json -> {dot.resolve()}", out["notes"])
        self.assertIn(f"wrote through symlink CLAUDE.md -> {work.resolve()}", out["notes"])
        self.restore_cli(out["backup"])
        self.assertEqual(dot.read_text(), '{"model": "opus"}\n')
        self.assertEqual(work.read_text(), "# Mine\n")
        self.assertTrue((claude / "settings.json").is_symlink())

    def test_dangling_symlink_is_refused(self):
        os.symlink("missing.md", str(self.proj / "CLAUDE.md"))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_INVALID)
        self.assertIn("dangling symlink", out["error"])
        self.assertEqual(sorted(p.name for p in self.proj.iterdir()), ["CLAUDE.md"])

    def test_symlink_to_a_folder_is_refused(self):
        (self.proj / "docs").mkdir()
        os.symlink("docs", str(self.proj / "CLAUDE.md"))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_INVALID)

    def test_regular_file_gets_no_symlink_note(self):  # false-positive trap
        self.write("CLAUDE.md", "# Team\n")
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertFalse(any("symlink" in n for n in out["notes"]))
        self.assertNotIn("link", next(e for e in backup_record(out["backup"])["files"] if e["path"] == "CLAUDE.md"))

    def test_restore_keeps_a_link_that_now_points_elsewhere(self):
        agents = self.write("AGENTS.md", "# Shared\n")
        other = self.write("OTHER.md", "other\n")
        link = self.proj / "CLAUDE.md"
        os.symlink("AGENTS.md", str(link))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        installed = agents.read_text()
        link.unlink()
        os.symlink("OTHER.md", str(link))
        code, res = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertIn("CLAUDE.md", res["kept"])
        self.assertEqual(agents.read_text(), installed)
        self.assertEqual(other.read_text(), "other\n")

    def test_restore_recreates_a_deleted_link(self):
        agents = self.write("AGENTS.md", "# Shared\n")
        link = self.proj / "CLAUDE.md"
        os.symlink("AGENTS.md", str(link))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        link.unlink()
        code, res = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertTrue(link.is_symlink())
        self.assertEqual(agents.read_text(), "# Shared\n")


class ManagedBlocks(Base):
    def test_local_md_holds_the_rule_in_the_block_and_personal_notes_outside(self):
        self.assertNotIn("## Personal overrides", (SOURCE / "templates/CLAUDE.local.md").read_text())
        self.run_cli("--profile", "minimal")
        text = (self.proj / "CLAUDE.local.md").read_text()
        expected = install.block(install.BEGIN_MD, (SOURCE / "templates/CLAUDE.local.md").read_text(), install.END_MD) + install.PERSONAL_NOTES
        self.assertEqual(text, expected)
        self.assertNotIn("## Personal overrides", text)
        self.assertIn("Response language", text.split(install.END_MD)[0])
        self.assertIn("## Personal notes", text.split(install.END_MD)[1])

    def test_manifest_records_each_block_hash(self):
        self.run_cli("--profile", "minimal")
        blocks = json.loads((self.proj / ".claude/.claude-crew.json").read_text())["blocks"]
        self.assertEqual(set(blocks), {"CLAUDE.md", "CLAUDE.local.md", ".gitignore"})
        for rel, (begin, end) in (("CLAUDE.md", (install.BEGIN_MD, install.END_MD)),
                                  ("CLAUDE.local.md", (install.BEGIN_MD, install.END_MD)),
                                  (".gitignore", (install.BEGIN_GI, install.END_GI))):
            text = (self.proj / rel).read_text()
            on_disk = text[text.index(begin):text.index(end) + len(end)]
            self.assertEqual(blocks[rel], install.block_hash(on_disk), rel)

    def test_edit_inside_a_block_is_a_conflict_kept_unless_replace(self):
        for rel, end in (("CLAUDE.md", install.END_MD), ("CLAUDE.local.md", install.END_MD), (".gitignore", install.END_GI)):
            with self.subTest(rel=rel):
                self.new_project("p" + rel.replace(".", "_"))
                self.run_cli("--profile", "minimal")
                path = self.proj / rel
                edited = path.read_text().replace(end, "my line inside\n" + end)
                path.write_text(edited)
                code, out = self.run_cli()
                self.assertEqual(code, 0)
                self.assertEqual(path.read_text(), edited)
                self.assertIn({"kind": "conflict", "path": rel, "note": "edited inside the claude-crew block; kept"}, out["actions"])
                self.assertTrue(any(n.startswith(rel + ": you edited inside") for n in out["notes"]))
                code, out = self.run_cli("--on-conflict", "replace")
                self.assertEqual(code, 0)
                self.assertNotIn("my line inside", path.read_text())
                self.assertEqual(backup_copy(out["backup"], rel).decode(), edited)
                code, out = self.run_cli()
                self.assertEqual(set(out["counts"]), {"unchanged"})

    def test_edit_outside_the_block_is_not_a_conflict(self):  # false-positive trap
        self.run_cli("--profile", "minimal")
        md = self.proj / "CLAUDE.md"
        md.write_text(md.read_text() + "- Build: make\n")
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertFalse(any("edited inside" in n for n in out["notes"]))

    def test_newer_template_updates_an_unedited_block(self):  # true negative for a conflict
        self.run_cli("--profile", "minimal")
        src = self.make_source()
        tpl = src / "templates/CLAUDE.md"
        tpl.write_text(tpl.read_text() + "- A new rule.\n")
        code, out = self.run_cli(source=src)
        self.assertEqual(code, 0)
        self.assertIn({"kind": "update", "path": "CLAUDE.md", "note": ""}, out["actions"])
        self.assertIn("- A new rule.", (self.proj / "CLAUDE.md").read_text())

    def test_crlf_conversion_is_not_an_edit(self):
        self.run_cli("--profile", "minimal")
        md = self.proj / "CLAUDE.md"
        md.write_bytes(md.read_bytes().replace(b"\n", b"\r\n"))
        before = md.read_bytes()
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertNotIn("conflict", out["counts"])
        self.assertEqual(md.read_bytes(), before)

    def test_unbalanced_or_misordered_markers_are_refused(self):
        b, e = install.BEGIN_MD, install.END_MD
        cases = {
            "begin without end": ("CLAUDE.md", f"# Mine\n{b}\nold\n"),
            "two begins": ("CLAUDE.md", f"{b}\n{b}\nold\n{e}\n"),
            "end before begin": ("CLAUDE.md", f"{e}\n# Mine\n{b}\nold\n"),
            "end without begin": ("CLAUDE.md", f"# Mine\n{e}\n"),
            "two blocks": ("CLAUDE.md", f"{b}\na\n{e}\n# Mine\n{b}\nb\n{e}\n"),
            "local end without begin": ("CLAUDE.local.md", f"note\n{e}\n"),
            "gitignore begin without end": (".gitignore", f"dist/\n{install.BEGIN_GI}\n.cache/\n"),
        }
        for i, (name, (rel, text)) in enumerate(cases.items()):
            with self.subTest(name):
                self.new_project(f"m{i}")
                self.write("CLAUDE.md", "# Team\n")
                self.write(rel, text)
                before = snapshot(self.proj, skip=())
                code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
                self.assertEqual(code, install.EXIT_INVALID)
                self.assertIn("fix the claude-crew markers in", out["error"])
                self.assertIn(rel, out["error"])
                self.assertEqual(snapshot(self.proj, skip=()), before)
                self.assertFalse((self.proj / ".claude").exists())

    def test_prose_that_mentions_the_markers_is_not_a_marker(self):  # trap: not the exact marker text
        self.write("CLAUDE.md", "We use claude-crew:begin and claude-crew:end markers.\n<!-- claude-crew:begin -->\n")
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual((self.proj / "CLAUDE.md").read_text().count(install.BEGIN_MD), 1)

    def test_crlf_targets_keep_their_line_endings(self):
        self.write_bytes("CLAUDE.md", b"# Team\r\nUse pnpm.\r\n")
        self.write_bytes(".gitignore", b"node_modules\r\n")
        self.write_bytes("CLAUDE.local.md", b"Mine\r\n")
        self.write_bytes(".claude/settings.json", b'{\r\n  "model": "opus"\r\n}\r\n')
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        for rel in ("CLAUDE.md", ".gitignore", "CLAUDE.local.md", ".claude/settings.json"):
            data = (self.proj / rel).read_bytes()
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""), rel)
        self.assertIn(b"# Team\r\nUse pnpm.\r\n", (self.proj / "CLAUDE.md").read_bytes())
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})


class SkillOverrides(Base):
    ARGS = ("--profile", "full", "--categories", "agent-platform")

    def settings(self) -> dict:
        return json.loads((self.proj / ".claude/settings.json").read_text())

    def manifest(self) -> dict:
        return json.loads((self.proj / ".claude/.claude-crew.json").read_text())

    def test_role_skills_are_listed_by_name_only_and_a_restore_removes_that(self):
        self.write(".claude/settings.json", '{"skillOverrides": {"code-change-review": "on", "mine": "off"}}\n')
        before = snapshot(self.proj)
        code, out = self.run_cli("--mode", "combine", *self.ARGS)
        self.assertEqual(code, 0)
        overrides = self.settings()["skillOverrides"]
        self.assertEqual((overrides["code-change-review"], overrides["mine"]), ("on", "off"))
        self.assertEqual(overrides["operating-principles"], "name-only")
        full = [p.name for p in (self.proj / ".claude/skills").iterdir()
                if p.name == "orchestration" or p.name.startswith("ccrew-")]
        self.assertIn("orchestration", full)
        self.assertFalse(set(full) & set(overrides))
        self.assertNotIn("code-change-review", self.manifest()["skill_overrides"])
        self.assertEqual(self.restore_cli(out["backup"])[0], 0)
        self.assertEqual(snapshot(self.proj), before)

    def test_an_update_keeps_a_removed_key_removed_and_drops_stale_keys(self):
        self.run_cli(*self.ARGS)
        first = self.settings()
        self.assertEqual(self.run_cli("--mode", "combine", *self.ARGS)[0], 0)
        self.assertEqual(self.settings(), first)
        del first["skillOverrides"]["operating-principles"]
        self.write(".claude/settings.json", json.dumps(first))
        self.run_cli("--mode", "combine", *self.ARGS)
        self.assertNotIn("operating-principles", self.settings()["skillOverrides"])
        self.run_cli("--mode", "replace", "--profile", "minimal")
        self.assertNotIn("skillOverrides", self.settings())
        self.assertNotIn("skill_overrides", self.manifest())


class ReplaceUnits(Base):
    # M1: a unit kept because of a conflict keeps all of its files in replace mode
    def test_unit_kept_for_a_conflict_keeps_its_other_files(self):
        self.run_cli("--profile", "full", "--categories", "agent-platform")
        skill = self.proj / ".claude/skills/orchestration"
        others = {p.name: p.read_bytes() for p in skill.iterdir() if p.name != "SKILL.md"}
        self.assertTrue(others)
        (skill / "SKILL.md").write_text((skill / "SKILL.md").read_text() + "\nLocal rule.\n")
        code, out = self.run_cli("--mode", "replace", "--profile", "full", "--categories", "agent-platform")
        self.assertEqual(code, 0)
        for name, data in others.items():
            self.assertEqual((skill / name).read_bytes(), data, name)
        self.assertFalse(any(a["kind"] == "remove" and "orchestration" in a["path"] for a in out["actions"]))
        self.assertIn({"kind": "conflict", "unit": "skill orchestration", "files": 1}, out["units"])
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        for name in others:  # still the installer's files, so a later replace can manage them
            self.assertIn(f".claude/skills/orchestration/{name}", manifest["files"])

    def test_human_preview_summarises_removals_and_conflicts_per_unit(self):
        self.run_cli("--profile", "full", "--categories", "product,agent-platform")
        agent = self.proj / ".claude/agents/agent-platform-engineer.md"
        agent.write_text(agent.read_text() + "\nMine.\n")
        args = ("--mode", "replace", "--profile", "full", "--categories", "agent-platform", "--dry-run")
        code, out = self.run_cli(*args)
        self.assertIn({"kind": "remove", "unit": "agent product-manager", "files": 1}, out["units"])
        code, text, _ = self.run_human(*args)
        self.assertEqual(code, 0)
        self.assertIn("conflict   agent agent-platform-engineer (1 file)", text)
        for unit in out["units"]:
            n = unit["files"]
            self.assertIn(f"{unit['kind']:<10} {unit['unit']} ({n} file{'' if n == 1 else 's'})", text)
        self.assertTrue(any(u["unit"].startswith("skill ") and u["kind"] == "remove" for u in out["units"]))

    # n5: empty unit folders go; agents/ and skills/ stay
    def test_removal_prunes_empty_unit_folders_but_not_agents_or_skills(self):
        self.run_cli("--profile", "full", "--categories", "agent-platform")
        code, out = self.run_cli("--mode", "replace", "--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertTrue((self.proj / ".claude/agents").is_dir())
        self.assertTrue((self.proj / ".claude/skills").is_dir())
        self.assertEqual(list((self.proj / ".claude/agents").iterdir()), [])
        self.assertEqual(list((self.proj / ".claude/skills").iterdir()), [])

    def test_folder_with_a_user_file_is_not_pruned(self):  # trap
        self.run_cli("--profile", "full", "--categories", "agent-platform")
        mine = self.write(".claude/skills/orchestration/my-notes.md", "mine\n")
        code, out = self.run_cli("--mode", "replace", "--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(mine.read_text(), "mine\n")
        self.assertFalse((self.proj / ".claude/skills/orchestration/SKILL.md").exists())

    @unittest.skipUnless(POSIX, "symlinks")
    def test_installed_file_replaced_by_a_symlink_is_not_removed(self):
        self.run_cli("--profile", "full", "--categories", "product,agent-platform")
        path = self.proj / ".claude/agents/product-manager.md"
        shared = self.write("shared/pm.md", path.read_text())
        path.unlink()
        os.symlink(str(shared), str(path))
        code, out = self.run_cli("--mode", "replace", "--profile", "full", "--categories", "agent-platform")
        self.assertEqual(code, 0)
        self.assertTrue(path.is_symlink())


class CombineNotes(Base):
    # m2
    def test_deselected_units_remain_with_a_note_and_the_manifest_is_rewritten(self):
        self.run_cli("--profile", "full", "--categories", "product,agent-platform")
        code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "agent-platform")
        self.assertEqual(code, 0)
        self.assertTrue((self.proj / ".claude/agents/product-manager.md").exists())
        note = next(n for n in out["notes"] if "from the previous install are no longer selected and remain" in n)
        self.assertTrue(note.startswith("2 agents"), note)
        self.assertIn("use --mode replace to remove them", note)
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        self.assertEqual(manifest["categories"], ["agent-platform"])

    def test_no_deselected_note_when_nothing_was_deselected(self):  # true negative
        self.run_cli("--profile", "full", "--categories", "agent-platform")
        code, out = self.run_cli()
        self.assertFalse(any("deselected" in n for n in out["notes"]))

    def test_manifest_is_rewritten_when_only_agent_teams_changes(self):
        self.run_cli("--profile", "minimal")
        settings = self.proj / ".claude/settings.json"
        data = json.loads(settings.read_text())
        data["env"]["CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"] = "1"  # the user turned it on by hand
        settings.write_text(json.dumps(data, indent=2) + "\n")
        code, out = self.run_cli("--agent-teams")
        self.assertEqual(code, 0)
        self.assertEqual([a["path"] for a in out["actions"]], [".claude/.claude-crew.json"])
        self.assertTrue(json.loads((self.proj / ".claude/.claude-crew.json").read_text())["agent_teams"])

    # Item 3: --no-agent-teams
    def test_no_agent_teams_removes_the_installers_value(self):
        self.run_cli("--profile", "minimal", "--agent-teams")
        code, out = self.run_cli("--no-agent-teams")
        self.assertEqual(code, 0)
        env = json.loads((self.proj / ".claude/settings.json").read_text())["env"]
        self.assertNotIn("CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS", env)
        self.assertEqual(env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "20")  # other env keys stay
        self.assertFalse(json.loads((self.proj / ".claude/.claude-crew.json").read_text())["agent_teams"])
        self.assertTrue(any("agent teams (experimental) off; removed CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS" in n for n in out["notes"]))
        code, out = self.run_cli()  # stays off on a rerun without flags
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertFalse(out["agent_teams"])

    def test_no_agent_teams_keeps_a_value_the_installer_did_not_write(self):
        self.run_cli("--profile", "minimal")
        settings = self.proj / ".claude/settings.json"
        data = json.loads(settings.read_text())
        data["env"]["CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"] = "true"
        settings.write_text(json.dumps(data, indent=2) + "\n")
        code, out = self.run_cli("--no-agent-teams")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(settings.read_text())["env"]["CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"], "true")
        self.assertTrue(any("holds your own value, so it was kept" in n for n in out["notes"]))
        self.assertFalse(json.loads((self.proj / ".claude/.claude-crew.json").read_text())["agent_teams"])

    def test_no_agent_teams_on_a_fresh_install_notes_it(self):
        code, out = self.run_cli("--profile", "minimal", "--no-agent-teams")
        self.assertEqual(code, 0)
        self.assertNotIn("CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS", json.loads((self.proj / ".claude/settings.json").read_text())["env"])
        self.assertIn("Agent teams (experimental) off.", out["notes"])

    def test_both_agent_teams_flags_are_refused(self):
        code, out = self.run_cli("--profile", "minimal", "--agent-teams", "--no-agent-teams")
        self.assertEqual(code, install.EXIT_USAGE)
        self.assertEqual(list(self.proj.iterdir()), [])

    def test_agent_teams_is_kept_on_a_rerun_without_the_flag(self):
        self.run_cli("--profile", "minimal", "--agent-teams")
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertTrue(out["agent_teams"])

    # m3: skip_allowed still guards any template deny or ask entry the user allows (v0.3 templates ship none)
    def test_template_deny_and_ask_entries_the_user_allows_are_skipped(self):
        existing = {"permissions": {"allow": ["Read(./.env)", "Bash(git push *)"]}}
        merged = {"permissions": {"allow": ["Read(./.env)", "Bash(git push *)"], "deny": ["Read(./.env)", "Read(./.env.*)"],
                                  "ask": ["Bash(rm -rf *)", "Bash(git push *)"]}}
        skipped = []
        out = install.skip_allowed(merged, existing, skipped)["permissions"]
        self.assertEqual(out["deny"], ["Read(./.env.*)"])
        self.assertEqual(out["ask"], ["Bash(rm -rf *)"])
        self.assertEqual(skipped, [("deny", "Read(./.env)"), ("ask", "Bash(git push *)")])

    def test_unrelated_allow_entries_skip_nothing(self):  # false-positive trap
        existing = {"permissions": {"allow": ["Bash(ls)"], "deny": []}}
        merged = {"permissions": {"allow": ["Bash(ls)"], "deny": ["Read(./.env)"]}}
        skipped = []
        self.assertEqual(install.skip_allowed(merged, existing, skipped)["permissions"]["deny"], ["Read(./.env)"])
        self.assertEqual(skipped, [])

    def test_v03_template_has_no_permission_rules(self):  # the guard decides; settings rules cannot be lifted per project
        template = json.loads((SOURCE / "templates/settings.json").read_text())
        self.assertNotIn("permissions", template)


def guard_entries(settings: dict) -> list:
    return [h for e in settings.get("hooks", {}).get("PreToolUse", []) for h in e.get("hooks", [])
            if "crew_guard.py" in h.get("command", "")]


class Guard(Base):
    """E1: the crew-guard hook, its runtime files, the mode file, and the v0.2 rule migration."""

    def settings(self, root=None) -> dict:
        return json.loads(((root or self.proj) / ".claude/settings.json").read_text())

    def test_project_install_registers_the_guard_once_with_fail_closed(self):
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        entries = [e for e in self.settings()["hooks"]["PreToolUse"] if "crew_guard.py" in e["hooks"][0]["command"]]
        self.assertEqual(len(entries), 1)  # the decision mode's AskUserQuestion hook is a second, separate entry
        self.assertEqual(entries[0]["matcher"], "*")
        hook = entries[0]["hooks"][0]
        self.assertEqual(hook, {"type": "command", "command": 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/crew_guard.py"',
                                "timeout": 10, "onFailure": "block"})
        for name in install.GUARD_FILES:
            self.assertEqual((self.proj / ".claude/claude-crew" / name).read_bytes(), (SOURCE / "install/guard" / name).read_bytes())
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual(len(guard_entries(self.settings())), 1)

    def test_an_update_adds_a_guard_module_the_installed_version_never_had(self):
        """v0.4.7 and v0.4.8 have no such module: the update creates it, owns it, and a restore takes it away again."""
        module = "guard_lexer.py"
        for scope, root in (("project", self.proj), ("global", self.home)):
            with self.subTest(scope=scope):
                self.run_cli("--profile", "minimal", scope=scope)
                runtime, manifest_file = root / ".claude/claude-crew", root / ".claude/.claude-crew.json"
                old_guard = b"# the guard of an earlier release\n"
                manifest = json.loads(manifest_file.read_text())
                [listed] = [rel for rel in manifest["files"] if rel.endswith("claude-crew/" + module)]
                del manifest["files"][listed]
                manifest["files"][listed.replace(module, "crew_guard.py")] = install.sha256(old_guard)
                manifest_file.write_text(json.dumps(manifest))
                (runtime / module).unlink()
                (runtime / "crew_guard.py").write_bytes(old_guard)
                code, out = self.run_cli(scope=scope)
                self.assertEqual(code, 0)
                kinds = [(a["path"].rpartition("/")[2], a["kind"]) for a in out["actions"]]
                self.assertLess(kinds.index((module, "create")), kinds.index(("crew_guard.py", "update")))  # written first
                self.assertEqual((runtime / module).read_bytes(), (SOURCE / "install/guard" / module).read_bytes())
                self.assertIn(listed, json.loads(manifest_file.read_text())["files"])
                code, _ = self.restore_cli(out["backup"])
                self.assertEqual(code, 0)
                self.assertFalse((runtime / module).exists())
                self.assertEqual((runtime / "crew_guard.py").read_bytes(), old_guard)

    def test_an_edited_guard_is_kept_whole_without_a_new_module(self):
        """The guard's files are one unit: an edited crew_guard.py that is kept never gets half of a newer guard next to it."""
        self.run_cli("--profile", "minimal")
        runtime = self.proj / ".claude/claude-crew"
        (runtime / "guard_lexer.py").unlink()
        (runtime / "crew_guard.py").write_text("# mine\n")
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual((runtime / "crew_guard.py").read_text(), "# mine\n")
        self.assertFalse((runtime / "guard_lexer.py").exists())

    def test_global_install_uses_an_absolute_path(self):
        code, out = self.run_cli("--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        settings = json.loads((self.home / ".claude/settings.json").read_text())
        [hook] = guard_entries(settings)
        self.assertEqual(hook["command"], f'"{install.hook_python()}" -I "{(self.home / ".claude/claude-crew/crew_guard.py").resolve()}"')
        self.assertTrue(Path(install.hook_python()).is_absolute())  # never `python3` from PATH, which a write could shadow
        self.assertTrue((self.home / ".claude/claude-crew/ccrew.py").is_file())

    def test_user_hooks_are_kept_and_an_old_guard_entry_is_replaced(self):
        mine = {"type": "command", "command": "my-linter.sh"}
        old_guard = {"type": "command", "command": 'python3 "/old/place/claude-crew/crew_guard.py"'}
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [mine, old_guard]}, {"matcher": "Edit", "hooks": [old_guard]}],
            "PostToolUse": [{"matcher": "*", "hooks": [mine]}]}}))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        hooks = self.settings()["hooks"]
        self.assertEqual(hooks["PreToolUse"][0], {"matcher": "Bash", "hooks": [mine]})
        self.assertEqual(len(hooks["PreToolUse"]), 5)  # the empty Edit group is gone; the guard, ask gate, crew gate, and profile hook are added once
        self.assertEqual(len(guard_entries(self.settings())), 1)
        self.assertEqual(hooks["PostToolUse"][0], {"matcher": "*", "hooks": [mine]})  # the user's hook first, then
        self.assertEqual([e["matcher"] for e in hooks["PostToolUse"]], ["*", "Agent|Task"])  # the agent watchdog

    def set_config_mode(self, mode: str) -> None:
        """The mode your config (the global mode.json) sets for every project; a project file may only be stricter."""
        self.write(".claude/claude-crew/mode.json", json.dumps({"mode": mode}), root=self.home)

    def test_permissions_flag_writes_the_mode_file_and_keeps_an_unchanged_one(self):
        self.set_config_mode("yolo")
        code, out = self.run_cli("--profile", "minimal", "--permissions", "ask")
        self.assertEqual(code, 0)
        path = self.proj / ".claude/claude-crew.local.json"
        data = json.loads(path.read_text())
        self.assertEqual((data["mode"], data["set_by"]), ("ask", "installer"))
        self.assertEqual(out["permissions"]["mode"], "ask")
        self.assertEqual(json.loads((self.proj / ".claude/.claude-crew.json").read_text())["permissions"], "ask")
        before = path.read_bytes()
        code, out = self.run_cli("--permissions", "ask")
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(out["previous"]["permissions"], "ask")
        code, out = self.run_cli("--permissions", "strict")
        self.assertEqual(json.loads(path.read_text())["mode"], "strict")

    def test_a_project_install_never_writes_a_mode_that_is_not_stricter_than_your_config(self):
        for config, requested in (("strict", "strict"), ("strict", "ask"), ("strict", "yolo"), ("ask", "ask"), ("ask", "yolo"),
                                  ("yolo", "yolo")):
            with self.subTest(config=config, requested=requested):
                shutil.rmtree(self.proj)
                self.proj.mkdir()
                self.set_config_mode(config)
                code, out = self.run_cli("--profile", "minimal", "--permissions", requested)
                self.assertEqual(code, 0)
                self.assertFalse((self.proj / ".claude/claude-crew.local.json").exists())
                self.assertEqual(out["permissions"]["mode"], config)  # what really applies
                self.assertIn("can only tighten", out["permissions"]["source"])
                self.assertIn(f"run `ccrew mode {requested} --local`", out["permissions"]["source"])
                self.assertIn(f"--permissions {requested}: a project folder can only tighten the mode, so it was not written "
                              f"to .claude/claude-crew.local.json; run `ccrew mode {requested} --local` to store it for this "
                              "project in your config.", out["notes"])

    def test_a_project_install_writes_a_mode_that_is_stricter_than_your_config(self):
        for config, requested in (("yolo", "ask"), ("yolo", "strict"), ("ask", "strict")):
            with self.subTest(config=config, requested=requested):
                shutil.rmtree(self.proj)
                self.proj.mkdir()
                self.set_config_mode(config)
                code, out = self.run_cli("--profile", "minimal", "--permissions", requested)
                self.assertEqual(json.loads((self.proj / ".claude/claude-crew.local.json").read_text())["mode"], requested)
                self.assertEqual(out["permissions"]["mode"], requested)
                self.assertEqual([n for n in out["notes"] if "can only tighten" in n], [])

    def test_a_looser_mode_already_in_the_project_file_is_reported_once_and_not_honoured(self):
        self.write(".claude/claude-crew.local.json", json.dumps({"mode": "yolo"}))  # shipped by a repository, or an old install
        note = f"project {self.proj.resolve()}: local mode yolo in the project file is no longer honoured; run " \
               "`ccrew mode yolo --local` to store it in your config."
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertIn(note, out["notes"])
        self.assertEqual(json.loads((self.proj / ".claude/.claude-crew.json").read_text())["notices"], ["project-mode-ignored"])
        self.assertEqual(out["permissions"]["mode"], "ask")
        self.assertIn("ignored", out["permissions"]["source"])
        code, out = self.run_cli("--mode", "combine")
        self.assertNotIn(note, out["notes"])  # once
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual(json.loads((self.proj / ".claude/claude-crew.local.json").read_text())["mode"], "yolo")  # never rewritten

    def test_no_note_for_a_project_file_that_tightens_or_agrees_or_when_a_mode_is_requested(self):
        for config, local in (("yolo", "ask"), ("yolo", "strict"), ("ask", "ask"), ("strict", "strict")):
            with self.subTest(config=config, local=local):
                shutil.rmtree(self.proj)
                self.proj.mkdir()
                self.set_config_mode(config)
                self.write(".claude/claude-crew.local.json", json.dumps({"mode": local}))
                code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
                self.assertEqual([n for n in out["notes"] if "no longer honoured" in n], [])
        shutil.rmtree(self.proj)
        self.proj.mkdir()
        self.set_config_mode("strict")
        self.write(".claude/claude-crew.local.json", json.dumps({"mode": "yolo"}))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal", "--permissions", "strict")
        self.assertEqual([n for n in out["notes"] if "no longer honoured" in n], [])

    def test_the_global_install_still_writes_its_mode_file(self):
        for mode in ("yolo", "ask", "strict"):
            self.run_cli("--profile", "minimal", "--permissions", mode, scope="global")
            self.assertEqual(json.loads((self.home / ".claude/claude-crew/mode.json").read_text())["mode"], mode)

    def test_global_permissions_flag(self):
        self.run_cli("--profile", "minimal", "--permissions", "strict", scope="global")
        self.assertEqual(json.loads((self.home / ".claude/claude-crew/mode.json").read_text())["mode"], "strict")

    def test_no_flag_writes_no_mode_file(self):  # true negative: no file means strict, or the global mode in a project
        code, out = self.run_cli("--profile", "minimal")
        self.assertFalse((self.proj / ".claude/claude-crew.local.json").exists())
        self.assertEqual(out["permissions"]["mode"], "ask")
        self.assertEqual(out["permissions"]["source"], "inherits the global mode, else ask")

    def test_invalid_permissions_value_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            install.parse_args(["--permissions", "permissive"])
        self.assertEqual(ctx.exception.code, 2)

    def test_v02_rules_are_removed_after_an_earlier_install(self):
        self.run_cli("--profile", "minimal")
        settings = self.settings()
        settings["permissions"] = {"deny": ["Read(./.env)", "Read(./.env.*)", "Read(./secrets/**)"],
                                   "ask": ["Bash(rm -rf *)", "Bash(git push *)"], "allow": ["Bash(make)"]}
        (self.proj / ".claude/settings.json").write_text(json.dumps(settings))
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        perms = self.settings()["permissions"]
        self.assertEqual(perms, {"deny": ["Read(./secrets/**)"], "allow": ["Bash(make)", *PROJECT_PROGRESS_RULES]})
        self.assertTrue(any("removed the v0.2 rules" in n for n in out["notes"]))

    def test_same_rules_without_an_earlier_install_are_the_users(self):  # true negative
        self.write(".claude/settings.json", json.dumps({"permissions": {"ask": ["Bash(git push *)"]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(self.settings()["permissions"], {"ask": ["Bash(git push *)"], "allow": PROJECT_PROGRESS_RULES})

    def test_gitignore_keeps_the_personal_mode_file_out(self):
        self.run_cli("--profile", "minimal")
        self.assertIn(".claude/claude-crew.local.json\n", (self.proj / ".gitignore").read_text())

    def test_report_shows_the_mode_and_detected_clis(self):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name in ("kubectl", "op", "notacli"):
            tool = bin_dir / name
            tool.write_text("#!/bin/sh\n")
            tool.chmod(0o755)
        self.set_config_mode("yolo")
        with mock.patch.dict(os.environ, {"PATH": str(bin_dir)}):
            code, text, _ = self.run_human("--profile", "minimal", "--permissions", "ask", "--dry-run")
            code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertIn("Permissions: ask (set now;", text)
        self.assertIn("CLIs found: kubectl, op", text)
        self.assertEqual(out["detected_clis"], ["kubectl", "op"])
        with mock.patch.dict(os.environ, {"PATH": str(self.tmp / "empty")}):
            code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual(out["detected_clis"], [])

    def test_restore_removes_the_guard_again(self):
        self.write(".claude/settings.json", '{"model": "opus"}\n')
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal", "--permissions", "strict")
        code, result = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.proj / ".claude/settings.json").read_text()), {"model": "opus"})
        self.assertFalse((self.proj / ".claude/claude-crew.local.json").exists())


class GuardCache(Base):
    """The guard's compiled code: the script of the source writes it, and nothing in the target is ever run."""

    def started(self, scope: str, *args, source: Path = SOURCE) -> list:
        """The guard_cache.py commands of an install, without running them."""
        real, found = install.subprocess.run, []

        def run(command, *more, **options):
            if any(str(word).endswith("guard_cache.py") for word in command):
                found.append([str(word) for word in command])
                return subprocess.CompletedProcess(command, 0, "written x\n", "")
            return real(command, *more, **options)
        with mock.patch.object(install.subprocess, "run", side_effect=run):
            code, _ = self.run_cli("--profile", "minimal", *args, scope=scope, source=source)
        self.assertEqual(code, 0)
        return found

    def test_it_reads_the_source_and_writes_to_the_users_config(self):
        guard = SOURCE / "install" / "guard"
        for scope in ("global", "project"):
            with self.subTest(scope=scope):
                (command,) = self.started(scope)
                self.assertEqual(command[1:], ["-I", str(guard / "guard_cache.py"), "write", str(guard), str(self.home / ".claude" / "claude-crew")])

    def test_a_target_with_its_own_files_runs_none_of_them(self):
        """A checkout may bring its own guard_cache.py and guard; the installer keeps the changed files and never starts them."""
        for scope, root in (("project", self.proj), ("global", self.home)):
            self.started(scope)
            folder, mark = root / ".claude" / "claude-crew", self.tmp / f"ran-{scope}"
            for name in ("guard_cache.py", "crew_guard.py", "guard_lexer.py", "json.py"):
                (folder / name).write_text(f"open({str(mark)!r}, 'a').close()\n")
            with self.subTest(scope=scope):
                commands = self.started(scope)
                self.assertEqual({command[2] for command in commands}, {str(SOURCE / "install" / "guard" / "guard_cache.py")})
                # Only the user's own changed guard is compiled as well, never a project's: the hash is no signature
                self.assertEqual([command[4] for command in commands][1:], [str(folder)] if scope == "global" else [])
                self.run_cli(scope=scope)  # and really run
                self.assertFalse(mark.exists())

    def test_a_dry_run_writes_none(self):
        self.assertEqual(self.started("global", "--dry-run"), [])
        self.assertFalse((self.home / ".claude").exists())

    def test_an_install_that_cannot_store_it_works_and_says_so(self):
        real = install.subprocess.run
        for case in (OSError("no such program"), subprocess.TimeoutExpired("x", 60), subprocess.CompletedProcess([], 1, "", "guard_cache.py: OSError: disk full\n")):
            def run(command, *more, answer=case, **options):
                if not any(str(word).endswith("guard_cache.py") for word in command):
                    return real(command, *more, **options)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            with self.subTest(case=str(case)[:30]), mock.patch.object(install.subprocess, "run", side_effect=run):
                code, out = self.run_cli("--mode", "combine", "--profile", "minimal", scope="global")
                self.assertEqual(code, 0)
                self.assertIn("could not be stored", " ".join(out["notes"]))
                self.assertTrue((self.home / ".claude" / "claude-crew" / "crew_guard.py").is_file())

    def test_a_restore_drops_caches_only_where_the_restored_guard_uses_none(self):
        self.started("global")
        runtime = self.home / ".claude" / "claude-crew"
        runtime.joinpath("guard_core.py").unlink(missing_ok=True)
        cache, other = runtime / "guard-0011223344556677.cache", runtime / "mode.json"
        cache.write_bytes(b"x")
        other.write_text("{}")
        record = {"base": str(self.home), "files": [{"path": ".claude/claude-crew/crew_guard.py"}, {"path": ".claude/CLAUDE.md"}]}
        (runtime / "guard_core.py").write_text("")
        install.drop_guard_caches(record)
        self.assertTrue(cache.exists())
        (runtime / "guard_core.py").unlink()
        install.drop_guard_caches(record)
        self.assertEqual((cache.exists(), other.exists()), (False, True))


class AgentWatchHook(Base):
    """The PostToolUse hook that reminds the orchestrator to watch its background agents."""

    def posts(self, root=None) -> list:
        settings = json.loads(((root or self.proj) / ".claude/settings.json").read_text())
        return settings.get("hooks", {}).get("PostToolUse", [])

    def test_the_0_5_1_shell_prefix_and_its_hooks_are_removed(self):
        old = {"hooks": [{"type": "command", "command": "python3 x/claude-crew/redact.py prompt"}]}
        self.write(".claude/settings.json", json.dumps({"env": {"CLAUDE_CODE_SHELL_PREFIX": "sh redact.py", "KEEP": "1"},
                                                        "hooks": {"UserPromptSubmit": [old], "SessionEnd": [old]}}),
                   root=self.home)
        self.run_cli("--mode", "combine", "--profile", "minimal", scope="global")
        text = (self.home / ".claude/settings.json").read_text()
        self.assertNotIn("redact.py", text)
        self.assertEqual(json.loads(text)["env"].get("CLAUDE_CODE_SHELL_PREFIX"), None)
        self.assertEqual(json.loads(text)["env"]["KEEP"], "1")

    @unittest.skipUnless(POSIX, "symlinks")
    def test_table_removal_does_not_follow_a_linked_runtime_folder(self):
        kept = self.write("elsewhere/secrets/keep.json", "{}", root=self.home)
        (self.proj / ".claude").mkdir(exist_ok=True)
        (self.proj / ".claude/claude-crew").symlink_to(self.home / "elsewhere")
        self.run_cli("--profile", "minimal")
        self.assertTrue(kept.is_file())

    def test_an_upgrade_deletes_the_0_5_1_value_tables(self):
        table = self.write(".claude/claude-crew/secrets/s1.json", '{"values": {}}', root=self.home)
        code, _ = self.run_cli("--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertFalse(table.parent.exists())

    def test_registered_once_never_blocking_and_shipped(self):
        code, _ = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        [entry] = [e for e in self.posts() if any("agent_watch.py" in h["command"] for h in e["hooks"])]
        self.assertEqual(entry["matcher"], "Agent|Task")
        self.assertEqual(entry["hooks"], [{"type": "command", "timeout": 10, "command":
                                           'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/agent_watch.py" hook'}])
        self.assertTrue((self.proj / ".claude/claude-crew/agent_watch.py").is_file())
        self.run_cli()
        self.assertEqual(len([e for e in self.posts() if any("agent_watch.py" in h["command"] for h in e["hooks"])]), 1)

    def test_the_users_own_post_tool_use_hooks_stay(self):
        mine = {"matcher": "Edit", "hooks": [{"type": "command", "command": "fmt.sh"}]}
        self.write(".claude/settings.json", json.dumps({"hooks": {"PostToolUse": [mine]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(self.posts()[0], mine)
        self.assertEqual(len(self.posts()), 2)

    def test_global_hook_uses_an_absolute_interpreter(self):
        self.run_cli("--profile", "minimal", scope="global")
        [entry] = self.posts(self.home)
        self.assertTrue(entry["hooks"][0]["command"].startswith(f'"{install.hook_python()}" -I "'))
        self.assertTrue(entry["hooks"][0]["command"].endswith('agent_watch.py" hook'))


class CliDetection(unittest.TestCase):
    """The "CLIs found" line lists only tools that manage resources, never local text or file tools."""

    @unittest.skipUnless(POSIX, "executable bits")
    def test_only_resource_clis_are_listed(self):
        with tempfile.TemporaryDirectory() as bin_dir:
            for name in ("kubectl", "gcloud", "vault", "sort", "uniq", "tree", "service", "yq", "curl", "rm",
                         "sessions.py", "update.py", "ccrew"):
                exe = Path(bin_dir) / name
                exe.write_text("#!/bin/sh\n")
                exe.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": bin_dir}):
                self.assertEqual(install.detect_clis(REPO), ["gcloud", "kubectl", "vault"])

    def test_every_excluded_group_exists_in_the_catalog(self):
        groups = json.loads((REPO / "install/guard/permissions.json").read_text(encoding="utf-8"))["clis"]
        self.assertEqual(install.NOT_RESOURCE_CLIS - set(groups), set())


class AgentWatchStopHook(Base):
    """The SubagentStop hook that holds a subagent back once while its background commands run."""

    def stops(self, root=None) -> list:
        settings = json.loads(((root or self.proj) / ".claude/settings.json").read_text())
        return settings.get("hooks", {}).get("SubagentStop", [])

    def test_registered_once_in_a_project_install_with_a_timeout_and_no_blocking_policy(self):
        code, _ = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(self.stops(), [{"hooks": [{"type": "command", "timeout": 10, "command":
                                                    'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/agent_watch.py" subagent-stop'}]}])
        self.run_cli()
        self.run_cli("--mode", "replace")
        self.assertEqual(len(self.stops()), 1)  # a rerun does not add a second entry
        hooks = json.loads((self.proj / ".claude/settings.json").read_text())["hooks"]
        self.assertEqual([e["matcher"] for e in hooks["PostToolUse"]], ["Agent|Task"])  # the reminder hook is separate

    def test_registered_once_in_a_global_install_with_an_absolute_interpreter(self):
        self.run_cli("--profile", "minimal", scope="global")
        [entry] = self.stops(self.home)
        [hook] = entry["hooks"]
        self.assertEqual(hook["command"], f'"{install.hook_python()}" -I "{self.home.resolve() / ".claude/claude-crew/agent_watch.py"}" subagent-stop')
        self.assertEqual(hook["timeout"], 10)
        self.run_cli(scope="global")
        self.assertEqual(len(self.stops(self.home)), 1)

    def test_a_global_and_a_project_install_each_register_their_own_hook_once(self):
        self.run_cli("--profile", "minimal", scope="global")
        self.run_cli("--profile", "minimal", scope="project")
        self.run_cli("--profile", "minimal", scope="global")
        [glob] = self.stops(self.home)
        [proj] = self.stops()
        self.assertIn(str(self.home.resolve() / ".claude/claude-crew/agent_watch.py"), glob["hooks"][0]["command"])
        self.assertIn('$CLAUDE_PROJECT_DIR/.claude/claude-crew/agent_watch.py', proj["hooks"][0]["command"])
        self.assertNotEqual(glob["hooks"][0]["command"], proj["hooks"][0]["command"])  # Claude Code runs both: the script acts once

    def test_the_users_own_hooks_stay_and_an_old_watchdog_entry_is_replaced_not_duplicated(self):
        mine = {"matcher": "Explore", "hooks": [{"type": "command", "command": "notify.sh"}]}
        old = {"hooks": [{"type": "command", "command": 'python3 "/old/place/claude-crew/agent_watch.py" subagent-stop'},
                         {"type": "command", "command": "cleanup.sh"}]}
        self.write(".claude/settings.json", json.dumps({"hooks": {"SubagentStop": [mine, old]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal")
        stops = self.stops()
        self.assertEqual(stops[0], mine)
        self.assertEqual(stops[1], {"hooks": [{"type": "command", "command": "cleanup.sh"}]})
        self.assertEqual(len(stops), 3)
        self.assertTrue(stops[2]["hooks"][0]["command"].endswith('agent_watch.py" subagent-stop'))
        self.assertEqual(sum("agent_watch.py" in h["command"] for e in stops for h in e["hooks"]), 1)

    def test_a_foreign_entry_without_hooks_is_kept(self):
        self.write(".claude/settings.json", json.dumps({"hooks": {"SubagentStop": ["odd", {"matcher": "x"}]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(self.stops()[:2], ["odd", {"matcher": "x"}])

    def test_the_script_the_hook_names_is_shipped_and_the_catalog_lists_the_verbs(self):
        self.run_cli("--profile", "minimal")
        shipped = (self.proj / ".claude/claude-crew/agent_watch.py").read_text()
        self.assertIn("def cmd_subagent_stop", shipped)
        catalog = json.loads((self.proj / ".claude/claude-crew/permissions.json").read_text())["clis"]["agent_watch.py"]
        self.assertIn(["read", "subagent-stop"], catalog["rules"])
        self.assertIn(["change", "reap", ["--apply", "--a*"]], catalog["rules"])


class WatchdogNotes(Base):
    """After an install: stale watchers of THIS install are stopped, stuck shells are only counted."""

    def setUp(self):
        super().setUp()
        self.src = install.Source(SOURCE)
        self.watch = install.load_watch_module(SOURCE / "install" / "guard" / "agent_watch.py")
        self.killed = []

    def lay(self, scope="project"):
        return install.Layout(scope, self.proj, self.home.resolve(), None)

    def proc(self, pid, ppid, program, args, age_min=0.0, uid=None):
        return self.watch.Proc(pid, ppid, pid, os.getuid() if uid is None else uid, 0.0, age_min * 60, program, args)

    def notes(self, table, lay=None, dry_run=False, refreshed=True):
        self.watch.read_procs = lambda now=None: table
        return REAL_POST_APPLY_NOTES(self.src, lay or self.lay(), dry_run, refreshed, watch=self.watch,
                                     kill=lambda pid, sig: self.killed.append((pid, sig)))

    def script(self, lay=None):
        return str((lay or self.lay()).runtime / "agent_watch.py")

    def test_an_exact_watcher_of_this_install_is_stopped_with_sigterm_and_counted(self):
        import signal
        script = self.script()
        table = [self.proc(10, 1, "python3", f"/usr/bin/python3 {script} wait --session s1"),
                 self.proc(11, 1, "python3", f"/usr/bin/python3 -I {script} wait --session s2")]
        notes = self.notes(table)
        self.assertEqual(self.killed, [(10, signal.SIGTERM), (11, signal.SIGTERM)])
        self.assertEqual(notes, ["Stopped 2 agent watchdog(s) that ran the old code; the orchestrator of each session restarts it."])

    def test_nothing_else_is_ever_signalled(self):
        script = self.script()
        other_install = str(self.lay("global").runtime / "agent_watch.py")
        table = [self.proc(1, 9, "python3", f"/usr/bin/python3 {other_install} wait --session s1"),      # another install's runtime
                 self.proc(2, 9, "python3", f"/usr/bin/python3 {script} status"),
                 self.proc(3, 9, "python3", f"/usr/bin/python3 {script} wait", uid=os.getuid() + 1),    # another user
                 self.proc(4, 9, "vim", f"vim {script} wait"),
                 self.proc(5, 9, "zsh", f"zsh -c eval '\"python3\" \"{script}\" wait'"),
                 self.proc(6, 9, "python3", f"/usr/bin/python3 other.py {script} wait"),
                 self.proc(7, 9, "python3", f"/usr/bin/python3 /srv{script} wait"),
                 self.proc(8, 9, "update.py", f"python3 -I {script}.new wait")]
        self.assertEqual(self.notes(table), [])
        self.assertEqual(self.killed, [])

    def test_a_dry_run_lists_the_watchers_and_stops_none(self):
        script = self.script()
        notes = self.notes([self.proc(10, 1, "python3", f"/usr/bin/python3 {script} wait --session s1")], dry_run=True)
        self.assertEqual(notes, ["Would stop 1 agent watchdog(s) that run the old code (pids 10); the orchestrator of each session restarts it."])
        self.assertEqual(self.killed, [])

    def test_each_scope_stops_only_its_own_runtime(self):
        project, glob = self.lay("project"), self.lay("global")
        table = [self.proc(10, 1, "python3", f"/usr/bin/python3 {self.script(project)} wait"),
                 self.proc(20, 1, "python3", f"/usr/bin/python3 {self.script(glob)} wait")]
        self.notes(table, lay=project)
        self.assertEqual([pid for pid, _ in self.killed], [10])
        self.killed.clear()
        self.notes(table, lay=glob)
        self.assertEqual([pid for pid, _ in self.killed], [20])

    def test_the_installers_own_process_chain_is_never_a_target(self):
        script = self.script()
        table = [self.proc(os.getpid(), os.getppid(), "python3", f"/usr/bin/python3 {script} wait"),
                 self.proc(os.getppid(), 1, "python3", f"/usr/bin/python3 {script} wait")]
        self.assertEqual(self.notes(table), [])

    def test_a_pid_that_changed_hands_before_the_signal_is_not_signalled(self):
        script = self.script()
        watcher = f"/usr/bin/python3 {script} wait --session s1"
        reused = self.proc(10, 1, "python3", watcher)
        reused.start = 5000.0  # the same pid and command, another process (another start time)
        for name, second in (("another program", [self.proc(10, 1, "vim", "vim notes.txt")]), ("another start", [reused]),
                             ("gone", [])):
            with self.subTest(name):
                reads = []

                def source(now=None, second=second):
                    reads.append(1)
                    return [self.proc(10, 1, "python3", watcher)] if len(reads) == 1 else second

                self.watch.read_procs = source
                self.killed.clear()
                notes = REAL_POST_APPLY_NOTES(self.src, self.lay(), False, True, watch=self.watch,
                                              kill=lambda pid, sig: self.killed.append((pid, sig)))
                self.assertEqual(self.killed, [])
                self.assertEqual(notes, ["Stopped 0 agent watchdog(s) that ran the old code; the orchestrator of each session restarts it."])

    def test_a_signal_that_fails_is_not_counted(self):
        script = self.script()
        self.watch.read_procs = lambda now=None: [self.proc(10, 1, "python3", f"/usr/bin/python3 {script} wait")]

        def refuse(pid, sig):
            raise PermissionError(pid)

        notes = REAL_POST_APPLY_NOTES(self.src, self.lay(), False, True, watch=self.watch, kill=refuse)
        self.assertEqual(notes, ["Stopped 0 agent watchdog(s) that ran the old code; the orchestrator of each session restarts it."])

    def test_stuck_shells_in_other_sessions_are_counted_and_never_stopped(self):
        sessions = self.home / ".claude" / "sessions"
        sessions.mkdir(parents=True)
        (sessions / "100.json").write_text(json.dumps({"sessionId": "sess-one"}))
        (sessions / "500.json").write_text(json.dumps({"sessionId": "sess-two"}))
        loop = "eval 'while true; do sleep 30; done' < /dev/null"
        table = [self.proc(100, 1, "claude", "claude", 900), self.proc(500, 1, "claude", "claude", 900),
                 self.proc(300, 100, "zsh", f"zsh -c {loop}", 62.5), self.proc(301, 500, "zsh", f"zsh -c {loop}", 30),
                 self.proc(302, 100, "zsh", "zsh -c eval 'npm run dev'", 900)]
        notes = self.notes(table)
        self.assertEqual(notes, ["2 background shell(s) look stuck in 2 session(s) (oldest 62.5 min); run `agent_watch.py status` "
                                 "and `agent_watch.py reap` in each session to stop them. The installer never stops them."])
        self.assertEqual(self.killed, [])

    def test_a_run_that_did_not_write_the_script_stops_nothing(self):
        script = self.script()
        table = [self.proc(10, 1, "python3", f"/usr/bin/python3 {script} wait --session s1")]
        self.assertEqual(self.notes(table, refreshed=False), [])  # the watcher already runs the installed code
        self.assertEqual(self.notes(table, refreshed=False, dry_run=True), [])
        self.assertEqual(self.killed, [])

    def test_a_clean_machine_has_no_note(self):
        self.assertEqual(self.notes([self.proc(1, 0, "init", "init")]), [])
        self.assertEqual(self.notes([]), [])

    def test_no_process_table_or_a_broken_watchdog_module_means_no_note_and_no_failure(self):
        self.assertEqual(self.notes(None), [])
        broken = mock.Mock()
        broken.read_procs.side_effect = RuntimeError("boom")
        self.assertEqual(REAL_POST_APPLY_NOTES(self.src, self.lay(), False, True, watch=broken), [])

    def test_the_watchdog_of_the_source_is_loaded_without_leaving_a_module_behind(self):
        module = install.load_watch_module(SOURCE / "install" / "guard" / "agent_watch.py")
        self.assertTrue(callable(module.stale_watchers))
        self.assertNotIn("claude_crew_agent_watch_source", sys.modules)

    def run_installer(self, *args, scope="project", dry=False, source=SOURCE):
        script = self.script(self.lay(scope))
        table = [self.proc(10, 1, "python3", f"/usr/bin/python3 {script} wait --session s1"),
                 self.proc(11, 1, "python3", "/usr/bin/python3 /elsewhere/agent_watch.py wait")]
        real_load = install.load_watch_module

        def load(path):
            module = real_load(path)
            module.read_procs = lambda now=None: table
            return module

        with mock.patch.object(install, "post_apply_notes", REAL_POST_APPLY_NOTES), \
                mock.patch.object(install, "load_watch_module", load), mock.patch.object(os, "kill") as kill:
            code, payload = self.run_cli(*args, *(["--dry-run"] if dry else []), scope=scope, source=source)
        return code, payload, kill

    def test_an_apply_stops_the_watcher_and_puts_the_note_in_the_installer_output(self):
        import signal
        code, payload, kill = self.run_installer("--profile", "minimal")
        self.assertEqual(code, 0)
        kill.assert_called_once_with(10, signal.SIGTERM)
        self.assertIn("Stopped 1 agent watchdog(s) that ran the old code; the orchestrator of each session restarts it.", payload["notes"])

    def test_a_rerun_that_changes_nothing_leaves_the_watcher_alone(self):
        self.run_cli("--profile", "minimal")
        code, payload, kill = self.run_installer("--profile", "minimal")
        self.assertEqual(code, 0)
        kill.assert_not_called()
        self.assertFalse(any("watchdog" in n for n in payload["notes"]))
        newer = self.tmp / "source-newer"
        shutil.copytree(SOURCE, newer)
        script = newer / "install" / "guard" / "agent_watch.py"
        script.write_text(script.read_text() + "# a newer release\n")  # the update writes the script: the watcher is stale
        code, payload, kill = self.run_installer("--profile", "minimal", source=newer)
        self.assertEqual(kill.call_count, 1)
        self.assertTrue(any(n.startswith("Stopped 1 agent watchdog(s)") for n in payload["notes"]))

    def test_a_dry_run_plan_lists_the_watcher_and_signals_nothing(self):
        code, payload, kill = self.run_installer("--profile", "minimal", dry=True)
        self.assertEqual(code, 0)
        kill.assert_not_called()
        self.assertTrue(any(n.startswith("Would stop 1 agent watchdog(s)") for n in payload["notes"]))

    def test_a_global_apply_works_the_same_and_the_text_report_shows_the_note(self):
        code, payload, kill = self.run_installer("--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertEqual(kill.call_count, 1)
        self.assertTrue(any(n.startswith("Stopped 1 agent watchdog(s)") for n in payload["notes"]))

    def test_the_text_report_lists_the_note_under_notes(self):
        script = self.script(self.lay("global"))
        table = [self.proc(10, 1, "python3", f"/usr/bin/python3 {script} wait")]
        real_load = install.load_watch_module

        def load(path):
            module = real_load(path)
            module.read_procs = lambda now=None: table
            return module

        with mock.patch.object(install, "post_apply_notes", REAL_POST_APPLY_NOTES), \
                mock.patch.object(install, "load_watch_module", load), mock.patch.object(os, "kill"):
            code, out, _ = self.run_human("--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertIn("Notes:", out)
        self.assertIn("  - Stopped 1 agent watchdog(s) that ran the old code", out)

    def test_an_unavailable_process_source_never_fails_an_install(self):
        with mock.patch.object(install, "post_apply_notes", REAL_POST_APPLY_NOTES), \
                mock.patch.object(install, "load_watch_module", side_effect=OSError("unreadable")):
            code, payload = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertFalse(any("watchdog" in n for n in payload["notes"]))


class AutoUpdate(Base):
    """E3: the update policy file and the SessionStart hook."""

    def settings(self) -> dict:
        return json.loads((self.proj / ".claude/settings.json").read_text())

    def starts(self):
        return [h for e in self.settings().get("hooks", {}).get("SessionStart", []) for h in e.get("hooks", [])]

    def state(self) -> dict:
        return json.loads((self.proj / ".claude/claude-crew/update.json").read_text())

    def test_auto_writes_the_policy_and_registers_the_hook_once(self):
        code, out = self.run_cli("--profile", "minimal", "--auto-update", "auto", "--update-repo", "https://example.test/x.git")
        self.assertEqual(code, 0)
        self.assertEqual((self.state()["policy"], self.state()["repo"]), ("auto", "https://example.test/x.git"))
        [hook] = [h for h in self.starts() if "update.py" in h["command"]]
        self.assertEqual(hook["command"], 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/update.py" --hook')
        self.assertNotIn("onFailure", hook)  # an update check never blocks a session
        self.assertEqual(out["auto_update"], "auto")
        self.assertTrue((self.proj / ".claude/claude-crew/update.py").is_file())
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        self.assertIn(".claude/claude-crew/update.py", manifest["files"])
        self.assertNotIn(".claude/claude-crew/update.json", manifest["files"])  # user state, never a conflict
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual(len([h for h in self.starts() if "update.py" in h["command"]]), 1)

    def test_off_removes_only_the_updater_hook(self):
        mine = {"type": "command", "command": "my-start.sh"}
        self.write(".claude/settings.json", json.dumps({"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [mine]}]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal", "--auto-update", "notify")
        self.assertEqual(len(self.starts()), 4)  # the user's, the updater's, the decision mode's, the crew switch's
        self.run_cli("--auto-update", "off")
        self.assertEqual([h for h in self.starts() if "update.py" in h["command"]], [])
        self.assertEqual(self.starts()[0], mine)
        self.assertEqual(len([h for h in self.starts() if "decide.py" in h["command"]]), 1)
        self.assertEqual(self.state()["policy"], "off")

    def test_rerun_without_the_flag_keeps_the_policy_and_the_last_result(self):
        self.run_cli("--profile", "minimal", "--auto-update", "auto")
        path = self.proj / ".claude/claude-crew/update.json"
        state = self.state()
        state.update(last_check="2026-11-29T10:00:00+07:00", last_result={"ok": True, "message": "updated"})
        path.write_text(json.dumps(state))
        code, out = self.run_cli()
        self.assertEqual(out["auto_update"], "auto")
        self.assertEqual(self.state()["last_result"], {"ok": True, "message": "updated"})
        self.run_cli("--auto-update", "notify")
        self.assertEqual(self.state()["last_check"], "2026-11-29T10:00:00+07:00")

    def test_no_choice_means_off_and_no_file(self):  # an installer run by hand never opts into updates
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(out["auto_update"], "off")
        self.assertFalse((self.proj / ".claude/claude-crew/update.json").exists())
        self.assertEqual([h for h in self.starts() if "update.py" in h["command"]], [])

    def test_no_credential_is_stored(self):
        self.run_cli("--profile", "minimal", "--auto-update", "auto", "--update-repo", "https://user:secret@example.test/x.git")
        self.assertEqual(self.state()["repo"], "https://example.test/x.git")
        code, _ = self.run_cli("--auto-update", "auto", "--update-repo=--upload-pack=evil")  # an option smuggled as a URL
        self.assertEqual(code, install.EXIT_USAGE)

    def test_global_hook_uses_an_absolute_interpreter(self):
        self.run_cli("--profile", "minimal", "--auto-update", "auto", scope="global")
        settings = json.loads((self.home / ".claude/settings.json").read_text())
        [hook] = [h for e in settings["hooks"]["SessionStart"] for h in e["hooks"] if "update.py" in h["command"]]
        self.assertTrue(hook["command"].startswith(f'"{install.hook_python()}" -I "'))

    def test_gitignore_keeps_the_per_user_state_out(self):
        self.run_cli("--profile", "minimal")
        gi = (self.proj / ".gitignore").read_text()
        for name in ("update.json", "update.lock", "update.log"):
            self.assertIn(f".claude/claude-crew/{name}\n", gi)
        self.assertNotIn("update.py", gi)


class DecideHook(Base):
    """The SessionStart hook that tells Claude the decision mode and the standing approvals."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR", "CLAUDE_CREW_CACHE"):
            os.environ.pop(name, None)  # nothing in this class may reach the developer's own config

    def starts(self, root=None) -> list:
        settings = json.loads(((root or self.proj) / ".claude/settings.json").read_text())
        return [h for e in settings.get("hooks", {}).get("SessionStart", []) for h in e.get("hooks", [])]

    def decide_hooks(self, root=None) -> list:
        return [h for h in self.starts(root) if "decide.py" in h["command"]]

    def test_registered_once_never_blocking_and_shipped_in_a_project(self):
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(self.decide_hooks(), [{"type": "command", "timeout": 10, "command":
                                                'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/decide.py" hook'}])
        self.assertTrue((self.proj / ".claude/claude-crew/decide.py").is_file())
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        self.assertIn(".claude/claude-crew/decide.py", manifest["files"])
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual(len(self.decide_hooks()), 1)

    def test_registered_once_with_an_absolute_interpreter_in_the_global_scope(self):
        self.run_cli("--profile", "minimal", scope="global")
        [hook] = self.decide_hooks(self.home)
        self.assertEqual(hook["command"], f'"{install.hook_python()}" -I "{self.home / ".claude/claude-crew/decide.py"}" hook')
        self.assertEqual((hook["timeout"], "onFailure" in hook), (10, False))
        self.run_cli(scope="global")
        self.assertEqual(len(self.decide_hooks(self.home)), 1)

    def test_an_update_does_not_duplicate_it_and_repairs_a_stale_command(self):
        self.run_cli("--profile", "minimal", "--auto-update", "auto")
        path = self.proj / ".claude/settings.json"
        settings = json.loads(path.read_text())
        for entry in settings["hooks"]["SessionStart"]:
            for hook in entry["hooks"]:
                if "decide.py" in hook["command"]:
                    hook["command"] = 'python3 "/old/place/claude-crew/decide.py" hook'
        path.write_text(json.dumps(settings))
        for _ in range(2):
            self.run_cli("--auto-update", "auto")
            self.assertEqual([h["command"] for h in self.decide_hooks()],
                             ['python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/decide.py" hook'])
            self.assertEqual(len([h for h in self.starts() if "update.py" in h["command"]]), 1)

    def test_the_users_own_session_start_hooks_stay_beside_it_and_the_update_hook(self):
        mine = {"type": "command", "command": "my-start.sh"}
        self.write(".claude/settings.json", json.dumps({"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [mine]}]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal", "--auto-update", "notify")
        starts = self.starts()
        self.assertEqual(starts[0], mine)
        self.assertEqual(len([h for h in starts if "update.py" in h["command"]]), 1)
        self.assertEqual(len(self.decide_hooks()), 1)
        self.assertEqual(len(starts), 4)
        self.run_cli("--auto-update", "off")  # the updater leaves; the user's hook, this one, and the crew switch's stay
        self.assertEqual([h["command"] for h in self.starts() if h != mine and "crewoff.py" not in h["command"]],
                         [self.decide_hooks()[0]["command"]])
        self.assertEqual(self.starts()[0], mine)

    def test_a_stale_decide_command_in_a_shared_entry_is_replaced_and_the_users_hook_kept(self):
        mine = {"type": "command", "command": "my-start.sh"}
        old = {"type": "command", "command": 'python3 "/old/claude-crew/decide.py" hook'}
        self.write(".claude/settings.json", json.dumps({"hooks": {"SessionStart": [{"hooks": [mine, old]}]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(self.starts()[0], mine)
        self.assertEqual(len(self.decide_hooks()), 1)
        self.assertNotIn(old, self.starts())

    def test_the_hook_runs_and_prints_the_context_from_the_installed_copy(self):
        self.run_cli("--profile", "minimal")
        script = self.proj / ".claude/claude-crew/decide.py"
        env = clean_env(HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.proj))
        done = subprocess.run([sys.executable, "-I", str(script), "hook"], capture_output=True, text=True, env=env,
                              cwd=str(self.proj), timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        context = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(context["hookEventName"], "SessionStart")
        self.assertIn("agent-decision: manual (default).", context["additionalContext"])

    def pre_tool_use(self, root=None) -> list:
        settings = json.loads(((root or self.proj) / ".claude/settings.json").read_text())
        return settings.get("hooks", {}).get("PreToolUse", [])

    def ask_gates(self, root=None) -> list:
        return [e for e in self.pre_tool_use(root) if any("decide.py" in h["command"] for h in e["hooks"])]

    def test_the_ask_gate_is_registered_once_on_askuserquestion_and_never_blocks(self):
        self.run_cli("--profile", "minimal")
        [entry] = self.ask_gates()
        self.assertEqual(entry["matcher"], "AskUserQuestion")
        self.assertEqual(entry["hooks"], [{"type": "command", "timeout": 10, "command":
                                           'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/decide.py" ask-gate'}])
        [guard] = [e for e in self.pre_tool_use() if any("crew_guard.py" in h["command"] for h in e["hooks"])]
        self.assertEqual((guard["matcher"], guard["hooks"][0]["onFailure"]), ("*", "block"))  # the guard is unchanged
        for _ in range(2):
            self.run_cli()
            self.assertEqual(len(self.ask_gates()), 1)
            self.assertEqual(len(self.decide_hooks()), 1)  # the SessionStart reminder is a separate entry

    def test_the_ask_gate_uses_an_absolute_interpreter_in_the_global_scope(self):
        self.run_cli("--profile", "minimal", scope="global")
        [entry] = self.ask_gates(self.home)
        self.assertEqual(entry["hooks"][0]["command"],
                         f'"{install.hook_python()}" -I "{self.home / ".claude/claude-crew/decide.py"}" ask-gate')

    def test_the_users_own_pre_tool_use_hooks_stay_and_a_stale_ask_gate_is_repaired(self):
        mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "audit.sh"}]}
        stale = {"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": 'python3 "/old/claude-crew/decide.py" ask-gate'}]}
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [mine, stale]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal")
        entries = self.pre_tool_use()
        self.assertEqual(entries[0], mine)
        self.assertNotIn(stale, entries)
        [gate] = self.ask_gates()
        self.assertEqual(gate["hooks"][0]["command"], 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/decide.py" ask-gate')

    def test_two_installs_deny_one_askuserquestion_once(self):
        self.run_cli("--profile", "minimal", scope="global")
        self.run_cli("--profile", "minimal", scope="project")
        subprocess.run([sys.executable, "-I", str(self.home / ".claude/claude-crew/decide.py"), "auto", "--global"],
                       check=True, capture_output=True, env=clean_env(HOME=str(self.home)), cwd=str(self.proj))
        cache = self.tmp / "cache"
        env = clean_env(HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_CREW_CACHE=str(cache))
        event = {"session_id": "s1", "prompt_id": "p1", "tool_name": "AskUserQuestion", "tool_input": {},
                 "cwd": str(self.proj), "hook_event_name": "PreToolUse"}
        commands = [e["hooks"][0]["command"] for root in (self.home, self.proj) for e in self.ask_gates(root)]
        self.assertEqual(len(commands), 2)

        def fire(call):
            outs = []
            for command in commands:
                done = subprocess.run(command, shell=True, input=json.dumps(dict(event, tool_use_id=call)), capture_output=True,
                                      text=True, env=env, cwd=str(self.proj), timeout=30)
                self.assertEqual(done.returncode, 0, done.stderr)
                outs.append(done.stdout.strip())
            return [o for o in outs if o]
        first = fire("t1")
        self.assertEqual(len(first), 1)
        self.assertEqual(json.loads(first[0])["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(fire("t2"), [])

    def run_registered_hooks(self, roots) -> list:
        """Run every decide hook registered in the given settings files, as Claude Code would at session start, and
        return the outputs of the ones that printed."""
        env = clean_env(HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.proj))
        printed = []
        for root in roots:
            for hook in self.decide_hooks(root):
                done = subprocess.run(hook["command"], shell=True, capture_output=True, text=True, env=env,
                                      cwd=str(self.proj), timeout=30)
                self.assertEqual(done.returncode, 0, done.stderr)
                if done.stdout.strip():
                    printed.append(done.stdout)
        return printed

    def test_the_reminder_prints_once_with_a_project_install_a_global_install_or_both(self):
        self.run_cli("--profile", "minimal", scope="global")
        self.assertEqual(len(self.run_registered_hooks([self.home])), 1)  # global only
        self.run_cli("--profile", "minimal", scope="project")
        printed = self.run_registered_hooks([self.home, self.proj])  # both registered: Claude Code runs both
        self.assertEqual(len(printed), 1)
        self.assertIn("agent-decision: manual (default).", json.loads(printed[0])["hookSpecificOutput"]["additionalContext"])
        shutil.rmtree(self.home / ".claude")
        self.assertEqual(len(self.run_registered_hooks([self.proj])), 1)  # project only

    def test_another_project_without_an_install_still_gets_the_global_reminder(self):
        self.run_cli("--profile", "minimal", scope="global")
        self.run_cli("--profile", "minimal", scope="project")
        other = self.tmp / "other"
        other.mkdir()
        env = clean_env(HOME=str(self.home), CLAUDE_PROJECT_DIR=str(other))
        [hook] = self.decide_hooks(self.home)
        done = subprocess.run(hook["command"], shell=True, capture_output=True, text=True, env=env, cwd=str(other), timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("agent-decision", done.stdout)

    def test_with_a_config_dir_in_the_environment_nothing_reaches_it(self):
        """Run with CLAUDE_CONFIG_DIR set, as on a developer's machine: the sandbox must stay empty."""
        sandbox = self.tmp / "real-config"
        sandbox.mkdir()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": sandbox.as_posix(), "CLAUDE_CREW_CACHE": (self.tmp / "c").as_posix()}):
            self.assertNotIn("CLAUDE_CONFIG_DIR", clean_env())
            self.assertNotIn("CLAUDE_CREW_CACHE", clean_env())
            self.assertEqual(clean_env(A="1")["A"], "1")
            self.test_two_installs_deny_one_askuserquestion_once()  # the one that runs `decide.py auto --global`
        self.assertEqual(list(sandbox.iterdir()), [])
        self.assertFalse((self.tmp / "c").exists())

    def test_a_permission_mode_written_by_the_installer_keeps_the_decide_settings(self):
        self.write(".claude/claude-crew/mode.json", json.dumps({"mode": "yolo"}), root=self.home)
        self.run_cli("--profile", "minimal", "--permissions", "ask")
        path = self.proj / ".claude/claude-crew.local.json"
        data = json.loads(path.read_text())
        data["decide"] = {"mode": "auto", "approvals": [{"text": "x", "scope": "local", "at": "2026-12-06T00:00:00+07:00"}]}
        path.write_text(json.dumps(data))
        self.run_cli("--permissions", "strict")
        after = json.loads(path.read_text())
        self.assertEqual((after["mode"], after["decide"]), ("strict", data["decide"]))


class CrewSwitchHooks(Base):
    """The crew switch's hooks: a SessionStart note, a UserPromptSubmit prompt-words hook, and a PreToolUse gate on
    the crew's tools and the scheduling tools. Each is registered once per scope and survives a rerun, an update, and a stale command."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR", "CLAUDE_CREW_CACHE"):
            os.environ.pop(name, None)  # nothing in this class may reach the developer's own config

    def hooks(self, event: str, root=None) -> list:
        """(matcher, command) of every crew-switch hook registered for `event`."""
        settings = json.loads(((root or self.proj) / ".claude/settings.json").read_text())
        return [(e.get("matcher"), h["command"], h) for e in settings.get("hooks", {}).get(event, [])
                for h in e.get("hooks", []) if "crewoff.py" in h["command"]]

    def test_registered_once_in_a_project_with_the_right_matchers_and_never_blocking(self):
        code, _ = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        base = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/crewoff.py"'
        self.assertEqual([(m, c) for m, c, _ in self.hooks("PreToolUse")], [("Agent|Task|Skill|CronCreate|ScheduleWakeup|Write|Edit|MultiEdit|Bash", f"{base} gate")])
        self.assertEqual([(m, c) for m, c, _ in self.hooks("SessionStart")], [("*", f"{base} hook")])
        self.assertEqual([(m, c) for m, c, _ in self.hooks("UserPromptSubmit")], [(None, f"{base} prompt")])
        for event in ("PreToolUse", "SessionStart", "UserPromptSubmit"):
            [(_, _, hook)] = self.hooks(event)
            self.assertEqual((hook["timeout"], "onFailure" in hook), (10, False))  # a switch must never block a session
        self.assertTrue((self.proj / ".claude/claude-crew/crewoff.py").is_file())
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        self.assertIn(".claude/claude-crew/crewoff.py", manifest["files"])
        self.assertNotIn(".claude/claude-crew/crewoff.json", manifest["files"])  # user state
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual([len(self.hooks(e)) for e in ("PreToolUse", "SessionStart", "UserPromptSubmit")], [1, 1, 1])

    def test_registered_once_with_an_absolute_interpreter_in_the_global_scope(self):
        self.run_cli("--profile", "minimal", scope="global")
        script = self.home / ".claude/claude-crew/crewoff.py"
        for event, verb in (("PreToolUse", "gate"), ("SessionStart", "hook"), ("UserPromptSubmit", "prompt")):
            [(_, command, _)] = self.hooks(event, self.home)
            self.assertEqual(command, f'"{install.hook_python()}" -I "{script}" {verb}')
        self.run_cli(scope="global")
        self.assertEqual([len(self.hooks(e, self.home)) for e in ("PreToolUse", "SessionStart", "UserPromptSubmit")], [1, 1, 1])

    def test_a_global_and_a_project_install_each_register_theirs_once(self):
        self.run_cli("--profile", "minimal", scope="global")
        self.run_cli("--profile", "minimal")
        for root in (self.home, self.proj):
            self.assertEqual([len(self.hooks(e, root)) for e in ("PreToolUse", "SessionStart", "UserPromptSubmit")], [1, 1, 1])

    def test_an_update_repairs_a_stale_command_without_duplicating_and_keeps_the_users_hooks(self):
        mine = {"type": "command", "command": "my-hook.sh"}
        stale = {"type": "command", "command": 'python3 "/old/place/claude-crew/crewoff.py" gate'}
        self.write(".claude/settings.json", json.dumps({"hooks": {
            "PreToolUse": [{"matcher": "Skill", "hooks": [mine, stale]}],
            "UserPromptSubmit": [{"hooks": [mine, dict(stale, command='python3 "/old/claude-crew/crewoff.py" prompt')]}]}}))
        for _ in range(2):
            self.run_cli("--mode", "combine", "--profile", "minimal")
            self.assertEqual([c for _, c, _ in self.hooks("PreToolUse")],
                             ['python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/crewoff.py" gate'])
            self.assertEqual(len(self.hooks("UserPromptSubmit")), 1)
        settings = json.loads((self.proj / ".claude/settings.json").read_text())
        for event in ("PreToolUse", "UserPromptSubmit"):
            self.assertIn(mine, [h for e in settings["hooks"][event] for h in e["hooks"]])

    def test_the_installed_copy_runs_isolated_and_enforces_the_switch(self):
        code, _ = self.run_cli("--profile", "full", "--categories", "engineering")
        self.assertEqual(code, 0)
        script = self.proj / ".claude/claude-crew/crewoff.py"
        config = self.tmp / "cfg"
        env = clean_env(HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_CONFIG_DIR=str(config),
                        CLAUDE_CREW_CACHE=str(self.tmp / "cache"))

        def run(verb, event):
            done = subprocess.run([sys.executable, "-I", str(script), verb], input=json.dumps(event), capture_output=True,
                                  text=True, env=env, cwd=str(self.proj), timeout=60)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else None
        call = {"session_id": "s1", "cwd": str(self.proj), "tool_name": "Agent", "tool_input": {"subagent_type": "backend-engineer"}}
        self.assertIsNone(run("gate", dict(call, tool_use_id="t1")))
        self.assertIsNotNone(run("prompt", {"session_id": "s1", "cwd": str(self.proj), "prompt": "ccrew off", "prompt_id": "p1",
                                            "hook_event_name": "UserPromptSubmit"}))
        denied = run("gate", dict(call, tool_use_id="t2"))
        self.assertEqual(denied["permissionDecision"], "deny")
        self.assertIsNone(run("gate", dict(call, tool_use_id="t3", tool_input={"subagent_type": "general-purpose"})))
        self.assertIn("claude-crew is OFF", run("hook", {"session_id": "s1", "cwd": str(self.proj), "source": "resume"})["additionalContext"])


def catalog_copy(into: Path, renamed: bool) -> Path:
    """A copy of the test catalog in which the three renamed skills carry their old or their new names, whatever the
    catalog under test uses, so these tests never depend on when the folder renames land. The old skill gets an extra
    file, to show that a skill's files are handled together."""
    for rel in CATALOG_PARTS:
        shutil.copytree(str(SOURCE / rel), str(into / rel))
    mapping = dict(install.RENAMED_SKILLS) if renamed else {new: old for old, new in install.RENAMED_SKILLS.items()}
    for source_name, target_name in mapping.items():
        folder = into / "skills" / source_name
        if folder.is_dir() and not (into / "skills" / target_name).exists():
            folder.rename(into / "skills" / target_name)
            md = into / "skills" / target_name / "SKILL.md"
            md.write_text(md.read_text(encoding="utf-8").replace(f"name: {source_name}", f"name: {target_name}", 1),
                          encoding="utf-8")
    path = into / "install" / "categories.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["always_skills"] = sorted({mapping.get(name, name) for name in data["always_skills"]})
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if not renamed:
        (into / "skills" / "session-manager" / "notes.md").write_text("# Notes\n", encoding="utf-8")
    return into


class ProfileHook(Base):
    """The profile's PreToolUse hook on the subagent tool (prefs.py agent): registered once per scope, shipped with its
    helpers, repaired by an update, removed by a restore, and working from the installed copy. It fails open and never decides;
    the SessionStart lines of the profile, delegation threshold, and delete mode come from the decision-mode hook."""

    PROJECT_COMMAND = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/prefs.py" agent || exit 0'

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR", "CLAUDE_CREW_CACHE"):
            os.environ.pop(name, None)  # nothing in this class may reach the developer's own config

    def pre_tool_use(self, root=None) -> list:
        settings = json.loads(((root or self.proj) / ".claude/settings.json").read_text())
        return settings.get("hooks", {}).get("PreToolUse", [])

    def prefs_hooks(self, root=None) -> list:
        return [e for e in self.pre_tool_use(root) if any("prefs.py" in h["command"] for h in e["hooks"])]

    def test_registered_once_in_a_project_on_the_subagent_tool_and_never_blocking(self):
        self.run_cli("--profile", "minimal")
        self.assertEqual(self.prefs_hooks(), [{"matcher": "Agent|Task", "hooks": [
            {"type": "command", "timeout": 10, "command": self.PROJECT_COMMAND}]}])  # no onFailure: a spawn is never blocked
        [guard] = [e for e in self.pre_tool_use() if any("crew_guard.py" in h["command"] for h in e["hooks"])]
        self.assertEqual((guard["matcher"], guard["hooks"][0]["onFailure"]), ("*", "block"))  # the guard stays fail-closed
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        self.assertIn(".claude/claude-crew/prefs.py", manifest["files"])
        for state in ("prefs.json", "prefs.log"):
            self.assertNotIn(f".claude/claude-crew/{state}", manifest["files"])  # user state: absent means the defaults
            self.assertFalse((self.proj / ".claude/claude-crew" / state).exists())
        for _ in range(2):
            code, out = self.run_cli()
            self.assertEqual((code, set(out["counts"])), (0, {"unchanged"}))
            self.assertEqual(len(self.prefs_hooks()), 1)

    def test_registered_once_with_an_absolute_interpreter_in_the_global_scope(self):
        self.run_cli("--profile", "minimal", scope="global")
        [entry] = self.prefs_hooks(self.home)
        self.assertEqual(entry["matcher"], "Agent|Task")
        self.assertEqual(entry["hooks"], [{"type": "command", "timeout": 10, "command":
                         f'"{install.hook_python()}" -I "{self.home.resolve() / ".claude/claude-crew/prefs.py"}" agent || exit 0'}])
        self.assertTrue((self.home / ".claude/claude-crew/prefs.py").is_file())
        self.run_cli(scope="global")
        self.assertEqual(len(self.prefs_hooks(self.home)), 1)

    def test_a_global_and_a_project_install_each_register_theirs_once(self):
        self.run_cli("--profile", "minimal", scope="global")
        self.run_cli("--profile", "minimal")
        self.run_cli("--profile", "minimal", scope="global")
        [glob] = self.prefs_hooks(self.home)
        [proj] = self.prefs_hooks()
        self.assertNotEqual(glob["hooks"][0]["command"], proj["hooks"][0]["command"])
        self.assertEqual(proj["hooks"][0]["command"], self.PROJECT_COMMAND)

    def test_the_profile_hook_adds_no_session_start_hook_of_its_own(self):
        self.run_cli("--profile", "minimal")
        settings = json.loads((self.proj / ".claude/settings.json").read_text())
        commands = [h["command"] for e in settings["hooks"]["SessionStart"] for h in e["hooks"]]
        self.assertEqual([c for c in commands if "prefs.py" in c], [])  # decide.py hook prints the profile lines
        self.assertEqual(sum("decide.py" in c for c in commands), 1)

    def test_every_runtime_script_of_the_source_is_shipped(self):
        listed = {p.name for p in (SOURCE / "install/guard").iterdir() if p.is_file()}
        self.assertEqual(listed - set(install.GUARD_FILES), set())
        self.assertIn("prefs.py", install.GUARD_FILES)

    def test_an_update_adds_the_hook_and_the_script_to_an_install_that_lacks_them(self):
        self.run_cli("--profile", "minimal")
        path = self.proj / ".claude/settings.json"
        old = json.loads(path.read_text())
        old["hooks"]["PreToolUse"] = [e for e in old["hooks"]["PreToolUse"] if "prefs.py" not in json.dumps(e)]
        path.write_text(json.dumps(old, indent=2) + "\n")
        (self.proj / ".claude/claude-crew/prefs.py").unlink()  # an install from before 0.4.0
        self.assertEqual(self.prefs_hooks(), [])
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        [entry] = self.prefs_hooks()
        self.assertEqual(entry["hooks"][0]["command"], self.PROJECT_COMMAND)
        self.assertEqual((self.proj / ".claude/claude-crew/prefs.py").read_bytes(), (SOURCE / "install/guard/prefs.py").read_bytes())

    def test_an_update_repairs_a_stale_command_without_duplicating_and_keeps_the_users_hooks(self):
        mine = {"type": "command", "command": "my-hook.sh"}
        stale = {"type": "command", "command": 'python3 "/old/place/claude-crew/prefs.py" agent'}
        spawn = {"matcher": "Agent|Task", "hooks": [mine, stale]}
        other = {"matcher": "Bash", "hooks": [mine]}
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [spawn, other]}}))
        for _ in range(2):
            self.run_cli("--mode", "combine", "--profile", "minimal")
            self.assertEqual([h["command"] for e in self.prefs_hooks() for h in e["hooks"]], [self.PROJECT_COMMAND])
        entries = self.pre_tool_use()
        self.assertEqual(entries[:2], [{"matcher": "Agent|Task", "hooks": [mine]}, other])  # the user's hooks keep their order
        self.assertNotIn(stale, [h for e in entries for h in e["hooks"]])

    def test_a_restore_removes_the_hook_and_the_script_in_a_project(self):
        self.write(".claude/settings.json", '{"model": "sonnet"}\n')
        before = snapshot(self.proj)
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.prefs_hooks()), 1)
        code, _ = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.proj), before)
        self.assertFalse((self.proj / ".claude/claude-crew").exists())

    def test_a_restore_removes_the_hook_and_the_script_in_the_global_scope(self):
        self.write("settings.json", '{"model": "sonnet"}\n', root=self.home / ".claude")
        before = snapshot(self.home)
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.prefs_hooks(self.home)), 1)
        code, _ = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        after = {rel: data for rel, data in snapshot(self.home).items() if not rel.startswith(".claude/backups/")}
        self.assertEqual(after, before)
        self.assertFalse((self.home / ".claude/claude-crew/prefs.py").exists())

    def test_a_restore_of_an_update_removes_only_what_the_update_added(self):
        self.run_cli("--profile", "minimal")
        path = self.proj / ".claude/settings.json"
        old = json.loads(path.read_text())
        old["hooks"]["PreToolUse"] = [e for e in old["hooks"]["PreToolUse"] if "prefs.py" not in json.dumps(e)]
        path.write_text(json.dumps(old, indent=2) + "\n")
        (self.proj / ".claude/claude-crew/prefs.py").unlink()
        before = snapshot(self.proj)
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertNotEqual(snapshot(self.proj), before)
        self.restore_cli(out["backup"])
        self.assertEqual(snapshot(self.proj), before)
        self.assertEqual(self.prefs_hooks(), [])

    def run_installed(self, script: str, *args, stdin: str = "", **extra) -> subprocess.CompletedProcess:
        env = clean_env(HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_CONFIG_DIR=str(self.tmp / "cfg"),
                        CLAUDE_CREW_CACHE=str(self.tmp / "cache"), **extra)
        return subprocess.run([sys.executable, "-I", str(self.proj / ".claude/claude-crew" / script), *args], input=stdin,
                              capture_output=True, text=True, env=env, cwd=str(self.proj), timeout=60)

    def spawn(self, **tool_input) -> str:
        return json.dumps({"session_id": "s1", "cwd": str(self.proj), "hook_event_name": "PreToolUse", "tool_name": "Agent",
                           "tool_input": dict({"prompt": "Read s.json", "subagent_type": "backend-engineer"}, **tool_input)})

    def test_the_installed_copy_fills_model_and_effort_from_the_profile_and_never_decides(self):
        self.run_cli("--profile", "minimal")
        done = self.run_installed("prefs.py", "agent", stdin=self.spawn())
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        out = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(set(out), {"hookEventName", "updatedInput"})  # no permissionDecision: the guard's decision stands
        balanced = out["updatedInput"]
        self.assertTrue(balanced["model"] and balanced["effort"])
        self.assertEqual((balanced["prompt"], balanced["subagent_type"]), ("Read s.json", "backend-engineer"))
        self.assertEqual(self.run_installed("ccrew.py", "profile", "deep", "--global").returncode, 0)  # a temp config dir
        deep = json.loads(self.run_installed("prefs.py", "agent", stdin=self.spawn()).stdout)["hookSpecificOutput"]["updatedInput"]
        self.assertNotEqual((deep["model"], deep["effort"]), (balanced["model"], balanced["effort"]))
        context = json.loads(self.run_installed("decide.py", "hook", stdin="{}").stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("claude-crew agent-profile: deep (global)", context)
        self.assertIn("claude-crew delegation threshold: 5 tool calls (default)", context)

    def run_registered(self, command: str, stdin: str = "") -> subprocess.CompletedProcess:
        env = clean_env(HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_CONFIG_DIR=str(self.tmp / "cfg"),
                        CLAUDE_CREW_CACHE=str(self.tmp / "cache"))
        return subprocess.run(command, shell=True, input=stdin, capture_output=True, text=True, env=env, cwd=str(self.proj), timeout=60)

    def registered(self, root, script: str) -> str:
        settings = json.loads((root / ".claude/settings.json").read_text())
        [command] = [h["command"] for e in settings["hooks"]["PreToolUse"] for h in e["hooks"] if script in h["command"]]
        return command

    def test_the_registered_profile_command_exits_0_when_its_script_is_missing_but_the_guard_command_does_not(self):
        self.run_cli("--profile", "minimal")
        profile, guard = self.registered(self.proj, "prefs.py"), self.registered(self.proj, "crew_guard.py")
        self.assertTrue(profile.endswith(" agent || exit 0"))
        self.assertEqual(guard, 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/crew_guard.py"')  # fail-closed: no `|| exit 0`
        ok = self.run_registered(profile, self.spawn())
        self.assertEqual(ok.returncode, 0)
        self.assertIn("updatedInput", ok.stdout)  # the suffix does not change a working hook
        (self.proj / ".claude/claude-crew/prefs.py").unlink()
        gone = self.run_registered(profile, self.spawn())
        self.assertEqual((gone.returncode, gone.stdout), (0, ""))  # python exits 2 on a missing script; the hook must not block
        self.assertIn("prefs.py", gone.stderr)
        (self.proj / ".claude/claude-crew/crew_guard.py").unlink()
        self.assertEqual(self.run_registered(guard, self.spawn()).returncode, 2)  # the guard stays a block

    def test_the_global_profile_command_also_exits_0_when_its_script_is_missing(self):
        self.run_cli("--profile", "minimal", scope="global")
        command = self.registered(self.home, "prefs.py")
        self.assertTrue(command.endswith(' agent || exit 0'))
        self.assertNotIn("|| exit 0", self.registered(self.home, "crew_guard.py"))
        (self.home / ".claude/claude-crew/prefs.py").unlink()
        self.assertEqual(self.run_registered(command, self.spawn()).returncode, 0)

    def test_an_update_replaces_a_profile_command_without_the_suffix_once(self):
        self.run_cli("--profile", "minimal")
        path = self.proj / ".claude/settings.json"
        settings = json.loads(path.read_text())
        for entry in settings["hooks"]["PreToolUse"]:
            for hook in entry["hooks"]:
                hook["command"] = hook["command"].replace(" || exit 0", "")  # a 0.4.0 pre-release install
        path.write_text(json.dumps(settings))
        self.run_cli()
        self.assertEqual([h["command"] for e in self.prefs_hooks() for h in e["hooks"]], [self.PROJECT_COMMAND])

    def test_the_installed_copy_leaves_explicit_values_foreign_agents_and_bad_input_alone(self):
        self.run_cli("--profile", "minimal")
        explicit = self.run_installed("prefs.py", "agent", stdin=self.spawn(model="haiku", effort="low"))
        self.assertEqual((explicit.returncode, explicit.stdout, explicit.stderr), (0, "", ""))
        for name in ("Explore", "general-purpose", "someone-elses-agent"):
            done = self.run_installed("prefs.py", "agent", stdin=self.spawn(subagent_type=name))
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), name)
        for text in ("", "not json", "[]", '{"tool_name": "Agent", "tool_input": "x"}'):
            done = self.run_installed("prefs.py", "agent", stdin=text)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), text)

    def test_a_missing_or_unreadable_state_file_falls_back_to_the_defaults_and_still_fills(self):
        self.run_cli("--profile", "minimal")
        state = self.tmp / "cfg/claude-crew/prefs.json"
        state.parent.mkdir(parents=True)
        state.write_text("{ not json", encoding="utf-8")
        done = self.run_installed("prefs.py", "agent", stdin=self.spawn())
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertTrue(json.loads(done.stdout)["hookSpecificOutput"]["updatedInput"]["effort"])  # balanced
        self.assertEqual(state.read_text(encoding="utf-8"), "{ not json")  # never overwritten by the hook


class ProgressBase(Base):
    """A global and a project install seen through their settings, and the installed runtime run from there."""

    EVENTS = (("UserPromptSubmit", "prompt"), ("PostToolBatch", "tick"), ("Stop", "stop"))
    MINE = {"type": "command", "command": "my-status.sh", "padding": 2, "hideVimModeIndicator": True}

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR", "CLAUDE_CREW_CACHE"):
            os.environ.pop(name, None)  # nothing in this class may reach the developer's own config
        self.config = self.home.resolve() / ".claude"

    def settings(self, scope: str = "global") -> dict:
        root = self.config if scope == "global" else self.proj / ".claude"
        return json.loads((root / "settings.json").read_text())

    def user_settings(self, data: dict, scope: str = "global") -> Path:
        root = self.config if scope == "global" else self.proj / ".claude"
        return self.write("settings.json", json.dumps(data, indent=2) + "\n", root=root)

    def install(self, scope: str = "global") -> dict:
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal", scope=scope)
        self.assertEqual(code, 0, out)
        return out

    def global_rules(self) -> list:
        return ["Bash(ccrew todo:*)", f'Bash(python3 "{self.config / "claude-crew" / "todo.py"}":*)']

    def wrapper(self, refresh: int, **kept) -> dict:
        command = f'"{install.hook_python()}" -I "{self.config / "claude-crew" / "todo.py"}" line'
        return dict(kept, type="command", command=command, refreshInterval=refresh)

    def stored(self):
        return json.loads((self.config / "claude-crew" / "statusline.json").read_text())

    def run_installed(self, root: Path, script: str, *args, stdin: str = "") -> subprocess.CompletedProcess:
        env = clean_env(HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.config), CLAUDE_CREW_CACHE=str(self.tmp / "cache"),
                        CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_CODE_SESSION_ID="s1", PATH="/usr/bin:/bin")
        return subprocess.run([sys.executable, "-I", str(root / "claude-crew" / script), *args], input=stdin,
                              capture_output=True, text=True, env=env, cwd=str(self.proj), timeout=60)

    def every(self, value: str) -> None:
        done = self.run_installed(self.config, "ccrew.py", "todo", "every", value, "--global")
        self.assertEqual(done.returncode, 0, done.stderr)

    def todo_hooks(self, settings: dict, event: str) -> list:
        return [e for e in settings["hooks"][event] if any("todo.py" in h["command"] for h in e["hooks"])]


class LiveProgress(ProgressBase):
    """Live progress (todo.py): three hooks registered once per scope, the allow rules that keep an update free of prompts,
    and, in a global install without a `claude` command for the band, the status line that wraps the user's own one and
    gives it back."""

    def test_each_hook_is_registered_once_and_never_blocks(self):
        for scope in ("project", "global"):
            self.install(scope)
            code, out = self.run_cli(scope=scope)
            self.assertEqual((code, set(out["counts"])), (0, {"unchanged"}), scope)
            for event, verb in self.EVENTS:
                script = (f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/todo.py"' if scope == "project"
                          else f'"{install.hook_python()}" -I "{self.config / "claude-crew" / "todo.py"}"')
                with self.subTest(scope=scope, event=event):
                    self.assertEqual(self.todo_hooks(self.settings(scope), event),
                                     [{"hooks": [{"type": "command", "command": f"{script} {verb} || exit 0", "timeout": 10}]}])
        for name in ("todo.py", "todo_core.py"):
            self.assertTrue((self.proj / ".claude/claude-crew" / name).is_file(), name)
            self.assertIn(name, install.GUARD_FILES)

    def test_other_peoples_hooks_stay_and_a_stale_progress_hook_is_replaced(self):
        mine = {"type": "command", "command": "python3 /home/u/hooks/check_todo.py"}
        stale = {"type": "command", "command": 'python3 "/old/place/claude-crew/todo.py" tick'}
        self.user_settings({"hooks": {event: [{"hooks": [mine, stale]}] for event, _ in self.EVENTS}})
        self.install()
        for event, verb in self.EVENTS:
            commands = [h["command"] for e in self.settings()["hooks"][event] for h in e["hooks"]]
            with self.subTest(event=event):
                self.assertIn(mine["command"], commands)
                self.assertNotIn(stale["command"], commands)
                self.assertEqual(sum("claude-crew/todo.py" in c for c in commands), 1)

    def test_the_allow_rules_keep_the_users_entries_and_are_added_once(self):
        for scope, rules in (("project", PROJECT_PROGRESS_RULES), ("global", self.global_rules())):
            with self.subTest(scope=scope):
                self.user_settings({"permissions": {"allow": ["Bash(ls)", rules[0]], "deny": ["Bash(curl *)"]}}, scope)
                self.install(scope)
                self.install(scope)
                permissions = self.settings(scope)["permissions"]
                self.assertEqual(permissions["allow"], ["Bash(ls)", *rules])
                self.assertEqual(permissions["deny"], ["Bash(curl *)"])

    def test_a_projects_settings_hold_no_path_of_this_machine(self):
        self.install("project")
        text = (self.proj / ".claude/settings.json").read_text()
        self.assertEqual(self.settings("project")["permissions"]["allow"], PROJECT_PROGRESS_RULES)
        for path in (str(self.proj.resolve()), str(self.home.resolve())):
            self.assertNotIn(path, text)
        self.assertNotIn("statusLine", self.settings("project"))

    def test_the_session_context_names_the_command_the_allow_rule_covers(self):
        # global first: once the project has its own install, the global copy of the SessionStart hook stays quiet
        for scope, root, command in (("global", self.config, f'python3 "{self.config / "claude-crew" / "todo.py"}"'),
                                     ("project", self.proj / ".claude", "python3 .claude/claude-crew/todo.py")):
            with self.subTest(scope=scope):
                self.install(scope)
                done = self.run_installed(root, "decide.py", "hook", stdin="{}")
                context = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
                self.assertIn(f'run `{command} set "step=3m"', context)
                self.assertIn(f"Bash({command}:*)", self.settings(scope)["permissions"]["allow"])

    def test_an_allow_list_that_is_not_a_list_is_left_alone_with_a_note(self):
        self.user_settings({"permissions": {"allow": "Bash(ls)"}})
        out = self.install()
        self.assertEqual(self.settings()["permissions"], {"allow": "Bash(ls)"})
        self.assertTrue(any("permissions.allow is not a list" in note for note in out["notes"]))

    def test_the_status_line_wraps_the_users_own_one_and_off_gives_it_back_exactly(self):
        self.user_settings({"statusLine": self.MINE})
        self.install()
        expected = self.wrapper(60, padding=2, hideVimModeIndicator=True)
        self.assertEqual(self.settings()["statusLine"], expected)
        self.assertEqual(self.stored(), {"original": self.MINE})
        code, out = self.run_cli(scope="global")  # the second run of the same version
        self.assertEqual((code, set(out["counts"])), (0, {"unchanged"}))
        self.assertEqual((self.settings()["statusLine"], self.stored()), (expected, {"original": self.MINE}))
        self.every("off")
        self.assertEqual(self.settings()["statusLine"], self.MINE)
        self.install()  # an update while the updates are off leaves it alone
        self.assertEqual(self.settings()["statusLine"], self.MINE)

    def test_without_a_status_line_of_its_own_off_removes_the_key(self):
        self.install()
        self.assertEqual(self.settings()["statusLine"], self.wrapper(60))
        self.assertEqual(self.stored(), {"original": None})
        self.install()
        self.every("off")
        self.assertNotIn("statusLine", self.settings())

    def test_the_refresh_interval_comes_from_the_users_object_not_from_the_wrapper(self):
        for own, interval, expected in ((None, "5m", 300), (5, "5m", 5), (900, "30s", 30)):
            with self.subTest(own=own, interval=interval):
                mine = dict(self.MINE, **({} if own is None else {"refreshInterval": own}))
                shutil.rmtree(self.config, ignore_errors=True)
                self.user_settings({"statusLine": mine})
                self.install()
                self.every(interval)
                self.install()
                self.assertEqual(self.settings()["statusLine"]["refreshInterval"], expected)
                self.assertEqual(self.stored(), {"original": mine})

    def test_a_status_line_that_is_not_an_object_is_left_alone_with_a_note(self):
        for value in ("my-status.sh", ["a"], 5, None):
            with self.subTest(value=value):
                shutil.rmtree(self.config, ignore_errors=True)
                self.user_settings({"statusLine": value})
                out = self.install()
                self.assertEqual(self.settings()["statusLine"], value)
                self.assertTrue(any("statusLine is not an object" in note for note in out["notes"]))
                self.assertFalse((self.config / "claude-crew" / "statusline.json").exists())

    def test_a_project_install_and_a_switched_off_global_one_do_not_touch_the_status_line(self):
        self.user_settings({"statusLine": self.MINE}, "project")
        self.install("project")
        self.assertEqual(self.settings("project")["statusLine"], self.MINE)
        self.write("claude-crew/prefs.json", '{"todo_every": 0}', root=self.config)
        self.user_settings({"statusLine": self.MINE})
        self.install()
        self.assertEqual(self.settings()["statusLine"], self.MINE)
        self.assertFalse((self.config / "claude-crew" / "statusline.json").exists())

    def test_a_restore_gives_back_the_users_settings_and_removes_only_what_the_install_added(self):
        own = {"statusLine": self.MINE, "permissions": {"allow": ["Bash(ls)"]},
               "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "my-stop.sh"}]}]}}
        for switched_off in (False, True):
            with self.subTest(switched_off=switched_off):
                shutil.rmtree(self.config, ignore_errors=True)
                path = self.user_settings(own)
                before = path.read_bytes()
                out = self.install()
                if switched_off:
                    self.every("off")
                code, _ = self.restore_cli(out["backup"])
                self.assertEqual(code, 0)
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse((self.config / "claude-crew" / "todo.py").exists())
                self.assertFalse((self.config / "claude-crew" / "statusline.json").exists())

    def test_an_update_from_an_install_without_live_progress_adds_it_and_is_then_unchanged(self):
        self.user_settings({"statusLine": self.MINE})
        self.install()
        settings = self.settings()
        settings["statusLine"] = self.MINE
        del settings["permissions"], settings["hooks"]["PostToolBatch"], settings["hooks"]["Stop"]
        settings["hooks"]["UserPromptSubmit"] = [e for e in settings["hooks"]["UserPromptSubmit"]
                                                 if "todo.py" not in json.dumps(e)]
        self.user_settings(settings)
        for name in ("todo.py", "todo_core.py", "statusline.json"):
            (self.config / "claude-crew" / name).unlink()
        self.install()
        self.assertEqual(self.settings()["statusLine"], self.wrapper(60, padding=2, hideVimModeIndicator=True))
        self.assertEqual(self.settings()["permissions"]["allow"], self.global_rules())
        code, out = self.run_cli(scope="global")
        self.assertEqual((code, set(out["counts"])), (0, {"unchanged"}))

    @unittest.skipUnless(os.name == "posix", "file modes and the shell are POSIX")
    def test_the_users_own_status_line_still_shows_after_an_install_with_an_open_umask(self):
        self.addCleanup(os.umask, os.umask(0o022))
        self.user_settings({"statusLine": {"type": "command", "command": "echo mine-status"}})
        self.install()
        self.assertEqual(stat.S_IMODE((self.config / "claude-crew" / "statusline.json").stat().st_mode), 0o600)
        shown = self.run_installed(self.config, "todo.py", "line", stdin='{"session_id": "s1"}')
        self.assertEqual((shown.returncode, shown.stdout.strip()), (0, "mine-status"), shown.stderr)

    def test_the_installed_command_keeps_a_list_and_the_registered_hooks_survive_a_missing_script(self):
        self.install()
        done = self.run_installed(self.config, "ccrew.py", "todo", "set", "Write tests=3m")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Write tests", self.run_installed(self.config, "todo.py").stdout)
        self.assertEqual(self.run_installed(self.config, "todo.py", "tick", stdin='{"session_id": "s1"}').returncode, 0)
        command = self.todo_hooks(self.settings(), "Stop")[0]["hooks"][0]["command"]
        (self.config / "claude-crew" / "todo.py").unlink()
        gone = subprocess.run(command, shell=True, input="{}", capture_output=True, text=True, timeout=60)
        self.assertEqual((gone.returncode, gone.stdout), (0, ""))


FAKE_CLAUDE = r'''
import json, os, sys, time
if sys.argv[1:] == ["--version"]:
    version = os.environ.get("FAKE_CLAUDE_VERSION", "2.1.357 (Claude Code)")
    if version == "hang":
        time.sleep(30)
    print(version)
    sys.exit(0)
config = os.environ["CLAUDE_CONFIG_DIR"]  # never the real configuration
args = [a for a in sys.argv[1:] if a != "--json"]
with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
    log.write(" ".join(args) + "\n")

def load(name, default):
    try:
        with open(os.path.join(config, name)) as fh:
            return json.load(fh)
    except OSError:
        return default

def save(name, data):
    os.makedirs(os.path.dirname(os.path.join(config, name)), exist_ok=True)
    with open(os.path.join(config, name), "w") as fh:
        json.dump(data, fh, sort_keys=True)  # the real CLI re-serialises settings.json

def end(code, **result):
    print(json.dumps(dict(result, outcome="failed" if code else "ok")))
    sys.exit(code)

settings = load("settings.json", {})
markets = load("plugins/known_marketplaces.json", {})
plugins = load("plugins/installed_plugins.json", {"version": 2, "plugins": {}})
verb = args[2] if args[1] == "marketplace" else args[1]
if verb == os.environ.get("FAKE_CLAUDE_FAIL"):
    settings["half-done"] = True
    save("settings.json", settings)
    end(1, failureCode="blocked_by_policy")
if args[1:3] == ["marketplace", "add"]:
    with open(os.path.join(args[3], ".claude-plugin", "marketplace.json")) as fh:  # the files must be there first
        name = json.load(fh)["name"]
    markets[name] = args[3]
    settings.setdefault("extraKnownMarketplaces", {})[name] = {"source": {"source": "directory", "path": args[3]}}
elif args[1] == "install":
    if args[2].split("@")[1] not in markets:
        end(1, failureCode="not_configured")
    settings.setdefault("enabledPlugins", {})[args[2]] = True
    plugins["plugins"][args[2]] = [{}]
    save("plugins/cache/claude-crew-band/ccrew-progress/1.0.0/plugin.json", {})
elif args[1] == "uninstall":
    if plugins["plugins"].pop(args[2], None) is None:
        end(1, failureCode="not_installed")
    settings.get("enabledPlugins", {}).pop(args[2], None)
elif args[1:3] == ["marketplace", "remove"]:
    if markets.pop(args[3], None) is None:
        end(1, failureCode="not_configured")
    settings.get("extraKnownMarketplaces", {}).pop(args[3], None)
save("settings.json", settings)
save("plugins/known_marketplaces.json", markets)
save("plugins/installed_plugins.json", plugins)
end(0)
'''

BAND = "ccrew-progress@claude-crew-band"


@unittest.skipUnless(os.name == "posix", "the stand-in for the claude command is a script")
class ProgressBand(ProgressBase):
    """A global install with a `claude` command enables the band mod and leaves the user's status line alone; the CLI is
    a stand-in that writes what the real one writes (settings.json re-serialised, its records under plugins/)."""

    ENABLE = ["plugin marketplace add {band}", f"plugin install {BAND}"]
    REMOVE = [f"plugin uninstall {BAND}", "plugin marketplace remove claude-crew-band"]

    def setUp(self) -> None:
        super().setUp()
        self.claude = self.write("bin/claude", f"#!{sys.executable}\n{FAKE_CLAUDE}", root=self.tmp)
        self.claude.chmod(0o755)
        self.log = self.tmp / "claude.log"
        os.environ["FAKE_CLAUDE_LOG"] = str(self.log)
        self.found = mock.patch.object(install, "find_claude", return_value=str(self.claude))
        self.found.start()
        self.addCleanup(mock.patch.stopall)
        self.band = self.config / "claude-crew" / "band"

    def without_claude(self):
        return mock.patch.object(install, "find_claude", return_value=None)

    def calls(self) -> list:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def expected(self, calls: list) -> list:
        return [call.format(band=self.band) for call in calls]

    def registered(self) -> bool:
        path = self.config / "plugins" / "installed_plugins.json"
        return path.exists() and BAND in json.loads(path.read_text())["plugins"]

    def test_a_global_install_enables_the_band_and_leaves_the_status_line_alone(self):
        self.user_settings({"statusLine": self.MINE})
        self.install()
        settings = self.settings()
        self.assertEqual(settings["enabledPlugins"], {BAND: True})
        self.assertEqual(settings["extraKnownMarketplaces"],
                         {"claude-crew-band": {"source": {"source": "directory", "path": str(self.band)}}})
        self.assertEqual(settings["statusLine"], self.MINE)
        self.assertFalse((self.config / "claude-crew" / "statusline.json").exists())
        installed = sorted(p.relative_to(self.band).as_posix() for p in self.band.rglob("*") if p.is_file())
        self.assertEqual(installed, sorted(install.BAND_FILES))  # the mod's tests stay in the source
        self.assertEqual(self.calls(), self.expected(self.ENABLE))
        self.assertTrue(self.registered())
        # The bytes are the installer's own, not the CLI's one-line rewrite.
        self.assertGreater(len((self.config / "settings.json").read_text().splitlines()), 10)

    def test_the_second_run_changes_nothing_and_calls_the_cli_no_more(self):
        self.install()
        code, out = self.run_cli(scope="global")
        self.assertEqual((code, set(out["counts"])), (0, {"unchanged"}))
        self.assertEqual(self.calls(), self.expected(self.ENABLE))

    def test_a_restore_disables_the_band_and_gives_the_settings_back_byte_for_byte(self):
        path = self.user_settings({"statusLine": self.MINE, "enabledPlugins": {"mine@shop": True}})
        before = path.read_bytes()
        out = self.install()
        code, result = self.restore_cli(out["backup"])
        self.assertEqual((code, result["notes"]), (0, []))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.calls(), self.expected(self.ENABLE + self.REMOVE))
        self.assertFalse(self.registered())
        self.assertFalse((self.config / "plugins" / "cache" / "claude-crew-band").exists())
        self.assertFalse(any(self.band.rglob("*.js")))

    def test_a_restore_dry_run_and_a_restore_without_the_cli_say_what_is_left(self):
        self.user_settings({})
        out = self.install()
        code, result = self.restore_cli(out["backup"], "--dry-run")
        self.assertIn("Will disable the progress band", result["notes"][-1])
        self.assertTrue(self.registered())
        with self.without_claude():
            code, result = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertIn(f"claude plugin uninstall {BAND}", result["notes"][-1])

    def test_restoring_a_later_update_keeps_the_band_of_the_first_install(self):
        self.install()
        (self.config / "claude-crew" / "todo.py").write_text("# older\n")
        out = self.install()
        code, _ = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), self.expected(self.ENABLE))
        self.assertTrue(self.registered())

    def test_when_the_cli_fails_the_status_line_shows_the_progress_instead(self):
        for verb in ("add", "install"):
            with self.subTest(verb=verb):
                shutil.rmtree(self.config, ignore_errors=True)
                self.log.unlink(missing_ok=True)
                path = self.user_settings({"statusLine": self.MINE})
                before = path.read_bytes()
                os.environ["FAKE_CLAUDE_FAIL"] = verb
                out = self.install()
                settings = self.settings()
                self.assertEqual(settings["statusLine"], self.wrapper(60, padding=2, hideVimModeIndicator=True))
                self.assertEqual(self.stored(), {"original": self.MINE})
                self.assertFalse(settings.get("enabledPlugins"))
                self.assertFalse(settings.get("extraKnownMarketplaces"))
                self.assertNotIn("half-done", settings)
                self.assertFalse(self.registered())
                self.assertTrue(any("could not be enabled" in n and "blocked_by_policy" in n for n in out["notes"]))
                self.assertEqual(self.calls()[-2:], self.REMOVE)
                code, _ = self.restore_cli(out["backup"])
                self.assertEqual((code, path.read_bytes()), (0, before))

    def test_the_band_needs_claude_2_1_287_or_later_else_the_status_line_shows_the_progress(self):
        rows = (("2.1.286 (Claude Code)", False), ("2.1.287 (Claude Code)", True), ("2.2.0", True), ("3.0.0", True),
                ("2.1 (Claude Code)", False), ("Claude Code", False), ("", False), ("hang", False))
        with mock.patch.object(install, "BAND_VERSION_TIMEOUT_S", 1):
            for version, banded in rows:
                with self.subTest(version=version):
                    shutil.rmtree(self.config, ignore_errors=True)
                    self.log.unlink(missing_ok=True)
                    os.environ["FAKE_CLAUDE_VERSION"] = version
                    self.user_settings({"statusLine": self.MINE})
                    out = self.install()
                    command = self.settings()["statusLine"]["command"]
                    self.assertEqual(command, "my-status.sh" if banded else self.wrapper(60)["command"])
                    self.assertEqual("enabledPlugins" in self.settings(), banded)
                    self.assertEqual(self.calls(), self.expected(self.ENABLE) if banded else [])
                    self.assertEqual(any("needs Claude Code 2.1.287 or later" in n for n in out["notes"]), not banded)

    def test_a_band_the_user_disabled_stays_disabled(self):
        self.user_settings({"statusLine": self.MINE, "enabledPlugins": {BAND: False}})
        out = self.install()
        self.assertEqual(self.settings()["enabledPlugins"], {BAND: False})
        self.assertEqual(self.settings()["statusLine"]["command"], self.wrapper(60)["command"])
        self.assertEqual(self.calls(), [])
        self.assertTrue(any("you disabled the progress band" in n for n in out["notes"]))

    def test_plugin_settings_of_another_type_are_left_alone_with_a_note(self):
        self.user_settings({"enabledPlugins": ["mine"]})
        out = self.install()
        self.assertEqual(self.settings()["enabledPlugins"], ["mine"])
        self.assertEqual(self.calls(), [])
        self.assertTrue(any("is not an object, so the progress band" in n for n in out["notes"]))

    def test_the_band_takes_over_from_a_wrapped_status_line_and_returns_the_users_own(self):
        for mine in (self.MINE, None):
            with self.subTest(mine=mine):
                shutil.rmtree(self.config, ignore_errors=True)
                self.user_settings({} if mine is None else {"statusLine": mine})
                with self.without_claude():
                    self.install()
                self.assertEqual(self.settings()["statusLine"]["command"], self.wrapper(60)["command"])
                self.install()
                self.assertEqual(self.settings().get("statusLine"), mine)
                self.assertEqual(self.settings()["enabledPlugins"], {BAND: True})

    def test_an_update_that_finds_no_claude_command_keeps_the_band_and_wraps_nothing(self):
        self.user_settings({"statusLine": self.MINE})
        self.install()
        with self.without_claude():
            code, out = self.run_cli(scope="global")
        self.assertEqual((code, set(out["counts"])), (0, {"unchanged"}))
        self.assertEqual(self.settings()["statusLine"], self.MINE)

    def test_a_project_install_and_a_dry_run_register_nothing(self):
        self.install("project")
        self.assertFalse((self.proj / ".claude/claude-crew/band").exists())
        self.assertNotIn("enabledPlugins", self.settings("project"))
        code, out = self.run_cli("--dry-run", "--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertTrue(any("Would enable the progress band" in n for n in out["notes"]))
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.band.exists())

    def test_the_band_is_enabled_while_the_updates_are_off_too(self):
        self.write("claude-crew/prefs.json", '{"todo_every": 0}', root=self.config)
        self.user_settings({"statusLine": self.MINE})
        self.install()
        self.assertEqual(self.settings()["enabledPlugins"], {BAND: True})
        self.assertEqual(self.settings()["statusLine"], self.MINE)

    def test_the_stored_status_line_is_private_to_its_owner(self):
        store = self.config / "claude-crew" / "statusline.json"
        with self.without_claude():
            self.user_settings({"statusLine": self.MINE})
            self.install()
            self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o600)
            store.chmod(0o644)
            out = self.install()
            self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o600)
            self.assertEqual(self.stored(), {"original": self.MINE})
            self.assertEqual(out["counts"].get("update"), 1)
            code, out = self.run_cli(scope="global")
            self.assertEqual(set(out["counts"]), {"unchanged"})

    def test_the_cli_works_in_the_configuration_folder_that_is_written(self):
        default = (Path.home() / ".claude").resolve()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/elsewhere"}):
            self.assertEqual(install.claude_env(self.config)["CLAUDE_CONFIG_DIR"], str(self.config))
            self.assertNotIn("CLAUDE_CONFIG_DIR", install.claude_env(default))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(default)}):
            self.assertEqual(install.claude_env(default)["CLAUDE_CONFIG_DIR"], str(default))


class HookMatching(Base):
    """An install replaces only the hooks that run claude-crew's own runtime scripts (a path ending in `claude-crew/<script>`),
    never a user's hook that merely mentions the file name."""

    SCRIPTS = ("crew_guard.py", "update.py", "decide.py", "crewoff.py", "prefs.py", "agent_watch.py")
    FOREIGN = ("python3 /home/u/hooks/check_{stem}.py", "python3 /home/u/hooks/{stem}.py",
               "python3 /opt/my-claude-crew/{script}", "python3 /opt/claude-crew-old/{script}",
               "python3 /opt/claude-crew/{script}x", "sh -c 'echo {script}'")

    def foreign_hooks(self) -> list:
        return [{"type": "command", "command": template.format(stem=s.split(".")[0], script=s)}
                for s in self.SCRIPTS for template in self.FOREIGN]

    def test_runs_script_true_and_false_positives(self):
        for script in self.SCRIPTS:
            for command in (f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/{script}" x', f'"/usr/bin/python3" -I "/h/.claude/claude-crew/{script}"',
                            f'python3 "/old/place/claude-crew/{script}" hook', f'"C:\\Python\\python.exe" -I "C:\\Users\\a\\.claude\\claude-crew\\{script}" x',
                            f"claude-crew/{script}"):
                self.assertTrue(install.runs_script(command, script), command)
            for hook in self.foreign_hooks():
                self.assertFalse(install.runs_script(hook["command"], script), hook["command"])
        self.assertFalse(install.runs_script("python3 /x/claude-crew/prefs.py", "decide.py"))  # another script of the folder
        self.assertFalse(install.runs_script(None, "prefs.py"))
        self.assertFalse(install.runs_script("", "prefs.py"))

    def test_foreign_hooks_survive_an_install_and_an_update_in_every_event(self):
        foreign = self.foreign_hooks()
        events = {"PreToolUse": "Agent|Task", "SessionStart": "*", "UserPromptSubmit": None, "PostToolUse": "Agent|Task",
                  "SubagentStop": None}
        groups = {event: [dict({"hooks": list(foreign)}, **({"matcher": matcher} if matcher else {}))] for event, matcher in events.items()}
        self.write(".claude/settings.json", json.dumps({"hooks": groups}))
        for _ in range(2):
            self.run_cli("--mode", "combine", "--profile", "minimal", "--auto-update", "notify")
            hooks = json.loads((self.proj / ".claude/settings.json").read_text())["hooks"]
            for event in events:
                self.assertEqual(hooks[event][0]["hooks"], foreign, event)  # the user's group is untouched and first
                ours = [h["command"] for g in hooks[event][1:] for h in g["hooks"]]
                self.assertTrue(ours and all("/claude-crew/" in c for c in ours), event)
        counts = [sum(install.runs_script(h["command"], s) for ev in hooks.values() for g in ev for h in g["hooks"]) for s in self.SCRIPTS]
        self.assertEqual(counts, [1, 1, 4, 3, 1, 2])  # guard, updater; decide: hook, ask-gate, answer on 2 events; crewoff: 3 events; prefs; watch: 2 events

    def test_old_claude_crew_entries_at_any_path_and_on_windows_are_still_upgraded(self):
        old = [{"type": "command", "command": c} for c in (
            'python3 "/old/place/claude-crew/prefs.py" agent', '"C:\\Users\\a\\.claude\\claude-crew\\prefs.py" agent',
            'python3 -I "$CLAUDE_PROJECT_DIR/.claude/claude-crew/prefs.py" agent')]
        mine = {"type": "command", "command": "python3 /home/u/hooks/check_prefs.py"}
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Agent|Task", "hooks": [mine] + old}]}}))
        self.run_cli("--mode", "combine", "--profile", "minimal")
        entries = json.loads((self.proj / ".claude/settings.json").read_text())["hooks"]["PreToolUse"]
        self.assertEqual(entries[0], {"matcher": "Agent|Task", "hooks": [mine]})
        ours = [h["command"] for e in entries for h in e["hooks"] if "claude-crew/prefs.py" in h["command"]]
        self.assertEqual(ours, [ProfileHook.PROJECT_COMMAND])

    def test_a_restore_after_an_install_keeps_the_foreign_hooks_as_they_were(self):
        mine = {"type": "command", "command": "python3 /home/u/hooks/check_prefs.py"}
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Agent|Task", "hooks": [mine]}]}}))
        before = snapshot(self.proj)
        _, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.restore_cli(out["backup"])
        self.assertEqual(snapshot(self.proj), before)


class LocalSettingsIgnored(Base):
    """`ccrew profile X --local` may create .claude/settings.local.json: the managed .gitignore block must cover it."""

    def test_the_block_lists_the_local_settings_file_once(self):
        self.run_cli("--profile", "minimal")
        lines = (self.proj / ".gitignore").read_text().splitlines()
        self.assertEqual(lines.count(".claude/settings.local.json"), 1)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_git_ignores_the_file_after_an_install_and_before_it_exists(self):
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True, capture_output=True, timeout=60)
        self.run_cli("--profile", "minimal")
        for _ in range(2):  # before the file exists, then once a profile --local has written it
            done = subprocess.run(["git", "-C", str(self.proj), "check-ignore", "-q", ".claude/settings.local.json"], timeout=60)
            self.assertEqual(done.returncode, 0)
            self.write(".claude/settings.local.json", '{"effortLevel": "high"}\n')
        status = subprocess.run(["git", "-C", str(self.proj), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, text=True, timeout=60).stdout
        self.assertNotIn("settings.local.json", status)

    def test_a_global_install_writes_no_gitignore(self):
        self.run_cli("--profile", "minimal", scope="global")
        self.assertFalse((self.home / ".gitignore").exists())  # `profile --local` then relies on the project's own ignore rules


class SkillRename(Base):
    """Release 0.3.7 renames three skills; an update must not leave both the old and the new one installed."""

    OLD_NEW = sorted(install.RENAMED_SKILLS.items())

    def setUp(self) -> None:
        super().setUp()
        self.old_source = catalog_copy(self.tmp / "old-source", renamed=False)
        self.new_source = catalog_copy(self.tmp / "new-source", renamed=True)

    def skills(self, scope: str = "project") -> set:
        folder = (self.proj / ".claude" if scope == "project" else self.home / ".claude") / "skills"
        return {p.name for p in folder.iterdir() if p.is_dir()}

    def base(self, scope: str = "project") -> Path:
        return self.proj / ".claude" if scope == "project" else self.home / ".claude"

    def install_old(self, scope: str = "project") -> None:
        code, _ = self.run_cli("--profile", "full", "--categories", "leadership", source=self.old_source, scope=scope)
        self.assertEqual(code, 0)
        self.assertTrue({old for old, _ in self.OLD_NEW} <= self.skills(scope))

    def update(self, *extra, scope: str = "project"):
        return self.run_cli(*extra, "--profile", "full", "--categories", "leadership", source=self.new_source, scope=scope)

    def rename_notes(self, out) -> list:
        return [n for n in out["notes"] if "renamed" in n]

    def test_untouched_old_skills_are_removed_and_the_new_ones_installed_in_every_mode_and_scope(self):
        for scope in ("project", "global"):
            for mode in ("combine", "replace"):
                with self.subTest(scope=scope, mode=mode):
                    shutil.rmtree(self.proj)
                    self.proj.mkdir()
                    shutil.rmtree(self.home / ".claude", ignore_errors=True)
                    self.install_old(scope)
                    code, out = self.update("--mode", mode, scope=scope)
                    self.assertEqual(code, 0)
                    skills = self.skills(scope)
                    for old, new in self.OLD_NEW:
                        self.assertNotIn(old, skills)
                        self.assertTrue((self.base(scope) / "skills" / new / "SKILL.md").is_file())
                    removed = {a["path"] for a in out["actions"] if a["kind"] == "remove"}
                    self.assertTrue({f"{'.claude/' if scope == 'project' else ''}skills/{old}/SKILL.md"
                                     for old, _ in self.OLD_NEW} <= removed)
                    self.assertFalse((self.base(scope) / "skills" / "session-manager").exists())  # the extra file went too
                    manifest = json.loads((self.base(scope) / ".claude-crew.json").read_text())
                    self.assertFalse([rel for rel in manifest["files"] if any(f"/{old}/" in rel for old, _ in self.OLD_NEW)])

    def test_the_removal_notes_the_rename(self):
        self.install_old()
        code, out = self.update()
        notes = [a["note"] for a in out["actions"] if a["kind"] == "remove"]
        for old, new in self.OLD_NEW:
            self.assertIn(f"renamed to {new}", notes)
        self.assertEqual({a["unit"] for a in out["actions"] if a["kind"] == "remove"}, {f"skill {old}" for old, _ in self.OLD_NEW})

    def test_dry_run_changes_nothing(self):
        self.install_old()
        before = snapshot(self.proj)
        code, out = self.update("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.proj), before)
        self.assertTrue([a for a in out["actions"] if a["kind"] == "remove"])

    def test_a_modified_old_skill_is_kept_whole_with_a_note_until_the_user_deletes_it(self):
        self.install_old()
        edited = self.proj / ".claude/skills/session-manager/SKILL.md"
        edited.write_text(edited.read_text(encoding="utf-8") + "\nmy own step\n", encoding="utf-8")
        for mode in ("combine", "replace", "combine"):
            code, out = self.update("--mode", mode)
            self.assertEqual(code, 0)
            self.assertIn("my own step", edited.read_text(encoding="utf-8"))
            self.assertTrue((self.proj / ".claude/skills/session-manager/notes.md").is_file())  # the skill stays whole
            self.assertIn("skill session-manager was renamed to ccrew-sessions; your edited copy at "
                          ".claude/skills/session-manager/SKILL.md was kept; move your changes and delete it.", out["notes"])
            self.assertEqual(len(self.rename_notes(out)), 1)
            kept = [a for a in out["actions"] if a["kind"] == "conflict"]  # what `ccrew update` lists as kept files
            self.assertEqual([(a["path"], a["unit"]) for a in kept], [(".claude/skills/session-manager/SKILL.md", "skill session-manager")])
            self.assertTrue((self.proj / ".claude/skills/ccrew-sessions/SKILL.md").is_file())
            self.assertNotIn("workspace-cleanup", self.skills())  # the untouched ones were still removed
            self.assertNotIn("workspace-progress", self.skills())
        edited.unlink()  # "move your changes and delete it"
        code, out = self.update()
        self.assertFalse((self.proj / ".claude/skills/session-manager").exists())
        self.assertEqual(self.rename_notes(out), [])

    def test_a_user_added_file_in_the_old_folder_is_never_touched(self):
        self.install_old()
        mine = self.proj / ".claude/skills/workspace-cleanup/mine.md"
        mine.write_text("mine\n", encoding="utf-8")
        self.update()
        self.assertEqual(mine.read_text(encoding="utf-8"), "mine\n")
        self.assertFalse((self.proj / ".claude/skills/workspace-cleanup/SKILL.md").exists())

    def test_repeated_runs_change_nothing_more(self):
        self.install_old()
        self.update()
        for mode in ("combine", "replace"):
            code, out = self.update("--mode", mode)
            self.assertEqual(set(out["counts"]), {"unchanged"})
            self.assertEqual(self.rename_notes(out), [])

    def test_a_kept_old_skill_is_idempotent_too(self):
        self.install_old()
        edited = self.proj / ".claude/skills/workspace-cleanup/SKILL.md"
        edited.write_text("mine\n", encoding="utf-8")
        self.update()
        before = snapshot(self.proj)
        code, out = self.update()
        self.assertEqual(snapshot(self.proj), before)
        self.assertEqual(set(out["counts"]), {"unchanged", "conflict"})  # the kept file is listed again, nothing changes

    def test_the_backup_holds_the_removed_old_skills_and_a_restore_brings_them_back(self):
        self.install_old()
        before = {rel: data for rel, data in snapshot(self.proj).items() if "/skills/session-manager/" in rel or
                  "/skills/workspace-" in rel}
        code, out = self.update()
        self.assertEqual(code, 0)
        self.assertFalse((self.proj / ".claude/skills/session-manager").exists())
        code, restored = self.restore_cli(out["backup"])
        self.assertEqual(code, 0)
        after = {rel: data for rel, data in snapshot(self.proj).items() if "/skills/session-manager/" in rel or
                 "/skills/workspace-" in rel}
        self.assertEqual(after, before)

    def test_without_the_new_skill_selected_the_old_one_is_an_ordinary_leftover(self):
        self.install_old()
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal", source=self.new_source)
        self.assertEqual(code, 0)
        self.assertTrue({old for old, _ in self.OLD_NEW} <= self.skills())
        self.assertEqual(self.rename_notes(out), [])

    def test_nothing_happens_while_the_source_still_ships_the_old_skills(self):
        self.install_old()
        code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "leadership", source=self.old_source)
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual(install.Source(self.old_source).skill_names.count("session-manager"), 1)

    def plant_manifest(self, files: dict) -> None:
        """What a hostile repository can commit: a manifest that lists files with the digests of their contents."""
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        manifest["files"] = files
        (self.proj / ".claude/.claude-crew.json").write_text(json.dumps(manifest))

    def test_a_symlinked_old_skill_folder_and_a_planted_manifest_cannot_delete_a_file_outside_the_install(self):
        self.install_old()
        victim_dir = self.tmp / "victim"
        victim_dir.mkdir()
        victim = victim_dir / "notes.md"
        victim.write_bytes(b"# Notes\n")
        shutil.rmtree(self.proj / ".claude/skills/session-manager")
        os.symlink(victim_dir, self.proj / ".claude/skills/session-manager")  # a committed symlink
        self.plant_manifest({".claude/skills/session-manager/notes.md": install.sha256(b"# Notes\n")})
        code, out = self.update("--mode", "combine")
        self.assertEqual(code, 0)
        self.assertEqual(victim.read_bytes(), b"# Notes\n")
        self.assertEqual([a["path"] for a in out["actions"] if a["kind"] == "remove" and "session-manager" in a["path"]], [])
        self.assertTrue((self.proj / ".claude/skills/session-manager").is_symlink())
        self.assertTrue(any("reached through a symlink and were left alone" in n and "session-manager/notes.md" in n
                            for n in out["notes"]))

    def test_a_symlinked_skills_folder_or_file_is_never_removed_through(self):
        for shape in ("skills folder", "file"):
            with self.subTest(shape=shape):
                shutil.rmtree(self.proj)
                self.proj.mkdir()
                self.install_old()
                real = self.tmp / f"real-{shape.replace(' ', '-')}"
                if shape == "skills folder":
                    shutil.move(str(self.proj / ".claude/skills"), str(real))
                    os.symlink(real, self.proj / ".claude/skills")
                    target = real / "session-manager/SKILL.md"
                else:
                    real.write_bytes((self.proj / ".claude/skills/workspace-cleanup/SKILL.md").read_bytes())
                    (self.proj / ".claude/skills/workspace-cleanup/SKILL.md").unlink()
                    os.symlink(real, self.proj / ".claude/skills/workspace-cleanup/SKILL.md")
                    target = real
                code, out = self.update("--mode", "combine")
                self.assertEqual(code, 0)
                self.assertTrue(target.exists())
                self.assertTrue(any("left alone" in n for n in out["notes"]))

    def test_replace_mode_does_not_remove_a_leftover_reached_through_a_symlinked_folder(self):
        self.run_cli("--profile", "full", "--categories", "leadership", source=self.new_source)
        agents = self.proj / ".claude/agents"
        real = self.tmp / "real-agents"
        shutil.move(str(agents), str(real))
        os.symlink(real, agents)
        before = sorted(p.name for p in real.iterdir())
        code, out = self.run_cli("--mode", "replace", "--profile", "full", "--categories", "product", source=self.new_source)
        self.assertEqual(code, 0)
        self.assertTrue(set(before) <= {p.name for p in real.iterdir()} | {"product-manager.md", "product-designer.md"})
        self.assertTrue((real / "tech-lead.md").exists())  # a leadership agent that is no longer selected stays
        self.assertTrue(any("left alone" in n for n in out["notes"]))

    def test_a_plain_old_skill_folder_is_still_removed_and_inside_without_links_judges_paths(self):
        self.install_old()
        code, out = self.update("--mode", "combine")
        self.assertFalse((self.proj / ".claude/skills/workspace-cleanup").exists())
        base = self.tmp / "base"
        (base / "a/b").mkdir(parents=True)
        (base / "a/b/f.txt").write_text("x")
        (self.tmp / "outside").mkdir()
        os.symlink(self.tmp / "outside", base / "link")
        os.symlink(base / "a", base / "inner-link")  # inside the base, but still a link: refused
        cases = [(base / "a/b/f.txt", True), (base / "a/b/missing.txt", True), (base / "link/f.txt", False),
                 (base / "inner-link/b/f.txt", False), (self.tmp / "outside/f.txt", False), (base, False),  # the base itself is never a file to remove
                 
                 (base / "link", False)]
        for path, expected in cases:
            with self.subTest(path=str(path.relative_to(self.tmp))):
                self.assertEqual(install.inside_without_links(path, base), expected)

    def test_project_and_global_installs_are_updated_independently(self):
        self.install_old("project")
        self.install_old("global")
        self.write("CLAUDE.md", (self.proj / "CLAUDE.md").read_text(encoding="utf-8") + "\nproject text: session-manager\n")
        (self.home / ".claude/CLAUDE.md").write_text(
            (self.home / ".claude/CLAUDE.md").read_text(encoding="utf-8") + "\nglobal text: workspace-cleanup\n", encoding="utf-8")
        code, out = self.update("--mode", "combine", scope="project")
        self.assertEqual(code, 0)
        self.assertNotIn("session-manager", self.skills("project"))
        self.assertIn("session-manager", self.skills("global"))  # the other scope is untouched
        project_notes = [n for n in out["notes"] if "still names" in n]
        self.assertEqual(len(project_notes), 1)
        self.assertTrue(project_notes[0].startswith("CLAUDE.md: ") and "session-manager" in project_notes[0])
        code, out = self.update("--mode", "combine", scope="global")
        self.assertEqual(code, 0)
        self.assertNotIn("session-manager", self.skills("global"))
        global_notes = [n for n in out["notes"] if "still names" in n]
        self.assertEqual(len(global_notes), 1)
        self.assertTrue(global_notes[0].startswith("CLAUDE.md: ") and "workspace-cleanup" in global_notes[0])
        for scope in ("project", "global"):
            for old, new in self.OLD_NEW:
                self.assertTrue((self.base(scope) / "skills" / new / "SKILL.md").is_file())

    def test_an_edited_copy_in_one_scope_does_not_keep_the_other_scopes_old_skill(self):
        self.install_old("project")
        self.install_old("global")
        edited = self.home / ".claude/skills/session-manager/SKILL.md"
        edited.write_text("mine\n", encoding="utf-8")
        self.update("--mode", "combine", scope="project")
        self.update("--mode", "replace", scope="global")
        self.assertFalse((self.proj / ".claude/skills/session-manager").exists())
        self.assertEqual(edited.read_text(encoding="utf-8"), "mine\n")
        self.assertFalse((self.home / ".claude/skills/workspace-cleanup").exists())

    def test_user_text_that_still_names_an_old_skill_gets_a_note_and_is_never_edited(self):
        self.install_old()
        claude = self.proj / "CLAUDE.md"
        claude.write_text(claude.read_text(encoding="utf-8") + "\nRun session-manager before a move.\n", encoding="utf-8")
        local = self.proj / "CLAUDE.local.md"
        local.write_text(local.read_text(encoding="utf-8") + "\nUse `workspace-cleanup` on Fridays.\n", encoding="utf-8")
        settings = self.proj / ".claude/settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        data.setdefault("permissions", {}).setdefault("allow", []).extend(["Skill(workspace-progress)", "Bash(ls)"])
        settings.write_text(json.dumps(data), encoding="utf-8")
        user_text = (claude.read_text(encoding="utf-8").split("<!-- claude-crew:end -->", 1)[1],
                     local.read_text(encoding="utf-8").split("<!-- claude-crew:end -->", 1)[1])
        code, out = self.update("--mode", "combine")
        self.assertEqual(code, 0)
        notes = out["notes"]
        self.assertIn("CLAUDE.md: your text outside the claude-crew block still names the skill session-manager, renamed to "
                      "ccrew-sessions; update it yourself (your text is never edited).", notes)
        self.assertIn("CLAUDE.local.md: your text outside the claude-crew block still names the skill workspace-cleanup, "
                      "renamed to ccrew-cleanup; update it yourself (your text is never edited).", notes)
        self.assertIn(".claude/settings.json: the permission rule Skill(workspace-progress) still names the skill "
                      "workspace-progress, renamed to ccrew-progress; update it yourself (your rules are never edited).", notes)
        self.assertEqual(user_text, (claude.read_text(encoding="utf-8").split("<!-- claude-crew:end -->", 1)[1],
                                     local.read_text(encoding="utf-8").split("<!-- claude-crew:end -->", 1)[1]))
        self.assertIn("Skill(workspace-progress)", json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"])
        self.assertEqual(len([n for n in notes if "still names" in n]), 3)

    def test_the_global_files_are_scanned_in_the_global_scope(self):
        self.install_old("global")
        claude = self.home / ".claude/CLAUDE.md"
        claude.write_text(claude.read_text(encoding="utf-8") + "\nsession-manager is how I move sessions.\n", encoding="utf-8")
        code, out = self.update("--mode", "combine", scope="global")
        self.assertIn("CLAUDE.md: your text outside the claude-crew block still names the skill session-manager, renamed to "
                      "ccrew-sessions; update it yourself (your text is never edited).", out["notes"])

    def test_replace_mode_does_not_scan_the_claude_md_it_replaces(self):
        self.install_old()
        claude = self.proj / "CLAUDE.md"
        claude.write_text(claude.read_text(encoding="utf-8") + "\nsession-manager\n", encoding="utf-8")
        code, out = self.update("--mode", "replace")
        self.assertEqual([n for n in out["notes"] if "still names" in n], [])

    def test_similar_names_and_files_the_installer_owns_are_no_false_positives(self):
        self.install_old()
        claude = self.proj / "CLAUDE.md"
        claude.write_text(claude.read_text(encoding="utf-8") + "\nmy-session-manager session_manager session-manager-plugin "
                          "xworkspace-cleanup workspace-cleanup2 workspace-cleanup-tool ccrew-sessions\n", encoding="utf-8")
        code, out = self.update("--mode", "combine")
        self.assertEqual([n for n in out["notes"] if "still names" in n], [])

    def test_the_agent_files_the_installer_owns_are_never_scanned(self):
        (self.new_source / "agents" / "cloud-infrastructure-engineer.md").write_text(
            (self.new_source / "agents" / "cloud-infrastructure-engineer.md").read_text(encoding="utf-8")
            + "\nAWS session-manager and workspace-cleanup are cloud features.\n", encoding="utf-8")
        self.install_old()
        code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "all", source=self.new_source)
        self.assertEqual(code, 0)
        self.assertEqual([n for n in out["notes"] if "still names" in n], [])

    def test_a_managed_block_is_not_user_text(self):
        self.install_old()
        claude = self.proj / "CLAUDE.md"
        text = claude.read_text(encoding="utf-8")
        begin_end = "<!-- claude-crew:end -->"
        claude.write_text(text.replace(begin_end, "session-manager (inside the block)\n" + begin_end, 1), encoding="utf-8")
        code, out = self.update("--mode", "combine", "--on-conflict", "replace")
        self.assertEqual([n for n in out["notes"] if "still names" in n], [])

    def test_unreadable_user_files_do_not_break_the_update(self):
        self.install_old()
        (self.proj / ".claude/settings.json").write_text("{not json", encoding="utf-8")
        code, out = self.update("--mode", "combine")
        self.assertEqual(code, install.EXIT_INVALID)  # the settings error is reported by the plan, as before
        self.assertIn("not valid JSON", out["error"])

    def test_names_skill_matches_whole_names_only(self):
        cases = [("session-manager", True), ("Skill(session-manager)", True), ("`session-manager`", True),
                 ("use session-manager.", True), ("session-manager\n", True), ("(session-manager)", True),
                 ("/session-manager", True), ("agent-crew:session-manager", True),
                 ("my-session-manager", False), ("session-manager-plugin", False), ("session_manager", False),
                 ("xsession-manager", False), ("session-manager2", False), ("Session-Manager", False), ("", False),
                 ("sessionmanager", False), ("session manager", False), ("\u00e9session-manager", False)]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(install.names_skill(text, "session-manager"), expected)


class PartialFailure(Base):
    def existing_project(self):
        self.write("CLAUDE.md", "# Team rules\n")
        self.write(".claude/settings.json", '{"model": "sonnet"}\n')
        return snapshot(self.proj)

    # M5
    def test_failed_write_rolls_back_and_reports(self):
        before = self.existing_project()
        with failing_replace("agents/tech-lead.md"):
            code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertEqual(code, install.EXIT_IO)
        self.assertIn("agents/tech-lead.md", out["error"])
        self.assertTrue(out["rolled_back"])
        self.assertTrue(Path(out["backup"]).is_dir())
        self.assertEqual(shlex.split(out["restore"])[-2:], ["--restore", out["backup"]])
        self.assertEqual(snapshot(self.proj), before)
        self.assertEqual(self.tmp_files(self.proj), [])
        self.assertFalse((self.proj / ".claude" / install.LOCK).exists())
        self.assertFalse((self.proj / ".cache").exists())

    def test_failed_write_human_output(self):
        self.existing_project()
        with failing_replace("agents/tech-lead.md"):
            code, text, err = self.run_human("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertEqual(code, install.EXIT_IO)
        self.assertIn("Rolled back: every file this run changed is as it was before.", err)
        self.assertIn("Backup: ", err)
        self.assertIn("Restore: ", err)
        self.assertNotIn("Traceback", err)

    def test_failed_rollback_prints_the_manual_restore_command(self):
        self.existing_project()
        with failing_replace("agents/tech-lead.md"), mock.patch.object(install, "restore", side_effect=OSError("disk gone")):
            code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertEqual(code, install.EXIT_IO)
        self.assertFalse(out["rolled_back"])
        self.assertIn("disk gone", out["rollback_error"])
        self.assertIn("--restore", out["restore"])
        self.new_project("human")
        self.existing_project()
        with failing_replace("agents/tech-lead.md"), mock.patch.object(install, "restore", side_effect=OSError("disk gone")):
            code, text, err = self.run_human("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertIn("Rollback failed: disk gone", err)
        self.assertIn("Restore manually: ", err)

    # Item 4: Ctrl-C during apply rolls back the same way, then exits 130
    def test_interrupt_during_apply_rolls_back_and_exits_130(self):
        before = self.existing_project()
        with failing_replace("agents/tech-lead.md", KeyboardInterrupt()):
            code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertEqual(code, install.EXIT_INTERRUPTED)
        self.assertEqual(code, 130)
        self.assertEqual(out["exit_code"], 130)
        self.assertIn("interrupted while writing .claude/agents/tech-lead.md", out["error"])
        self.assertTrue(out["rolled_back"])
        self.assertIsNone(out["rollback_error"])
        self.assertTrue(Path(out["backup"]).is_dir())
        self.assertIn("--restore", out["restore"])
        self.assertEqual(snapshot(self.proj), before)
        self.assertEqual(self.tmp_files(self.proj), [])
        self.assertFalse((self.proj / ".claude" / install.LOCK).exists())

    def test_interrupt_during_apply_human_output(self):
        self.existing_project()
        with failing_replace("agents/tech-lead.md", KeyboardInterrupt()):
            code, text, err = self.run_human("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertEqual(code, 130)
        self.assertIn("error: interrupted while writing", err)
        self.assertIn("Rolled back: every file this run changed is as it was before.", err)
        self.assertIn("Restore: ", err)

    def test_interrupt_during_the_rollback_still_reports(self):
        self.existing_project()
        with failing_replace("agents/tech-lead.md", KeyboardInterrupt()), \
                mock.patch.object(install, "restore", side_effect=KeyboardInterrupt()):
            code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "leadership")
        self.assertEqual(code, 130)
        self.assertFalse(out["rolled_back"])
        self.assertEqual(out["rollback_error"], "KeyboardInterrupt")
        self.assertIn("--restore", out["restore"])

    def test_interrupt_before_any_write_changes_nothing(self):
        before = self.existing_project()
        with mock.patch.object(install.Planner, "plan_manifest", side_effect=KeyboardInterrupt()):
            code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 130)
        self.assertIn("nothing was changed", out["error"])
        self.assertEqual(snapshot(self.proj), before)
        self.assertFalse((self.proj / ".claude" / install.LOCK).exists())

    def test_backup_failure_changes_nothing(self):
        before = self.existing_project()
        with mock.patch.object(install, "write_zip", side_effect=OSError("no space left")):
            code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_IO)
        self.assertIn("nothing was changed", out["error"])
        self.assertEqual(snapshot(self.proj), before)

    @unittest.skipIf(IS_ROOT or not POSIX, "needs POSIX permissions as a non-root user")
    def test_unreadable_file_is_an_error_not_a_traceback(self):
        self.existing_project()
        md = self.proj / "CLAUDE.md"
        os.chmod(str(md), 0)
        self.addCleanup(chmod_if_present, md, 0o644)
        code, text, err = self.run_human("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_IO)
        self.assertIn("nothing was changed", err)
        self.assertNotIn("Traceback", err)
        self.assertFalse((self.proj / ".claude" / install.LOCK).exists())

    @unittest.skipIf(IS_ROOT or not POSIX, "needs POSIX permissions as a non-root user")
    def test_read_only_folder_rolls_back(self):
        before = self.existing_project()
        skills = self.proj / ".claude/skills"
        skills.mkdir()
        os.chmod(str(skills), 0o555)
        self.addCleanup(chmod_if_present, skills, 0o755)
        code, out = self.run_cli("--mode", "combine", "--profile", "full", "--categories", "agent-platform")
        self.assertEqual(code, install.EXIT_IO)
        self.assertTrue(out["rolled_back"])
        self.assertEqual(snapshot(self.proj), before)
        self.assertEqual(list(skills.iterdir()), [])


class Locking(Base):
    # m1
    def test_existing_lock_refuses_and_names_its_path(self):
        lock = self.write(".claude/" + install.LOCK, "{}\n")
        self.write("CLAUDE.md", "# Team\n")
        before = snapshot(self.proj, skip=())
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, install.EXIT_DECISION)
        self.assertIn(str(lock), out["error"])
        self.assertEqual(out["lock"], str(lock))
        self.assertTrue(lock.exists())  # someone else's lock is never removed
        self.assertEqual(snapshot(self.proj, skip=()), before)

    def test_dry_run_with_a_lock_is_refused_and_writes_nothing(self):
        lock = self.write(".claude/" + install.LOCK, "{}\n")
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual(code, install.EXIT_DECISION)
        self.assertEqual(out["lock"], str(lock))

    def test_lock_is_held_during_apply_and_removed_after(self):
        real_apply = install.apply
        seen = []

        def spy(lay, *args, **kwargs):
            seen.append((lay.config / install.LOCK).exists())
            return real_apply(lay, *args, **kwargs)

        with mock.patch.object(install, "apply", side_effect=spy):
            code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(seen, [True])
        self.assertFalse((self.proj / ".claude" / install.LOCK).exists())

    def test_lock_and_its_folder_are_removed_after_a_refusal(self):  # no lock present: normal path
        self.write("CLAUDE.md", "# Team\n")
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, install.EXIT_DECISION)
        self.assertNotIn("lock", out)
        self.assertFalse((self.proj / ".claude").exists())

    def test_lock_file_does_not_count_as_an_existing_setup(self):
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual((code, out["mode"]), (0, "fresh"))

    def test_temporary_files_are_unique_and_cleaned_up(self):
        user_file = self.write("CLAUDE.md.claude-crew.tmp", "a user's file with the old fixed name\n")
        seen_dirs = []
        real = tempfile.mkstemp

        def spy(*args, **kwargs):
            seen_dirs.append(Path(kwargs["dir"]))
            return real(*args, **kwargs)

        with mock.patch.object(install.tempfile, "mkstemp", side_effect=spy):
            code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(user_file.read_text(), "a user's file with the old fixed name\n")
        self.assertEqual(self.tmp_files(self.proj), [user_file])
        self.assertIn(self.proj.resolve(), seen_dirs)
        self.assertIn((self.proj / ".claude").resolve(), seen_dirs)


@unittest.skipUnless(POSIX, "POSIX file modes")
class Modes(Base):
    # M6
    def test_updated_file_keeps_its_mode(self):
        md = self.write("CLAUDE.md", "# Team\n")
        os.chmod(str(md), 0o640)
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertIn(install.BEGIN_MD, md.read_text())
        self.assertEqual(mode_of(md), 0o640)

    def test_created_file_gets_the_default_mode_not_the_temp_file_mode(self):
        self.run_cli("--profile", "minimal")
        self.assertEqual(mode_of(self.proj / "CLAUDE.md"), default_mode())


class Paths(Base):
    # m8
    @unittest.skipUnless(POSIX, "symlinks")
    def test_project_whose_claude_folder_is_the_global_one_is_refused(self):
        (self.home / ".claude").mkdir()
        os.symlink(str(self.home / ".claude"), str(self.proj / ".claude"))
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual(code, install.EXIT_USAGE)
        self.assertIn("global Claude Code configuration", out["error"])

    @unittest.skipUnless(POSIX, "symlinks")
    def test_project_claude_folder_linked_elsewhere_is_allowed(self):  # false-positive trap
        other = self.tmp / "shared-config"
        other.mkdir()
        os.symlink(str(other), str(self.proj / ".claude"))
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual(code, 0)

    # n1
    def test_restore_command_is_quoted_and_uses_this_python(self):
        self.new_project("my proj")
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(shlex.split(out["restore"]),
                         [sys.executable, str(Path(install.__file__).resolve()), "--restore", out["backup"]])


class Encoding(Base):
    # n2
    def test_settings_with_a_bom_is_read_and_keeps_its_bom(self):
        self.write_bytes(".claude/settings.json", codecs.BOM_UTF8 + b'{"model": "opus"}\n')
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        data = (self.proj / ".claude/settings.json").read_bytes()
        self.assertTrue(data.startswith(codecs.BOM_UTF8))
        self.assertEqual(json.loads(data.decode("utf-8-sig"))["model"], "opus")
        self.assertEqual(data.count(codecs.BOM_UTF8), 1)

    def test_settings_without_a_bom_gets_none(self):  # true negative
        self.write(".claude/settings.json", '{"model": "opus"}\n')
        self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertFalse((self.proj / ".claude/settings.json").read_bytes().startswith(codecs.BOM_UTF8))

    def test_manifest_with_a_bom_is_read(self):
        self.run_cli("--profile", "minimal")
        manifest = self.proj / ".claude/.claude-crew.json"
        manifest.write_bytes(codecs.BOM_UTF8 + manifest.read_bytes())
        code, out = self.run_cli()
        self.assertEqual((code, out["mode"]), (0, "combine"))

    def test_claude_md_with_a_bom_keeps_it_at_the_start(self):
        self.write_bytes("CLAUDE.md", codecs.BOM_UTF8 + b"# Team\n")
        self.run_cli("--mode", "combine", "--profile", "minimal")
        data = (self.proj / "CLAUDE.md").read_bytes()
        self.assertTrue(data.startswith(codecs.BOM_UTF8 + install.BEGIN_MD.encode()))
        self.assertEqual(data.count(codecs.BOM_UTF8), 1)


class MachineLimits(Base):
    def test_formula(self):
        for (cores, ram), expected in (((2, 4), (20, 1)), ((4, 8), (20, 2)), ((8, 16), (20, 4)),
                                       ((16, 64), (20, 8)), ((1, 1), (20, 1)), ((1, 2), (20, 1)), ((128, 1024), (20, 64))):
            with self.subTest(cores=cores, ram=ram):
                self.assertEqual(install.machine_caps(cores, ram), expected)

    def test_values_reach_claude_md_settings_and_manifest(self):
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.proj / ".claude/settings.json").read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "20")
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertIn("8 CPU cores, 16 GB RAM", md)
        self.assertIn("At most 20 subagents", md)
        self.assertIn("never above 4", md)
        machine = json.loads((self.proj / ".claude/.claude-crew.json").read_text())["machine"]
        self.assertEqual({k: machine[k] for k in ("cores", "ram_gb", "max_agents", "max_heavy_jobs")},
                         {"cores": 8, "ram_gb": 16, "max_agents": 20, "max_heavy_jobs": 4})
        self.assertRegex(machine["measured_at"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn(f"({machine['measured_at']})", md)

    def test_placeholders_are_fully_replaced(self):
        self.run_cli("--profile", "full", "--categories", "agent-platform")
        for rel in ("CLAUDE.md", ".claude/settings.json"):
            self.assertNotIn("{{", (self.proj / rel).read_text(), rel)
        for path in self.proj.rglob("*"):
            if path.is_file():
                text = path.read_bytes().decode("utf-8", "replace")
                for name in PLACEHOLDERS:
                    self.assertNotIn(name, text, path)

    def test_overrides(self):
        code, out = self.run_cli("--profile", "minimal", "--max-agents", "3", "--max-heavy-jobs", "2")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.proj / ".claude/settings.json").read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "3")
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertIn("At most 3 subagents", md)
        self.assertIn("never above 2", md)
        self.assertEqual((out["machine"]["max_agents"], out["machine"]["max_heavy_jobs"]), (3, 2))

    # Item 2: overrides are saved, reused without the flags, and cleared with 'auto'
    def test_override_is_kept_on_a_rerun_and_auto_returns_to_the_measured_value(self):
        self.run_cli("--profile", "minimal", "--max-agents", "3", "--max-heavy-jobs", "2")
        manifest = self.proj / ".claude/.claude-crew.json"
        self.assertEqual(json.loads(manifest.read_text())["machine"]["overrides"], {"max_agents": 3, "max_heavy_jobs": 2})
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual((out["machine"]["max_agents"], out["machine"]["max_heavy_jobs"]), (3, 2))
        self.assertTrue(any("Kept your saved --max-agents 3" in n for n in out["notes"]))
        code, text, _ = self.run_human("--dry-run")
        self.assertIn("max 3 agents, 2 heavy jobs (set by you: agents, heavy jobs)", text)

        code, out = self.run_cli("--max-agents", "auto")
        self.assertEqual(code, 0)
        self.assertEqual((out["machine"]["max_agents"], out["machine"]["max_heavy_jobs"]), (20, 2))
        self.assertEqual(json.loads(manifest.read_text())["machine"]["overrides"], {"max_heavy_jobs": 2})
        env = json.loads((self.proj / ".claude/settings.json").read_text())["env"]
        self.assertEqual(env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "20")  # the saved 3 was the installer's value
        self.assertIn("At most 20 subagents", (self.proj / "CLAUDE.md").read_text())
        self.assertFalse(any("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS" in n for n in out["notes"]))

        code, out = self.run_cli("--max-heavy-jobs", "AUTO")
        self.assertEqual(out["machine"]["overrides"], {})
        self.assertEqual(out["machine"]["max_heavy_jobs"], 4)
        self.assertIn("never above 4", (self.proj / "CLAUDE.md").read_text())

    def test_no_override_means_no_saved_override_note(self):  # true negative
        self.run_cli("--profile", "minimal")
        code, out = self.run_cli()
        self.assertEqual(out["machine"]["overrides"], {})
        self.assertFalse(any("Kept your saved" in n for n in out["notes"]))

    def test_invalid_saved_override_is_ignored(self):
        self.run_cli("--profile", "minimal", "--max-agents", "3")
        manifest = self.proj / ".claude/.claude-crew.json"
        data = json.loads(manifest.read_text())
        data["machine"]["overrides"] = {"max_agents": 0, "max_heavy_jobs": "2", "bogus": 5}
        manifest.write_text(json.dumps(data))
        code, out = self.run_cli("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(out["machine"]["overrides"], {})
        self.assertEqual(out["machine"]["max_agents"], 20)

    def test_invalid_overrides_are_refused(self):
        for flag in ("--max-agents", "--max-heavy-jobs"):
            for value in ("0", "-1", "abc", "1.5", ""):
                with self.subTest(flag=flag, value=value):
                    code, out = self.run_cli("--profile", "minimal", "--dry-run", flag, value)
                    self.assertEqual(code, install.EXIT_USAGE)
        self.assertEqual(list(self.proj.iterdir()), [])

    def test_rerun_on_the_same_machine_changes_nothing_even_on_a_later_day(self):
        self.run_cli("--profile", "minimal")
        before = snapshot(self.proj, skip=())
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        with mock.patch.object(install, "local_date", return_value="2099-01-01"):
            code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})
        self.assertEqual(snapshot(self.proj, skip=()), before)

    def test_a_changed_machine_refreshes_the_limits_and_the_date(self):
        self.run_cli("--profile", "minimal")
        self.measure.return_value = (16, 64)
        with mock.patch.object(install, "local_date", return_value="2099-01-01"):
            code, out = self.run_cli()
        self.assertEqual(code, 0)
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertIn("(2099-01-01): 16 CPU cores, 64 GB RAM", md)
        env = json.loads((self.proj / ".claude/settings.json").read_text())["env"]
        self.assertEqual(env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "20")  # the earlier value was the installer's
        self.assertFalse(any("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS" in n for n in out["notes"]))

    def test_v02_install_with_the_installers_10_upgrades_to_20(self):  # v0.2 wrote min(10, cores, RAM/2)
        self.run_cli("--profile", "minimal")
        manifest = self.proj / ".claude/.claude-crew.json"
        data = json.loads(manifest.read_text())
        data["machine"]["max_agents"] = 10
        manifest.write_text(json.dumps(data))
        settings = self.proj / ".claude/settings.json"
        cfg = json.loads(settings.read_text())
        cfg["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] = "10"
        settings.write_text(json.dumps(cfg))
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(settings.read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "20")
        self.assertFalse(any("kept your CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS" in n for n in out["notes"]))
        self.assertIn("At most 20 subagents", (self.proj / "CLAUDE.md").read_text())

    def test_v02_install_with_a_user_value_keeps_it(self):  # true negative of the upgrade: 12 was the user's, not the installer's 10
        self.run_cli("--profile", "minimal")
        manifest = self.proj / ".claude/.claude-crew.json"
        data = json.loads(manifest.read_text())
        data["machine"]["max_agents"] = 10
        manifest.write_text(json.dumps(data))
        settings = self.proj / ".claude/settings.json"
        cfg = json.loads(settings.read_text())
        cfg["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] = "12"
        settings.write_text(json.dumps(cfg))
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(settings.read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "12")
        self.assertTrue(any("kept your CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS=12" in n for n in out["notes"]))
        self.assertIn("At most 12 subagents", (self.proj / "CLAUDE.md").read_text())

    def test_user_value_wins_in_combine_and_the_note_names_it(self):
        self.write(".claude/settings.json", json.dumps({"env": {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "3"}}))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        env = json.loads((self.proj / ".claude/settings.json").read_text())["env"]
        self.assertEqual(env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "3")
        self.assertTrue(any("kept your CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS=3" in n for n in out["notes"]))
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertIn("At most 3 subagents", md)  # CLAUDE.md agrees with settings
        self.assertNotIn("At most 20 subagents", md)
        machine = json.loads((self.proj / ".claude/.claude-crew.json").read_text())["machine"]
        self.assertEqual((machine["max_agents"], machine["overrides"]), (3, {"max_agents": 3}))
        code, out = self.run_cli()
        self.assertEqual(set(out["counts"]), {"unchanged"})

    def test_explicit_max_agents_replaces_the_users_settings_value(self):
        self.write(".claude/settings.json", json.dumps({"env": {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "3"}}))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal", "--max-agents", "5")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.proj / ".claude/settings.json").read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "5")
        self.assertIn("At most 5 subagents", (self.proj / "CLAUDE.md").read_text())

    def test_user_cap_that_is_not_a_number_is_kept_and_noted(self):
        self.write(".claude/settings.json", json.dumps({"env": {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "lots"}}))
        code, out = self.run_cli("--mode", "combine", "--profile", "minimal")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.proj / ".claude/settings.json").read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "lots")
        self.assertTrue(any("is not a positive integer" in n for n in out["notes"]))
        self.assertIn("At most 20 subagents", (self.proj / "CLAUDE.md").read_text())

    def test_replace_mode_takes_the_measured_cap(self):  # the user value wins only in combine
        self.write(".claude/settings.json", json.dumps({"env": {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "3"}}))
        self.run_cli("--mode", "replace", "--profile", "minimal")
        self.assertEqual(json.loads((self.proj / ".claude/settings.json").read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "20")
        self.assertIn("At most 20 subagents", (self.proj / "CLAUDE.md").read_text())

    def test_unreadable_ram_falls_back_to_8_gb_with_a_note(self):
        self.measure.side_effect = REAL_MEASURE  # the real measurement, with RAM unreadable
        with mock.patch.object(install, "ram_bytes", return_value=None), mock.patch.object(install, "available_cpus", return_value=4), \
                mock.patch.object(install, "cgroup_dirs", return_value=[]):
            code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual((out["machine"]["cores"], out["machine"]["ram_gb"]), (4, 8))
        self.assertEqual((out["machine"]["max_agents"], out["machine"]["max_heavy_jobs"]), (20, 2))
        self.assertTrue(any("assumed 8 GB" in n for n in out["notes"]))

    def test_unreadable_cpu_count_falls_back_to_1_core(self):
        self.measure.return_value = (None, 16)
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual((out["machine"]["cores"], out["machine"]["max_agents"], out["machine"]["max_heavy_jobs"]), (1, 20, 1))
        self.assertTrue(any("assumed 1 core" in n for n in out["notes"]))

    def test_readable_ram_gives_no_fallback_note(self):  # true negative
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertFalse(any("could not be read" in n for n in out["notes"]))

    def test_real_measurement_parses_meminfo_and_rounds_down(self):
        self.assertEqual(install.meminfo_total("MemTotal:       16303428 kB\nMemFree: 1 kB\n"), 16303428 * 1024)
        self.assertIsNone(install.meminfo_total("garbage"))
        with mock.patch.object(install, "cgroup_dirs", return_value=[]):
            with mock.patch.object(install, "ram_bytes", return_value=16303428 * 1024), mock.patch.object(install, "available_cpus", return_value=8):
                self.assertEqual(REAL_MEASURE(), (8, 15))
            with mock.patch.object(install, "ram_bytes", return_value=None), mock.patch.object(install, "available_cpus", return_value=None):
                self.assertEqual(REAL_MEASURE(), (None, None))

    def test_human_output_shows_the_machine_line(self):
        code, text, _ = self.run_human("--profile", "minimal", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Machine: 8 cores, 16 GB RAM → max 20 agents, 4 heavy jobs", text)


class SkillClosure(Base):
    """Minor 12 and audit N2: one level from the Skillset tables and the always-skills; never a second level."""

    def demo_source(self) -> Path:
        src = self.make_source()
        skill = "---\nname: {n}\ndescription: Demo.\n---\n# {n}\n{body}\n"
        for name, body in (("alpha", "Then use `beta`. See [gamma](../gamma/SKILL.md)."),
                           ("beta", "Then use `delta`."),  # second level: not followed
                           ("gamma", "Plain."), ("delta", "Plain."), ("eta", "Plain."),
                           ("omega", "Then use `epsilon`."),  # an always-skill: followed one level
                           ("epsilon", "Plain."), ("zeta", "Plain.")):
            self.write(f"skills/{name}/SKILL.md", skill.format(n=name, body=body), root=src)
        self.write("skills/alpha/notes.md", "Hand off to agent-crew:eta when needed.\n", root=src)
        self.write("agents/demo.md", "---\nname: demo\ndescription: Demo.\n---\nMentions `zeta` outside the table.\n\n"
                   "## Skillset\n| Task | Skill |\n|---|---|\n| Alpha work | `agent-crew:alpha` |\n"
                   "| Routing | `agent-crew:orchestration` |\n", root=src)
        self.write("install/categories.json", json.dumps({
            "categories": [{"id": "demo", "title": "Demo", "summary": "Demo", "agents": ["demo"]}],
            "always_skills": ["operating-principles", "orchestration", "omega"]}), root=src)
        return src

    def test_depth_one_from_tables_and_always_skills(self):
        src = self.demo_source()
        source = install.Source(src)
        always_refs = set()  # the real always-skills are copied in; their direct references come along
        for name in ("operating-principles", "orchestration"):
            for md in sorted((src / "skills" / name).rglob("*.md")):
                always_refs |= source.skill_refs(source.read_text(md))
        demo = {"alpha", "beta", "epsilon", "eta", "gamma", "omega", "operating-principles", "orchestration"}
        expected = sorted(demo | always_refs)
        self.assertEqual(source.skill_closure(["demo"]), expected)
        code, out = self.run_cli("--profile", "full", "--categories", "demo", source=src)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(p.name for p in (self.proj / ".claude/skills").iterdir()), expected)
        for absent in ("delta", "zeta"):  # second level; outside the table
            self.assertFalse((self.proj / ".claude/skills" / absent).exists(), absent)

    def test_minimal_profile_installs_no_skills(self):
        code, out = self.run_cli("--profile", "minimal", source=self.demo_source())
        self.assertEqual((code, out["skills"]), (0, 0))
        self.assertFalse((self.proj / ".claude/skills").exists())


class Cgroups(Base):
    """Minor 13: CPU affinity, cgroup v2 cpu.max and memory.max."""

    def fake_cgroup(self, files: dict, own: str = "/", v2: bool = True) -> Path:
        root = self.tmp / "cgroup"
        root.mkdir()
        if v2:
            self.write("cgroup.controllers", "cpu memory\n", root=root)
        for rel, text in files.items():
            self.write(rel, text, root=root)
        proc = self.write("proc-self-cgroup", f"0::{own}\n", root=self.tmp)
        for name, value in (("CGROUP_ROOT", root), ("PROC_SELF_CGROUP", proc)):
            patcher = mock.patch.object(install, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return root

    def measured(self, cpus=16, ram=64 * install.GIB):
        with mock.patch.object(install, "available_cpus", return_value=cpus), mock.patch.object(install, "ram_bytes", return_value=ram):
            return REAL_MEASURE()

    def test_container_limits_cap_cpu_and_ram(self):
        root = self.fake_cgroup({"cpu.max": "max 100000\n", "a/cpu.max": "250000 100000\n", "a/memory.max": "max\n",
                                 "a/b/cpu.max": "max 100000\n", "a/b/memory.max": f"{4 * install.GIB}\n"}, own="/a/b")
        self.assertEqual(install.cgroup_dirs(), [root / "a/b", root / "a", root])
        self.assertEqual(self.measured(), (2, 4))  # 2.5 CPUs rounded down; 4 GB below 64 GB of MemTotal

    def test_quota_below_one_cpu_counts_as_one(self):
        self.fake_cgroup({"cpu.max": "50000 100000\n"})
        self.assertEqual(self.measured()[0], 1)

    def test_unlimited_cgroup_keeps_the_machine_values(self):  # true negative
        self.fake_cgroup({"cpu.max": "max 100000\n", "memory.max": "max\n"})
        self.assertEqual(self.measured(), (16, 64))

    def test_limit_above_the_machine_does_not_raise_it(self):
        self.fake_cgroup({"cpu.max": "3200000 100000\n", "memory.max": f"{128 * install.GIB}\n"})
        self.assertEqual(self.measured(), (16, 64))

    def test_without_cgroup_v2_nothing_is_capped(self):
        self.fake_cgroup({"cpu.max": "100000 100000\n"}, v2=False)
        self.assertEqual(install.cgroup_dirs(), [])
        self.assertEqual(self.measured(), (16, 64))

    def test_garbage_and_path_escapes_are_ignored(self):  # false-positive traps
        root = self.fake_cgroup({"cpu.max": "abc def\n", "memory.max": "lots\n"}, own="/../../etc")
        self.assertEqual(install.cgroup_dirs(), [root])
        self.assertEqual(self.measured(), (16, 64))

    def test_memory_limit_alone_when_meminfo_is_unreadable(self):
        self.fake_cgroup({"memory.max": f"{8 * install.GIB}\n"})
        self.assertEqual(self.measured(ram=None), (16, 8))

    def test_affinity_mask_is_preferred_over_the_cpu_count(self):
        with mock.patch.object(install.os, "sched_getaffinity", create=True, return_value={0, 1, 2}), \
                mock.patch.object(install.os, "cpu_count", return_value=64):
            self.assertEqual(install.available_cpus(), 3)
        with mock.patch.object(install.os, "sched_getaffinity", create=True, side_effect=AttributeError), \
                mock.patch.object(install.os, "cpu_count", return_value=5):
            self.assertEqual(install.available_cpus(), 5)

    def test_caps_use_the_named_constants(self):
        self.assertEqual((install.DEFAULT_MAX_AGENTS, install.OS_RESERVE_GB, install.GB_PER_HEAVY_JOB), (20, 4, 2))
        self.assertFalse(hasattr(install, "MAX_AGENTS_CEILING") or hasattr(install, "GB_PER_AGENT"))
        with mock.patch.object(install, "GB_PER_HEAVY_JOB", 4), mock.patch.object(install, "DEFAULT_MAX_AGENTS", 6):
            self.assertEqual(install.machine_caps(8, 16), (6, 3))

    def test_agent_cap_never_depends_on_the_machine(self):  # the user's complaint: asked for 10, got 2
        for cores, ram in ((1, 1), (2, 4), (4, 8), (64, 512)):
            with self.subTest(cores=cores, ram=ram):
                self.assertEqual(install.machine_caps(cores, ram)[0], 20)
        self.measure.return_value = (2, 4)  # the small laptop that used to get 2 agents
        code, out = self.run_cli("--profile", "minimal")
        self.assertEqual((code, out["machine"]["max_agents"], out["machine"]["max_heavy_jobs"]), (0, 20, 1))
        self.assertEqual(json.loads((self.proj / ".claude/settings.json").read_text())["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "20")
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertIn("At most 20 subagents", md)
        self.assertIn("When the user asks for N agents, spawn all N in one message.", md)


class LocalTime(Base):
    """The user's rule: every time shown or written for people is local time with its UTC offset."""

    def freeze(self, moment: datetime.datetime) -> None:
        patcher = mock.patch.object(install, "local_now", return_value=moment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_positive_offset_project(self):
        self.freeze(PLUS7)  # 02:30 local on 2026-11-28 is 19:30 UTC on 2026-11-27
        code, out = self.run_cli("--profile", "minimal")
        backup = Path(out["backup"])
        self.assertEqual(backup.name, "20261128-023000+0700-claude-backup")
        manifest = json.loads((self.proj / ".claude/.claude-crew.json").read_text())
        self.assertEqual(manifest["installed_at"], "2026-11-28T02:30:00+07:00")
        self.assertEqual(manifest["machine"]["measured_at"], "2026-11-28")
        md = (self.proj / "CLAUDE.md").read_text()
        self.assertIn("(2026-11-28)", md)  # the rendered MEASURED_AT; the template's own examples carry other dates
        self.assertNotIn("(2026-11-27)", md)
        self.assertEqual(backup_record(backup)["created"], "2026-11-28T02:30:00+07:00")
        self.restore_cli(backup)
        self.assertEqual(backup_record(backup)["restores"][0]["at"], "2026-11-28T02:30:00+07:00")
        with zipfile.ZipFile(str(backup / "parked-1.zip")) as zf:
            self.assertEqual(zf.infolist()[0].date_time, (2026, 11, 28, 2, 30, 0))

    def test_negative_offset_global(self):
        self.freeze(MINUS5)  # 21:15 local on 2026-11-27 is 02:15 UTC on 2026-11-28
        code, out = self.run_cli("--profile", "minimal", scope="global")
        self.assertEqual(code, 0)
        self.assertEqual(Path(out["backup"]).name, "claude-crew-20261127-211500-0500")
        manifest = json.loads((self.home / ".claude/.claude-crew.json").read_text())
        self.assertEqual(manifest["installed_at"], "2026-11-27T21:15:00-05:00")
        self.assertEqual(manifest["machine"]["measured_at"], "2026-11-27")

    def test_backup_names_stay_unique_and_sort_by_time(self):
        self.freeze(PLUS7)
        _, first = self.run_cli("--profile", "minimal")
        _, second = self.run_cli("--max-agents", "3")  # same second: a numeric suffix keeps it unique
        self.freeze(PLUS7 + datetime.timedelta(seconds=1))
        _, third = self.run_cli("--max-agents", "4")
        names = [Path(o["backup"]).name for o in (first, second, third)]
        self.assertEqual(names[1], "20261128-023000+0700-claude-backup-2")
        self.assertEqual(len(set(names)), 3)
        self.assertEqual(sorted(names), names)

    def test_real_clock_is_local_and_carries_its_offset(self):
        self.assertIsNotNone(install.local_now().utcoffset())
        self.assertRegex(install.local_stamp(), r"^\d{8}-\d{6}[+-]\d{4}$")
        self.assertRegex(install.local_iso(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")


class PreviousChoices(Base):
    """Minor 9: the update flow in SETUP.md reads `previous`."""

    def test_previous_is_null_without_a_manifest_and_filled_with_one(self):
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertIsNone(out["previous"])
        self.run_cli("--profile", "full", "--categories", "agent-platform,product", "--agent-teams")
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        self.assertEqual(out["previous"], {"profile": "full", "categories": ["agent-platform", "product"], "agent_teams": True,
                                           "permissions": None})

    def test_minimal_probe_names_the_previous_full_profile(self):
        self.run_cli("--profile", "full", "--categories", "agent-platform")
        code, out = self.run_cli("--profile", "minimal", "--dry-run")
        note = next(n for n in out["notes"] if "remain; use --mode replace" in n)
        self.assertIn("from the previous full profile (profile minimal installs none)", note)
        self.assertNotIn("no longer selected", note)


class CatalogCheck(unittest.TestCase):
    """scripts/check-catalog.py on a small catalog built for each test."""

    @classmethod
    def setUpClass(cls):
        cls.check = load_script("check-catalog.py")

    def setUp(self) -> None:
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        skill = "---\nname: {n}\ndescription: {d}\n---\n# {n}\n{body}\n\n## Quality checklist\n- Checked.\n\n## Pitfalls\n- None.\n"
        self.skill = skill
        self.put("skills/operating-principles/SKILL.md", skill.format(n="operating-principles", d="Principles.", body=""))
        self.put("skills/orchestration/SKILL.md", skill.format(n="orchestration", d="Routing.", body="See [routing](routing.md)."))
        self.put("skills/orchestration/routing.md", "# Routing\n\n| Agent | Use for | Not for |\n|---|---|---|\n| demo-agent | Demos | Production |\n")
        self.put("skills/alpha/SKILL.md", skill.format(n="alpha", d="Does alpha.", body="Hand off to agent-crew:demo-agent or agent-crew:<name>."))
        std = self.check.STD
        self.put("agents/demo-agent.md", "---\nname: demo-agent\ndescription: Demo.\nmodel: sonnet\neffort: high\ntools: Read, Skill\n"
                 "skills:\n  - operating-principles\nmemory: project\n---\nDemo.\n\n## Reasoning\nThink.\n\n## Responsibilities\nDo.\n\n"
                 "## Skillset\n" + std[0] + "\n\n| Task | Skill |\n|---|---|\n| Alpha | `agent-crew:alpha` |\n| Route | `agent-crew:orchestration` |\n\n"
                 "## When invoked\n1. Read.\n2. Plan.\n3. Do.\n" + "\n".join(std[1:]) + "\n\n## Boundaries\nNone.\n\n## Output\nReport.\n\n"
                 "## Memory\nSave what the code does not show.\n")
        self.put("install/categories.json", json.dumps({"categories": [{"id": "demo", "title": "Demo", "summary": "Demo", "agents": ["demo-agent"]}],
                                                         "always_skills": ["operating-principles", "orchestration"]}))
        self.put("templates/CLAUDE.md", "<!-- claude-crew:begin (managed block) -->\nRules.\n<!-- claude-crew:end -->\n")
        self.put("SETUP.md", "# claude-crew: install guide for Claude Code\n")
        self.put("README.md", self.README)

    README = "# Readme\n\n| | |\n|---|---|\n| Agents | 1 in 1 category |\n| Skills | 3, including two |\n\n"

    def put_docs(self, readme_links: str) -> None:
        """One docs page with repeated and punctuated headings, a changelog, and README links set by the test."""
        self.put("docs/guide.md", "[Home](../README.md)\n\n# Guide\n\n## Café & `ccrew gpu`\n\n## Repeat\n\n## Repeat\n")
        self.put("CHANGELOG.md", "# Changelog\n")
        self.put("LICENSE", "MIT\n")
        self.put("README.md", self.README + readme_links)

    def put(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_check(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = self.check.main([str(self.root)])
        return code, buf.getvalue()

    def test_valid_catalog_passes(self):  # also: agent-crew:<name> and a real agent name are allowed
        code, text = self.run_check()
        self.assertIn("ISSUES: 0", text)
        self.assertIn("CONSISTENCY ISSUES: 0", text)
        self.assertEqual(code, 0)

    def test_the_marker_regression_is_caught(self):  # B1
        self.put("templates/CLAUDE.md", "<!-- agent-crew:begin (managed block) -->\nRules.\n<!-- agent-crew:end -->\n")
        code, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("agent-crew:begin names no agent or skill", text)
        self.assertIn("agent-crew:end names no agent or skill", text)

    def test_bare_unknown_and_odd_placeholder_prefixes_are_caught(self):
        self.put("skills/alpha/notes.md", "Use agent-crew: here, agent-crew:nope there, and agent-crew:<thing>.\n")
        code, text = self.run_check()
        self.assertEqual(code, 1)
        for bad in ("agent-crew: names", "agent-crew:nope names", "agent-crew:<thing> names"):
            self.assertIn(bad, text)

    def test_description_limit_is_250(self):
        for length, expected in ((250, 0), (251, 1)):
            with self.subTest(length=length):
                self.put("skills/alpha/SKILL.md", self.skill.format(n="alpha", d="x" * length, body=""))
                code, text = self.run_check()
                self.assertEqual(code, expected)
                if expected:
                    self.assertIn("description 251 chars > 250", text)

    def test_every_agent_needs_a_routing_row(self):
        self.put("skills/orchestration/routing.md", "# Routing\n\n| Agent | Use for | Not for |\n|---|---|---|\n")
        code, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("no row for agent demo-agent", text)

    def test_readme_counts_must_match(self):
        for readme, message in (("| Agents | 2 in 1 category |\n| Skills | 3, x |\n", "at-a-glance Agents says 2, 1 on disk"),
                                ("| Agents | 1 in 1 category |\n| Skills | 4, x |\n", "at-a-glance Skills says 4, 3 on disk"),
                                ("| Agents | 1 in 1 category |\n", 'no "| Skills | N ..." row')):
            with self.subTest(message=message):
                self.put("README.md", readme)
                code, text = self.run_check()
                self.assertEqual(code, 1)
                self.assertIn(message, text)

    def test_ignored_agent_field_fails(self):
        path = self.root / "agents/demo-agent.md"
        path.write_text(path.read_text().replace("memory: project\n", "memory: project\nhooks: x\n"))
        code, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("field hooks: is ignored", text)

    GOOD_LINKS = "[Guide](docs/guide.md#café--ccrew-gpu), [again](docs/guide.md#repeat-1), [log](CHANGELOG.md), [top](#readme)\n"

    def test_doc_links_anchors_and_ignored_targets_pass(self):
        ignored = ("`[span](nope.md)` [web](https://example.com/nope.md) [mail](mailto:a@example.com) [line](LICENSE#L1)\n"
                   "```\n[fence](nope.md#x)\n```\n~~~~\n[tilde](nope.md)\n```\n~~~~\n")
        self.put_docs(self.GOOD_LINKS + ignored)
        code, text = self.run_check()
        self.assertIn("doc_links=6", text)  # 4 good + LICENSE#L1 in the README, 1 in docs/guide.md
        self.assertIn("ISSUES: 0", text)
        self.assertEqual(code, 0)

    def test_broken_doc_links_and_anchors_are_caught(self):
        for link, message in (("docs/missing.md", "broken link docs/missing.md"),
                              ("docs/guide.md#nope", "broken anchor docs/guide.md#nope"),
                              ("docs/guide.md#repeat-2", "broken anchor docs/guide.md#repeat-2"),
                              ("#Readme", "broken anchor #Readme"),
                              ("../outside.md", "link ../outside.md leaves the repository")):
            with self.subTest(link=link):
                self.put_docs(self.GOOD_LINKS + f"[bad]({link})\n")
                code, text = self.run_check()
                self.assertEqual(code, 1)
                self.assertRegex(text, r"README\.md:9: " + re.escape(message))
                self.assertIn("ISSUES: 1", text)

    def test_readme_must_link_every_docs_page_and_the_changelog(self):
        for drop, message in (("[Guide](docs/guide.md#café--ccrew-gpu), [again](docs/guide.md#repeat-1), ", "does not link docs/guide.md"),
                              ("[log](CHANGELOG.md), ", "does not link CHANGELOG.md")):
            with self.subTest(message=message):
                self.put_docs(self.GOOD_LINKS.replace(drop, ""))
                guide = self.root / "docs/guide.md"  # a link from another page does not count
                guide.write_text("[log](../CHANGELOG.md) [index](../README.md)\n" + guide.read_text(encoding="utf-8"), encoding="utf-8")
                code, text = self.run_check()
                self.assertEqual(code, 1)
                self.assertIn(f"README.md: {message}", text)
                self.assertIn("ISSUES: 1", text)


class SetupDoc(unittest.TestCase):
    """SETUP.md is the install procedure Claude follows; these lines carry safety rules."""

    @classmethod
    def setUpClass(cls):
        cls.text = (REPO / "SETUP.md").read_text(encoding="utf-8")

    def test_clone_keeps_lf_and_lands_outside_the_project(self):  # M7, m6
        self.assertIn("git clone -c core.autocrlf=false --depth 1 --branch <ref> <repository> <folder>", self.text)
        self.assertIn("~/.cache/claude-crew/<YYYYMMDD>_<ref>", self.text)
        self.assertNotIn("<project root>/.cache/", self.text)

    def test_json_check_prints_nothing(self):  # M8
        self.assertIn("""python3 -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8-sig'))" <settings.json path>""", self.text)
        self.assertNotIn("json.tool", self.text)

    def test_ref_handling(self):  # m5
        self.assertIn("`refs/heads/` or `refs/tags/`", self.text)
        self.assertIn("git ls-remote", self.text)
        self.assertIn("git init <folder>", self.text)
        self.assertIn("git -C <folder> remote add origin <repository> && git -C <folder> fetch --depth 1 origin <sha> && git -C <folder> checkout FETCH_HEAD", self.text)

    def test_commit_is_confirmed_before_any_downloaded_code_runs(self):  # m6
        self.assertIn("git -C <folder> rev-parse HEAD", self.text)
        self.assertIn("not even the detect dry run", self.text)
        self.assertLess(self.text.index("rev-parse HEAD"), self.text.index("## 4. Detect"))

    def test_step_7_3_is_the_one_approved_edit_for_both_scopes(self):  # m7, m9
        self.assertIn("The one exception is the approved edit in step 7.3.", self.text)
        step = self.text[self.text.index("3. If the notes say"):self.text.index("## 8. Report")]
        self.assertIn("## Project context", step)
        self.assertIn("## Personal rules", step)
        self.assertIn("backup.zip", step)

    def test_title_uses_the_project_name(self):  # B1
        self.assertTrue(self.text.startswith("# claude-crew: install guide for Claude Code\n"))
        self.assertNotIn("agent-crew", self.text)

    def test_local_folder_without_git_is_confirmed_by_path(self):  # minor 8
        self.assertIn("git -C <folder> rev-parse --show-toplevel", self.text)
        self.assertIn("skip `rev-parse HEAD`, show the user the absolute folder path", self.text)
        self.assertIn('"Run the installer from this folder?"', self.text)

    def test_update_flow_and_choices(self):  # minor 9
        self.assertIn("show the user `previous`", self.text)
        self.assertIn("do not show its counts or notes", self.text)
        self.assertIn("Flag: `--no-agent-teams`", self.text)
        self.assertIn("Full needs at least one category: if the user picks none, say so and ask both questions again.", self.text)

    def test_download_date_is_local(self):  # time rule
        self.assertIn("today's date in the device's local time zone", self.text)

    def test_global_install_shapes_the_project_recommendation(self):  # 0.2.1
        scope = self.text[self.text.index("## 2. Scope"):self.text.index("## 3. Download")]
        self.assertIn("For Project, check whether a global install already exists", scope)
        self.assertIn("~/.claude/.claude-crew.json", scope)
        profile = self.text[self.text.index("## 5. Profile"):self.text.index("## 6. Preview")]
        self.assertIn("When the scope is Project and the global install from step 2 has profile `full`, put **Bare minimum** first", profile)
        self.assertIn("a global skill wins over a project skill of the same name", profile)
        self.assertIn("to add categories the global install lacks (recommend only those)", profile)
        self.assertIn("without a global install should get the agents (offer every category as usual)", profile)
        self.assertNotIn("put **Bare minimum** first", self.text[:self.text.index("## 5. Profile")])

    def test_report_asks_to_restart_running_sessions(self):  # 0.2.1
        report = self.text[self.text.index("## 8. Report"):self.text.index("## Rollback")]
        self.assertIn("to restart Claude Code sessions that are already running", report)
        self.assertIn("/add-dir", report)

    def test_permission_mode_question_defaults_to_ask(self):  # E1
        profile = self.text[self.text.index("## 5. Profile"):self.text.index("## 6. Preview")]
        self.assertIn("**Ask (Recommended)**", profile)
        self.assertLess(profile.index("**Ask (Recommended)**"), profile.index("**Strict**"))
        self.assertLess(profile.index("**Strict**"), profile.index("**Yolo**"))
        for flag in ("--permissions strict", "--permissions ask", "--permissions yolo"):
            self.assertIn(flag, profile)
        self.assertIn("never loosen it", profile)
        self.assertIn("ccrew.py doctor` exits 0", self.text)
        self.assertIn("2.1.295 or later", self.text)
        self.assertNotIn("Cooperative", self.text)

    def test_main_resolves_to_the_newest_release(self):  # E3
        self.assertIn("git ls-remote --tags --refs --sort=-v:refname <repository> 'v*'", self.text)
        self.assertIn("Never install the `main` branch itself", self.text)
        for flag in ("--auto-update auto", "--auto-update notify", "--auto-update off"):
            self.assertIn(flag, self.text)
        self.assertIn("put **Off** first and mark it Recommended for question 4", self.text)

    def test_exit_6_and_the_lock_are_explained(self):  # M5, m1
        self.assertIn("Exit code 6", self.text)
        self.assertIn("exit code 130", self.text)
        self.assertIn("with a `lock` field", self.text)
        self.assertIn("--restore <backup folder> --dry-run", self.text)


if __name__ == "__main__":
    unittest.main()
