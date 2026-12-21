#!/usr/bin/env python3
"""cleanup: find and remove what builds, tests, agents, and containers leave behind. Dry run by default.

    cleanup.py [--dir DIR] [--only SECTION,...] [--trash [--include-secrets]] [--apply] [--json]
               [--keep-days N] [--keep-tags N] [--go-cache-limit GIB]
               [--deps] [--unused-images] [--remove-volume NAME ...] [--context NAME ...]

Sections, all by default (`--only` picks some):
  worktrees  this project's git worktrees: removes one whose branch is merged into the default branch (or has its
             tree: a squash merge), that is clean (no changes, no ignored files except build output), unlocked,
             not in use, inside the project, and untouched for a day, with its branch; prunes entries whose
             folder is gone (and their merged branches); flags worktrees outside .cache/<YYYYMMDD>_worktrees/.
  branches   local branches merged into the default branch. Never the default branch, a protected name (main,
             master, develop, release/*, ...), a checked-out branch, or a remote branch.
  build      build output and tool caches inside the project: __pycache__, .pytest_cache, .mypy_cache,
             .ruff_cache, *.egg-info, .next, .turbo, coverage files, Go test binaries; dist/, build/, target/,
             coverage/ and Go binaries only when git ignores them. Never a tracked file, a nested repository, or a
             path behind a symlink. --deps adds virtual environments and node_modules.
  cache      the project's .cache/ (scratch by convention). Kept in place: entries named by a project file
             (tracked or untracked, CLAUDE.md, CLAUDE.local.md, .claude/ instructions), listed in .cache/KEEP (one
             glob per line), in use by a process, holding a worktree, named like a credential or backup, or holding
             such a file, a mount point, or a git clone (a repository with a remote, read from its config file;
             no git runs inside it). Of the rest, entries untouched for
             --keep-days are removed, and entries untouched for a day whose name is not <YYYYMMDD>_<topic> are
             renamed into that layout.
  lang       machine-wide language caches: `go clean -cache -testcache` above --go-cache-limit when no Go build
             runs (`go clean -modcache` with --deps), golangci-lint, uv (`uv cache prune`), pip, and pnpm
             (`pnpm store prune`). Each tool runs from the filesystem root, so no project config can point it at
             another folder; its cache folder is printed, and passed explicitly where the tool takes one (uv,
             pip, pnpm).
  docker     local Docker engines (unix or npipe sockets; contexts on one endpoint counted once; a remote engine
             only when named with --context): dangling images; tags of a repository older than its newest
             --keep-tags and than a day, that no container uses and no project file pins; exited testcontainers;
             anonymous volumes no container uses; compose networks no container uses; build cache unused for
             24 h. Named volumes may hold data and are only listed, unless named with --remove-volume. Other
             unused images are listed; --unused-images removes those created over --keep-days ago.
  trash      only with --trash (never part of the default run): every entry of the project's trash/, removed for
             good; offered once when `ccrew delete permanent` is switched on. --trash alone runs only this section.
             Only in a project. Kept, with the reason: an entry that is a symlink, holds a mount point (at any depth;
             a mount made after the plan is never entered either), or holds a credential-named file (.env*, *.pem,
             *.key, id_rsa, credentials*, *.kdbx ...); --include-secrets removes the credential ones. It is only ever
             run by you, after the dry run: nothing in claude-crew starts it.

The project sections refuse the filesystem root and the home folder (or a folder above it), and skip build and
cache in a folder that is no project (no git repository and no project file). Removal is final: only regenerable
output and unclaimed scratch qualify, so nothing goes to trash. Paths are reached again right before acting, one
folder at a time without following symlinks; worktree and branch removals check the merge again first. Git runs
without optional locks, with fsmonitor and the repository's own filter drivers turned off. A dry run changes
nothing.

Exit codes: 0 ok, 2 usage (or an unsafe folder), 5 an action failed (the others still ran).

Complexity: time O(F + C + D) and space O(F + C + D), where F is the number of files under the project outside
pruned folders, C the number of files under .cache/, and D the number of Docker objects; each tree is walked once
per check (capped at WALK_LIMIT entries per item), and git and docker are called a bounded number of times per
section, plus a few calls per removed object.

Standard library only; Python 3.8+ (3.11+ for folder-descriptor removal; older versions check paths instead).
"""
from __future__ import annotations

import argparse
import bisect
import datetime
import errno
import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

EXIT_OK, EXIT_USAGE, EXIT_FAILED = 0, 2, 5
SECTIONS = ("worktrees", "branches", "build", "cache", "lang", "docker")
PROJECT_SECTIONS = ("worktrees", "branches", "build", "cache", "trash")
TRASH = "trash"               # the section --trash adds, and the project folder it empties
DAY_S = 86400
KEEP_DAYS = 7                 # a .cache entry untouched this long is stale scratch
SETTLE_S = DAY_S              # a .cache entry or worktree untouched this long may be renamed or removed
KEEP_TAGS = 2                 # newest tags of an image repository that always stay
IMAGE_MIN_AGE_S = DAY_S       # a superseded image younger than this stays: a build or rollback may still use it
GO_CACHE_LIMIT_GIB = 5.0
BUILDER_KEEP = "24h"          # build cache used within this window stays
WALK_LIMIT = 1_000_000        # entries walked per item; beyond it the item is kept as too large to inspect
REPOS_MAX = 20                # git clones inspected per .cache entry; more and the entry is kept
CORPUS_FILE_MAX = 2 * 1024 * 1024
CORPUS_FILES_MAX = 5000
SHOW_UNUSED_IMAGES = 30       # unused images listed one by one in the text report
GROUP_MIN = 5                 # longer runs of alike items print as one line (JSON keeps every item)
CMD_TIMEOUT_S = 120
LONG_TIMEOUT_S = 1800         # go clean -cache on a large cache, builder prune
DOCKER_TIMEOUT_S = 60
GIB = 1024 ** 3
NEUTRAL_CWD = os.path.abspath(os.sep)  # language tools run here: no project config can redirect them

DATED = re.compile(r"^\d{8}_[A-Za-z0-9][A-Za-z0-9._-]*$")
WORKTREES_DIR = re.compile(r"^\d{8}_worktrees$")
SENSITIVE = re.compile(r"(?i)(pass|secret|token|credential|\.env|\.pem$|\.key$|\.p12$|\.pfx$|\.kdbx$|id_rsa|"
                       r"id_ed25519|kubeconfig|netrc|backup|\.bak$|\.dump$|\.bundle$|snapshot)")
STRONG_SECRET = re.compile(r"(?i)^(id_(rsa|dsa|ecdsa|ed25519)|\.pgpass|\.netrc|credentials(\.json)?|"
                           r".+\.(pem|key|p12|pfx|kdbx|jks|keystore|dump|bak)|"
                           r"\.env(\.(?!example$|sample$|template$|dist$)[^.]+)?)$")
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis", ".tox", ".nox", "htmlcov",
              ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".angular"}
CACHE_FILES = re.compile(r"^(\.coverage(\..+)?|coverage.*\.out|cover\.out|.+\.coverprofile|.+\.tsbuildinfo|.+\.py[co])$")
GENERIC_DIRS = {"dist", "build", "out", "target", "coverage", "storybook-static", "playwright-report", "test-results",
                "blob-report"}
DEPENDENCY_DIRS = {"node_modules", ".venv", "venv"}
PRUNE_NAMES = {".git", "node_modules"}
PRUNE_ROOT = (".git", ".cache", "trash", ".claude/worktrees")
PROJECT_MARKERS = (".git", "CLAUDE.md", "CLAUDE.local.md", ".claude/settings.json", ".claude/settings.local.json",
                   "pyproject.toml", "setup.py", "package.json", "go.mod", "Cargo.toml", "pom.xml", "build.gradle",
                   "build.gradle.kts", "Makefile", "compose.yaml", "docker-compose.yml")
PROTECTED_BRANCH = re.compile(r"^(main|master|develop|development|dev|trunk|stage|staging|prod|production|"
                              r"release[/-].*|hotfix[/-].*|local/.*)$")
BINARY_MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce",
                b"\xca\xfe\xba\xbe", b"MZ")
INSTRUCTION_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/settings.json", ".claude/settings.local.json")
INSTRUCTION_DIRS = (".claude/skills", ".claude/commands", ".claude/agents", ".claude/rules", ".claude/hooks")
GO_BUSY = re.compile(r"(^|/)go (build|test|run|vet|install|generate)\b|/pkg/tool/\S+/(compile|link|asm|vet)\b|"
                     r"golangci-lint (run|cache)")
UV_BUSY = re.compile(r"(^|/)uv (sync|pip|run|add|remove|lock|tool|venv)\b")
PNPM_BUSY = re.compile(r"(^|/)pnpm (install|i|add|update|up|remove|rm)\b")
DOCKER_BUILD_BUSY = re.compile(r"(^|/)docker(-compose)? (build|buildx|image build|compose (\S+ )*build)\b|"
                               r"(^|/)buildctl\b")
LOCAL_ENDPOINT = ("unix://", "npipe://")
GIT = ("git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false",
       "-c", f"core.hooksPath={os.devnull}")
FILTER_KEY = re.compile(r"(?i)^filter\..+\.(clean|smudge|process)$")
REMOTE_OR_INCLUDE = re.compile(r"(?im)^\s*\[\s*(remote|include|includeif)\b")
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
FD_SAFE = (sys.version_info >= (3, 11) and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
           and all(fn in os.supports_dir_fd for fn in (os.open, os.stat, os.unlink, os.rename, os.mkdir, os.utime, os.rmdir))
           and os.listdir in os.supports_fd)

Check = Callable[[], Optional[str]]


class CleanupError(Exception):
    pass


@dataclass
class Item:
    section: str
    action: str                      # remove, move, run, keep, report
    target: str                      # a path relative to the project, a ref, or a name
    reason: str
    size: int = 0                    # bytes the action frees (an estimate for images and caches)
    path: Optional[str] = None       # remove and move: absolute path
    dest: Optional[str] = None       # move: absolute destination
    commands: List[List[str]] = field(default_factory=list)  # run: argv lists, in order
    cwd: Optional[str] = None        # where the commands run
    timeout: int = CMD_TIMEOUT_S
    verify: Optional[Check] = field(default=None, repr=False, compare=False)  # run right before acting
    status: str = "planned"          # planned, done, gone, failed
    message: str = ""

    @property
    def acts(self) -> bool:
        return self.action in ("remove", "move", "run")


@dataclass
class Options:
    apply: bool = False
    sections: Tuple[str, ...] = SECTIONS
    keep_days: int = KEEP_DAYS
    keep_tags: int = KEEP_TAGS
    go_cache_limit: float = GO_CACHE_LIMIT_GIB
    deps: bool = False
    unused_images: bool = False
    remove_volumes: Tuple[str, ...] = ()
    contexts: Tuple[str, ...] = ()
    trash_secrets: bool = False      # --include-secrets: trash/ entries holding a credential-named file go too


@dataclass
class TreeInfo:
    size: int = 0                    # bytes on disk
    newest: float = 0.0              # newest mtime of the item or anything under it
    count: int = 0                   # entries under it
    truncated: bool = False          # the walk stopped at the limit
    secret: Optional[str] = None     # the first file named like a credential
    repos: List[Path] = field(default_factory=list)  # every folder holding a .git entry
    mount: Optional[Path] = None     # the first folder on another file system (a mount point)


# ------------------------------------------------------------------------------------------------ small helpers

def run(argv: Sequence[str], cwd: Optional[str] = None, timeout: int = CMD_TIMEOUT_S,
        stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    """Run a command; a missing program or a timeout becomes return code 127 with the reason in stderr."""
    try:
        return subprocess.run(list(argv), cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8",
                              errors="surrogateescape", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def human_size(size: float) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB"


def clean(text: object) -> str:
    """Text safe for a terminal: control and format characters escaped, so a name cannot forge report lines."""
    return "".join(ch if unicodedata.category(ch)[0] != "C" else ascii(ch)[1:-1] for ch in str(text))


def listing(path) -> List[os.DirEntry]:
    """A folder's entries, sorted by name, with the scandir handle closed."""
    with os.scandir(path) as entries:
        return sorted(entries, key=lambda e: e.name)


def disk_bytes(st: os.stat_result) -> int:
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def tree_info(path: Path, limit: int = WALK_LIMIT) -> TreeInfo:
    """Size, newest mtime, and what may hold work under a file or folder, never following symlinks. O(n log n)."""
    st = os.lstat(path)
    info = TreeInfo(disk_bytes(st), st.st_mtime)
    if not stat.S_ISDIR(st.st_mode):
        return info
    stack = [str(path)]
    while stack:
        folder = stack.pop()
        try:
            entries = listing(folder)
        except OSError:
            continue
        if any(e.name == ".git" for e in entries):
            info.repos.append(Path(folder))
        for entry in entries:
            info.count += 1
            if info.count > limit:
                info.truncated = True
                return info
            try:
                est = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            info.size += disk_bytes(est)
            info.newest = max(info.newest, est.st_mtime)
            if stat.S_ISDIR(est.st_mode):
                if est.st_dev != st.st_dev:
                    info.mount = info.mount or Path(entry.path)
                    continue  # another file system: never counted, never descended into
                stack.append(entry.path)
            elif info.secret is None and STRONG_SECRET.match(entry.name):
                info.secret = entry.name
    return info


def dir_size(path: Optional[Path]) -> int:
    """Bytes on disk of a large folder: `du` when present (much faster on caches of a million files)."""
    if not path or not path.is_dir():
        return 0
    if shutil.which("du"):
        out = run(["du", "-sk", str(path)], timeout=LONG_TIMEOUT_S)
        if out.returncode == 0 and out.stdout.split():
            try:
                return int(out.stdout.split()[0]) * 1024
            except ValueError:
                pass
    return tree_info(path).size


def is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def is_binary_executable(path: Path) -> bool:
    try:
        if not os.access(path, os.X_OK):
            return False
        with open(path, "rb") as handle:
            head = handle.read(4)
    except OSError:
        return False
    return any(head.startswith(magic) for magic in BINARY_MAGIC)


def regenerable(name: str) -> bool:
    """A file or folder name that a build, a test run, or a package install recreates."""
    return (name in CACHE_DIRS or name in GENERIC_DIRS or name in DEPENDENCY_DIRS or name.endswith(".egg-info")
            or bool(CACHE_FILES.match(name)))


def local_day(timestamp: float) -> str:
    return datetime.datetime.fromtimestamp(timestamp).strftime("%Y%m%d")


def slug(name: str) -> str:
    text = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip(".-_")
    return text[:60] or "misc"


def local_config_keys(repo: Path) -> Optional[List[str]]:
    """Keys of a repository's own config (local and worktree scope, includes and includeIf resolved in the
    repository's context), or None when git cannot read it. Reading config runs nothing."""
    out = run(GIT + ("-C", str(repo), "config", "--includes", "--show-scope", "--name-only", "--list"), timeout=30)
    if out.returncode != 0:
        return None
    pairs = (line.partition("\t") for line in out.stdout.splitlines())
    return [key for scope, _, key in pairs if scope in ("local", "worktree")]


def filter_overrides(keys: Optional[Iterable[str]]) -> Optional[Tuple[str, ...]]:
    """`-c` pairs that disarm the filter drivers among a repository's own config keys: `git status` and `git
    worktree remove` may run a clean filter, and a repository's config is not trusted. clean and smudge become
    `cat`, process becomes `false` (git then fails, and the item is kept). None when that cannot be done: the
    config is unreadable (or git is older than 2.26), or a driver name holds `=`, which `-c` would split."""
    if keys is None:
        return None
    pairs: List[str] = []
    for key in sorted(k for k in keys if FILTER_KEY.match(k)):
        if "=" in key:
            return None
        pairs += ["-c", f"{key}={'false' if key.lower().endswith('.process') else 'cat'}"]
    return tuple(pairs)


def repo_git(repo: Path) -> Optional[Tuple[str, ...]]:
    """The git prefix for one repository or worktree (safe options, its own filter drivers disarmed), or None
    when its drivers cannot be disarmed."""
    overrides = filter_overrides(local_config_keys(repo))
    return None if overrides is None else GIT + overrides + ("-C", str(repo))


# --------------------------------------------------------------------------------------------------- processes

class Processes:
    """This user's other processes: working folders and open files (Linux /proc), and command lines (ps)."""

    def __init__(self) -> None:
        self._paths: Optional[List[Tuple[str, int]]] = None
        self._commands: Optional[List[Tuple[int, str]]] = None
        self.available = Path("/proc/self/fd").is_dir()

    def _load_paths(self) -> List[Tuple[str, int]]:
        if self._paths is not None:
            return self._paths
        found: List[Tuple[str, int]] = []
        if self.available:
            me, uid = os.getpid(), os.getuid()
            for entry in listing("/proc"):
                if not entry.name.isdigit() or int(entry.name) == me:
                    continue
                pid = int(entry.name)
                try:
                    if entry.stat().st_uid != uid:
                        continue
                    found.append((os.readlink(f"/proc/{pid}/cwd"), pid))
                    for fd in listing(f"/proc/{pid}/fd"):
                        target = os.readlink(fd.path)
                        if target.startswith("/"):
                            found.append((target, pid))
                except OSError:
                    continue
        self._paths = sorted((p[:-len(" (deleted)")] if p.endswith(" (deleted)") else p, pid) for p, pid in found)
        return self._paths

    def user(self, path: Path) -> Optional[int]:
        """A pid whose working folder or an open file is at or under path, else None. O(log n + k)."""
        paths = self._load_paths()
        prefix = os.path.realpath(path)
        i = bisect.bisect_left(paths, (prefix, -1))
        while i < len(paths) and paths[i][0].startswith(prefix):
            if is_within(paths[i][0], prefix):
                return paths[i][1]
            i += 1
        return None

    def busy(self, pattern: re.Pattern) -> Optional[str]:
        """`<program> (pid N)` for this user's first other process whose command line matches pattern. The
        command line itself is never returned: it can carry secrets."""
        if self._commands is None:
            out = run(["ps", "-A", "-o", "pid=", "-o", "uid=", "-o", "args="], timeout=30)
            me = os.getpid()
            uid = str(os.getuid()) if hasattr(os, "getuid") else None
            commands = []
            for line in out.stdout.splitlines():
                parts = line.split(None, 2)
                if len(parts) == 3 and parts[0].isdigit() and int(parts[0]) != me and parts[1] in (uid, None):
                    commands.append((int(parts[0]), parts[2]))
            self._commands = commands
        for pid, args in self._commands:
            if pattern.search(args):
                return f"{clean(os.path.basename(args.split()[0]))[:40]} (pid {pid})"
        return None


# ------------------------------------------------------------------------------------------------------ context

class Context:
    """The project being cleaned and what the sections share: git facts, processes, notes."""

    def __init__(self, start: Path, options: Options, now: Optional[float] = None) -> None:
        self.options = options
        self.now = time.time() if now is None else now
        self.procs = Processes()
        self.notes: List[str] = []
        self.prefix: Tuple[str, ...] = GIT
        self.armed = False
        top = run(GIT + ("-C", str(start), "rev-parse", "--show-toplevel"), timeout=30)
        self.git = top.returncode == 0 and bool(top.stdout.strip())
        self.root = Path(top.stdout.strip()) if self.git else start
        self._worktrees: Optional[List[Dict[str, str]]] = None
        if self.git:
            listed = self.worktrees()
            if listed:  # run from a linked worktree: the project is the main checkout
                self.root = Path(listed[0]["worktree"])
            overrides = filter_overrides(local_config_keys(self.root))
            self.armed = overrides is None  # filter drivers git cannot disarm: no worktree check runs git status
            self.prefix = GIT + (overrides or ())
        self.root = self.root.resolve()
        self.is_project = self.git or any((self.root / marker).exists() for marker in PROJECT_MARKERS)
        self._default: Optional[str] = None
        self._tracked: Optional[Tuple[Set[str], Set[str]]] = None

    def git_run(self, *args: str, cwd: Optional[Path] = None, timeout: int = CMD_TIMEOUT_S,
                stdin: Optional[str] = None) -> subprocess.CompletedProcess:
        return run(self.prefix + ("-C", str(cwd or self.root)) + args, timeout=timeout, stdin=stdin)

    def git_argv(self, *args: str) -> List[str]:
        return list(self.prefix + ("-C", str(self.root)) + args)

    def refresh(self) -> None:
        """Forget what may have changed since the plan: the worktree list and the process table."""
        self._worktrees = None
        self.procs = Processes()

    def worktrees(self) -> List[Dict[str, str]]:
        """`git worktree list --porcelain -z` as dicts; the first is the main checkout."""
        if self._worktrees is None:
            out, sep = self.git_run("worktree", "list", "--porcelain", "-z"), "\0"
            if out.returncode != 0:  # git before 2.36 has no -z
                out, sep = self.git_run("worktree", "list", "--porcelain"), "\n"
            blocks, current = [], {}
            for token in out.stdout.split(sep) + [""]:
                if not token:
                    if current:
                        blocks.append(current)
                    current = {}
                    continue
                key, _, value = token.partition(" ")
                current[key] = value
            self._worktrees = blocks if out.returncode == 0 else []
        return self._worktrees

    def default_branch(self) -> Optional[str]:
        if self._default is None:
            head = self.git_run("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
            names = [head.stdout.strip().partition("/")[2]] if head.returncode == 0 else []
            for name in names + ["main", "master", "trunk", "develop"]:
                if name and self.git_run("rev-parse", "--verify", "--quiet", head_ref(name)).returncode == 0:
                    self._default = name
                    break
            else:
                self._default = ""
        return self._default or None

    def tracked(self) -> Tuple[Set[str], Set[str]]:
        """(tracked files, folders that hold a tracked file), relative to the root with '/' separators."""
        if self._tracked is None:
            files: Set[str] = set()
            if self.git:
                out = self.git_run("ls-files", "-z", timeout=LONG_TIMEOUT_S)
                files = {f for f in out.stdout.split("\0") if f}
            dirs: Set[str] = set()
            for name in files:
                parent = name.rpartition("/")[0]
                while parent and parent not in dirs:
                    dirs.add(parent)
                    parent = parent.rpartition("/")[0]
            self._tracked = (files, dirs)
        return self._tracked

    def ignored(self, rels: List[str]) -> Set[str]:
        """Which of these relative paths git ignores (an empty set outside git)."""
        if not self.git or not rels:
            return set()
        out = self.git_run("check-ignore", "-z", "--stdin", stdin="\0".join(rels) + "\0")
        return {p for p in out.stdout.split("\0") if p} if out.returncode in (0, 1) else set()

    def rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def age_days(self, mtime: float) -> int:
        return int(max(0.0, self.now - mtime) // DAY_S)


def unsafe_root(root: Path) -> Optional[str]:
    """Why a folder must not be cleaned as a project: the filesystem root, the home folder or one above it, or a
    folder whose .cache is the user's cache folder."""
    home = Path.home().resolve()
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache").resolve()
    if root == Path(root.anchor):
        return "it is the filesystem root"
    if is_within(str(home), str(root)):
        return "it is your home folder or a folder above it"
    if (root / ".cache").resolve() == cache_home:
        return "its .cache is your user cache folder"
    return None


# --------------------------------------------------------------------------------------------------- worktrees

def head_ref(branch: str) -> str:
    """The full ref of a local branch: a tag or path of the same name can never stand in for it."""
    return f"refs/heads/{branch}"


def is_ancestor(ctx: Context, commit: str, target: str) -> bool:
    return ctx.git_run("merge-base", "--is-ancestor", commit, target).returncode == 0


def same_tree(ctx: Context, commit: str, target: str) -> bool:
    """A branch squash-merged into target has target's tree (compared by hash: no diff driver runs)."""
    left = ctx.git_run("rev-parse", "--verify", "--quiet", f"{commit}^{{tree}}").stdout.strip()
    right = ctx.git_run("rev-parse", "--verify", "--quiet", f"{target}^{{tree}}").stdout.strip()
    return bool(left) and left == right


def worktree_branch(wt: Dict[str, str]) -> Optional[str]:
    ref = wt.get("branch", "")
    return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else None


def worktree_tip(wt: Dict[str, str]) -> str:
    branch = worktree_branch(wt)
    return head_ref(branch) if branch else wt.get("HEAD", "")


def worktree_home(ctx: Context, path: Path) -> str:
    cache = ctx.root / ".cache"
    if path.parent.parent == cache and WORKTREES_DIR.match(path.parent.name):
        return "standard"
    if is_within(str(path), str(ctx.root / ".claude" / "worktrees")):
        return "claude"
    return "elsewhere"


def ignored_work(rel: str) -> bool:
    """An ignored file that may be work: named like a credential, or under no folder a build recreates."""
    parts = rel.strip('"').split("/")
    if STRONG_SECRET.match(parts[-1]):
        return True
    return not (regenerable(parts[-1]) or any(regenerable(p) for p in parts[:-1]))


def worktree_status(ctx: Context, path: Path) -> Optional[str]:
    """Why a worktree's files may hold work: changes, untracked files, or ignored files that no build recreates.
    Every ignored file is listed one by one, so a `.env` inside an ignored `build/` still counts."""
    prefix = None if ctx.armed else repo_git(path)
    if prefix is None:
        return "its git config defines filter drivers that cannot be disarmed: not inspected"
    status = run(prefix + ("status", "--porcelain", "--ignored=traditional", "--untracked-files=all",
                           "--ignore-submodules=all"), timeout=CMD_TIMEOUT_S)
    if status.returncode != 0:
        return "git status failed"
    held: Set[str] = set()
    for line in status.stdout.splitlines():
        if not line.startswith("!! "):
            return "uncommitted changes"
        if ignored_work(line[3:]):
            held.add(line[3:].strip('"').rpartition("/")[2])
    if held:
        return "holds ignored files that may be work: " + ", ".join(clean(n) for n in sorted(held)[:3])
    return None


def worktree_hold(ctx: Context, wt: Dict[str, str], path: Path, default: Optional[str]) -> Tuple[Optional[str], int]:
    """(why a linked worktree stays, or None when it can go; its size on disk)."""
    if "locked" in wt:
        return "locked: an agent may still run in it", 0
    if not is_within(os.path.realpath(path), str(ctx.root)):
        return "outside the project: remove it yourself once its work is done", 0
    pid = ctx.procs.user(path)
    if pid:
        return f"in use by pid {pid}", 0
    if not default:
        return "no default branch to compare with", 0
    tip, target = worktree_tip(wt), head_ref(default)
    if not tip or not (is_ancestor(ctx, tip, target) or same_tree(ctx, tip, target)):
        return f"has commits not in {default}", 0
    why = worktree_status(ctx, path)
    if why:
        return why, 0
    try:
        info = tree_info(path)
    except OSError:
        return "unreadable", 0
    if ctx.now - info.newest < SETTLE_S:
        return "touched less than a day ago", info.size
    return None, info.size


def worktree_recheck(ctx: Context, path: Path, default: str) -> Check:
    """Right before removal: the same checks on a fresh worktree list and process table."""
    def check() -> Optional[str]:
        ctx.refresh()
        wt = next((w for w in ctx.worktrees()[1:] if w.get("worktree") == str(path)), None)
        return "no longer a registered worktree" if wt is None else worktree_hold(ctx, wt, path, default)[0]
    return check


def branch_recheck(ctx: Context, branch: str, default: str) -> Check:
    def check() -> Optional[str]:
        merged = is_ancestor(ctx, head_ref(branch), head_ref(default))
        return None if merged else f"{branch} moved since the plan: not merged into {default} now"
    return check


def deletable_branch(branch: Optional[str], default: str) -> bool:
    return bool(branch) and branch != default and not PROTECTED_BRANCH.match(branch or "")


def plan_gone_worktrees(ctx: Context, gone: List[Dict[str, str]], default: Optional[str]) -> List[Item]:
    items = [Item("worktrees", "run", "git worktree prune", f"{len(gone)} registered worktree(s) whose folder is gone",
                  commands=[ctx.git_argv("worktree", "prune")])]
    for wt in gone:
        branch = worktree_branch(wt)
        if default and deletable_branch(branch, default) and is_ancestor(ctx, head_ref(branch), head_ref(default)):
            items.append(Item("worktrees", "remove", f"branch {branch}",
                              f"its worktree folder is gone; merged into {default}",
                              commands=[ctx.git_argv("branch", "-D", branch)],
                              verify=branch_recheck(ctx, branch, default)))
    return items


def plan_worktrees(ctx: Context) -> List[Item]:
    if not ctx.git:
        return []
    items: List[Item] = []
    listed = ctx.worktrees()[1:]
    default = ctx.default_branch()
    gone = [w for w in listed if "prunable" in w]
    if gone:
        items += plan_gone_worktrees(ctx, gone, default)
    for wt in listed:
        if "prunable" in wt or "bare" in wt:
            continue
        path = Path(wt["worktree"])
        place = "" if worktree_home(ctx, path) == "standard" else "; outside .cache/<YYYYMMDD>_worktrees/"
        why, size = worktree_hold(ctx, wt, path, default)
        if why or not default:
            items.append(Item("worktrees", "keep", ctx.rel(path), (why or "") + place))
            continue
        branch = worktree_branch(wt)
        own = filter_overrides(local_config_keys(path)) or ()  # None was refused by worktree_status already
        commands = [list(ctx.prefix + own + ("-C", str(ctx.root), "worktree", "remove", str(path)))]
        if deletable_branch(branch, default):
            commands.append(ctx.git_argv("branch", "-D", branch))
        how = (f"merged into {default}" if is_ancestor(ctx, worktree_tip(wt), head_ref(default))
               else f"same tree as {default} (squash merge)")
        items.append(Item("worktrees", "remove", ctx.rel(path), f"{how}; clean{place}", size=size, commands=commands,
                          verify=worktree_recheck(ctx, path, default)))
    return items


# ---------------------------------------------------------------------------------------------------- branches

def local_branches(ctx: Context, *args: str) -> List[str]:
    out = ctx.git_run("branch", *args, "--format=%(refname)")
    return sorted(r[len("refs/heads/"):] for r in out.stdout.split() if r.startswith("refs/heads/"))


def plan_branches(ctx: Context, taken: Set[str]) -> List[Item]:
    """Merged local branches; `taken` are those the worktrees section already deletes (left out of every line)."""
    default = ctx.default_branch() if ctx.git else None
    if not default:
        return []
    checked_out = {worktree_branch(w) for w in ctx.worktrees()}
    items: List[Item] = []
    for name in local_branches(ctx, "--merged", head_ref(default)):
        if name == default or name in taken:
            continue
        if PROTECTED_BRANCH.match(name) or name in checked_out:
            items.append(Item("branches", "keep", name, "protected name" if PROTECTED_BRANCH.match(name)
                              else "checked out in a worktree"))
            continue
        # -D after a fresh ancestry check: -d would compare with the checked-out branch, not the default one.
        items.append(Item("branches", "remove", name, f"merged into {default}",
                          commands=[ctx.git_argv("branch", "-D", name)], verify=branch_recheck(ctx, name, default)))
    unmerged = [b for b in local_branches(ctx, "--no-merged", head_ref(default)) if b not in taken]
    if unmerged:
        items.append(Item("branches", "report", f"{len(unmerged)} unmerged",
                          f"not in {default}; the owner decides: {', '.join(unmerged[:10])}"
                          + (" ..." if len(unmerged) > 10 else "")))
    out = ctx.git_run("branch", "-r", "--merged", head_ref(default), "--format=%(refname:short)")
    remote = [r for r in out.stdout.split() if "/" in r and not r.endswith("/HEAD") and r.partition("/")[2] != default]
    if remote:
        items.append(Item("branches", "report", f"{len(remote)} remote merged",
                          "remote branches are never deleted here (outward-facing): " + ", ".join(sorted(remote)[:10])))
    return items


# ------------------------------------------------------------------------------------------------------- build

def go_binary_names(folder: Path) -> Set[str]:
    """Names `go build` gives binaries in a module folder: the module's last path element and cmd/<name>."""
    names: Set[str] = set()
    try:
        for line in (folder / "go.mod").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("module "):
                names.add(line.split()[1].strip('"').rstrip("/").rpartition("/")[2])
                break
        cmd = folder / "cmd"
        if cmd.is_dir() and not cmd.is_symlink():
            names.update(e.name for e in listing(cmd) if e.is_dir(follow_symlinks=False))
    except (OSError, IndexError):
        pass
    return {n for n in names if n}


def walk_build(ctx: Context) -> Tuple[List[Tuple[Path, str]], List[Path]]:
    """Candidates as (path, kind), kind 'cache' (always) or 'ignored' (only when git ignores it), and the
    dependency folders (virtual environments, node_modules) found with --deps."""
    root, deps = ctx.root, ctx.options.deps
    skip = {str(root / p) for p in PRUNE_ROOT}
    found: List[Tuple[Path, str]] = []
    dependencies: List[Path] = []
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = listing(folder)
        except OSError:
            continue
        names = {e.name for e in entries}
        go_names = go_binary_names(folder) if "go.mod" in names else set()
        if folder.name == "bin" and (folder.parent / "go.mod").is_file():
            go_names = go_binary_names(folder.parent)
        for entry in entries:
            path = Path(entry.path)
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.path in skip or entry.name in PRUNE_NAMES and not (deps and entry.name == "node_modules"):
                    continue
                if (path / ".git").exists():
                    continue  # a nested repository or submodule has its own owner
                if (path / "pyvenv.cfg").is_file():
                    if deps:
                        dependencies.append(path)
                    continue
                if entry.name == "node_modules":  # reached only with --deps
                    dependencies.append(path)
                    continue
                if entry.name in CACHE_DIRS or entry.name.endswith(".egg-info"):
                    found.append((path, "cache"))
                    continue
                if entry.name in GENERIC_DIRS:
                    found.append((path, "ignored"))
                stack.append(path)
            elif entry.is_file(follow_symlinks=False):
                if CACHE_FILES.match(entry.name):
                    found.append((path, "cache"))
                elif entry.name.endswith(".test") and is_binary_executable(path):
                    found.append((path, "cache"))
                elif entry.name in go_names and is_binary_executable(path):
                    found.append((path, "ignored"))
    return found, dependencies


def plan_build(ctx: Context) -> List[Item]:
    files, dirs = ctx.tracked()
    found, dependencies = walk_build(ctx)
    found += [(p, "cache") for p in dependencies]
    ignored = ctx.ignored([ctx.rel(p) for p, kind in found if kind == "ignored"])
    chosen: List[Path] = []
    for path, kind in found:
        rel = ctx.rel(path)
        if rel in files or rel in dirs:
            continue  # tracked, or holds tracked files
        if kind == "ignored" and rel not in ignored:
            continue
        chosen.append(path)
    chosen.sort(key=lambda p: str(p))
    items: List[Item] = []
    last: Optional[str] = None
    for path in chosen:
        if last and is_within(str(path), last):
            continue  # inside a folder already chosen
        last = str(path)
        kind = ("virtual environment" if (path / "pyvenv.cfg").is_file() else "dependencies"
                if path.name == "node_modules" else "build output or tool cache")
        info = tree_info(path)
        if info.mount:
            items.append(Item("build", "keep", ctx.rel(path), f"holds a mount point ({clean(ctx.rel(info.mount))})"))
            continue
        items.append(Item("build", "remove", ctx.rel(path), kind, size=info.size, path=str(path)))
    return items


# ------------------------------------------------------------------------------------------------------- cache

def keep_globs(cache: Path) -> List[str]:
    try:
        lines = (cache / "KEEP").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [ln.strip().rstrip("/") for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def corpus(ctx: Context) -> List[Path]:
    """Files that may name a .cache entry: tracked and untracked (not ignored) text files mentioning .cache, and
    local instruction files."""
    paths: List[Path] = []
    if ctx.git:
        out = ctx.git_run("grep", "--untracked", "-l", "-I", "-z", "-F", "-e", ".cache", timeout=LONG_TIMEOUT_S)
        paths += [ctx.root / p for p in out.stdout.split("\0") if p]
    for name in INSTRUCTION_FILES:
        paths.append(ctx.root / name)
    for folder in INSTRUCTION_DIRS:
        base = ctx.root / folder
        if base.is_dir() and not base.is_symlink():
            for current, subdirs, names in os.walk(base):
                paths += [Path(current) / n for n in names]
    unique, seen = [], set()
    for path in paths:
        if str(path) not in seen and path.is_file() and not path.is_symlink():
            seen.add(str(path))
            unique.append(path)
    return unique[:CORPUS_FILES_MAX]


def referenced(ctx: Context, names: List[str]) -> Dict[str, str]:
    """Entry name -> a project file that names it next to `.cache`. O(total bytes of the corpus)."""
    if not names:
        return {}
    pattern = re.compile(r"(?<![A-Za-z0-9._-])(" + "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
                         + r")(?![A-Za-z0-9_-])")
    found: Dict[str, str] = {}
    for path in corpus(ctx):
        try:
            if path.stat().st_size > CORPUS_FILE_MAX:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if ".cache" not in text:
            continue
        for match in pattern.finditer(text):
            found.setdefault(match.group(1), ctx.rel(path))
        if len(found) == len(names):
            break
    return found


def dated_destination(cache: Path, entry: Path, mtime: float, taken: Set[str]) -> Path:
    stem = entry.name if entry.is_dir() else entry.name.rsplit(".", 1)[0] if "." in entry.name[1:] else entry.name
    base = f"{local_day(mtime)}_{slug(stem)}"
    name, n = base, 2
    while name in taken or (cache / name).exists():
        name, n = f"{base}-{n}", n + 1
    taken.add(name)
    return cache / name if entry.is_dir() else cache / name / entry.name


def clone_hold(repo: Path) -> Optional[str]:
    """Why a git repository inside a .cache entry stays, read from its config file without running git (the
    repository is untrusted): a clone (a remote, or an include that may add one) or a linked checkout. A
    repository without a remote is scratch by the .cache convention."""
    gitdir = repo / ".git"
    if not gitdir.is_dir() or gitdir.is_symlink():
        return "a linked checkout"
    try:
        text = (gitdir / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "an unreadable git config"
    return "a git clone" if REMOTE_OR_INCLUDE.search(text) else None


def held_work(ctx: Context, info: TreeInfo) -> Optional[str]:
    """Why a stale .cache entry still stays: a file named like a credential, a mount point, or a git clone."""
    if info.secret:
        return f"holds a file named like a credential ({clean(info.secret)}): never opened; remove it by hand"
    if info.mount:
        return f"holds a mount point ({clean(ctx.rel(info.mount))}): never descended into"
    if len(info.repos) > REPOS_MAX:
        return f"holds over {REPOS_MAX} git repositories: too many to inspect"
    for repo in info.repos:
        why = clone_hold(repo)
        if why:
            return f"holds {why} ({clean(ctx.rel(repo))}): remove it by hand once its work is pushed"
    return None


def cache_verdict(ctx: Context, entry: Path, refs: Dict[str, str], globs: List[str],
                  holders: Set[str]) -> Tuple[str, str, int, float]:
    """(action, reason, size, mtime of the entry itself) for one top-level .cache entry."""
    name = entry.name
    st = os.lstat(entry)
    if stat.S_ISLNK(st.st_mode):
        return "keep", "symlink: left alone", 0, st.st_mtime
    info = tree_info(entry)

    def keep(why: str) -> Tuple[str, str, int, float]:
        return "keep", why, info.size, st.st_mtime

    if str(entry) in holders:
        return keep("holds git worktrees (see the worktrees section)")
    if WORKTREES_DIR.match(name) and stat.S_ISDIR(st.st_mode) and info.count == 0:
        return "remove", "empty worktree folder", info.size, st.st_mtime
    if any(fnmatch.fnmatchcase(name, g) for g in globs):
        return keep("listed in .cache/KEEP")
    if name in refs:
        return keep(f"named by {refs[name]}")
    if SENSITIVE.search(name):
        return keep("named like a credential or backup: never opened; remove it by hand when unneeded")
    pid = ctx.procs.user(entry)
    if pid:
        return keep(f"in use by pid {pid}")
    if info.truncated:
        return keep(f"over {WALK_LIMIT:,} entries: too large to inspect")
    if info.mount:
        return keep(f"holds a mount point ({clean(ctx.rel(info.mount))}): never descended into")
    idle = ctx.now - info.newest
    if idle >= ctx.options.keep_days * DAY_S:
        why = held_work(ctx, info)
        return keep(why) if why else ("remove", f"untouched for {ctx.age_days(info.newest)} days", info.size, st.st_mtime)
    if stat.S_ISDIR(st.st_mode) and info.count == 0 and idle >= SETTLE_S:
        return "remove", "empty folder", info.size, st.st_mtime
    if not DATED.match(name) and idle >= SETTLE_S:
        return "move", "not in the <YYYYMMDD>_<topic> layout", info.size, st.st_mtime
    return keep(f"recent: touched {ctx.age_days(info.newest)} day(s) ago")


def plan_cache(ctx: Context) -> List[Item]:
    cache = ctx.root / ".cache"
    if not cache.is_dir() or cache.is_symlink():
        return []
    entries = [Path(e.path) for e in listing(cache) if e.name != "KEEP"]
    holders = set()
    for wt in ctx.worktrees()[1:] if ctx.git else []:
        path = Path(wt["worktree"])
        if is_within(str(path), str(cache)):
            holders.add(str(cache / path.relative_to(cache).parts[0]))
    refs = referenced(ctx, [p.name for p in entries])
    globs, taken, items = keep_globs(cache), set(), []
    if not ctx.procs.available:
        ctx.notes.append("in-use check unavailable on this system: .cache entries are judged by age only")
    for entry in entries:
        try:
            action, reason, size, mtime = cache_verdict(ctx, entry, refs, globs, holders)
        except OSError as exc:
            items.append(Item("cache", "keep", ctx.rel(entry), f"unreadable: {exc.strerror or exc}"))
            continue
        item = Item("cache", action, ctx.rel(entry), reason, path=str(entry))
        if action == "remove":
            item.size = size
        elif action == "move":
            item.dest = str(dated_destination(cache, entry, mtime, taken))
            item.reason += f" -> {ctx.rel(Path(item.dest))}"
        items.append(item)
    return items


# -------------------------------------------------------------------------------------------------------- lang

def tool_path(argv: List[str]) -> Optional[Path]:
    """The folder a tool reports, asked from a neutral folder so no project config can redirect it."""
    out = run(argv, cwd=NEUTRAL_CWD, timeout=30)
    lines = out.stdout.strip().splitlines() if out.returncode == 0 else []
    text = lines[-1].strip() if lines else ""
    return Path(text) if text and os.path.isabs(text) else None


def lang_run(target: str, reason: str, size: int, argv: List[str], timeout: int = CMD_TIMEOUT_S) -> Item:
    return Item("lang", "run", target, reason, size=size, commands=[argv], cwd=NEUTRAL_CWD, timeout=timeout)


def plan_go(ctx: Context) -> List[Item]:
    cache = tool_path(["go", "env", "GOCACHE"])
    size, limit = dir_size(cache), ctx.options.go_cache_limit
    where = f"{human_size(size)} at {cache}" if cache else "location unknown"
    busy = ctx.procs.busy(GO_BUSY)
    items: List[Item] = []
    if size <= limit * GIB:
        items.append(Item("lang", "report", "Go build cache", f"{where}, under {limit:g} GiB"))
    elif busy:
        items.append(Item("lang", "keep", "Go build cache", f"{where}; a Go build runs: {busy}"))
    else:
        items.append(lang_run("Go build cache", f"{where}, over {limit:g} GiB", size,
                              ["go", "clean", "-cache", "-testcache"], LONG_TIMEOUT_S))
    if ctx.options.deps:
        mods = tool_path(["go", "env", "GOMODCACHE"])
        msize = dir_size(mods)
        if busy:
            items.append(Item("lang", "keep", "Go module cache", f"{human_size(msize)} at {mods}; a Go build runs"))
        elif msize:
            items.append(lang_run("Go module cache", f"{human_size(msize)} at {mods} (--deps)", msize,
                                  ["go", "clean", "-modcache"], LONG_TIMEOUT_S))
    return items


def plan_golangci(ctx: Context) -> List[Item]:
    status = run(["golangci-lint", "cache", "status"], cwd=NEUTRAL_CWD, timeout=30).stdout
    found = next((line.partition(":")[2].strip() for line in status.splitlines() if line.startswith("Dir:")), "")
    size = dir_size(Path(found)) if os.path.isabs(found) else 0
    if not size or ctx.procs.busy(GO_BUSY):
        return []
    return [lang_run("golangci-lint cache", f"{human_size(size)} at {found}", size, ["golangci-lint", "cache", "clean"])]


def plan_uv(ctx: Context) -> List[Item]:
    cache = tool_path(["uv", "cache", "dir"])
    size = dir_size(cache)
    if not size:
        return []
    if not (cache / "CACHEDIR.TAG").is_file():
        return [Item("lang", "keep", "uv cache", f"{cache} has no CACHEDIR.TAG: not a uv cache, left alone")]
    busy = ctx.procs.busy(UV_BUSY)
    if busy:
        return [Item("lang", "keep", "uv cache", f"{human_size(size)} at {cache}; uv runs: {busy}")]
    return [lang_run("uv cache", f"unused entries of {human_size(size)} at {cache}", 0,
                     ["uv", "cache", "prune", "--cache-dir", str(cache)], LONG_TIMEOUT_S)]


def plan_pip(ctx: Context, pip: str) -> List[Item]:
    cache = tool_path([pip, "cache", "dir"])
    size = dir_size(cache)
    if not size:
        return []
    return [lang_run("pip cache", f"{human_size(size)} at {cache}", size, [pip, "cache", "purge", "--cache-dir", str(cache)])]


def plan_pnpm(ctx: Context) -> List[Item]:
    store = tool_path(["pnpm", "store", "path"])
    size = dir_size(store)
    if not size:
        return []
    busy = ctx.procs.busy(PNPM_BUSY)
    if busy:
        return [Item("lang", "keep", "pnpm store", f"{human_size(size)} at {store}; pnpm runs: {busy}")]
    return [lang_run("pnpm store", f"packages no project references, of {human_size(size)} at {store}", 0,
                     ["pnpm", "store", "prune", "--store-dir", str(store)], LONG_TIMEOUT_S)]


def plan_lang(ctx: Context) -> List[Item]:
    items: List[Item] = []
    if shutil.which("go"):
        items += plan_go(ctx)
    if shutil.which("golangci-lint"):
        items += plan_golangci(ctx)
    if shutil.which("uv"):
        items += plan_uv(ctx)
    pip = shutil.which("pip3") or shutil.which("pip")
    if pip:
        items += plan_pip(ctx, pip)
    if shutil.which("pnpm"):
        items += plan_pnpm(ctx)
    npm = Path.home() / ".npm" / "_cacache"
    if npm.is_dir():
        items.append(Item("lang", "report", "npm cache", f"{human_size(dir_size(npm))} at {npm}; not touched "
                          "(`npm cache clean --force` empties it)"))
    return items


# ------------------------------------------------------------------------------------------------------ docker

class Engine:
    """One Docker engine, reached through a context (None: the environment's default)."""

    def __init__(self, context: Optional[str]) -> None:
        self.context = context
        self.label = context or "default"

    def argv(self, *args: str) -> List[str]:
        return ["docker"] + (["--context", self.context] if self.context else []) + list(args)

    def run(self, *args: str, timeout: int = DOCKER_TIMEOUT_S) -> subprocess.CompletedProcess:
        return run(self.argv(*args), timeout=timeout)

    def json_lines(self, *args: str) -> List[Dict]:
        out = self.run(*args)
        rows = []
        for line in out.stdout.splitlines() if out.returncode == 0 else []:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows

    def inspect(self, kind: str, ids: List[str]) -> List[Dict]:
        """`docker <kind> inspect` in batches; objects that vanished in between are skipped."""
        result: List[Dict] = []
        for start in range(0, len(ids), 200):
            out = self.run(*([kind, "inspect"] if kind else ["inspect"]), *ids[start:start + 200])
            try:
                result += json.loads(out.stdout or "[]")
            except ValueError:
                continue
        return result


def is_local_endpoint(endpoint: str) -> bool:
    return endpoint.startswith(LOCAL_ENDPOINT)


def docker_engines(wanted: Sequence[str] = ()) -> Tuple[List[Engine], List[str]]:
    """(engines, notes). Local engines (unix or npipe sockets), each endpoint once; a remote engine only when its
    context is named in `wanted`, which then limits the run to those contexts."""
    if not shutil.which("docker"):
        return [], []
    host = os.environ.get("DOCKER_HOST")
    if host:
        if is_local_endpoint(host):
            return [Engine(None)], (["DOCKER_HOST is set: --context ignored"] if wanted else [])
        return [], ["DOCKER_HOST points at a remote engine: skipped"]
    rows = Engine(None).json_lines("context", "ls", "--format", "{{json .}}")
    if not rows:  # the current context could be remote: without the list there is no telling
        return [], ["docker contexts unreadable: skipped"]
    engines, notes, endpoints = [], [], set()
    for row in rows:
        name, endpoint = row.get("Name") or "", row.get("DockerEndpoint") or ""
        if row.get("Error") or endpoint in endpoints or (wanted and name not in wanted):
            continue
        if not wanted and not is_local_endpoint(endpoint):
            notes.append(f"docker context {clean(name)} is a remote engine: skipped (--context {clean(name)} "
                         "includes it)")
            continue
        endpoints.add(endpoint)
        engines.append(Engine(name))
    notes += [f"docker context {clean(n)} not found" for n in wanted if n not in {e.context for e in engines}]
    return engines, notes


def parse_docker_size(text: str) -> int:
    match = re.match(r"\s*([\d.]+)\s*([kKMGT]?B)", text or "")
    if not match:
        return 0
    scale = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}[match.group(2)]
    return int(float(match.group(1)) * scale)


def parse_created(text: str) -> float:
    """Docker's RFC 3339 time with nanoseconds -> epoch seconds (0 when unparsable)."""
    match = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?", text or "")
    if not match:
        return 0.0
    zone = match.group(2) or "Z"
    zone = "+00:00" if zone == "Z" else zone
    try:
        return datetime.datetime.fromisoformat(match.group(1) + zone).timestamp()
    except ValueError:
        return 0.0


def project_pins(ctx: Context, refs: Iterable[str]) -> Set[str]:
    """Image refs that a tracked project file spells out (compose files, Dockerfiles, scripts)."""
    refs = sorted(set(refs))
    if not ctx.git or not refs:
        return set()
    args = ["grep", "-h", "-o", "-I", "-F"]
    for ref in refs:
        args += ["-e", ref]
    out = ctx.git_run(*args, timeout=LONG_TIMEOUT_S)
    return set(out.stdout.split()) & set(refs)


def tags_of(image: Dict) -> List[str]:
    """repo:tag names of an image; digest names (repo@sha256:...) are dangling leftovers, pruned separately."""
    return [ref for ref in image.get("RepoTags") or [] if "@" not in ref and ":" in ref.rpartition("/")[2]]


def classify_tags(ctx: Context, images: List[Dict], used: Set[str]) -> Tuple[List[Tuple[str, Dict, str]],
                                                                          List[Tuple[str, Dict]]]:
    """Unused tagged images as (removable: ref, image, why) and (kept: ref, image). O(T log T) in tags."""
    by_repo: Dict[str, List[Tuple[float, str, Dict]]] = {}
    for image in images:
        for ref in tags_of(image):
            by_repo.setdefault(ref.rpartition(":")[0], []).append((parse_created(image.get("Created", "")), ref, image))
    removable: List[Tuple[str, Dict, str]] = []
    kept: List[Tuple[str, Dict]] = []
    for repo, rows in by_repo.items():
        rows.sort(key=lambda r: r[0], reverse=True)
        for rank, (created, ref, image) in enumerate(rows):
            if image.get("Id") in used:
                continue
            age = ctx.now - created
            if rank >= ctx.options.keep_tags and age >= IMAGE_MIN_AGE_S:
                removable.append((ref, image, f"superseded: older than the newest {ctx.options.keep_tags} tags of {repo}"))
            elif ctx.options.unused_images and age >= ctx.options.keep_days * DAY_S:
                removable.append((ref, image, f"unused, created over {ctx.options.keep_days} days ago (--unused-images)"))
            else:
                kept.append((ref, image))
    return removable, kept


def plan_images(ctx: Context, engine: Engine, used: Set[str]) -> List[Item]:
    ids = sorted({i for i in engine.run("images", "-q", "--no-trunc").stdout.split() if i})
    images = engine.inspect("image", ids)
    items: List[Item] = []
    dangling = engine.json_lines("images", "--filter", "dangling=true", "--format", "{{json .}}")
    if dangling:
        # The engine's own prune: what counts as dangling differs between the classic and the containerd store.
        items.append(Item("docker", "run", f"{engine.label}: {len(dangling)} dangling image(s)",
                          "untagged, no container uses them", size=sum(parse_docker_size(r.get("Size", "")) for r in dangling),
                          commands=[engine.argv("image", "prune", "-f")]))
    removable, kept = classify_tags(ctx, images, used)
    pinned = project_pins(ctx, [ref for ref, _, _ in removable])
    kept += [(ref, image) for ref, image, _ in removable if ref in pinned]
    removable = [r for r in removable if r[0] not in pinned]
    planned = {ref for ref, _, _ in removable}
    sized: Set[str] = set()
    for ref, image, why in removable:
        whole = set(tags_of(image)) <= planned
        size = int(image.get("Size") or 0) if whole and image["Id"] not in sized else 0
        sized.add(image["Id"])
        items.append(Item("docker", "run", f"{engine.label}: {ref}", why + ("" if whole else "; other tags keep the image"),
                          size=size, commands=[engine.argv("rmi", ref)]))
    if kept:
        total = sum(int(i.get("Size") or 0) for i in {i["Id"]: i for _, i in kept}.values())
        shown = ", ".join(sorted(ref for ref, _ in kept)[:SHOW_UNUSED_IMAGES])
        items.append(Item("docker", "report", f"{engine.label}: {len(kept)} unused tagged image(s)",
                          f"{human_size(total)} kept (newest {ctx.options.keep_tags} tags of a repository, younger "
                          f"than a day, or pinned by this project; --unused-images removes those created over "
                          f"{ctx.options.keep_days} days ago): {shown}" + (" ..." if len(kept) > SHOW_UNUSED_IMAGES else "")))
    return items


def plan_volumes(ctx: Context, engine: Engine) -> List[Item]:
    names = [n for n in engine.run("volume", "ls", "-q", "--filter", "dangling=true").stdout.split() if n]
    items: List[Item] = []
    wanted = set(ctx.options.remove_volumes)
    for volume in engine.inspect("volume", names):
        name, labels = volume.get("Name", ""), volume.get("Labels") or {}
        anonymous = "com.docker.volume.anonymous" in labels or (
            re.fullmatch(r"[0-9a-f]{64}", name) is not None and "com.docker.compose.volume" not in labels)
        if anonymous:  # a named volume never goes on a label alone: anyone can set one
            items.append(Item("docker", "run", f"{engine.label}: volume {name[:12]}", "anonymous, no container uses it",
                              commands=[engine.argv("volume", "rm", name)]))
            continue
        if name in wanted:
            wanted.discard(name)
            items.append(Item("docker", "run", f"{engine.label}: volume {name}", "named with --remove-volume",
                              commands=[engine.argv("volume", "rm", name)]))
            continue
        project = labels.get("com.docker.compose.project", "")
        folder = labels.get("com.docker.compose.project.working_dir", "")
        where = (f"; compose project {project}" if project else "") + (
            f"; its folder {folder} is gone" if folder and not os.path.isdir(folder) else "")
        items.append(Item("docker", "keep", f"{engine.label}: volume {name}",
                          f"named volume, may hold data{where}; --remove-volume {name} removes it"))
    for name in sorted(wanted):
        items.append(Item("docker", "keep", f"{engine.label}: volume {name}", "--remove-volume: not found or in use"))
    return items


def plan_networks(engine: Engine, attached: Set[str]) -> List[Item]:
    ids = [i for i in engine.run("network", "ls", "-q", "--filter", "type=custom").stdout.split() if i]
    items: List[Item] = []
    for network in engine.inspect("network", ids):
        name, labels, nid = network.get("Name", ""), network.get("Labels") or {}, network.get("Id", "")
        if network.get("Containers") or name in attached or nid in attached or not nid:
            continue
        if "com.docker.compose.network" in labels:
            items.append(Item("docker", "run", f"{engine.label}: network {name}",
                              "compose network, no container uses it (compose recreates it on up)",
                              commands=[engine.argv("network", "rm", nid)]))
        else:
            items.append(Item("docker", "keep", f"{engine.label}: network {name}",
                              "created by hand, no container uses it (may be shared or external)"))
    return items


def plan_containers(engine: Engine, containers: List[Dict]) -> List[Item]:
    items: List[Item] = []
    exited: Dict[str, int] = {}
    for container in containers:
        state = (container.get("State") or {}).get("Status", "")
        labels = (container.get("Config") or {}).get("Labels") or {}
        if state not in ("exited", "created", "dead"):
            continue
        if labels.get("org.testcontainers") == "true":
            items.append(Item("docker", "run", f"{engine.label}: container {container.get('Name', '').lstrip('/')}",
                              "exited testcontainers leftover",
                              commands=[engine.argv("rm", "-v", container.get("Id", ""))]))
        else:
            project = labels.get("com.docker.compose.project", "(no compose project)")
            exited[project] = exited.get(project, 0) + 1
    if exited:
        items.append(Item("docker", "report", f"{engine.label}: {sum(exited.values())} stopped container(s)",
                          "kept (their stacks may start again): " + ", ".join(f"{p} {n}" for p, n in sorted(exited.items()))))
    return items


def plan_build_cache(ctx: Context, engine: Engine) -> List[Item]:
    cache = next((r for r in engine.json_lines("system", "df", "--format", "{{json .}}")
                  if r.get("Type") == "Build Cache"), None)
    reclaim = parse_docker_size((cache or {}).get("Reclaimable", ""))
    if not reclaim:
        return []
    busy = ctx.procs.busy(DOCKER_BUILD_BUSY)
    if busy:
        return [Item("docker", "keep", f"{engine.label}: build cache", f"a build runs: {busy}")]
    return [Item("docker", "run", f"{engine.label}: build cache",
                 f"entries unused for {BUILDER_KEEP} (up to {human_size(reclaim)} reclaimable)", size=reclaim,
                 commands=[engine.argv("builder", "prune", "-f", "--filter", f"until={BUILDER_KEEP}")],
                 timeout=LONG_TIMEOUT_S)]


def plan_engine(ctx: Context, engine: Engine) -> List[Item]:
    if engine.run("version", "--format", "{{.Server.Version}}", timeout=15).returncode != 0:
        ctx.notes.append(f"docker engine {clean(engine.label)} unreachable: skipped")
        return []
    containers = engine.inspect("", [c for c in engine.run("ps", "-aq", "--no-trunc").stdout.split() if c])
    used = {c.get("Image", "") for c in containers}
    attached: Set[str] = set()
    for container in containers:
        for name, endpoint in ((container.get("NetworkSettings") or {}).get("Networks") or {}).items():
            attached.add(name)
            attached.add((endpoint or {}).get("NetworkID", ""))
    return (plan_containers(engine, containers) + plan_images(ctx, engine, used) + plan_volumes(ctx, engine)
            + plan_networks(engine, attached) + plan_build_cache(ctx, engine))


def plan_docker(ctx: Context) -> List[Item]:
    engines, notes = docker_engines(ctx.options.contexts)
    ctx.notes += notes
    items: List[Item] = []
    for engine in engines:
        items += plan_engine(ctx, engine)
    return items


# -------------------------------------------------------------------------------------------------------- plan

def trash_keep_reason(ctx: Context, entry: os.DirEntry, info: TreeInfo) -> Optional[str]:
    """Why a trash/ entry is kept: a mount point under it, or a credential-named file (or a walk too long to tell)
    unless --include-secrets was given."""
    if info.mount:
        return f"holds a mount point ({clean(ctx.rel(info.mount))}): never descended into"
    if ctx.options.trash_secrets:
        return None
    secret = info.secret or (entry.name if STRONG_SECRET.match(entry.name) else None)
    if secret:
        return f"holds a file named like a credential ({clean(secret)}): never opened; --include-secrets removes it"
    if info.truncated:
        return f"over {WALK_LIMIT:,} entries: too large to check for credentials; --include-secrets removes it"
    return None


def trash_item(ctx: Context, entry: os.DirEntry) -> Item:
    """One entry of trash/: removed, unless it is a symlink or trash_keep_reason says to keep it (never followed)."""
    target = f"{TRASH}/{entry.name}"
    if entry.is_symlink():
        return Item(TRASH, "keep", target, "symlink: left alone")
    info = tree_info(Path(entry.path))
    why = trash_keep_reason(ctx, entry, info)
    if why:
        return Item(TRASH, "keep", target, why, info.size)
    return Item(TRASH, "remove", target, "trash batch (ccrew cleanup --trash)", info.size, path=entry.path)


def plan_trash(ctx: Context) -> List[Item]:
    """Every entry of the project's trash/ folder, to remove for good. Nothing in a folder that is no project, and
    nothing when trash/ is a symlink. O(entries under trash/)."""
    folder = ctx.root / TRASH
    if not folder.is_dir() or folder.is_symlink():
        return []
    if not ctx.is_project:
        ctx.notes.append("not a project (no git repository and no project file): trash skipped")
        return []
    return [trash_item(ctx, entry) for entry in listing(folder)]


def make_plan(ctx: Context) -> List[Item]:
    chosen = ctx.options.sections
    items: List[Item] = []
    if "worktrees" in chosen:
        items += plan_worktrees(ctx)
    if "branches" in chosen:
        taken = {c[-1] for i in items if i.section == "worktrees" for c in i.commands if c[-3:-1] == ["branch", "-D"]}
        items += plan_branches(ctx, taken)
    if not ctx.is_project and {"build", "cache"} & set(chosen):
        ctx.notes.append("not a project (no git repository and no project file): build and cache skipped")
    elif "build" in chosen or "cache" in chosen:
        items += plan_build(ctx) if "build" in chosen else []
        items += plan_cache(ctx) if "cache" in chosen else []
    if TRASH in chosen:
        items += plan_trash(ctx)
    if "lang" in chosen:
        items += plan_lang(ctx)
    if "docker" in chosen:
        items += plan_docker(ctx)
    return items


# ------------------------------------------------------------------------------------------------------- apply

def open_dir(root: Path, folder: Path) -> int:
    """An fd of folder, reached from root one name at a time without following a symlink. O(depth)."""
    try:
        parts = folder.relative_to(root).parts
    except ValueError:
        raise CleanupError("is outside the project")
    fd = os.open(str(root), DIR_FLAGS)
    try:
        for part in parts:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise CleanupError("a parent folder is a symlink now")
        raise
    return fd


def stat_at(name: str, fd: int) -> Optional[os.stat_result]:
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def rmtree_reporting(path, **kwargs) -> None:
    errors: List[str] = []
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=lambda fn, p, exc: errors.append(f"{p}: {exc}"), **kwargs)
    else:
        shutil.rmtree(path, onerror=lambda fn, p, exc: errors.append(f"{p}: {exc[1]}"), **kwargs)
    if errors:
        raise CleanupError(f"{len(errors)} entries not removed, first: {errors[0]}")


def checked_path(path: str, root: Path) -> Path:
    """Without folder descriptors: the path again, right before acting (inside the project, not a symlink)."""
    target = Path(path)
    st = os.lstat(target)  # FileNotFoundError: already gone
    if stat.S_ISLNK(st.st_mode):
        raise CleanupError("is a symlink now")
    if not is_within(os.path.realpath(target.parent), str(root)) or target == root:
        raise CleanupError("is outside the project")
    return target


def remove_path(path: str, root: Path) -> None:
    target = Path(path)
    if target == root or not is_within(str(target), str(root)):
        raise CleanupError("is outside the project")
    if not FD_SAFE:
        target = checked_path(path, root)
        if target.is_dir():
            rmtree_reporting(target)
        else:
            os.unlink(target)
        return
    fd = open_dir(root, target.parent)
    try:
        st = stat_at(target.name, fd)
        if st is None:
            raise FileNotFoundError(path)
        if stat.S_ISLNK(st.st_mode):
            raise CleanupError("is a symlink now")
        if stat.S_ISDIR(st.st_mode):
            rmtree_reporting(target.name, dir_fd=fd)
        else:
            os.unlink(target.name, dir_fd=fd)
    finally:
        os.close(fd)


def remove_within(name: str, parent_fd: int, dev: int) -> List[str]:
    """Remove entry `name` of the folder `parent_fd` for good, never entering a folder on another file system than `dev`
    (a mount point at any depth stays, with everything behind it) and never following a symlink. Returns what stayed.
    O(entries); one open descriptor per level of depth; iterative, so no recursion limit."""
    stayed: List[str] = []
    stack: List[Tuple[str, int, int, List[str]]] = []      # (name, its fd, its parent fd, names still to visit)

    def visit(child: str, pfd: int) -> None:
        st = os.stat(child, dir_fd=pfd, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode):
            os.unlink(child, dir_fd=pfd)
        elif st.st_dev != dev:
            stayed.append(f"{child}: on another file system, not entered")
        else:
            fd = os.open(child, DIR_FLAGS, dir_fd=pfd)
            stack.append((child, fd, pfd, os.listdir(fd)))

    try:
        visit(name, parent_fd)
        while stack:
            child, fd, pfd, left = stack[-1]
            if left:
                visit(left.pop(), fd)
                continue
            stack.pop()
            os.close(fd)
            try:
                os.rmdir(child, dir_fd=pfd)
            except OSError:
                if not stayed:  # a folder that holds a kept mount point cannot go either
                    raise
    finally:
        for _, fd, _, _ in stack:
            os.close(fd)
    return stayed


def remove_trash_entry(path: str, root: Path) -> None:
    """Remove one trash/ entry like remove_path, but never across a file system boundary (a mount made after the plan,
    or deep inside). Without folder descriptors the entry is checked for a mount point right before it goes."""
    target = Path(path)
    if target == root or not is_within(str(target), str(root)):
        raise CleanupError("is outside the project")
    if not FD_SAFE:
        mount = tree_info(checked_path(path, root)).mount
        if mount:
            raise CleanupError(f"holds a mount point ({mount.name}): nothing removed")
        return remove_path(path, root)
    fd = open_dir(root, target.parent)
    try:
        st = stat_at(target.name, fd)
        if st is None:
            raise FileNotFoundError(path)
        if stat.S_ISLNK(st.st_mode):
            raise CleanupError("is a symlink now")
        stayed = remove_within(target.name, fd, os.fstat(fd).st_dev)
    finally:
        os.close(fd)
    if stayed:
        raise CleanupError(f"{len(stayed)} entries not removed, first: {stayed[0]}")


def move_path(path: str, dest: str, root: Path) -> None:
    source, target, cache = Path(path), Path(dest), root / ".cache"
    if source.parent != cache or target.parent not in (cache,) and target.parent.parent != cache:
        raise CleanupError(f"cannot move to {target}: outside .cache")
    if not FD_SAFE:
        source = checked_path(path, root)
        if target.exists():
            raise CleanupError(f"cannot move to {target}: it exists")
        mtime = os.lstat(source).st_mtime
        if target.parent != cache:
            target.parent.mkdir()
        os.rename(source, target)
        if target.parent != cache:
            os.utime(target.parent, (mtime, mtime))
        return
    cfd = open_dir(root, cache)
    dfd = cfd
    try:
        st = stat_at(source.name, cfd)
        if st is None:
            raise FileNotFoundError(path)
        if stat.S_ISLNK(st.st_mode):
            raise CleanupError("is a symlink now")
        if target.parent != cache:
            os.mkdir(target.parent.name, dir_fd=cfd)
            dfd = os.open(target.parent.name, DIR_FLAGS, dir_fd=cfd)
        if stat_at(target.name, dfd) is not None:
            raise CleanupError(f"cannot move to {target}: it exists")
        os.rename(source.name, target.name, src_dir_fd=cfd, dst_dir_fd=dfd)
        if dfd != cfd:
            os.utime(target.parent.name, (st.st_mtime, st.st_mtime), dir_fd=cfd, follow_symlinks=False)
    finally:
        if dfd != cfd:
            os.close(dfd)
        os.close(cfd)


def shown(argv: List[str]) -> str:
    """A command without the git options this tool adds, for messages."""
    if argv[:1] == ["git"]:
        words = list(argv[1:])
        while words and words[0] in ("--no-optional-locks", "-c", "-C"):  # the options GIT and repo_git add
            words = words[1:] if words[0] == "--no-optional-locks" else words[2:]
        return " ".join(["git"] + words)
    return " ".join(argv)


def act(ctx: Context, item: Item) -> None:
    if item.verify:
        problem = item.verify()
        if problem:
            raise CleanupError(problem)
    if item.action == "remove" and item.path:
        (remove_trash_entry if item.section == TRASH else remove_path)(item.path, ctx.root)
    elif item.action == "move" and item.path and item.dest:
        move_path(item.path, item.dest, ctx.root)
    for argv in item.commands:
        out = run(argv, cwd=item.cwd, timeout=item.timeout)
        if out.returncode != 0:
            text = (out.stderr or out.stdout).strip()
            raise CleanupError(text.splitlines()[-1] if text else f"`{shown(argv)}` exited {out.returncode}")


def apply_plan(ctx: Context, items: List[Item]) -> None:
    for item in items:
        if not item.acts:
            continue
        try:
            act(ctx, item)
            item.status = "done"
        except FileNotFoundError:
            item.status, item.message = "gone", "already gone"
        except (OSError, CleanupError) as exc:
            item.status, item.message = "failed", str(exc)
    if {"worktrees", "cache"} & set(ctx.options.sections):
        drop_empty_worktree_folders(ctx)


def drop_empty_worktree_folders(ctx: Context) -> None:
    cache = ctx.root / ".cache"
    if not cache.is_dir() or cache.is_symlink():
        return
    for entry in listing(cache):
        if WORKTREES_DIR.match(entry.name) and entry.is_dir(follow_symlinks=False):
            try:
                os.rmdir(entry.path)  # only when empty
            except OSError:
                pass


# ------------------------------------------------------------------------------------------------------ report

MARK = {"remove": "remove", "move": "move", "run": "clean", "keep": "keep", "report": "info"}


def summary(items: List[Item]) -> Dict[str, object]:
    acting = [i for i in items if i.acts and i.status in ("planned", "done", "gone")]
    return {"actions": len(acting), "bytes": sum(i.size for i in acting),
            "failed": sum(1 for i in items if i.status == "failed"),
            "kept": sum(1 for i in items if i.action == "keep")}


def report_lines(rows: List[Item]) -> List[str]:
    """One line per item; runs of more than GROUP_MIN items with the same action, reason, and outcome become one."""
    lines: List[str] = []
    i = 0
    while i < len(rows):
        j = i
        key = (rows[i].action, rows[i].reason, rows[i].status)
        while j + 1 < len(rows) and (rows[j + 1].action, rows[j + 1].reason, rows[j + 1].status) == key:
            j += 1
        group = rows[i:j + 1] if j - i + 1 > GROUP_MIN else [rows[i]]
        first = group[0]
        failed = [g for g in group if g.message]
        state = "" if first.status == "planned" else f" [{first.status}" + (
            f": {failed[0].message}" if failed else "") + "]"
        size = sum(g.size for g in group)
        target = first.target if len(group) == 1 else f"{first.target} and {len(group) - 1} more"
        line = f"{MARK[first.action]:<6} {target}{' ' + human_size(size) if size else ''}  {first.reason}{state}"
        lines.append("  " + clean(line))
        i += len(group)
    return lines


def print_report(ctx: Context, items: List[Item], free_before: int, free_after: Optional[int]) -> None:
    mode = "applied" if ctx.options.apply else "dry run; add --apply to act"
    print(f"cleanup of {clean(ctx.root)} ({mode})")
    for section in ctx.options.sections:
        rows = [i for i in items if i.section == section]
        print(f"\n== {section}" + ("" if rows else ": nothing to do"))
        for line in report_lines(rows):
            print(line)
    for note in ctx.notes:
        print(f"\nNote: {clean(note)}")
    total = summary(items)
    verb = "freed" if ctx.options.apply else "would free"
    print(f"\nTotal: {total['actions']} action(s), {verb} about {human_size(total['bytes'])} "
          f"(images and caches are estimates); kept {total['kept']}; failed {total['failed']}.")
    line = f"Disk free on {ctx.root.anchor or '/'}: {human_size(free_before)}"
    if free_after is not None:
        line += f" before, {human_size(free_after)} after ({human_size(free_after - free_before)} freed)"
    print(line)


# --------------------------------------------------------------------------------------------------------- cli

def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    # No abbreviations: crew-guard matches `--apply` literally, so `--app` must not mean it.
    parser = argparse.ArgumentParser(prog="cleanup.py", description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--dir", default=".", help="the project folder (default: the current folder)")
    parser.add_argument("--only", default="", help="comma-separated sections: " + ",".join(SECTIONS))
    parser.add_argument("--apply", action="store_true", help="act on the plan (default: dry run)")
    parser.add_argument("--trash", action="store_true", help="empty the project's trash/ (alone: only that)")
    parser.add_argument("--include-secrets", action="store_true",
                        help="with --trash: also remove entries holding credential-named files (default: kept)")
    parser.add_argument("--json", action="store_true", help="print the plan or result as JSON")
    parser.add_argument("--keep-days", type=int, default=KEEP_DAYS, help=f".cache age to remove (default {KEEP_DAYS})")
    parser.add_argument("--keep-tags", type=int, default=KEEP_TAGS, help=f"newest image tags kept (default {KEEP_TAGS})")
    parser.add_argument("--go-cache-limit", type=float, default=GO_CACHE_LIMIT_GIB,
                        help=f"GiB of Go build cache allowed (default {GO_CACHE_LIMIT_GIB:g})")
    parser.add_argument("--deps", action="store_true", help="also virtual environments, node_modules, Go modules")
    parser.add_argument("--unused-images", action="store_true", help="also unused images older than --keep-days")
    parser.add_argument("--remove-volume", action="append", default=[], metavar="NAME",
                        help="remove this unused named volume (repeatable)")
    parser.add_argument("--context", action="append", default=[], metavar="NAME",
                        help="act on this Docker context only, local or remote (repeatable)")
    args = parser.parse_args(argv)
    sections = tuple(s.strip() for s in args.only.split(",") if s.strip()) or (() if args.trash else SECTIONS)
    unknown = [s for s in sections if s not in SECTIONS]
    if unknown:
        parser.error(f"unknown section(s): {', '.join(unknown)}; choose from {', '.join(SECTIONS)}")
    if args.keep_days < 1 or args.keep_tags < 1 or args.go_cache_limit < 0:
        parser.error("--keep-days and --keep-tags must be at least 1, --go-cache-limit at least 0")
    if args.include_secrets and not args.trash:
        parser.error("--include-secrets only goes with --trash")
    if not Path(os.path.expanduser(args.dir)).is_dir():
        parser.error(f"--dir {args.dir}: not a folder")
    args.sections = tuple(s for s in SECTIONS if s in sections) + ((TRASH,) if args.trash else ())
    return args


def main(argv: Optional[List[str]] = None) -> int:
    try:
        args = parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code == 0 else EXIT_USAGE
    options = Options(apply=args.apply, sections=args.sections, keep_days=args.keep_days, keep_tags=args.keep_tags,
                      go_cache_limit=args.go_cache_limit, deps=args.deps, unused_images=args.unused_images,
                      remove_volumes=tuple(args.remove_volume), contexts=tuple(args.context),
                      trash_secrets=args.include_secrets)
    ctx = Context(Path(os.path.expanduser(args.dir)).resolve(), options)
    unsafe = unsafe_root(ctx.root) if set(options.sections) & set(PROJECT_SECTIONS) else None
    if unsafe:
        print(f"cleanup.py: refusing {clean(ctx.root)}: {unsafe}. Run it in a project folder, or pass "
              "--only lang,docker for the machine-wide sections.", file=sys.stderr)
        return EXIT_USAGE
    free_before = shutil.disk_usage(ctx.root).free
    items = make_plan(ctx)
    free_after = None
    if options.apply:
        apply_plan(ctx, items)
        free_after = shutil.disk_usage(ctx.root).free
    if args.json:
        print(json.dumps({"root": str(ctx.root), "apply": options.apply, "sections": list(options.sections),
                          "items": [{k: v for k, v in asdict(i).items() if k not in ("timeout", "verify")} for i in items],
                          "summary": summary(items), "notes": ctx.notes,
                          "disk_free": {"before": free_before, "after": free_after}}, indent=1))
    else:
        print_report(ctx, items, free_before, free_after)
    return EXIT_FAILED if any(i.status == "failed" for i in items) else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
