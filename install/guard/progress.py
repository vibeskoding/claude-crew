#!/usr/bin/env python3
"""progress: a read-only roll-up of the project plan (milestones, programs, tasks) with git as a cross-check.

    progress.py [ID] [--dir DIR] [--plan PATH ...] [--json]

Plan discovery: Markdown files under plan/, plans/, .plan/, docs/plan/, docs/plans/ (two levels deep), plus
ROADMAP.md and PLAN.md at the project root. `--plan PATH` (a .md file or a folder, repeatable) replaces that search.
Symlinks are not followed, and nothing whose real path lies outside the project folder is read, `--plan` included
(a symlinked parent such as docs -> elsewhere is skipped with a note). Files over 2 MiB are skipped. Without --dir
the project folder is the top of the git repository you are in, else the current folder.

Work items are the rows of Markdown tables whose header has a Status column and whose first cell is a hierarchical
ID: letter-prefixed numbers joined by dots (M1, M1.P2, M1.P2.E3, M1.P2.E3.T4). The outer pipes of a table are
optional. A cell is read up to 800 characters. The hierarchy is the ID prefix; a
missing parent row is created from its children. Name column: the first of Name, Title, Item, Task, Story, Epic,
else the second column. Optional columns: Owner, Estimate, Due or Target, Done (a YYYY-MM-DD date). When an ID has
two rows, the one in the deeper file wins (then the later path).

Statuses (case-insensitive prefix, English and Indonesian): done (done, complete, closed, selesai), running (in
progress, running, wip, doing, partial, berjalan, sedang, proses), review (ready for review), blocked (blocked,
waiting, menunggu, tertahan; a lone check mark means done and a lone no-entry sign means blocked),
deferred (deferred, on hold, ditunda), todo (todo, planned, not started, belum), not counted (superseded, abandoned,
cancelled, dropped: the row and everything under it), anything else is unknown and listed.

Roll-up: progress of a node = done leaves / counted leaves under it. A row with no child rows is a leaf, so a
program row marked done with no task rows counts as done.

Git cross-check, from the default branch only (origin/HEAD, else main, master, trunk, develop): a commit subject
that cites a task ID as an exact upper-case token (or a range such as M1.P2.E3.T4-T6) marks that task landed.
Commits mark tasks, not milestones: only IDs at depth 2 or deeper (M1.P2) can land, so "draft the M3 plan" does not
finish M3. A subject under an odd number of `Revert "` prefixes undoes the next older citation of that task (a
revert of a revert cites it again), and a commit dated outside the years 1970-9999 lands its task without a date.
A task landed in git but not done in the plan counts as done and is listed as "plan out of date". Other branches
never mark anything done.

Pace: leaves landed per working day (Monday to Friday) over the last 14 calendar days, dated by the Done column,
else by the first commit that cites the leaf. Work is taken to go in plan order (ID order), so estimates
accumulate: a node's estimated finish, in working days from today in local time, is when the open leaves of
everything before it plus its own are done at the pace. A milestone finishes with its last open program, and a
finished node adds nothing and has no estimate. Blocked and deferred leaves stay in the queue. No estimate when no
leaf landed or fewer than 3 leaves landed in the window; the reason is printed.

In flight (git): commits not pushed, linked worktrees (paths relative to the main checkout; those outside
.cache/<YYYYMMDD>_worktrees/ are flagged), local branches not merged into the default branch.

Read-only: it writes nothing, fetches nothing, and runs git with --no-optional-locks. Names are printed with control
characters escaped.

Exit codes: 0 ok, 2 usage, 3 no plan found (with the expected layout).

Complexity: time O(P + L + N log N) and space O(P + L + N), where P is the size of the plan files, L the number of
commits read (one `git log` call, at most 200000 commits), and N the number of work items; each plan file is read
once, each commit subject is scanned once, and the roll-up is one pass up and one pass down the ID tree.

Standard library only; Python 3.8+.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

EXIT_OK, EXIT_USAGE, EXIT_NO_PLAN = 0, 2, 3
ASCII_GLYPHS = {"·": "-", "└": "`", "…": "..."}  # for a terminal that cannot show them
PLAN_DIRS = ("plan", "plans", ".plan", "docs/plan", "docs/plans")
PLAN_ROOT_FILES = ("ROADMAP.md", "PLAN.md")
PLAN_SUFFIXES = (".md", ".markdown")
MAX_PLAN_FILES = 200
MAX_PLAN_BYTES = 2 * 1024 * 1024
MAX_NAME = 200
MAX_CELL = MAX_NAME * 4       # characters of a cell that are looked at; the rest is dropped before any pattern runs
REVERT_PREFIX = 'Revert "'     # what `git revert` writes around the subject it undoes
MAX_STAMP = 253402214399      # 9999-12-31T23:59:59Z, the last second datetime can show
WINDOW_DAYS = 14              # calendar days the pace is measured over
MIN_POINTS = 3                # leaves that must have landed in the window for an estimate
LOG_LIMIT = 200000            # commits read from the default branch
RANGE_LIMIT = 500             # leaves a commit range such as T4-T6 may expand to
NAME_WIDTH = 48               # item names are cut to this width in the text table
LIST_LIMIT = 5                # entries per list in the text output
ROW_LIMIT = 12                # program rows shown under one milestone
NOTE_LIMIT = 10
GIT_TIMEOUT_S = 30
GIT = ("git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false",
       "-c", f"core.hooksPath={os.devnull}")
DEFAULT_BRANCHES = ("main", "master", "trunk", "develop")
WORKTREE_HOME = re.compile(r"^\.cache/[0-9]{8}_worktrees/[^/]+(/.*)?$")
LAYOUT_HINT = (
    "Expected: Markdown files under plan/, plans/, .plan/, docs/plan/ or docs/plans/ (two levels), or ROADMAP.md or\n"
    "PLAN.md at the project root, holding a table whose header has a Status column and whose first cell is an ID\n"
    "(M1, M1.P2, M1.P2.T3). For example plan/README.md:\n"
    "  | ID | Name | Owner | Status | Target |\n"
    "  |---|---|---|---|---|\n"
    "  | M1 | First release | team | Running | 2027-01-31 |\n"
    "  | M1.P1 | Core API | team | Done | |\n"
    "Pass --plan PATH to read plan files from another place.")

ID_RE = re.compile(r"[A-Za-z]+[0-9]{1,9}(?:\.[A-Za-z]+[0-9]{1,9})*")
SEGMENT_RE = re.compile(r"([A-Za-z]+)([0-9]+)")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CELL_SPLIT = re.compile(r"(?<!\\)\|")
SEPARATOR_CELL = re.compile(r":?-+:?")
LINK = re.compile(r"!?\[([^\[\]]*)\]\([^()]*\)")   # no pattern here may scan to the end of a cell from each opener
HTML = re.compile(r"<[^<>]*>")
COMMIT_TOKEN = re.compile(r"(?<![A-Za-z0-9_.])([A-Z]+[0-9]{1,9}(?:\.[A-Z]+[0-9]{1,9})*)(?:-([A-Z]+)([0-9]{1,9}))?"
                          r"(?![A-Za-z0-9_])(?!\.[A-Za-z0-9])")
AHEAD = re.compile(r"ahead ([0-9]+)")
NAME_HEADERS = ("name", "title", "item", "task", "story", "epic")

# (status, prefixes of the normalised text: lower case, runs of space, "_" and "-" as one space), tried in order
STATUS_WORDS = (
    ("skipped", ("supersede", "abandon", "cancel", "drop", "dibatalkan", "batal")),
    ("done", ("done", "complete", "closed", "selesai")),
    ("review", ("review", "in review", "ready for review")),
    ("running", ("in progress", "running", "wip", "doing", "partial", "berjalan", "sedang", "proses", "dalam proses")),
    ("blocked", ("block", "wait", "menunggu", "tertahan")),
    ("deferred", ("deferred", "on hold", "ditunda")),
    ("todo", ("todo", "to do", "planned", "not started", "belum")),
)
SYMBOL_STATUS = {"✅": "done", "⛔": "blocked"}  # used when the words say nothing
COUNTED = ("done", "running", "review", "blocked", "deferred", "todo", "unknown")


# ------------------------------------------------------------------------------------------------ small helpers

class UsageError(Exception):
    """A bad option or ID (exit 2)."""


class NoPlan(Exception):
    """No plan file, or no work item in it (exit 3)."""


def clean(text: object) -> str:
    """Text safe for a terminal: control and format characters escaped, so a name cannot forge report lines."""
    return "".join(ch if unicodedata.category(ch)[0] != "C" else ascii(ch)[1:-1] for ch in str(text))


def shorten(text: str, width: int) -> str:
    return text if len(text) <= width else text[:width - 1] + "…"


def run(argv: Sequence[str]) -> subprocess.CompletedProcess:
    """Run a command; a missing program or a timeout becomes return code 127 with the reason in stderr."""
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


# --------------------------------------------------------------------------------------------- plan file parsing

def cell_text(cell: str) -> str:
    """A table cell as plain text: links reduced to their text, emphasis, code marks and HTML tags removed."""
    text = HTML.sub(" ", LINK.sub(r"\1", cell[:MAX_CELL])).replace("`", "").replace("*", "").replace("~~", "")
    return " ".join(text.split())


def normalize_status(raw: str) -> str:
    """done, running, review, blocked, deferred, todo, skipped (not counted), or unknown."""
    plain = cell_text(raw)
    text = re.sub(r"[\s_\-]+", " ", re.sub(r"^[\W_]+", "", plain.lower()))
    for status, prefixes in STATUS_WORDS:
        if text.startswith(prefixes):
            return status
    return SYMBOL_STATUS.get(plain[:1], "unknown")


def split_row(line: str) -> List[str]:
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [c.strip().replace("\\|", "|") for c in CELL_SPLIT.split(body)]


def is_separator(cells: Sequence[str]) -> bool:
    return bool(cells) and all(SEPARATOR_CELL.fullmatch(c) for c in cells)


@dataclass
class Columns:
    status: int
    name: Optional[int] = None
    owner: Optional[int] = None
    estimate: Optional[int] = None
    due: Optional[int] = None
    done: Optional[int] = None


def column_map(header: Sequence[str]) -> Optional[Columns]:
    """Where each known column sits; None when the table has no Status column."""
    names = [cell_text(c).lower() for c in header]
    if "status" not in names:
        return None
    cols = Columns(status=names.index("status"))
    for index, name in enumerate(names):
        if index == 0:
            continue  # the first cell of a row is its ID
        if cols.name is None and name in NAME_HEADERS:
            cols.name = index
        elif cols.owner is None and name == "owner":
            cols.owner = index
        elif cols.estimate is None and name == "estimate":
            cols.estimate = index
        elif cols.due is None and name.startswith(("due", "target")):
            cols.due = index
        elif cols.done is None and (name == "done" or name.startswith("done ")):
            cols.done = index
    if cols.name is None and len(names) > 1 and cols.status != 1:
        cols.name = 1
    return cols


def cell_at(cells: Sequence[str], index: Optional[int]) -> str:
    """A cell as plain text, cut to MAX_NAME; empty when the column is absent or the row is short."""
    return cell_text(cells[index])[:MAX_NAME] if index is not None and index < len(cells) else ""


@dataclass
class Row:
    id: str
    name: str
    owner: str
    estimate: str
    due: str
    raw_status: str
    done: Optional[datetime.date]
    file: str
    line: int


def parse_date(text: str) -> Optional[datetime.date]:
    match = DATE_RE.search(text)
    try:
        return datetime.date.fromisoformat(match.group(0)) if match else None
    except ValueError:
        return None


def parse_rows(text: str, file: str) -> List[Row]:
    """Work-item rows of every table with a Status column; tables inside code fences are skipped. O(len(text))."""
    rows: List[Row] = []
    in_fence, pending, cols = False, None, None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence, pending, cols = not in_fence, None, None
            continue
        if in_fence:
            continue
        if "|" not in stripped:  # a table ends at the first line without a cell separator; outer pipes are optional
            pending, cols = None, None
            continue
        cells = split_row(stripped)
        if cols is None:
            if pending is not None and is_separator(cells):
                cols, pending = column_map(pending), None
            else:
                pending = cells
            continue
        item_id = cell_text(cells[0]).upper()
        if not ID_RE.fullmatch(item_id):
            continue
        rows.append(Row(item_id, cell_at(cells, cols.name) or item_id, cell_at(cells, cols.owner),
                        cell_at(cells, cols.estimate), cell_at(cells, cols.due), cell_at(cells, cols.status),
                        parse_date(cell_at(cells, cols.done)), file, number))
    return rows


def markdown_files(folder: Path, depth: int) -> List[Path]:
    """Markdown files in a folder and in its subfolders down to `depth` levels; symlinks are not followed."""
    found: List[Path] = []
    try:
        with os.scandir(folder) as scan:
            entries = sorted(scan, key=lambda e: e.name)
    except OSError:
        return found
    for entry in entries:
        if entry.is_symlink():
            continue
        if entry.is_file() and entry.name.lower().endswith(PLAN_SUFFIXES):
            found.append(Path(entry.path))
        elif entry.is_dir() and depth > 1:
            found.extend(markdown_files(Path(entry.path), depth - 1))
    return found


def inside(path: Path, root_real: str) -> bool:
    """Whether the path, with every symlink resolved, is the project folder or under it."""
    real = os.path.realpath(path)
    return real == root_real or real.startswith(root_real.rstrip(os.sep) + os.sep)


def discover_plans(root: Path, overrides: Sequence[str]) -> Tuple[List[Path], List[str]]:
    """The plan files to read, and notes about places skipped. Nothing outside the project folder is read, even
    through a symlinked parent. Raises UsageError for a --plan outside it, or neither a Markdown file nor a folder."""
    root_real = os.path.realpath(root)
    found: List[Path] = []
    notes: List[str] = []
    if overrides:
        for given in overrides:
            path = Path(given) if os.path.isabs(given) else root / given
            if not inside(path, root_real):
                raise UsageError(f"--plan {clean(given)}: outside the project folder")
            if path.is_dir():
                found.extend(markdown_files(path, 2))
            elif path.is_file() and path.name.lower().endswith(PLAN_SUFFIXES):
                found.append(path)
            else:
                raise UsageError(f"--plan {clean(given)}: not a Markdown file or a folder")
        return unique(found), notes
    for name in PLAN_DIRS + PLAN_ROOT_FILES:
        path = root / name
        if path.is_symlink() or not (path.is_dir() if name in PLAN_DIRS else path.is_file()):
            continue
        if not inside(path, root_real):
            notes.append(f"{name} is outside the project folder (a symlinked parent) and was skipped")
        elif name in PLAN_DIRS:
            found.extend(markdown_files(path, 2))
        else:
            found.append(path)
    return unique(found), notes


def unique(paths: Iterable[Path]) -> List[Path]:
    seen, out = set(), []
    for path in paths:
        key = os.path.realpath(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


# ----------------------------------------------------------------------------------------------------- the tree

@dataclass
class Node:
    id: str
    name: str = ""
    owner: str = ""
    estimate: str = ""
    due: str = ""
    raw_status: str = ""
    own_status: str = ""                       # the row's status ("" for a parent made from its children)
    done_date: Optional[datetime.date] = None
    file: str = ""
    line: int = 0
    explicit: bool = False
    parent: Optional[str] = None
    children: List[str] = field(default_factory=list)
    depth: int = 1
    excluded: bool = False                     # under a superseded row, or superseded itself
    landed: Optional[datetime.date] = None     # date of the first default-branch commit that cites it
    in_git: bool = False
    status: str = ""                           # own status of a leaf (done when landed), rolled-up for a parent
    counts: "collections.Counter[str]" = field(default_factory=collections.Counter)
    estimate_date: Optional[datetime.date] = None

    @property
    def leaves(self) -> int:
        return sum(self.counts.values())

    @property
    def done(self) -> int:
        return self.counts["done"]

    @property
    def percent(self) -> int:
        return 100 * self.done // self.leaves if self.leaves else 0


def sort_key(item_id: str) -> List[Tuple[str, int]]:
    return [(m.group(1), int(m.group(2))) for m in map(SEGMENT_RE.fullmatch, item_id.split("."))]


def load_nodes(rows: Iterable[Row]) -> Tuple[Dict[str, Node], List[str]]:
    """Nodes by ID, with parents made from their children and children sorted. Rows must come shallow file first."""
    nodes: Dict[str, Node] = {}
    notes: List[str] = []
    for row in rows:
        status = normalize_status(row.raw_status)
        old = nodes.get(row.id)
        if old is not None and old.own_status != status and len(notes) < NOTE_LIMIT:
            notes.append(f"{row.id} is in {old.file}:{old.line} and {row.file}:{row.line} with different statuses; "
                         "the second one is used")
        nodes[row.id] = Node(row.id, row.name, row.owner, row.estimate, row.due, row.raw_status, status, row.done,
                             row.file, row.line, explicit=True)
    for item_id in list(nodes):
        parts = item_id.split(".")
        for size in range(len(parts) - 1, 0, -1):
            parent = ".".join(parts[:size])
            if parent in nodes:
                break
            nodes[parent] = Node(parent, parent)
    for node in nodes.values():
        parts = node.id.split(".")
        node.depth = len(parts)
        node.parent = ".".join(parts[:-1]) or None
        if node.parent:
            nodes[node.parent].children.append(node.id)
    for node in nodes.values():
        node.children.sort(key=sort_key)
    return nodes, notes


def rollup(nodes: Dict[str, Node]) -> None:
    """Fill status and counts of every node: one pass down (exclusions) and one pass up (counts). O(N log N)."""
    order = sorted(nodes.values(), key=lambda n: n.depth)
    for node in order:
        parent = nodes[node.parent] if node.parent else None
        node.excluded = bool(parent and parent.excluded) or (node.explicit and node.own_status == "skipped")
    for node in reversed(order):
        if not node.children and not node.excluded:
            node.status = "done" if node.in_git else node.own_status
            node.counts = collections.Counter({node.status: 1})
        elif node.children:
            node.status = node_status(node.counts)
        if node.parent and not node.excluded:
            nodes[node.parent].counts.update(node.counts)


def node_status(counts: "collections.Counter[str]") -> str:
    total, done = sum(counts.values()), counts["done"]
    if total == 0:
        return ""
    if done == total:
        return "done"
    open_count = total - done
    if counts["running"] or 0 < counts["review"] < open_count:
        return "running"
    for status in ("review", "blocked"):
        if counts[status]:
            return status
    if done:
        return "running"
    for status in ("todo", "deferred"):
        if counts[status]:
            return status
    return "unknown"


# ---------------------------------------------------------------------------------------------------------- git

@dataclass
class GitInfo:
    available: bool = False
    reason: str = ""
    branch: str = ""            # the default branch
    ref: str = ""
    log: List[Tuple[int, str]] = field(default_factory=list)   # (committer timestamp, subject), newest first
    in_flight: Dict[str, Any] = field(default_factory=dict)


def git_run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return run(GIT + ("-C", str(root)) + args)


def find_default(root: Path) -> Tuple[str, str]:
    """(branch name, ref) of the default branch, or ("", "")."""
    head = git_run(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    names = [head.stdout.strip().partition("/")[2]] if head.returncode == 0 else []
    for name in [n for n in names if n] + list(DEFAULT_BRANCHES):
        for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"):
            if git_run(root, "rev-parse", "--verify", "--quiet", ref).returncode == 0:
                return name, ref
    return "", ""


def read_git(root: Path) -> GitInfo:
    """The default branch's history (one `git log`) and the in-flight facts. Never writes, never fetches."""
    info = GitInfo()
    if git_run(root, "rev-parse", "--git-dir").returncode != 0:
        info.reason = "not a git repository"
        return info
    info.branch, info.ref = find_default(root)
    if not info.ref:
        info.reason = f"no default branch found (looked for origin/HEAD, {', '.join(DEFAULT_BRANCHES)})"
        return info
    out = git_run(root, "log", info.ref, "--no-color", f"--max-count={LOG_LIMIT}", "--format=%ct%x1f%s")
    if out.returncode != 0:
        info.reason = f"git log failed: {clean(out.stderr.strip())[:200]}"
        return info
    for line in out.stdout.splitlines():
        stamp, _, subject = line.partition("\x1f")
        try:
            info.log.append((int(stamp), subject))
        except ValueError:
            continue
    info.available = True
    info.in_flight = in_flight(root, info)
    return info


def worktrees(root: Path) -> List[Dict[str, str]]:
    out, sep = git_run(root, "worktree", "list", "--porcelain", "-z"), "\0"
    if out.returncode != 0:  # git before 2.36 has no -z
        out, sep = git_run(root, "worktree", "list", "--porcelain"), "\n"
    blocks: List[Dict[str, str]] = []
    current: Dict[str, str] = {}
    for token in (out.stdout.split(sep) if out.returncode == 0 else []) + [""]:
        if token:
            key, _, value = token.partition(" ")
            current[key] = value
        elif current:
            blocks.append(current)
            current = {}
    return blocks


def in_flight(root: Path, info: GitInfo) -> Dict[str, Any]:
    """Unpushed commits, linked worktrees, and local branches not merged into the default branch."""
    tracking = git_run(root, "for-each-ref", "--format=%(refname:short)%09%(upstream:short)%09%(upstream:track)",
                       "refs/heads")
    default_ahead: Optional[int] = None
    default_upstream = ""
    other_ahead = 0
    for line in tracking.stdout.splitlines():
        name, _, rest = line.partition("\t")
        upstream, _, track = rest.partition("\t")
        ahead = int(AHEAD.search(track).group(1)) if AHEAD.search(track) else 0
        if name == info.branch:
            default_upstream = upstream
            default_ahead = ahead if upstream else None
        elif upstream:
            other_ahead += ahead
    unmerged = git_run(root, "for-each-ref", f"--no-merged={info.ref}", "--format=%(refname:short)", "refs/heads")
    blocks = worktrees(root)
    main_path = blocks[0].get("worktree", "") if blocks else ""
    linked = []
    for block in blocks[1:]:
        rel = Path(os.path.relpath(block.get("worktree", ""), main_path)).as_posix() if main_path else ""
        linked.append({"path": rel, "branch": block.get("branch", "").replace("refs/heads/", "", 1) or "(detached)",
                       "outside_cache": not WORKTREE_HOME.match(rel)})
    return {"default_upstream": default_upstream, "unpushed_default": default_ahead,
            "unpushed_other_branches": other_ahead, "worktrees": linked,
            "unmerged_branches": [b for b in unmerged.stdout.splitlines() if b]}


def cited_ids(subject: str) -> Iterable[str]:
    """Every ID a commit subject cites, with ranges such as M1.P2.E3.T4-T6 expanded (to RANGE_LIMIT leaves)."""
    for match in COMMIT_TOKEN.finditer(subject):
        first, letters, end = match.group(1), match.group(2), match.group(3)
        yield first
        prefix, _, last = first.rpartition(".")
        segment = SEGMENT_RE.fullmatch(last)
        if end and segment and segment.group(1) == letters:
            start = int(segment.group(2))
            for number in range(start + 1, min(int(end), start + RANGE_LIMIT) + 1):
                yield f"{prefix}.{letters}{number}" if prefix else f"{letters}{number}"


def commit_date(stamp: int) -> Optional[datetime.date]:
    """The local date of a commit timestamp, or None when it is outside what a date can hold (a forged commit)."""
    if not 0 <= stamp <= MAX_STAMP:
        return None
    try:
        return datetime.datetime.fromtimestamp(stamp).date()
    except (ValueError, OverflowError, OSError):
        return None


def strip_reverts(subject: str) -> Tuple[str, int]:
    """(the subject without its leading `Revert "` prefixes, how many there were). O(len(subject))."""
    position = count = 0
    while subject.startswith(REVERT_PREFIX, position):
        position += len(REVERT_PREFIX)
        count += 1
    return subject[position:], count


def mark_landed(nodes: Dict[str, Node], log: Sequence[Tuple[int, str]]) -> None:
    """Set landed and in_git on the tasks cited in the default branch's history. Commits mark tasks, not milestones:
    only items at depth 2 or deeper, so "draft the M3 plan" cannot finish M3. The log is walked newest first. A
    subject under an odd number of `Revert "` prefixes is a revert: each pending revert of an ID cancels the next
    older citation of it (an even number of prefixes, a revert of a revert, is a citation again). The last dated
    write is the first commit that still cites a task; a commit with an impossible date lands its task without a
    date, and never erases a date. O(total subject length)."""
    pending: "collections.Counter[str]" = collections.Counter()
    for stamp, subject in log:
        text, reverts = strip_reverts(subject)
        when = commit_date(stamp)
        for item_id in dict.fromkeys(cited_ids(text)):
            node = nodes.get(item_id)
            if node is None or node.children or node.depth < 2 or node.own_status == "skipped":
                continue
            if reverts % 2:
                pending[item_id] += 1
            elif pending[item_id]:
                pending[item_id] -= 1
            else:
                if when is not None or not node.in_git:
                    node.landed = when
                node.in_git = True


# ------------------------------------------------------------------------------------------------ pace and dates

def working_days(start: datetime.date, end: datetime.date) -> int:
    """Monday-to-Friday days from start to end, both included."""
    days = (end - start).days + 1
    return sum(1 for i in range(max(days, 0)) if (start + datetime.timedelta(days=i)).weekday() < 5)


def add_working_days(day: datetime.date, count: int) -> Optional[datetime.date]:
    """The date `count` working days after `day` (a weekend counts as the Friday before); None past year 9999. O(1)."""
    while day.weekday() > 4:
        day -= datetime.timedelta(days=1)
    weeks, rest = divmod(count, 5)
    try:
        day += datetime.timedelta(weeks=weeks)
        while rest:
            day += datetime.timedelta(days=1)
            rest -= 1 if day.weekday() < 5 else 0
    except OverflowError:
        return None
    return day


def landing_date(node: Node) -> Optional[datetime.date]:
    """The Done column's date when the plan says done, else the first citing commit's date."""
    return (node.done_date if node.own_status == "done" else None) or node.landed


def measure_pace(nodes: Dict[str, Node], today: datetime.date, git: GitInfo) -> Dict[str, Any]:
    start = today - datetime.timedelta(days=WINDOW_DAYS - 1)
    landed = 0
    for node in nodes.values():
        if not node.children and node.status == "done" and not node.excluded:
            when = landing_date(node)
            landed += when is not None and start <= when <= today
    days = working_days(start, today)
    sources = ["the Done column"] + ([f"commit subjects on {git.branch}"] if git.available else [])
    pace: Dict[str, Any] = {"window_days": WINDOW_DAYS, "working_days": days, "landed": landed,
                               "per_working_day": round(landed / days, 2) if landed else 0.0, "estimate": False,
                               "reason": "", "sources": sources}
    if landed == 0:
        pace["reason"] = f"no item landed in the last {WINDOW_DAYS} days"
    elif landed < MIN_POINTS:
        pace["reason"] = f"only {landed} of the {MIN_POINTS} items needed landed in the last {WINDOW_DAYS} days"
    else:
        pace["estimate"] = True
    return pace


def open_before_end(nodes: Dict[str, Node]) -> Dict[str, int]:
    """For each node, the open leaves (counted, not done) from the start of the plan through the last leaf under
    that node, in plan order. Plan order is ID order, which lists a node before its children and a subtree
    contiguously, so the last leaf seen under a node closes its subtree. O(N log N + N * depth)."""
    running, through = 0, {}
    for node in sorted(nodes.values(), key=lambda n: sort_key(n.id)):
        if node.children or node.excluded:
            continue
        running += node.status != "done"
        parts = node.id.split(".")
        for size in range(1, len(parts) + 1):
            through[".".join(parts[:size])] = running
    return through


def set_estimates(nodes: Dict[str, Node], pace: Dict[str, Any], today: datetime.date) -> None:
    """Cumulative in plan order: open leaves up to the end of a node, divided by the pace. A node with nothing open
    gets none. Rounded up to whole working days."""
    if not pace["estimate"]:
        return
    landed, days = int(pace["landed"]), int(pace["working_days"])
    through = open_before_end(nodes)
    for node in nodes.values():
        if node.leaves - node.done > 0:
            node.estimate_date = add_working_days(today, -(-through[node.id] * days // landed))


# ----------------------------------------------------------------------------------------------------- report

def item_dict(node: Node) -> Dict[str, Any]:
    return {"id": node.id, "name": node.name, "parent": node.parent, "children": node.children, "depth": node.depth,
            "owner": node.owner, "estimate": node.estimate, "due": node.due, "status": node.status,
            "plan_status": node.raw_status, "leaves": node.leaves, "done": node.done, "percent": node.percent,
            "counts": {k: v for k, v in node.counts.items() if v}, "counted": not node.excluded,
            "landed_in_git": node.in_git,
            "estimate_date": node.estimate_date.isoformat() if node.estimate_date else None,
            "file": node.file, "line": node.line, "explicit": node.explicit}


def in_subtree(item_id: str, focus: Optional[str]) -> bool:
    return focus is None or item_id == focus or item_id.startswith(focus + ".")


def with_notes(message: str, notes: Sequence[str]) -> str:
    """The message, followed by why plan sources were skipped, so an empty result explains itself."""
    return message + (f" ({'; '.join(clean(n) for n in notes[:NOTE_LIMIT])})" if notes else "")


def read_rows(root: Path, overrides: Sequence[str]) -> Tuple[List[Row], List[str], List[str]]:
    """(work-item rows, plan files that held some, notes). Shallow files come first, so the deeper file wins a
    duplicate ID. Raises NoPlan when there is no plan file or no row, UsageError for a bad --plan."""
    files, notes = discover_plans(root, overrides)
    if not files:
        raise NoPlan(with_notes(f"no plan files found under {clean(root)}", notes))
    files.sort(key=lambda p: (len(relative(p, root).split("/")), relative(p, root)))
    if len(files) > MAX_PLAN_FILES:
        notes.append(f"{len(files)} plan files found; only the first {MAX_PLAN_FILES} were read")
        files = files[:MAX_PLAN_FILES]
    rows: List[Row] = []
    used: List[str] = []
    for path in files:
        rel = relative(path, root)
        try:
            if path.stat().st_size > MAX_PLAN_BYTES:
                notes.append(f"{rel} is over {MAX_PLAN_BYTES // 1024 // 1024} MiB and was skipped")
                continue
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            notes.append(f"{rel} could not be read: {exc.strerror or exc}")
            continue
        found = parse_rows(text, rel)
        if found:
            used.append(rel)
        rows.extend(found)
    if not rows:
        raise NoPlan(with_notes(f"{plural(len(files), 'plan file')} found, but no table with a Status column and an "
                                "ID in its first cell", notes))
    return rows, used, notes


def focus_view(nodes: Dict[str, Node], scope: Node) -> Dict[str, Any]:
    """What `progress.py ID` lists: the children, and for children that are all leaves, the open ones."""
    kids = [nodes[c] for c in scope.children]
    return {"children": scope.children, "all_leaves": bool(kids) and not any(k.children for k in kids),
            "open": [k.id for k in kids if not k.children and not k.excluded and k.status != "done"],
            "done": sum(1 for k in kids if not k.children and k.status == "done")}


def totals_of(nodes: Dict[str, Node], scope: Optional[Node], not_counted: int) -> Dict[str, Any]:
    counts = scope.counts if scope is not None else sum((n.counts for n in nodes.values() if n.depth == 1),
                                                        collections.Counter())
    leaves = sum(counts.values())
    return {"leaves": leaves, "done": counts["done"], "percent": 100 * counts["done"] // leaves if leaves else 0,
            "counts": {k: v for k, v in counts.items() if v}, "not_counted": not_counted}


def build_report(root: Path, overrides: Sequence[str] = (), focus: Optional[str] = None,
                 now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """Everything the text and JSON outputs show. Raises UsageError for a bad --plan or an unknown ID, and NoPlan
    when no plan file or work item is found."""
    now = now or datetime.datetime.now()
    today = now.date()
    rows, used, notes = read_rows(root, overrides)
    nodes, load_notes = load_nodes(rows)
    notes.extend(load_notes)
    if focus is not None and focus not in nodes:
        known = ", ".join(sorted((n.id for n in nodes.values() if n.depth == 1), key=sort_key)[:LIST_LIMIT * 2])
        raise UsageError(f"unknown ID {clean(focus)}; top-level IDs: {known}")
    git = read_git(root)
    if git.available:
        mark_landed(nodes, git.log)
    else:
        notes.append(f"git cross-check skipped: {git.reason}")
    rollup(nodes)
    pace = measure_pace(nodes, today, git)
    set_estimates(nodes, pace, today)
    ordered = sorted(nodes.values(), key=lambda n: sort_key(n.id))
    scope = nodes[focus] if focus else None
    leaves = [n for n in ordered if not n.children and not n.excluded and in_subtree(n.id, focus)]
    not_counted = sum(1 for n in ordered if not n.children and n.excluded and in_subtree(n.id, focus))
    report: Dict[str, Any] = {
        "root": str(root), "generated": now.astimezone().isoformat(timespec="seconds"), "today": today.isoformat(),
        "focus": focus, "plan_files": used, "default_branch": git.branch or None,
        "git": {"available": git.available, "reason": git.reason},
        "totals": totals_of(nodes, scope, not_counted),
        "milestones": [n.id for n in ordered if n.depth == 1],
        "items": [item_dict(n) for n in ordered],
        "running": [n.id for n in leaves if n.status in ("running", "review")],
        "blocked": [n.id for n in leaves if n.status == "blocked"],
        "plan_out_of_date": [{"id": n.id, "name": n.name, "plan_status": n.raw_status,
                              "landed": n.landed.isoformat() if n.landed else None}
                             for n in leaves if n.in_git and n.own_status != "done"],
        "unknown_statuses": [{"id": n.id, "name": n.name, "status": n.raw_status, "file": n.file, "line": n.line}
                             for n in leaves if n.status == "unknown"],
        "pace": pace, "in_flight": git.in_flight, "notes": notes[:NOTE_LIMIT],
    }
    if scope is not None:
        report["focus_view"] = focus_view(nodes, scope)
    return report


# ------------------------------------------------------------------------------------------------------- text

def share(done: int, total: int) -> str:
    return f"{done}/{total} · {100 * done // total if total else 0}%"


def label(item: Dict[str, Any], owner: bool = False) -> str:
    name = clean(item["name"])
    text = f"{shorten(name, NAME_WIDTH - len(item['id']) - 3)} ({item['id']})" if name != item["id"] else name
    return f"{text} - {shorten(clean(item['owner']), 20)}" if owner and item["owner"] else text


def describe(item: Dict[str, Any]) -> str:
    return f"{label(item, owner=True)} [{clean(item['status'])}]"


def estimate_cell(item: Dict[str, Any]) -> str:
    parts = []
    if item["estimate_date"]:
        parts.append(f"est {item['estimate_date']}")
    if item["due"] and item["status"] != "done":
        parts.append(f"due {shorten(clean(item['due']), 12)}")
    return ", ".join(parts) or "-"


def table_row(item: Dict[str, Any], indent: str = "", owner: bool = False) -> Tuple[str, str, str, str]:
    return (indent + label(item, owner), share(item["done"], item["leaves"]), clean(item["status"]) or "-",
            estimate_cell(item))


def program_rows(by_id: Dict[str, Dict[str, Any]], milestone: Dict[str, Any]) -> List[Tuple[str, str, str, str]]:
    kids = [by_id[c] for c in milestone["children"] if by_id[c]["leaves"]]
    hidden_done = 0
    if len(kids) > ROW_LIMIT:
        open_kids = [k for k in kids if k["status"] != "done"]
        hidden_done = len(kids) - len(open_kids)
        kids = open_kids
    rows = [table_row(k, "  └ ") for k in kids[:ROW_LIMIT]]
    if hidden_done:
        rows.append((f"  └ {plural(hidden_done, 'finished program')} not shown", "", "", ""))
    if len(kids) > ROW_LIMIT:
        rows.append((f"  └ {len(kids) - ROW_LIMIT} more: ccrew progress {milestone['id']}", "", "", ""))
    return rows


def default_rows(report: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]) -> List[Tuple[str, str, str, str]]:
    roots = [by_id[i] for i in report["milestones"] if by_id[i]["leaves"]]
    finished = [r for r in roots if r["status"] == "done"]
    rows: List[Tuple[str, str, str, str]] = []
    if finished:
        total = sum(r["leaves"] for r in finished)
        ids = ", ".join(str(r["id"]) for r in finished[:LIST_LIMIT]) + (", ..." if len(finished) > LIST_LIMIT else "")
        rows.append((f"{plural(len(finished), 'finished milestone')} ({ids})", share(total, total), "done", "-"))
    for root in (r for r in roots if r["status"] != "done"):
        rows.append(table_row(root))
        if root["done"] or set(root["counts"]) & {"running", "review", "blocked"}:
            rows.extend(program_rows(by_id, root))
    return rows


def focus_rows(report: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]) -> List[Tuple[str, str, str, str]]:
    focus = by_id[str(report["focus"])]
    view = report.get("focus_view") or {}
    if not focus["children"]:
        return [table_row(focus, owner=True)]
    if view["all_leaves"]:
        return [table_row(by_id[i], owner=True) for i in view["open"]]
    return [table_row(by_id[c]) for c in focus["children"] if by_id[c]["leaves"]]


def format_table(rows: List[Tuple[str, str, str, str]]) -> List[str]:
    header = ("Item", "Progress", "Status", "Estimate")
    widths = [max(len(r[i]) for r in [header] + rows) for i in range(4)]
    lines = []
    for row in [header] + rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
        if row is header:
            lines.append("  ".join("-" * w for w in widths))
    return lines


def bullets(title: str, entries: List[str]) -> List[str]:
    if not entries:
        return []
    shown = entries[:LIST_LIMIT] + ([f"... and {len(entries) - LIST_LIMIT} more"] if len(entries) > LIST_LIMIT else [])
    return [title] + [f"  {entry}" for entry in shown]


def flight_lines(report: Dict[str, Any]) -> List[str]:
    git = report["git"]
    if not git["available"]:
        return []
    flight = report["in_flight"]
    branch = clean(report["default_branch"])
    ahead = flight["unpushed_default"]
    if ahead is None:
        push = f"{branch}: no upstream configured, so unpushed commits are unknown"
    elif ahead:
        push = f"{branch}: {plural(ahead, 'commit')} not pushed to {clean(flight['default_upstream'])}"
    else:
        push = f"{branch}: pushed"
    entries = [push]
    if flight["unpushed_other_branches"]:
        entries.append(f"other branches: {plural(flight['unpushed_other_branches'], 'commit')} not pushed")
    wts = flight["worktrees"]
    if wts:
        shown = [f"{clean(w['path'])} [{clean(w['branch'])}]" + (" (outside .cache/<YYYYMMDD>_worktrees/)"
                                                                if w["outside_cache"] else "") for w in wts]
        entries.append(f"{plural(len(wts), 'linked worktree')}: " + "; ".join(shown[:LIST_LIMIT])
                       + (f"; ... and {len(shown) - LIST_LIMIT} more" if len(shown) > LIST_LIMIT else ""))
    unmerged = flight["unmerged_branches"]
    if unmerged:
        entries.append(f"{plural(len(unmerged), 'local branch')} not merged into {branch}: "
                       + ", ".join(clean(b) for b in unmerged[:LIST_LIMIT])
                       + (f", ... and {len(unmerged) - LIST_LIMIT} more" if len(unmerged) > LIST_LIMIT else ""))
    return ["In flight"] + [f"  {e}" for e in entries]


def basis_line(report: Dict[str, Any]) -> str:
    pace = report["pace"]
    where = clean(" and ".join(pace["sources"]))
    if pace["estimate"]:
        return (f"Estimate basis: {plural(pace['landed'], 'item')} landed in the last {pace['window_days']} days "
                f"({pace['working_days']} working days) = {pace['per_working_day']} per working day, from {where}; "
                "estimates add up in plan order: a row finishes when everything before it and itself are done at this "
                "pace; blocked and deferred items stay in the queue.")
    return f"Estimate basis: none, {pace['reason']} (from {where})."


def render_text(report: Dict[str, Any]) -> str:
    by_id = {str(i["id"]): i for i in report["items"]}
    totals = report["totals"]
    focus = report["focus"]
    head = f"{label(by_id[str(focus)])}: " if focus else "Plan: "
    counts = totals["counts"]
    tail = ", ".join(f"{counts[k]} {k}" for k in COUNTED if counts.get(k) and k != "done")
    lines = [f"{head}{totals['done']} of {totals['leaves']} items done ({totals['percent']}%)"
             + (f"; {tail}" if tail else "")
             + (f"; {totals['not_counted']} not counted (superseded)" if totals["not_counted"] else "")]
    rows = focus_rows(report, by_id) if focus else default_rows(report, by_id)
    lines += [""] + format_table(rows)
    view = report.get("focus_view")
    if view and view["all_leaves"] and view["done"]:
        lines.append(f"{plural(view['done'], 'finished item')} not shown.")
    sections = [bullets("Running", [describe(by_id[i]) for i in report["running"]]),
                bullets("Blocked", [describe(by_id[i]) for i in report["blocked"]]),
                flight_lines(report),
                bullets("Plan out of date (landed on the default branch, not done in the plan)",
                        [f"{shorten(clean(o['name']), NAME_WIDTH)} ({o['id']}): plan says "
                         f"{clean(o['plan_status']) or 'nothing'}, "
                         f"{'landed ' + o['landed'] if o['landed'] else 'landed on an unknown date'}"
                         for o in report["plan_out_of_date"]]),
                bullets("Unknown statuses",
                        [f"{shorten(clean(u['name']), NAME_WIDTH)} ({u['id']}): \"{clean(u['status'])}\" "
                         f"({clean(u['file'])}:{u['line']})" for u in report["unknown_statuses"]])]
    for section in sections:
        if section:
            lines += [""] + section
    lines += ["", basis_line(report)]
    lines += [f"Note: {clean(n)}" for n in report["notes"]]
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------------- main

def parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="progress", description="Read-only roll-up of the project plan with a git "
                                "cross-check: milestones, programs, progress bars, estimates, what is in flight.")
    p.add_argument("id", nargs="?", help="a plan ID such as M1 or M1.P2: show that node's children")
    p.add_argument("--dir", default=None,
                   help="the project folder (default: the top of the git repository you are in, else here)")
    p.add_argument("--plan", action="append", default=[], metavar="PATH",
                   help="a Markdown file or folder to read instead of the usual plan locations (repeatable)")
    p.add_argument("--json", action="store_true", help="print the data as JSON")
    return p.parse_args(argv)


def default_root() -> Path:
    """The top of the git work tree the current folder is in, else the current folder."""
    here = Path(os.getcwd()).resolve()
    top = git_run(here, "rev-parse", "--show-toplevel")
    return Path(top.stdout.strip()).resolve() if top.returncode == 0 and top.stdout.strip() else here


def main(argv: Optional[Sequence[str]] = None, now: Optional[datetime.datetime] = None) -> int:
    try:
        args = parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code == 0 else EXIT_USAGE
    root = default_root() if args.dir is None else Path(os.path.expanduser(args.dir)).resolve()
    if not root.is_dir():
        print(f"progress.py: {clean(args.dir)} is not a folder.", file=sys.stderr)
        return EXIT_USAGE
    focus = args.id.strip().upper() if args.id else None
    if focus is not None and not ID_RE.fullmatch(focus):
        print(f"progress.py: {clean(args.id)} is not an ID such as M1 or M1.P2.", file=sys.stderr)
        return EXIT_USAGE
    try:
        report = build_report(root, args.plan, focus, now)
    except UsageError as exc:
        print(f"progress.py: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except NoPlan as exc:
        print(f"progress.py: {exc}.\n{LAYOUT_HINT}", file=sys.stderr)
        return EXIT_NO_PLAN
    text = json.dumps(report, indent=1) if args.json else render_text(report)
    try:
        print(text)
    except UnicodeEncodeError:  # a terminal without these glyphs
        print(text.translate(str.maketrans(ASCII_GLYPHS)).encode("ascii", "replace").decode("ascii"))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
