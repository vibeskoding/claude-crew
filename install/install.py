#!/usr/bin/env python3
"""claude-crew installer.

Installs the working agreement (CLAUDE.md, settings) and, optionally, role agents
with the skills they use into a project's `.claude/` folder or the user's global
Claude Code configuration. Python 3.8+, standard library only.

Every run plans first. `--dry-run` prints the plan and changes nothing. A real run
holds a lock, backs up every file it changes or removes before writing anything,
rolls back by itself if a write fails, and prints the command that restores the
backup. A restore never discards a file: a file changed since the install is saved
into the backup first, or left in place. Times shown or written for people use the
device's local time zone with its UTC offset.

Exit codes: 0 done; 2 usage; 3 a decision is needed (an existing setup needs
--mode) or another run holds the lock; 4 the source failed its integrity check;
5 a file the installer must read is invalid; 6 a file operation failed (the
output says whether the changes were rolled back); 130 interrupted (Ctrl-C;
changes already made are rolled back the same way).
"""
from __future__ import annotations

import argparse
import codecs
import datetime
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

try:  # zip compression needs zlib, which minimal Python builds may lack
    import zlib  # noqa: F401
    ZIP_COMPRESSION = zipfile.ZIP_DEFLATED
except ImportError:  # pragma: no cover
    ZIP_COMPRESSION = zipfile.ZIP_STORED

BEGIN_MD = "<!-- claude-crew:begin (managed block; replaced on update, edit outside it) -->"
END_MD = "<!-- claude-crew:end -->"
BEGIN_GI = "# >>> claude-crew (managed) >>>"
END_GI = "# <<< claude-crew (managed) <<<"
MANIFEST = ".claude-crew.json"
LOCK = ".claude-crew.lock"
BACKUP_FORMAT = 2
PLUGIN_PREFIX = "agent-crew:"  # the plugin's namespace; an install uses bare names
CHECKSUM_FOLDERS = ("agents", "skills", "templates", "install", ".claude-plugin")  # SHA256SUMS covers these (scripts/release.py)
PERSONAL_NOTES = ("\n## Personal notes\n<!-- Add your own notes here; the installer never changes text "
                  "outside the claude-crew block. -->\n")
MAX_AGENTS_ENV = "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"
GUARD_DIR = "claude-crew"                   # runtime folder in the config dir: the guard hook, ccrew, the CLI catalog
# Written in this order: crew_guard.py, which every tool call runs, comes after all it loads.
GUARD_FILES = ("guard_lazy.py", "guard_lexer.py", "guard_options.py", "guard_paths.py", "guard_vars.py", "guard_moves.py", "guard_repo.py",
               "guard_cache.py", "ccrew.py", "permissions.json", "update.py", "sessions.py", "agent_watch.py",
               "cleanup.py", "progress.py", "decide.py", "gpu.py", "gpu_probe.mjs", "crewoff.py", "prefs.py", "todo_core.py", "todo.py", "redact.py", "guard_core.py", "crew_guard.py")
GUARD_CORE = "guard_core.py"                # the guard itself; a runtime folder without it has no use for a cache
GUARD_CACHES = "guard-*.cache"              # its compiled code, in the runtime folder of the user's config (guard_cache.py)
GUARD_CACHE_TIMEOUT_S = 60
UPDATE_MARK = "update.py"                   # identifies the updater's SessionStart hook in settings
DECIDE_MARK = "decide.py"                   # identifies the decision mode's SessionStart hook in settings
DECIDE_HOOK_TIMEOUT_S = 10
CREWOFF_MARK = "crewoff.py"                 # identifies the crew switch's SessionStart, UserPromptSubmit, and PreToolUse hooks
# The tools crewoff.py gate looks at: claude-crew's own agents and skills (Agent, Task, Skill), and the ways to schedule the
# words "ccrew on" as a prompt (CronCreate, ScheduleWakeup, a /loop skill call, a write to loop.md or scheduled_tasks.json).
CREWOFF_MATCHER = "Agent|Task|Skill|CronCreate|ScheduleWakeup|Write|Edit|MultiEdit|Bash"
CREWOFF_HOOK_TIMEOUT_S = 10
PREFS_MARK = "prefs.py"                     # identifies the profile's PreToolUse hook on the subagent tool in settings
PREFS_MATCHER = "Agent|Task"                # prefs.py agent fills a missing model or effort of a claude-crew agent
PREFS_HOOK_TIMEOUT_S = 10
TODO_MARK = "todo.py"                       # identifies the live progress hooks and status line in settings
TODO_HOOKS = (("UserPromptSubmit", "prompt"), ("PostToolBatch", "tick"), ("Stop", "stop"))  # event -> todo.py verb
TODO_HOOK_TIMEOUT_S = 10
TODO_ALLOW_RULE = "Bash(ccrew todo:*)"      # with the todo.py form next to it: no prompt for a progress update
STATUSLINE_STORE = "statusline.json"        # <runtime>/statusline.json: the user's own status line, which todo.py's runs
STATUSLINE_STORE_MODE = 0o600               # todo.py runs the command it holds only when no one else can read or write it
BAND_DIR = "band"                           # <runtime>/band: a marketplace folder with the mod that draws the progress
BAND_FILES = (".claude-plugin/marketplace.json", "ccrew-progress/.claude-plugin/plugin.json",
              "ccrew-progress/hooks/hooks.json", "ccrew-progress/hooks/register.js",
              "ccrew-progress/hooks/narrator.js")  # its tests are not installed
BAND_MARKETPLACE = "claude-crew-band"
BAND_PLUGIN_ID = f"ccrew-progress@{BAND_MARKETPLACE}"
BAND_CLI_TIMEOUT_S = 60
BAND_MIN_CLAUDE = (2, 1, 287)               # the first Claude Code that runs mods
BAND_VERSION_TIMEOUT_S = 5
FAIL_OPEN = " || exit 0"                   # ends the profile and progress hook commands: a missing script never blocks
ASK_GATE_MATCHER = "AskUserQuestion"        # the tool decide.py ask-gate nudges in auto mode
WATCH_MARK = "agent_watch.py"               # identifies the agent watchdog's PostToolUse and SubagentStop hooks in settings
WATCH_MATCHER = "Agent|Task"                # the subagent tool (Task is its former name)
WATCH_HOOK_TIMEOUT_S = 10
UPDATE_STATE = "update.json"                # <runtime>/update.json: policy, repository, last check, last result
UPDATE_POLICIES = ("auto", "notify", "off")
UPDATE_HOOK_TIMEOUT_S = 10
DEFAULT_UPDATE_REPO = "https://github.com/vibeskoding/claude-crew.git"
# Skills renamed between releases: old name -> new name. Kept here, not in categories.json, because it is migration
# history that every later release must still know (a user can update from any earlier one); the table is inert
# until the source ships the new skill and no longer ships the old one. Never remove an entry.
RENAMED_SKILLS = {"workspace-cleanup": "ccrew-cleanup", "workspace-progress": "ccrew-progress",
                  "session-manager": "ccrew-sessions", "ccrew-decide": "ccrew-agent-decision",
                  "ccrew-profile": "ccrew-agent-profile"}
GUARD_MARK = "crew_guard.py"                # identifies the guard's hook in settings
LOCAL_MODE_FILE = "claude-crew.local.json"  # project: .claude/claude-crew.local.json, personal and git-ignored
GLOBAL_MODE_FILE = "mode.json"              # global: <config>/claude-crew/mode.json
PERMISSION_MODES = ("strict", "ask", "yolo")
MODE_RANK = {"strict": 0, "ask": 1, "yolo": 2}  # a project folder may only choose a mode stricter than the user's config
GUARD_TIMEOUT_S = 10
# v0.2 wrote these as settings rules. crew-guard covers them in every mode, so an update removes them.
LEGACY_PERMISSIONS = {"deny": ("Read(./.env)", "Read(./.env.*)"), "ask": ("Bash(rm -rf *)", "Bash(git push *)")}
# Catalog groups for local tools (files, text, processes, HTTP clients, claude-crew itself): not listed as resource CLIs.
NOT_RESOURCE_CLIS = {"core-read", "rm", "dd", "find", "read-by-options", "chmod", "kill", "sudo", "perl", "crontab",
                     "systemctl", "service", "yq", "shell-builtins", "curl", "wget", "httpie",
                     "ccrew", "update.py", "sessions.py", "agent_watch.py", "cleanup.py", "progress.py", "decide.py", "gpu.py",
                     "prefs.py", "todo.py"}
AGENT_TEAMS_ENV = "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"
AGENT_TEAMS_OFF = "Agent teams (experimental) off."
CAP_FLAGS = {"max_agents": "--max-agents", "max_heavy_jobs": "--max-heavy-jobs"}
PLACEHOLDER = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
SKILL_OVERRIDES = "skillOverrides"          # settings.json: how Claude Code lists a skill
NAME_ONLY = "name-only"                     # listed without its description; agents' preloads are unaffected
RETIRED_PREFIX = ("CLAUDE_CODE_SHELL_PREFIX", "redact.py")  # 0.5.1 set it; MCP servers could not start
SKILL_REF = re.compile(re.escape(PLUGIN_PREFIX) + r"([a-z0-9][a-z0-9-]*)")
SKILLSET_ROW = re.compile(r"^\| .+ \| `" + re.escape(PLUGIN_PREFIX) + r"([a-z0-9][a-z0-9-]*)` \|$", re.M)
ROUTING_ROW = re.compile(r"^\| ([a-z0-9-]+) \|")
FQ_OLD = ("Always use the fully qualified names below; bare names can collide with "
          "built-in or other plugins' skills.")
FQ_NEW = "Use the skill names below exactly as written."
ROUTING_OLD = f"Agent names are fully qualified as `{PLUGIN_PREFIX}<name>` when you delegate."
ROUTING_NEW = ("Route only to agents that are installed (`.claude/agents/` in the project, "
               "`~/.claude/agents/` globally). For a role that is not installed, do the work "
               "in the main session or recommend installing its category.")

# Machine-limit guidance, rendered into the CLAUDE.md "Machine limits" section and the subagent cap in settings.
DEFAULT_MAX_AGENTS = 20  # Claude Code's own CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS default (env-vars docs, 2026-11-29).
                         # Subagents run inside the Claude Code process and cost API tokens, not local CPU or RAM,
                         # so the machine does not bound them; heavy local jobs are what the machine limits.
OS_RESERVE_GB = 4        # RAM kept free for the operating system and the user's own applications
GB_PER_HEAVY_JOB = 2     # assumption: one heavy local job (a build, a test suite, a container, a browser) peaks near 2 GB
ASSUMED_RAM_GB = 8       # used, with a note, when total RAM cannot be read
GIB = 1024 ** 3
CGROUP_ROOT = Path("/sys/fs/cgroup")        # cgroup v2 mount (Linux, containers)
PROC_SELF_CGROUP = Path("/proc/self/cgroup")

EXIT_OK, EXIT_USAGE, EXIT_DECISION, EXIT_INTEGRITY, EXIT_INVALID, EXIT_IO = 0, 2, 3, 4, 5, 6
EXIT_INTERRUPTED = 130
EXIT_CODES_HELP = ("exit codes: 0 done; 2 usage; 3 an existing setup needs --mode, or another run holds the lock; "
                   "4 integrity failure in the source; 5 a file the installer must read is invalid; "
                   "6 a file operation failed (the output says whether the changes were rolled back); "
                   "130 interrupted (changes already made are rolled back)")


class SetupError(Exception):
    """An expected failure with its exit code; `extra` goes into the JSON error output."""

    def __init__(self, message: str, code: int, **extra) -> None:
        super().__init__(message)
        self.code = code
        self.extra = extra


class ApplyError(Exception):
    """A write failed or was interrupted after the backup was made; carries the outcome of the automatic rollback."""

    def __init__(self, message: str, backup: Path, rolled_back: bool, rollback_error=None, code: int = EXIT_IO) -> None:
        super().__init__(message)
        self.backup = backup
        self.rolled_back = rolled_back
        self.rollback_error = rollback_error
        self.code = code


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bytes(path: Path):
    return path.read_bytes() if path.is_file() else None


def decode(data: bytes, path: Path) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SetupError(f"{path} is not UTF-8 text; fix or move it, then rerun", EXIT_INVALID) from exc


def get_as(mapping, key, kind, default=None):
    """mapping[key] when `mapping` is a dict and the value has the expected type, else `default`."""
    value = mapping.get(key) if isinstance(mapping, dict) else None
    return value if isinstance(value, kind) else default


def runs_script(command: str, script: str) -> bool:
    """True when `command` runs claude-crew's runtime script `script`, from any config or project folder: the path ends in
    `claude-crew/<script>` (either slash, so a Windows path counts) with no name character around it. A foreign hook that
    only mentions the file name (`check_prefs.py`, `my-claude-crew/prefs.py`) does not match. O(len(command))."""
    path = f"{GUARD_DIR}/{script}"
    for found in re.finditer(re.escape(path), str(command).replace("\\", "/")):
        text = found.string
        before = text[found.start() - 1] if found.start() else "/"
        after = text[found.end()] if found.end() < len(text) else " "
        if not (before.isalnum() or before in "_.-") and not (after.isalnum() or after in "_.-"):
            return True
    return False


def without_mark(entries: list, mark: str) -> list:
    """Hook groups with every hook that runs the runtime script `mark` removed (see `runs_script`); emptied groups go,
    foreign entries stay."""
    kept_entries = []
    for entry in entries:
        inner = get_as(entry, "hooks", list) if isinstance(entry, dict) else None
        if inner is None:
            kept_entries.append(entry)
            continue
        kept = [h for h in inner if not (isinstance(h, dict) and runs_script(h.get("command", ""), mark))]
        if kept:
            kept_entries.append(dict(entry, hooks=kept))
    return kept_entries


def local_now() -> datetime.datetime:
    """Now in the device's local time zone, with its UTC offset (standard library; works on Windows)."""
    return datetime.datetime.now().astimezone()


def local_stamp() -> str:
    """Backup folder stamp such as 20261128-050800+0700: sortable, local, with the offset."""
    return local_now().strftime("%Y%m%d-%H%M%S%z")


def local_date() -> str:
    return local_now().strftime("%Y-%m-%d")


def local_iso() -> str:
    """ISO 8601 with the local offset, such as 2026-11-28T05:08:00+07:00."""
    return local_now().isoformat(timespec="seconds")


def within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def safe_rel(rel) -> bool:
    """True for a relative path that stays inside its base: not absolute, no drive, no '..'."""
    if not isinstance(rel, str) or not rel or "\0" in rel:
        return False
    if rel.startswith(("/", "\\")) or PureWindowsPath(rel).drive or PurePosixPath(rel).is_absolute():
        return False
    return ".." not in re.split(r"[\\/]", rel)


def inside_without_links(path: Path, base: Path) -> bool:
    """True when `path` lies below `base` and neither it nor any folder between `base` and it is a symlink, so a removal
    cannot leave the install (CWE-59). The real path must stay inside the real `base` as well."""
    try:
        parts = path.relative_to(base).parts
    except ValueError:
        return False
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            return False
    real_base = os.path.realpath(base)
    return os.path.realpath(path).startswith(real_base + os.sep)


def config_mode(lay) -> str:
    """The mode your config sets for every project (mode.json in the global runtime folder): ask when nothing is set,
    strict when the file is invalid."""
    data = read_bytes(lay.global_config / GUARD_DIR / GLOBAL_MODE_FILE)
    if data is None:
        return "ask"
    try:
        body = json.loads(data.decode("utf-8-sig"))
        mode = body.get("mode", "ask" if "projects" in body else None)
    except (ValueError, AttributeError, TypeError):
        mode = None
    return mode if mode in PERMISSION_MODES else "strict"


def dump_json(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def stored_status_line(data):
    """The user's own status line in the bytes of <runtime>/statusline.json, or None when there is none to read."""
    try:
        body = json.loads(data.decode("utf-8-sig")) if data is not None else None
    except ValueError:
        return None
    return get_as(body, "original", dict)


def canonical(value) -> str:
    """A hashable, order-independent key for any JSON value."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def checksum_matches(data: bytes, digest: str) -> bool:
    if sha256(data) == digest:
        return True
    # A text file checked out with CRLF endings (core.autocrlf) still matches its LF original.
    return b"\0" not in data and b"\r\n" in data and sha256(data.replace(b"\r\n", b"\n")) == digest


def checksum_files(root: Path) -> list:
    """Every file SHA256SUMS must list: the CHECKSUM_FOLDERS, without __pycache__ folders or .pyc files."""
    out = []
    for top in CHECKSUM_FOLDERS:
        for path in sorted((root / top).rglob("*")):
            rel = path.relative_to(root)
            if path.is_file() and "__pycache__" not in rel.parts and path.suffix != ".pyc":
                out.append(rel.as_posix())
    return out


class TextFile:
    """An existing target file's text plus its BOM and newline style, so it is written back the same way."""

    def __init__(self, data: bytes, path: Path) -> None:
        self.bom = data.startswith(codecs.BOM_UTF8)
        self.text = decode(data[len(codecs.BOM_UTF8):] if self.bom else data, path)
        crlf = self.text.count("\r\n")
        self.newline = "\r\n" if crlf and crlf >= self.text.count("\n") - crlf else "\n"

    def encode(self, text: str) -> bytes:
        return (codecs.BOM_UTF8 if self.bom else b"") + text.encode("utf-8")


def with_newline(text: str, newline: str) -> str:
    """Convert LF text to the given newline style."""
    return text if newline == "\n" else text.replace("\r\n", "\n").replace("\n", newline)


# ---------------------------------------------------------------- file operations

def has_mode(path: Path, mode) -> bool:
    """True when `path` has the file mode asked for; none asked for, or a system without POSIX modes, counts as yes."""
    return mode is None or os.name != "posix" or stat.S_IMODE(path.stat().st_mode) == mode


def default_file_mode() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def write_atomic(dest: Path, data: bytes, mode=None) -> None:
    """Write through a unique temporary file in the same folder; keep the existing mode unless `mode` is given."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + dest.name + ".", suffix=".claude-crew.tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        elif dest.is_file():
            shutil.copymode(str(dest), tmp)
        else:
            os.chmod(tmp, default_file_mode())
        os.replace(tmp, str(dest))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_zip(path: Path, members) -> None:
    """Create a new zip, never overwriting one, from (name, data, mode) members, stamped with local time."""
    stamp = local_now().timetuple()[:6]
    with zipfile.ZipFile(str(path), "x", compression=ZIP_COMPRESSION) as archive:
        for name, data, mode in members:
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = ZIP_COMPRESSION
            info.external_attr = ((stat.S_IFREG | (0o644 if mode is None else mode)) & 0xFFFF) << 16
            archive.writestr(info, data)


def prune_empty_dirs(start: Path, stops, base: Path) -> None:
    """Remove empty folders from `start` upwards; stop at a folder in `stops`, at `base`, or at the first non-empty one."""
    stops = set(stops)
    folder = start
    while folder not in stops and folder != base and within(folder, base):
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


# ---------------------------------------------------------------- machine

def meminfo_total(text: str):
    match = re.search(r"^MemTotal:\s+(\d+)\s*kB", text, re.M)
    return int(match.group(1)) * 1024 if match else None


def ram_bytes():
    """Total physical RAM in bytes, or None when it cannot be read."""
    try:
        if sys.platform.startswith("linux"):
            return meminfo_total(Path("/proc/meminfo").read_text(encoding="ascii", errors="replace"))
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 universal_newlines=True, timeout=10, check=True).stdout
            return int(out.strip())
        if os.name == "nt":
            import ctypes

            class MemoryStatusEx(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = MemoryStatusEx()
            status.dwLength = ctypes.sizeof(MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys)
    except (OSError, ValueError, AttributeError, ImportError, subprocess.SubprocessError):
        return None
    return None


def available_cpus():
    """CPUs this process may run on: the affinity mask where the OS has one, else the CPU count."""
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count()


def cgroup_dirs(root: Path = None, proc: Path = None) -> list:
    """This process's cgroup v2 folder and its parents up to the mount root; empty without cgroup v2."""
    root = root or CGROUP_ROOT
    proc = proc or PROC_SELF_CGROUP
    if not (root / "cgroup.controllers").is_file():
        return []
    try:
        lines = proc.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        lines = []
    own = next((line[3:] for line in lines if line.startswith("0::")), "/").strip().strip("/")
    leaf = root / own if own else root
    if ".." in PurePosixPath(own).parts or not leaf.is_dir():
        leaf = root
    dirs = [leaf]
    while dirs[-1] != root:
        dirs.append(dirs[-1].parent)
    return dirs


def cgroup_fields(folder: Path, name: str) -> list:
    try:
        return (folder / name).read_text(encoding="ascii", errors="replace").split()
    except OSError:
        return []


def cgroup_cpu_limit(dirs):
    """Whole CPUs allowed by cgroup v2 cpu.max (quota / period, rounded down, at least 1); None when unlimited."""
    limits = []
    for folder in dirs:
        fields = cgroup_fields(folder, "cpu.max")
        if len(fields) == 2 and fields[0].isdigit() and fields[1].isdigit() and int(fields[1]) > 0:
            limits.append(max(1, int(fields[0]) // int(fields[1])))
    return min(limits) if limits else None


def cgroup_memory_limit(dirs):
    """Bytes allowed by cgroup v2 memory.max; None when it is 'max' or absent."""
    limits = []
    for folder in dirs:
        fields = cgroup_fields(folder, "memory.max")
        if len(fields) == 1 and fields[0].isdigit():
            limits.append(int(fields[0]))
    return min(limits) if limits else None


def measure_machine():
    """(CPU cores, RAM in whole GB rounded down or None), within this process's CPU affinity and cgroup v2 limits."""
    dirs = cgroup_dirs()
    cores = available_cpus()
    cpu_limit = cgroup_cpu_limit(dirs)
    if cpu_limit:
        cores = min(cores, cpu_limit) if cores else cpu_limit
    ram = ram_bytes()
    memory_limit = cgroup_memory_limit(dirs)
    if memory_limit:
        ram = min(ram, memory_limit) if ram else memory_limit
    return cores, (ram // GIB if ram else None)


def machine_caps(cores: int, ram_gb: int):
    """(max agents, max heavy jobs). Agents: Claude Code's default, whatever the machine. Heavy jobs keep half
    the CPU and OS_RESERVE_GB of RAM free."""
    max_agents = DEFAULT_MAX_AGENTS
    max_heavy_jobs = max(1, min(cores // 2, (ram_gb - OS_RESERVE_GB) // GB_PER_HEAVY_JOB))
    return max_agents, max_heavy_jobs


def cap_argument(value, flag: str):
    """None (flag omitted), 'auto' (clear a saved override), or a positive integer."""
    if value is None:
        return None
    if value.strip().lower() == "auto":
        return "auto"
    if not re.fullmatch(r"[0-9]+", value.strip()) or int(value) < 1:
        raise SetupError(f"{flag} must be a positive integer or 'auto', got {value!r}", EXIT_USAGE)
    return int(value)


def saved_overrides(old: dict) -> dict:
    return {k: v for k, v in get_as(old, "overrides", dict, {}).items()
            if k in CAP_FLAGS and isinstance(v, int) and not isinstance(v, bool) and v >= 1}


def resolve_machine(prev, max_agents=None, max_heavy_jobs=None):
    """The machine record for this run, and notes about anything assumed or reused.

    An override given on the command line is saved in the manifest and reused when the flag is omitted;
    'auto' clears it back to the default (agents) or the measured value (heavy jobs).
    """
    notes = []
    cores, ram_gb = measure_machine()
    if not cores or cores < 1:
        cores = 1
        notes.append("The CPU count could not be read; assumed 1 core.")
    if ram_gb is None:
        ram_gb = ASSUMED_RAM_GB
        notes.append(f"Total RAM could not be read; assumed {ASSUMED_RAM_GB} GB. "
                     "Use --max-heavy-jobs to set the heavy-job limit yourself.")
    old = get_as(prev, "machine", dict, {})
    overrides = saved_overrides(old)
    for key, arg in (("max_agents", max_agents), ("max_heavy_jobs", max_heavy_jobs)):
        if arg == "auto":
            overrides.pop(key, None)
        elif arg is not None:
            overrides[key] = arg
        elif key in overrides:
            notes.append(f"Kept your saved {CAP_FLAGS[key]} {overrides[key]}; pass {CAP_FLAGS[key]} auto for the default.")
    agents, heavy = machine_caps(cores, ram_gb)
    machine = {"cores": cores, "ram_gb": ram_gb,
               "max_agents": overrides.get("max_agents", agents), "max_heavy_jobs": overrides.get("max_heavy_jobs", heavy),
               "measured_at": local_date(), "overrides": dict(sorted(overrides.items()))}
    same = old.get("measured_at") and all(
        old.get(key) == machine[key] for key in ("cores", "ram_gb", "max_agents", "max_heavy_jobs"))
    if same:  # keep the date so an unchanged machine does not rewrite the block every day
        machine["measured_at"] = old["measured_at"]
    return machine, notes


def machine_line(machine: dict) -> str:
    line = (f"Machine: {machine['cores']} cores, {machine['ram_gb']} GB RAM → max {machine['max_agents']} agents, "
            f"{machine['max_heavy_jobs']} heavy jobs")
    if machine.get("overrides"):
        names = {"max_agents": "agents", "max_heavy_jobs": "heavy jobs"}
        line += " (set by you: " + ", ".join(names[k] for k in machine["overrides"]) + ")"
    return line


def render(text: str, values: dict, name: str) -> str:
    """Fill {{NAME}} placeholders; an unknown one means the template and the installer do not match."""
    unknown = sorted({name_ for name_ in PLACEHOLDER.findall(text) if name_ not in values})
    if unknown:
        raise SetupError(f"templates/{name} has unknown placeholders ({', '.join(unknown)}); "
                         "use the installer from the same checkout", EXIT_INTEGRITY)
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


# ---------------------------------------------------------------- source

class Source:
    """A checkout of this repository: agents/, skills/, templates/, install/."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        for need in ("agents", "skills", "templates", "install/categories.json"):
            if not (self.root / need).exists():
                raise SetupError(f"source {self.root} has no {need}; point --source at the repository root", EXIT_USAGE)
        try:
            cat = json.loads(self.read_text(self.root / "install/categories.json"))
            self.categories = cat["categories"]
            self.always_skills = cat["always_skills"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SetupError(f"{self.root / 'install/categories.json'} is not a valid category list ({exc})", EXIT_INTEGRITY) from exc
        self.agent_names = sorted(p.stem for p in (self.root / "agents").glob("*.md"))
        self.skill_names = sorted(p.name for p in (self.root / "skills").iterdir() if (p / "SKILL.md").is_file())
        try:
            plugin = json.loads((self.root / ".claude-plugin/plugin.json").read_bytes().decode("utf-8-sig"))
            self.version = plugin["version"]
        except (OSError, KeyError, ValueError, TypeError):
            self.version = "unknown"

    def read_text(self, path: Path) -> str:
        """A source text file as UTF-8 with LF endings; anything that is not UTF-8 means a damaged checkout."""
        try:
            text = path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SetupError(f"source file {path} is not UTF-8 text; the checkout may be damaged", EXIT_INTEGRITY) from exc
        return text.replace("\r\n", "\n")

    def template(self, name: str) -> str:
        return self.read_text(self.root / "templates" / name)

    def verify_integrity(self) -> int:
        """Check SHA256SUMS: every listed file matches, and every file it must cover is listed.

        Returns the number of files checked (0 when SHA256SUMS is absent).
        """
        sums = self.root / "SHA256SUMS"
        if not sums.is_file():
            return 0
        bad, listed = [], set()
        for line in self.read_text(sums).splitlines():
            if not line.strip():
                continue
            parts = line.split(None, 1)
            if len(parts) != 2 or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
                raise SetupError(f"{sums} has a malformed line: {line[:80]!r}", EXIT_INTEGRITY)
            digest, rel = parts[0].lower(), parts[1].strip().lstrip("*")
            listed.add(rel)
            data = read_bytes(self.root / rel) if safe_rel(rel) else None
            if data is None or not checksum_matches(data, digest):
                bad.append(rel)
        unlisted = [rel for rel in checksum_files(self.root) if rel not in listed]
        problems = []
        for label, items in (("integrity check failed for", bad), ("not listed in SHA256SUMS", unlisted)):
            if items:
                problems.append(f"{label}: " + ", ".join(items[:10]) + ("" if len(items) <= 10 else f" and {len(items) - 10} more"))
        if problems:
            raise SetupError("; ".join(problems), EXIT_INTEGRITY)
        return len(listed)

    def agents_for(self, category_ids) -> list:
        index = {c["id"]: c for c in self.categories}
        unknown = [c for c in category_ids if c not in index]
        if unknown:
            raise SetupError("unknown categories: " + ", ".join(unknown) +
                             "; valid: " + ", ".join(index), EXIT_USAGE)
        names = []
        for cid in category_ids:
            for agent in index[cid]["agents"]:
                if agent not in names:
                    names.append(agent)
        missing = [a for a in names if a not in self.agent_names]
        if missing:
            raise SetupError("categories.json names agents with no file: " + ", ".join(missing), EXIT_INTEGRITY)
        return names

    def skill_refs(self, text: str) -> set:
        """Skills a text names directly: `agent-crew:` references, backticked names, and ../name/ links."""
        refs = set(SKILL_REF.findall(text))
        refs |= set(re.findall(r"`([a-z0-9][a-z0-9-]*)`", text))
        refs |= set(re.findall(r"\]\(\.\./([a-z0-9][a-z0-9-]*)/", text))
        return {r for r in refs if r in self.skill_names}

    def skillset(self, agent: str) -> set:
        """The skills in an agent's Skillset table."""
        text = self.read_text(self.root / "agents" / f"{agent}.md")
        return {s for s in SKILLSET_ROW.findall(text) if s in self.skill_names}

    # Complexity: O(B) time for B bytes of agent and table-skill files read, O(S) space for S skill names.
    def skill_closure(self, agents) -> list:
        """The agents' Skillset-table skills and the always-skills, plus the skills any of them reference
        directly. One level only: references of references are not followed."""
        always = {s for s in self.always_skills if s in self.skill_names}
        table = set()
        for agent in agents:
            table |= self.skillset(agent)
        chosen = table | always
        for name in sorted(chosen):
            for md in sorted((self.root / "skills" / name).rglob("*.md")):
                chosen |= self.skill_refs(self.read_text(md))
        return sorted(chosen)


def transform(text: str, rel: str, installed_agents, all_agents) -> str:
    """Adapt plugin text to a .claude install: bare names, routing limited to installed agents."""
    text = text.replace(FQ_OLD, FQ_NEW).replace(ROUTING_OLD, ROUTING_NEW)
    text = text.replace(PLUGIN_PREFIX, "")
    if rel.endswith("skills/orchestration/routing.md"):
        text = filter_routing(text, set(installed_agents), set(all_agents))
    return text


def row_agent(line: str):
    """The agent name of a routing table row such as '| tech-lead | … |', else None."""
    match = ROUTING_ROW.match(line)
    return match.group(1) if match else None


# Complexity: O(L) time and space for L lines of routing.md.
def filter_routing(text: str, keep: set, known: set) -> str:
    """Drop rows for agents that are not installed, and sections whose agent table is left empty."""
    sections, current = [], []
    for line in text.splitlines(keepends=True):
        if line.startswith("## ") and current:
            sections.append(current)
            current = []
        current.append(line)
    sections.append(current)
    out = []
    for section in sections:
        names = [row_agent(line) for line in section]
        listed = [name for name in names if name in known]
        if listed and not any(name in keep for name in listed):
            continue
        out.extend(line for line, name in zip(section, names) if name not in known or name in keep)
    return "".join(out)


# ---------------------------------------------------------------- target

class Layout:
    def __init__(self, scope: str, target: Path, home: Path, config_env) -> None:
        self.scope = scope
        self.global_config = Path(config_env).expanduser().resolve() if config_env else (home / ".claude").resolve()
        if scope == "project":
            self.base = target.resolve()
            self.config = self.base / ".claude"
            self.claude_md = self.base / "CLAUDE.md"
            self.claude_local = self.base / "CLAUDE.local.md"
            self.settings_local = self.config / "settings.local.json"
            self.gitignore = self.base / ".gitignore"
            self.dirs = [self.base / ".cache", self.base / "trash"]
            self.backup_root = self.base / "trash"
        else:
            self.config = self.global_config
            self.base = self.config
            self.claude_md = self.config / "CLAUDE.md"
            self.claude_local = None
            self.settings_local = None
            self.gitignore = None
            self.dirs = []
            self.backup_root = self.config / "backups"
        self.settings = self.config / "settings.json"
        self.agents_dir = self.config / "agents"
        self.skills_dir = self.config / "skills"
        self.manifest = self.config / MANIFEST
        self.runtime = self.config / GUARD_DIR
        self.mode_file = self.config / LOCAL_MODE_FILE if scope == "project" else self.runtime / GLOBAL_MODE_FILE

    def guard_command(self) -> str:
        """The PreToolUse hook command: project installs travel with the repository, global ones use an absolute path."""
        # -I: isolated mode, so nothing planted next to the guard can be imported. Global installs name the interpreter
        # by absolute path, so a python3 planted earlier on PATH is never run; a project travels to other machines,
        # where only `python3` on PATH can be assumed.
        if self.scope == "project":
            return f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/{GUARD_DIR}/{GUARD_MARK}"'
        return f'"{hook_python()}" -I "{self.runtime / GUARD_MARK}"'

    def update_command(self) -> str:
        """The SessionStart hook that checks for releases: never blocks a session (no onFailure block)."""
        if self.scope == "project":
            return f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/{GUARD_DIR}/{UPDATE_MARK}" --hook'
        return f'"{hook_python()}" -I "{self.runtime / UPDATE_MARK}" --hook'

    def decide_command(self, verb: str) -> str:
        """A decision-mode hook, `hook` (SessionStart: the mode and the standing approvals) or `ask-gate` (PreToolUse on
        AskUserQuestion); neither ever blocks."""
        if self.scope == "project":
            return f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/{GUARD_DIR}/{DECIDE_MARK}" {verb}'
        return f'"{hook_python()}" -I "{self.runtime / DECIDE_MARK}" {verb}'

    def crewoff_command(self, verb: str) -> str:
        """A crew-switch hook: `hook` (SessionStart), `prompt` (UserPromptSubmit), or `gate` (PreToolUse on Agent|Task|Skill|CronCreate|ScheduleWakeup|Write|Edit|MultiEdit|Bash);
        none ever blocks a session."""
        if self.scope == "project":
            return f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/{GUARD_DIR}/{CREWOFF_MARK}" {verb}'
        return f'"{hook_python()}" -I "{self.runtime / CREWOFF_MARK}" {verb}'

    def prefs_command(self) -> str:
        """The PreToolUse hook on the subagent tool that applies the profile; it never blocks and never decides."""
        return self.fail_open_command(PREFS_MARK, "agent")

    def fail_open_command(self, script: str, verb: str) -> str:
        """A hook that must never block. A missing script makes Python exit 2, which Claude Code treats as a block, so the
        command ends in `|| exit 0` (sh and cmd); the guard's command stays fail-closed."""
        if self.scope == "project":
            return f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/{GUARD_DIR}/{script}" {verb}{FAIL_OPEN}'
        return f'"{hook_python()}" -I "{self.runtime / script}" {verb}{FAIL_OPEN}'

    def statusline_command(self) -> str:
        """The status line of a global install: todo.py runs the user's own one and adds the progress rows."""
        return f'"{hook_python()}" -I "{self.runtime / TODO_MARK}" line'

    def watch_command(self) -> str:
        """The PostToolUse hook that reminds the orchestrator to watch its background agents; never blocks."""
        if self.scope == "project":
            return f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/{GUARD_DIR}/{WATCH_MARK}" hook'
        return f'"{hook_python()}" -I "{self.runtime / WATCH_MARK}" hook'

    def stop_command(self) -> str:
        """The SubagentStop hook that holds a subagent back once while its background commands still run; fails open."""
        if self.scope == "project":
            return f'python3 -I "$CLAUDE_PROJECT_DIR/.claude/{GUARD_DIR}/{WATCH_MARK}" subagent-stop'
        return f'"{hook_python()}" -I "{self.runtime / WATCH_MARK}" subagent-stop'

    def rel(self, path: Path) -> str:
        return path.relative_to(self.base).as_posix()

    def show(self, path: Path) -> str:
        """A path relative to the base when it is inside it, absolute otherwise."""
        try:
            return self.rel(path)
        except ValueError:
            return str(path)

    def unit_of(self, rel: str):
        """'agent <name>' or 'skill <name>' for a catalog file, None for anything else."""
        path = self.base / rel
        for kind, root in (("agent", self.agents_dir), ("skill", self.skills_dir)):
            try:
                parts = path.relative_to(root).parts
            except ValueError:
                continue
            if parts:
                return f"{kind} {Path(parts[0]).stem if kind == 'agent' else parts[0]}"
        return None

    def has_existing_setup(self) -> bool:
        def present(path: Path) -> bool:
            return path.exists() or path.is_symlink()

        def populated(folder: Path) -> bool:
            return folder.is_dir() and any(p.name != LOCK for p in folder.iterdir())

        if self.scope == "project":
            return populated(self.config) or present(self.claude_md)
        return (present(self.claude_md) or present(self.settings)
                or populated(self.agents_dir) or populated(self.skills_dir))

    def previous_manifest(self):
        data = read_bytes(self.manifest)
        if data is None:
            return None
        try:
            prev = json.loads(TextFile(data, self.manifest).text)
        except ValueError as exc:
            raise SetupError(f"{self.manifest} is not valid JSON; move it aside and rerun", EXIT_INVALID) from exc
        shapes = (("files", dict), ("blocks", dict), ("machine", dict), ("categories", list))
        if not isinstance(prev, dict) or any(key in prev and not isinstance(prev[key], kind) for key, kind in shapes):
            raise SetupError(f"{self.manifest} is not a claude-crew manifest; move it aside and rerun", EXIT_INVALID)
        return prev


class Target:
    """A path the installer may write: its current bytes and, for a symlink, the file it points to."""

    def __init__(self, lay: Layout, path: Path) -> None:
        self.path = path
        self.rel = lay.rel(path)
        self.dest = path
        self.link = None
        if path.is_symlink():
            raw = os.readlink(str(path))
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError) as exc:
                raise SetupError(f"{path} is a symlink that cannot be followed ({exc}); fix the link, then rerun", EXIT_INVALID) from exc
            if not resolved.exists():
                raise SetupError(f"{path} is a dangling symlink (to {raw}); fix or remove the link, then rerun", EXIT_INVALID)
            self.dest = resolved
            self.link = {"target": raw, "resolved": str(resolved)}
        if self.dest.exists() and not self.dest.is_file():
            raise SetupError(f"{path} is not a regular file; move it aside, then rerun", EXIT_INVALID)
        self.data = read_bytes(self.dest)


class Lock:
    """An exclusive lock file in the configuration folder: one installer run at a time."""

    def __init__(self, config: Path) -> None:
        self.config = config
        self.path = config / LOCK
        self.held = False
        self.created_config = False

    def refusal(self) -> SetupError:
        return SetupError(f"another claude-crew run holds the lock {self.path}; wait for it to finish. If no run is "
                          "active, an earlier run was interrupted: move that file to trash and rerun.",
                          EXIT_DECISION, lock=str(self.path))

    def check(self) -> None:
        """For a dry run: refuse while another run holds the lock, without creating anything."""
        if self.path.exists() or self.path.is_symlink():
            raise self.refusal()

    def acquire(self) -> None:
        if not self.config.is_dir():
            self.config.mkdir(parents=True)
            self.created_config = True
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            raise self.refusal() from None
        self.held = True
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "started": local_iso()}) + "\n")

    def release(self) -> None:
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False
        if self.created_config:
            try:
                self.config.rmdir()  # only when this run created it and left it empty
            except OSError:
                pass


# ---------------------------------------------------------------- planning

class Action:
    def __init__(self, kind: str, rel: str, data=None, note: str = "", dest=None, link=None, unit=None, mode=None) -> None:
        self.kind = kind  # create | update | unchanged | conflict | remove | mkdir
        self.rel = rel
        self.data = data
        self.note = note
        self.dest = dest  # the path written: the resolved file for a symlink
        self.link = link
        self.unit = unit
        self.mode = mode  # the file mode to set; None keeps the existing one

    def as_dict(self) -> dict:
        out = {"kind": self.kind, "path": self.rel, "note": self.note}
        if self.unit:
            out["unit"] = self.unit
        return out


def block(begin: str, body: str, end: str) -> str:
    return f"{begin}\n{body.rstrip(chr(10))}\n{end}\n"


def block_hash(text: str) -> str:
    """Hash of a managed block from its begin marker through its end marker, ignoring CRLF versus LF."""
    return sha256(text.replace("\r\n", "\n").rstrip("\n").encode("utf-8"))


# Complexity: O(n·m) time for n characters and a marker of m characters, O(1) extra space.
def find_block(text: str, begin: str, end: str, path: Path):
    """The managed block's match (group 1 is the block), None without markers; unbalanced markers are an error."""
    n_begin, n_end = text.count(begin), text.count(end)
    if n_begin == 0 and n_end == 0:
        return None
    if n_begin != 1 or n_end != 1 or text.index(end) < text.index(begin):
        raise SetupError(f"fix the claude-crew markers in {path}: expected one begin marker followed by one end "
                         f"marker, found {n_begin} begin and {n_end} end; nothing was changed", EXIT_INVALID)
    pattern = re.compile("(" + re.escape(begin) + "(?:(?!" + re.escape(begin) + ").)*?" + re.escape(end) + r")\r?\n?", re.S)
    return pattern.search(text)


def names_skill(text: str, name: str) -> bool:
    """True when `name` appears as a whole skill name: not inside a longer name (my-session-manager, session_manager)."""
    return re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text) is not None


def listed_in_full(skill: str) -> bool:
    """The skills the main session picks by description; every other one is listed by name only."""
    return skill == "orchestration" or skill.startswith("ccrew-")


def merge_settings(existing, template, prefer_existing: bool, conflicts: list, path=()):
    if isinstance(existing, dict) and isinstance(template, dict):
        out = dict(existing)
        for key, value in template.items():
            out[key] = merge_settings(existing[key], value, prefer_existing, conflicts, path + (key,)) if key in existing else value
        return out
    if isinstance(existing, list) and isinstance(template, list):
        return existing + [item for item in template if item not in existing]
    if existing == template:
        return existing
    conflicts.append(".".join(path))
    return existing if prefer_existing else template


# Complexity: O(n) time and space for n permission entries (set lookups by canonical JSON).
def skip_allowed(merged: dict, existing: dict, skipped: list) -> dict:
    """Combine mode: drop template deny and ask entries that the user's settings already allow."""
    old = get_as(existing, "permissions", dict, {})
    allow = {canonical(item) for item in get_as(old, "allow", list, [])}
    perms = get_as(merged, "permissions", dict)
    if not allow or perms is None:
        return merged
    perms = dict(perms)
    for kind in ("deny", "ask"):
        items = get_as(perms, kind, list)
        if items is None:
            continue
        had = {canonical(item) for item in get_as(old, kind, list, [])}
        keep = []
        for item in items:
            key = canonical(item)
            if key in allow and key not in had:
                skipped.append((kind, item))
            else:
                keep.append(item)
        if keep or kind in old:
            perms[kind] = keep
        else:
            del perms[kind]
    return dict(merged, permissions=perms)


class Planner:
    def __init__(self, src: Source, lay: Layout, args, machine: dict, prev) -> None:
        self.src, self.lay, self.args, self.machine = src, lay, args, machine
        self.prev = prev or {}
        self.actions = []
        self.notes = []
        self.blocks = {}  # rel -> hash of the managed block as written
        self.owned = {}  # rel -> hash of a catalog file as written by this installer
        self.skill_overrides = []  # skills whose skillOverrides entry this installer added
        self.notices = set(get_as(self.prev, "notices", list, []))  # one-time notes already shown (kept in the manifest)
        self.linked = []  # files of the previous install reached through a symlink: never removed
        self.claude = None  # the `claude` command that can register the progress band, set by build_plan
        self.register_band = self.new_band = False  # the band needs the CLI; this run is the first to enable it
        self.selected_agents, self.selected_skills = [], []
        self.permissions = getattr(args, "permissions", None) or get_as(self.prev, "permissions", str)
        self.update_state = read_update_state(lay)
        self.update_policy = resolve_update_policy(args, self.update_state)
        self.update_repo = resolve_update_repo(args, src, self.update_state)

    def target(self, path: Path) -> Target:
        return Target(self.lay, path)

    def add(self, tgt: Target, desired: bytes, note: str = "", unit=None, mode=None) -> None:
        if tgt.data is None:
            kind = "create"
        elif tgt.data == desired and has_mode(tgt.dest, mode):
            kind = "unchanged"
        else:
            kind = "update"
        self.actions.append(Action(kind, tgt.rel, None if kind == "unchanged" else desired, note, tgt.dest, tgt.link, unit, mode))
        if tgt.link and kind != "unchanged":
            verb = "writes" if self.args.dry_run else "wrote"
            self.notes.append(f"{verb} through symlink {tgt.rel} -> {self.lay.show(tgt.dest)}")

    def merge_block(self, tgt: Target, tf: TextFile, begin: str, end: str, managed: str, at_top: bool):
        """New text with the managed block added or refreshed; None when the user edited inside it and it is kept."""
        text, nl = tf.text, tf.newline
        new = with_newline(managed, nl)
        new_hash = block_hash(managed)
        match = find_block(text, begin, end, tgt.path)
        if match is None:
            self.blocks[tgt.rel] = new_hash
            if at_top:
                return new + (nl + text if text else "")
            if text and not text.endswith("\n"):
                text += nl
            return text + (nl if text else "") + new
        current_hash = block_hash(match.group(1))
        recorded = get_as(get_as(self.prev, "blocks", dict, {}), tgt.rel, str)
        if current_hash != new_hash and recorded and current_hash != recorded:
            if self.args.on_conflict == "keep":
                self.blocks[tgt.rel] = recorded  # stays a conflict until resolved
                return None
            self.notes.append(f"{tgt.rel}: replaced your edits inside the claude-crew block; the backup keeps them.")
        self.blocks[tgt.rel] = new_hash
        return text[:match.start()] + new + text[match.end():]

    def add_with_block(self, tgt: Target, begin: str, end: str, managed: str, at_top: bool) -> None:
        tf = TextFile(tgt.data, tgt.path)
        text = self.merge_block(tgt, tf, begin, end, managed, at_top)
        if text is None:
            self.actions.append(Action("conflict", tgt.rel, note="edited inside the claude-crew block; kept",
                                       dest=tgt.dest, link=tgt.link))
            self.notes.append(f"{tgt.rel}: you edited inside the claude-crew block, so it was kept. Move your text "
                              "outside the markers, or rerun with --on-conflict replace (the backup keeps your version).")
        else:
            self.add(tgt, tf.encode(text))

    def add_block_file(self, path: Path, begin: str, end: str, managed: str, fresh: str, at_top: bool) -> None:
        """A file holding a managed block: created as `fresh`, otherwise only the block is added or refreshed."""
        tgt = self.target(path)
        if tgt.data is None:
            self.blocks[tgt.rel] = block_hash(managed)
            self.add(tgt, fresh.encode("utf-8"))
        else:
            self.add_with_block(tgt, begin, end, managed, at_top)

    def placeholder_values(self) -> dict:
        m = self.machine
        return {"MEASURED_AT": m["measured_at"], "CPU_CORES": str(m["cores"]), "RAM_GB": str(m["ram_gb"]),
                "MAX_AGENTS": str(m["max_agents"]), "MAX_HEAVY_JOBS": str(m["max_heavy_jobs"])}

    def previous_cap(self):
        """The subagent cap this installer wrote on its previous run, as a string, or None."""
        cap = get_as(get_as(self.prev, "machine", dict, {}), "max_agents", int)
        return None if cap is None else str(cap)

    def adopt_user_cap(self) -> None:
        """Combine mode: a subagent cap the user set in settings.json wins; CLAUDE.md shows it and the manifest saves it."""
        if self.args.max_agents not in (None, "auto"):
            return  # an explicit --max-agents replaces the file's value (plan_settings)
        tgt = self.target(self.lay.settings)
        if tgt.data is None:
            return
        try:
            settings = json.loads(TextFile(tgt.data, tgt.path).text)
        except (ValueError, SetupError):
            return  # plan_settings reports an unreadable file
        raw = get_as(settings, "env", dict, {}).get(MAX_AGENTS_ENV)
        value = str(raw) if isinstance(raw, (str, int)) and not isinstance(raw, bool) else None
        if value is None or value in (str(self.machine["max_agents"]), self.previous_cap()):
            return  # absent, already in agreement, or the installer's own earlier value
        if not re.fullmatch(r"[1-9][0-9]*", value.strip()):
            self.notes.append(f"{tgt.rel}: {MAX_AGENTS_ENV} is not a positive integer; it was kept, and CLAUDE.md "
                              f"shows the default limit {self.machine['max_agents']}.")
            return
        cap = int(value)
        self.machine["max_agents"] = cap
        self.machine["overrides"] = dict(sorted(dict(self.machine.get("overrides") or {}, max_agents=cap).items()))
        self.notes.append(f"{tgt.rel}: kept your {MAX_AGENTS_ENV}={cap}; CLAUDE.md uses it and the manifest saves it "
                          f"as --max-agents {cap} (pass --max-agents auto for the default).")

    def plan(self, mode: str, profile: str, categories, agent_teams: bool) -> None:
        if mode == "combine":
            self.adopt_user_cap()
        values = self.placeholder_values()
        for folder in self.lay.dirs:
            if not folder.is_dir():
                self.actions.append(Action("mkdir", self.lay.rel(folder), dest=folder))
        self.plan_claude_md(mode, values)
        if self.lay.claude_local is not None:  # user state; only the managed block is added or refreshed
            local_block = block(BEGIN_MD, self.src.template("CLAUDE.local.md"), END_MD)
            self.add_block_file(self.lay.claude_local, BEGIN_MD, END_MD, local_block, local_block + PERSONAL_NOTES, at_top=False)
        settings_at = len(self.actions)  # settings.json keeps this place in the apply order
        if self.lay.settings_local is not None:
            tgt = self.target(self.lay.settings_local)
            if tgt.data is None:
                self.add(tgt, self.src.template("settings.local.json").encode("utf-8"))
        if self.lay.gitignore is not None:
            gi_block = block(BEGIN_GI, self.src.template("gitignore"), END_GI)
            self.add_block_file(self.lay.gitignore, BEGIN_GI, END_GI, gi_block, gi_block, at_top=False)
            if not (self.lay.base / ".git").exists():
                self.notes.append("Not a git repository: the .gitignore entries take effect once git is initialised.")
        self.plan_catalog(mode, profile, categories)
        self.plan_settings_file(mode, values, agent_teams)  # after the catalog: it lists the installed skills
        self.actions.insert(settings_at, self.actions.pop())
        self.plan_mode_file()
        self.plan_update_state()

    def plan_update_state(self) -> None:
        """update.json: written when the policy or repository changes; the updater's last check and result are kept."""
        state = dict(self.update_state or {})
        if state.get("policy") == self.update_policy and state.get("repo") == self.update_repo:
            return
        if not self.update_state and self.update_policy == "off" and not getattr(self.args, "auto_update", None):
            return  # nothing chosen and nothing saved: no file
        state.update(policy=self.update_policy, repo=self.update_repo)
        state.setdefault("last_check", None)
        state.setdefault("last_result", None)
        tgt = self.target(self.lay.runtime / UPDATE_STATE)
        self.add(tgt, (json.dumps(state, indent=2) + "\n").encode("utf-8"), f"auto-update {self.update_policy}")

    def plan_mode_file(self) -> None:
        """The permission mode file, written only for --permissions; the same mode already there is left as it is. A
        project folder may only tighten the mode (a repository can write it): a project install writes
        claude-crew.local.json only for a mode stricter than your config's, and says what to run otherwise."""
        mode = getattr(self.args, "permissions", None)
        if self.lay.scope == "project":
            self.note_ignored_project_mode(mode)
        if not mode:
            return
        if self.lay.scope == "project" and MODE_RANK[mode] >= MODE_RANK[config_mode(self.lay)]:
            self.notes.append(f"--permissions {mode}: a project folder can only tighten the mode, so it was not written to "
                              f"{self.lay.show(self.lay.mode_file)}; run `ccrew mode {mode} --local` to store it for this "
                              "project in your config.")
            return
        tgt = self.target(self.lay.mode_file)
        current = None
        if tgt.data is not None:
            try:
                current = json.loads(TextFile(tgt.data, tgt.path).text)
            except ValueError:
                pass
            if isinstance(current, dict) and current.get("mode") == mode:
                self.actions.append(Action("unchanged", tgt.rel))
                return
        body = dict(current) if isinstance(current, dict) else {}  # keeps the local file's `decide` settings
        body.update(mode=mode, set_by="installer", set_at=local_iso())
        self.add(tgt, (json.dumps(body, indent=2) + "\n").encode("utf-8"), f"permission mode {mode}")

    def note_ignored_project_mode(self, requested) -> None:
        """Once: a mode in this project's file that is not stricter than your config's is no longer honoured."""
        data = read_bytes(self.lay.mode_file)
        try:
            mode = json.loads(data.decode("utf-8-sig")).get("mode") if data is not None else None
        except (ValueError, AttributeError):
            mode = None
        if mode in PERMISSION_MODES and MODE_RANK[mode] > MODE_RANK[config_mode(self.lay)] and not requested \
                and "project-mode-ignored" not in self.notices:
            self.notices.add("project-mode-ignored")
            self.notes.append(f"project {self.lay.base}: local mode {mode} in the project file is no longer honoured; run "
                              f"`ccrew mode {mode} --local` to store it in your config.")


    def plan_claude_md(self, mode: str, values: dict) -> None:
        """CLAUDE.md: the managed block, then a section that belongs to the user."""
        project = self.lay.scope == "project"
        managed = block(BEGIN_MD, render(self.src.template("CLAUDE.md"), values, "CLAUDE.md"), END_MD)
        fresh = managed + self.src.template("project-context.md" if project else "global-personal.md")
        if mode != "replace":
            self.add_block_file(self.lay.claude_md, BEGIN_MD, END_MD, managed, fresh, at_top=True)
            return
        tgt = self.target(self.lay.claude_md)
        self.blocks[tgt.rel] = block_hash(managed)
        if tgt.data is None:
            self.add(tgt, fresh.encode("utf-8"))
            return
        tf = TextFile(tgt.data, tgt.path)
        if tf.text.replace("\r\n", "\n") != fresh:
            carry = "its project facts into 'Project context'" if project else "your personal rules into 'Personal rules'"
            self.notes.append(f"{tgt.rel}: the previous file is in the backup; carry {carry}.")
        self.add(tgt, tf.encode(with_newline(fresh, tf.newline)))

    def plan_settings_file(self, mode: str, values: dict, agent_teams: bool) -> None:
        """settings.json: placeholders are filled in the text, before parsing."""
        try:
            template = json.loads(render(self.src.template("settings.json"), values, "settings.json"))
        except ValueError as exc:
            raise SetupError(f"templates/settings.json is not valid JSON ({exc})", EXIT_INTEGRITY) from exc
        if agent_teams:
            template.setdefault("env", {})[AGENT_TEAMS_ENV] = "1"
            self.notes.append("Agent teams (experimental) on: subagents Claude names launch as teammates.")
        tgt = self.target(self.lay.settings)
        if tgt.data is not None:
            self.plan_settings(tgt, template, mode)
            return
        if self.args.no_agent_teams:
            self.notes.append(AGENT_TEAMS_OFF)
        self.add(tgt, dump_json(self.finish_settings(tgt, template)).encode("utf-8"))

    def finish_settings(self, tgt: Target, merged: dict) -> dict:
        """Register the guard, updater, decision-mode, crew-switch, profile, agent-watch, and live progress hooks exactly
        once, keeping every other hook; after a claude-crew install, drop the v0.2 rules. The profile hook (prefs.py,
        matcher Agent|Task) has no `onFailure`: it fails open and never decides. Its SessionStart lines come from the
        decision-mode hook. Live progress also gets its allow rules and, in a global install, a place to show."""
        out = dict(merged)
        perms = get_as(out, "permissions", dict)
        if self.prev and perms is not None:
            perms, removed = dict(perms), []
            for kind, legacy in LEGACY_PERMISSIONS.items():
                items = get_as(perms, kind, list)
                if items is None:
                    continue
                removed += [item for item in items if item in legacy]
                keep = [item for item in items if item not in legacy]
                if keep:
                    perms[kind] = keep
                else:
                    del perms[kind]
            if removed:
                self.notes.append(f"{tgt.rel}: removed the v0.2 rules {', '.join(removed)}; crew-guard covers them in every mode.")
            if perms:
                out["permissions"] = perms
            else:
                del out["permissions"]
        hooks = dict(get_as(out, "hooks", dict, {}))
        entries = get_as(hooks, "PreToolUse", list, [])
        for mark in (GUARD_MARK, DECIDE_MARK, CREWOFF_MARK, PREFS_MARK):
            entries = without_mark(entries, mark)
        entries.append({"matcher": "*", "hooks": [{"type": "command", "command": self.lay.guard_command(),
                                                   "timeout": GUARD_TIMEOUT_S, "onFailure": "block"}]})
        entries.append({"matcher": ASK_GATE_MATCHER, "hooks": [{"type": "command", "command": self.lay.decide_command("ask-gate"),
                                                                "timeout": DECIDE_HOOK_TIMEOUT_S}]})
        entries.append({"matcher": CREWOFF_MATCHER, "hooks": [{"type": "command", "command": self.lay.crewoff_command("gate"),
                                                               "timeout": CREWOFF_HOOK_TIMEOUT_S}]})
        entries.append({"matcher": PREFS_MATCHER, "hooks": [{"type": "command", "command": self.lay.prefs_command(),
                                                             "timeout": PREFS_HOOK_TIMEOUT_S}]})
        hooks["PreToolUse"] = entries
        starts = without_mark(without_mark(without_mark(get_as(hooks, "SessionStart", list, []), UPDATE_MARK), DECIDE_MARK),
                              CREWOFF_MARK)
        if self.update_policy != "off":
            starts.append({"matcher": "startup|resume", "hooks": [{"type": "command", "command": self.lay.update_command(),
                                                                   "timeout": UPDATE_HOOK_TIMEOUT_S}]})
        starts.append({"matcher": "*", "hooks": [{"type": "command", "command": self.lay.decide_command("hook"),
                                                  "timeout": DECIDE_HOOK_TIMEOUT_S}]})
        starts.append({"matcher": "*", "hooks": [{"type": "command", "command": self.lay.crewoff_command("hook"),
                                                  "timeout": CREWOFF_HOOK_TIMEOUT_S}]})
        hooks["SessionStart"] = starts
        for event, extra in (("PermissionRequest", {"matcher": "*"}), ("Elicitation", {})):
            # decide.py answer: with confirmation yolo and agent-decision auto, no prompt reaches the user
            hooks[event] = without_mark(get_as(hooks, event, list, []), DECIDE_MARK) + [dict(extra, hooks=[
                {"type": "command", "command": self.lay.decide_command("answer"), "timeout": DECIDE_HOOK_TIMEOUT_S}])]
        hooks["UserPromptSubmit"] = without_mark(get_as(hooks, "UserPromptSubmit", list, []), CREWOFF_MARK) + [
            {"hooks": [{"type": "command", "command": self.lay.crewoff_command("prompt"), "timeout": CREWOFF_HOOK_TIMEOUT_S}]}]
        posts = without_mark(get_as(hooks, "PostToolUse", list, []), WATCH_MARK)
        posts.append({"matcher": WATCH_MATCHER, "hooks": [{"type": "command", "command": self.lay.watch_command(),
                                                           "timeout": WATCH_HOOK_TIMEOUT_S}]})
        hooks["PostToolUse"] = posts
        hooks["SubagentStop"] = without_mark(get_as(hooks, "SubagentStop", list, []), WATCH_MARK) + [
            {"hooks": [{"type": "command", "command": self.lay.stop_command(), "timeout": WATCH_HOOK_TIMEOUT_S}]}]
        for event, verb in TODO_HOOKS:
            hooks[event] = without_mark(get_as(hooks, event, list, []), TODO_MARK) + [{"hooks": [
                {"type": "command", "command": self.lay.fail_open_command(TODO_MARK, verb), "timeout": TODO_HOOK_TIMEOUT_S}]}]
        out["hooks"] = hooks
        env = out.get("env")
        name, mark = RETIRED_PREFIX
        if isinstance(env, dict) and mark in str(env.get(name, "")):
            out["env"] = {key: value for key, value in env.items() if key != name}
        for event, groups in list(hooks.items()):
            hooks[event] = without_mark(groups, mark) if isinstance(groups, list) else groups
            if not hooks[event]:
                del hooks[event]
        prefs = load_source_module(self.src.root / "install" / "guard" / "prefs.py", "claude_crew_prefs_source")
        out = self.allow_progress_updates(tgt, out, prefs)
        return self.override_skills(tgt, self.show_progress(tgt, out, prefs))

    # Complexity: O(n) for n entries of permissions.allow.
    def allow_progress_updates(self, tgt: Target, settings: dict, prefs) -> dict:
        """Add the allow rules for `ccrew todo` and todo.py, each once, keeping every entry; crew-guard still judges
        `every`. A project's settings are committed, so its todo.py rule is relative to the project root."""
        script = (prefs.PROJECT_TODO_COMMAND if self.lay.scope == "project"
                  else prefs.script_command(self.lay.runtime.resolve()))
        permissions = settings.get("permissions", {})
        allow = permissions.get("allow", []) if isinstance(permissions, dict) else None
        if not isinstance(allow, list):
            self.notes.append(f"{tgt.rel}: permissions.allow is not a list, so no allow rule for ccrew todo was added; "
                              "Claude Code asks before each progress update.")
            return settings
        missing = [rule for rule in (TODO_ALLOW_RULE, f"Bash({script}:*)") if rule not in allow]
        if not missing:
            return settings
        return dict(settings, permissions=dict(permissions, allow=allow + missing))

    def show_progress(self, tgt: Target, settings: dict, prefs) -> dict:
        """A global install shows the progress in the band mod above the prompt and leaves the user's status line alone;
        where the band cannot be enabled, in the status line. A project install does neither."""
        if self.lay.scope != "global":
            return settings
        core = load_source_module(self.src.root / "install" / "guard" / "todo_core.py", "claude_crew_todo_source")
        banded = self.enable_band(tgt, settings, prefs)
        if banded is None:
            return self.wrap_status_line(tgt, settings, prefs, core)
        return self.unwrap_status_line(tgt, banded, core)

    # Complexity: O(n) for the bytes of the CLI's plugin record.
    def enable_band(self, tgt: Target, settings: dict, prefs):
        """The settings with the progress band enabled, or None when it cannot be: the user disabled it, a settings value
        has an unexpected type, or there is no `claude` command new enough to register it with. One that is set up stays."""
        plugins, markets = settings.get("enabledPlugins", {}), settings.get("extraKnownMarketplaces", {})
        if not isinstance(plugins, dict) or not isinstance(markets, dict):
            self.notes.append(f"{tgt.rel}: enabledPlugins or extraKnownMarketplaces is not an object, so the progress band "
                              "was not enabled.")
            return None
        enabled = plugins.get(BAND_PLUGIN_ID)
        if enabled is False:
            self.notes.append(f"{tgt.rel}: you disabled the progress band ({BAND_PLUGIN_ID}); it stays disabled.")
            return None
        if not (enabled is True and band_registered(self.lay.config)):
            if self.claude and self.runs_mods(prefs):
                self.register_band, self.new_band = True, enabled is not True
            elif enabled is not True:
                return None
        source = {"source": {"source": "directory", "path": str(self.lay.runtime / BAND_DIR)}}
        return dict(settings, extraKnownMarketplaces=dict(markets, **{BAND_MARKETPLACE: source}),
                    enabledPlugins=dict(plugins, **{BAND_PLUGIN_ID: True}))

    def runs_mods(self, prefs) -> bool:
        """True when the `claude` command says it is new enough for the band mod; a note says why not."""
        version = prefs.claude_version(self.claude, BAND_VERSION_TIMEOUT_S)
        if version is not None and version >= BAND_MIN_CLAUDE:
            return True
        said = ".".join(map(str, version)) if version else "no readable version"
        self.notes.append(f"The progress band needs Claude Code {'.'.join(map(str, BAND_MIN_CLAUDE))} or later and "
                          f"`claude --version` gave {said}; live progress shows in the status line.")
        return False

    def unwrap_status_line(self, tgt: Target, settings: dict, core) -> dict:
        """The user's own status line returns when the band takes over from a wrapped one."""
        if not core.runs_todo(settings.get("statusLine")):
            return settings
        original = core.stored_original(str(self.lay.runtime / STATUSLINE_STORE))
        if original is core.KEEP:
            self.notes.append(f"{tgt.rel}: {STATUSLINE_STORE} is missing or broken, so statusLine still runs todo.py next "
                              "to the progress band; set your own statusLine again.")
            return settings
        if original is None:
            return {key: value for key, value in settings.items() if key != "statusLine"}
        return dict(settings, statusLine=original)

    def wrap_status_line(self, tgt: Target, settings: dict, prefs, core) -> dict:
        """The progress in the status line: todo.py runs the user's own one, kept in <runtime>/statusline.json, and adds
        the rows. Nothing changes while the updates are off globally or when statusLine is not an object."""
        current = settings.get("statusLine")
        if "statusLine" in settings and not isinstance(current, dict):
            self.notes.append(f"{tgt.rel}: statusLine is not an object, so it was left as it is; live progress shows in "
                              "the chat only.")
            return settings
        seconds = prefs.global_value("todo_every", self.lay.global_config / prefs.PREFS_FILE)
        if not seconds:
            return settings
        store = self.target(self.lay.runtime / STATUSLINE_STORE)
        wrapped, original = core.wrapped_statusline(current, self.lay.statusline_command(), seconds,
                                                    stored_status_line(store.data))
        # KEEP: it already runs todo.py, so the stored status line stays as it is, with the mode todo.py asks for.
        data = store.data if original is core.KEEP else dump_json({"original": original}).encode("utf-8")
        if data is not None:
            self.add(store, data, mode=STATUSLINE_STORE_MODE)
        return dict(settings, statusLine=wrapped)

    # Complexity: O(S log S) time and O(S) space for S skill names.
    def override_skills(self, tgt: Target, settings: dict) -> dict:
        """List the installed role skills by name only. A value the user set is kept, a key the user removed stays
        removed, and a key added earlier for a skill that is gone is dropped while it still says name-only."""
        current = settings.get(SKILL_OVERRIDES, {})
        if not isinstance(current, dict):
            self.notes.append(f"{tgt.rel}: {SKILL_OVERRIDES} is not an object, so it was left as it is.")
            return settings
        before = {name for name in get_as(self.prev, "skill_overrides", list, []) if isinstance(name, str)}
        installed = {name for name in self.src.skill_names
                     if self.lay.rel(self.lay.skills_dir / name / "SKILL.md") in self.owned}
        present = installed | set(self.selected_skills)
        overrides = {k: v for k, v in current.items() if not (k in before - present and v == NAME_ONLY)}
        added = {name for name in installed - before - set(overrides) if not listed_in_full(name)}
        overrides.update({name: NAME_ONLY for name in sorted(added)})
        self.skill_overrides = sorted(added | (before & present))
        if overrides == current:
            return settings
        out = dict(settings)
        if overrides:
            out[SKILL_OVERRIDES] = overrides
        else:
            del out[SKILL_OVERRIDES]
        return out

    def plan_settings(self, tgt: Target, template: dict, mode: str) -> None:
        tf = TextFile(tgt.data, tgt.path)
        try:
            existing = json.loads(tf.text)
        except ValueError as exc:
            raise SetupError(f"{tgt.path} is not valid JSON; fix it, then rerun (nothing was changed)", EXIT_INVALID) from exc
        if not isinstance(existing, dict):
            raise SetupError(f"{tgt.path} must hold a JSON object", EXIT_INVALID)
        base = existing
        # The installer's own earlier cap, or an explicit --max-agents, is not a user value to keep.
        env = get_as(existing, "env", dict)
        new_cap = get_as(get_as(template, "env", dict, {}), MAX_AGENTS_ENV, str)
        explicit = self.args.max_agents not in (None, "auto")
        if new_cap is not None and env is not None and MAX_AGENTS_ENV in env and (
                explicit or str(env[MAX_AGENTS_ENV]) == self.previous_cap()):
            base = dict(existing, env=dict(env))
            base["env"][MAX_AGENTS_ENV] = new_cap
        conflicts = []
        merged = merge_settings(base, template, mode != "replace", conflicts)
        skipped = []
        if mode != "replace":
            merged = skip_allowed(merged, existing, skipped)
        if self.args.no_agent_teams:
            merged = self.drop_agent_teams(tgt, merged)
        merged = self.finish_settings(tgt, merged)
        if conflicts:
            winner = "kept your" if mode != "replace" else "took the template's"
            self.notes.append(f"{tgt.rel}: {winner} value for " + ", ".join(conflicts) + ".")
        for kind, item in skipped:
            self.notes.append(f"{tgt.rel}: skipped the template's {kind} entry {item} because your allow list has it.")
        if merged == existing:
            self.actions.append(Action("unchanged", tgt.rel))
        else:
            self.add(tgt, tf.encode(with_newline(dump_json(merged), tf.newline)))

    def drop_agent_teams(self, tgt: Target, merged: dict) -> dict:
        """--no-agent-teams: remove the env key, but only when it holds the value this installer writes."""
        env = get_as(merged, "env", dict)
        value = env.get(AGENT_TEAMS_ENV) if env is not None else None
        if value is None:
            self.notes.append(AGENT_TEAMS_OFF)
            return merged
        if value != "1":
            self.notes.append(f"{tgt.rel}: agent teams are off in the manifest, but {AGENT_TEAMS_ENV} holds your own "
                              "value, so it was kept; remove it by hand to turn agent teams off.")
            return merged
        self.notes.append(f"{tgt.rel}: agent teams (experimental) off; removed {AGENT_TEAMS_ENV}.")
        out = dict(merged)
        env = {k: v for k, v in env.items() if k != AGENT_TEAMS_ENV}
        if env:
            out["env"] = env
        else:
            del out["env"]
        return out

    # Complexity: O(B) time and space for B bytes of selected catalog files (each read, transformed, and hashed once).
    def plan_catalog(self, mode: str, profile: str, categories) -> None:
        prev_files = get_as(self.prev, "files", dict, {})
        agents = self.src.agents_for(categories) if profile == "full" else []
        skills = self.src.skill_closure(agents) if profile == "full" else []
        self.selected_agents, self.selected_skills = agents, skills
        units = self.catalog_units(agents, skills)
        renames = self.active_renames()
        renamed = self.plan_renamed_skills(renames, prev_files)
        selected = self.plan_units(units, prev_files)
        self.plan_leftovers(mode, profile, {name for name, _ in units}, selected | renamed, prev_files)
        self.plan_rename_mentions(renames, mode)
        if self.linked:
            shown = ", ".join(sorted(set(self.linked))[:3]) + ("" if len(set(self.linked)) <= 3 else " and more")
            self.notes.append(f"{len(set(self.linked))} file(s) of the previous install are reached through a symlink and were "
                              f"left alone: {shown}.")

    def catalog_units(self, agents, skills) -> list:
        """(unit name, [(destination, desired bytes)]) for every selected agent and skill."""
        src, lay = self.src, self.lay
        units = []
        for agent in agents:
            text = transform(src.read_text(src.root / "agents" / f"{agent}.md"), f"agents/{agent}.md", agents, src.agent_names)
            units.append((f"agent {agent}", [(lay.agents_dir / f"{agent}.md", text.encode("utf-8"))]))
        for skill in skills:
            files = []
            for path in sorted((src.root / "skills" / skill).rglob("*")):
                if not path.is_file():
                    continue
                if path.suffix == ".md":
                    data = transform(src.read_text(path), path.relative_to(src.root).as_posix(), agents, src.agent_names).encode("utf-8")
                else:
                    data = path.read_bytes()
                files.append((lay.skills_dir / path.relative_to(src.root / "skills"), data))
            units.append((f"skill {skill}", files))
        guard = src.root / "install" / "guard"
        runtime_files = [(lay.runtime / name, (guard / name).read_bytes()) for name in GUARD_FILES]
        if lay.scope == "global":  # the progress band is a plugin of the user's own configuration
            runtime_files += [(lay.runtime / BAND_DIR / name, (guard / BAND_DIR / name).read_bytes()) for name in BAND_FILES]
        units.append(("guard", runtime_files))
        return units

    def plan_units(self, units, prev_files: dict) -> set:
        """Plan each unit as a whole; return every file of every selected unit, including units kept for a conflict."""
        selected = set()
        for unit, files in units:
            targets = [(self.target(dest), desired) for dest, desired in files]
            selected.update(t.rel for t, _ in targets)
            conflicted = [t.rel for t, desired in targets
                          if t.data is not None and t.data != desired and prev_files.get(t.rel) != sha256(t.data)]
            if conflicted and self.args.on_conflict == "keep":
                for t, _ in targets:
                    if t.rel in conflicted:
                        self.actions.append(Action("conflict", t.rel, note=f"{unit}: modified or custom file kept",
                                                   dest=t.dest, unit=unit))
                    elif t.data is not None and prev_files.get(t.rel) == sha256(t.data):
                        self.owned[t.rel] = prev_files[t.rel]  # still the installer's, untouched
                self.notes.append(f"{unit}: kept your version ({len(conflicted)} file(s)); rerun with --on-conflict replace to overwrite.")
                continue
            for t, desired in targets:
                self.add(t, desired, "overwrote a modified or custom file" if t.rel in conflicted else "", unit)
                self.owned[t.rel] = sha256(desired)
        return selected

    def active_renames(self) -> dict:
        """{old: new} for the renames in RENAMED_SKILLS this source carries out: it ships the new skill, not the old."""
        names = set(self.src.skill_names)
        return {old: new for old, new in RENAMED_SKILLS.items() if new in names and old not in names}

    # Complexity: O(F) time and space for the F files in the previous manifest; each is read and hashed once.
    def plan_renamed_skills(self, renames: dict, prev_files: dict) -> set:
        """Files of a skill renamed in this release, in any mode: removed when the user never edited the skill, else the
        whole old skill is kept (a note says so) and stays in the manifest, so every run repeats the note until the
        user's copy is gone and the next run removes the rest. Only when the new skill is selected: otherwise the
        old one is an ordinary leftover. Returns the files handled here."""
        found = {}
        for rel, digest in sorted(prev_files.items()):
            unit = self.lay.unit_of(rel) if safe_rel(rel) else None
            old = unit[len("skill "):] if unit and unit.startswith("skill ") else None
            path = self.lay.base / rel
            if old not in renames or renames[old] not in self.selected_skills:
                continue
            if not inside_without_links(path, self.lay.base):
                self.linked.append(rel)
                continue
            current = read_bytes(path)
            if current is not None:
                found.setdefault(old, []).append((rel, digest, path, sha256(current) == digest))
        for old, files in sorted(found.items()):
            new = renames[old]
            edited = [rel for rel, _, _, untouched in files if not untouched]
            for rel, digest, path, untouched in files:
                if not edited:
                    self.actions.append(Action("remove", rel, note=f"renamed to {new}", dest=path, unit=f"skill {old}"))
                    continue
                self.owned[rel] = digest
                if not untouched:  # reported like any kept file, so `ccrew update` names it in its result
                    self.actions.append(Action("conflict", rel, note=f"renamed to {new}; your edited copy was kept",
                                               dest=path, unit=f"skill {old}"))
            if edited:
                shown = ", ".join(edited[:3]) + ("" if len(edited) <= 3 else f" and {len(edited) - 3} more")
                self.notes.append(f"skill {old} was renamed to {new}; your edited copy at {shown} was kept; "
                                  "move your changes and delete it.")
        return {rel for files in found.values() for rel, _, _, _ in files}

    def plan_rename_mentions(self, renames: dict, mode: str) -> None:
        """Note, never edit, the user's own text that still names a renamed skill: CLAUDE.md and CLAUDE.local.md outside
        the claude-crew block (CLAUDE.md is skipped in replace mode, which replaces it), and the permission rules of the
        settings files. Files the installer owns (agents, skills, templates) are not scanned."""
        if not renames:
            return
        documents = [self.lay.claude_local] + ([] if mode == "replace" else [self.lay.claude_md])
        for path in documents:
            outside = self.text_outside_block(path) if path is not None else None
            for old, new in sorted(renames.items()):
                if outside is not None and names_skill(outside, old):
                    self.notes.append(f"{self.lay.show(path)}: your text outside the claude-crew block still names the "
                                      f"skill {old}, renamed to {new}; update it yourself (your text is never edited).")
        for path in (self.lay.settings, self.lay.settings_local):
            rules = self.permission_rules(path) if path is not None else []
            for old, new in sorted(renames.items()):
                hits = [rule for rule in rules if names_skill(rule, old)]
                if hits:
                    self.notes.append(f"{self.lay.show(path)}: the permission rule {', '.join(hits[:3])} still names the "
                                      f"skill {old}, renamed to {new}; update it yourself (your rules are never edited).")

    def text_outside_block(self, path: Path):
        """The text of a user file without the claude-crew block, or None when it is missing or cannot be read."""
        data = read_bytes(path)
        if data is None:
            return None
        try:
            text = TextFile(data, path).text
            match = find_block(text, BEGIN_MD, END_MD, path)
        except SetupError:
            return None  # the plan reports unreadable text and broken markers itself
        return text if match is None else text[:match.start()] + text[match.end():]

    def permission_rules(self, path: Path) -> list:
        """The permission rules (strings of allow, ask, deny) in a settings file; none when it is missing or invalid."""
        data = read_bytes(path)
        try:
            settings = json.loads(TextFile(data, path).text) if data is not None else None
        except (ValueError, SetupError):
            return []
        permissions = get_as(settings, "permissions", dict, {})
        return [rule for kind in ("allow", "ask", "deny") for rule in get_as(permissions, kind, list, [])
                if isinstance(rule, str)]

    def plan_leftovers(self, mode: str, profile: str, unit_names: set, selected: set, prev_files: dict) -> None:
        """Files this installer placed earlier that no selected unit includes any more."""
        remaining = set()
        for rel, digest in sorted(prev_files.items()):
            if rel in selected or not safe_rel(rel):
                continue
            path = self.lay.base / rel
            if not inside_without_links(path, self.lay.base):
                self.linked.append(rel)  # reached through a symlink: not the installer's file, never removed
                continue
            cur = read_bytes(path)
            if cur is None:
                continue
            unchanged = sha256(cur) == digest
            unit = self.lay.unit_of(rel)
            if mode == "replace" and unchanged:
                self.actions.append(Action("remove", rel, note="no longer selected", dest=path, unit=unit))
                continue
            if unchanged:
                self.owned[rel] = digest
            if mode != "replace" and unit and unit not in unit_names:
                remaining.add(unit)
        if remaining:
            n_agents = sum(1 for u in remaining if u.startswith("agent "))
            n_skills = len(remaining) - n_agents
            parts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((n_agents, "agent"), (n_skills, "skill")) if n]
            if profile == "minimal":
                tail = " from the previous full profile (profile minimal installs none) remain"
            else:
                tail = " from the previous install are no longer selected and remain"
            self.notes.append(" and ".join(parts) + tail + "; use --mode replace to remove them.")

    def plan_manifest(self, scope: str, profile: str, categories, agent_teams: bool) -> None:
        manifest = {
            "tool": "claude-crew",
            "version": self.src.version,
            "scope": scope,
            "profile": profile,
            "categories": categories,
            "agent_teams": agent_teams,
            "permissions": self.permissions,
            "machine": self.machine,
            "blocks": dict(sorted(self.blocks.items())),
            "files": dict(sorted(self.owned.items())),
        }
        if self.skill_overrides:
            manifest["skill_overrides"] = self.skill_overrides
        if self.notices:
            manifest["notices"] = sorted(self.notices)
        tgt = self.target(self.lay.manifest)
        if tgt.data is not None and {k: v for k, v in self.prev.items() if k != "installed_at"} == manifest:
            self.actions.append(Action("unchanged", tgt.rel))
            return
        manifest["installed_at"] = local_iso()
        self.add(tgt, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))


def unit_summary(actions) -> list:
    counts = {}
    for a in actions:
        if a.unit and a.kind in ("remove", "conflict"):
            counts[(a.kind, a.unit)] = counts.get((a.kind, a.unit), 0) + 1
    return [{"kind": kind, "unit": unit, "files": n} for (kind, unit), n in sorted(counts.items())]


# ---------------------------------------------------------------- the guard's compiled code

def write_guard_cache(lay: Layout, src: Source, folder: Path):
    """Store the compiled code of the guard in `folder`, made by the Python that the hook runs with; a note when the user
    should know something, else None. The guard_cache.py of the source does it: of `folder` it only reads files, and nothing
    in an install's target is ever run. The guard works without the cache, only slower, so nothing here fails an install."""
    python = hook_python() if lay.scope == "global" else shutil.which("python3") or sys.executable
    tool = src.root / "install" / "guard" / "guard_cache.py"
    try:
        done = subprocess.run([python, "-I", str(tool), "write", str(folder), str(lay.global_config / GUARD_DIR)], capture_output=True,
                              text=True, timeout=GUARD_CACHE_TIMEOUT_S)
        problem = "" if done.returncode == 0 else (done.stderr.strip().splitlines() or [f"exit code {done.returncode}"])[-1]
    except (OSError, subprocess.SubprocessError) as exc:
        done, problem = None, str(exc)
    if problem:
        return (f"The guard's compiled code could not be stored ({problem}). The guard works, but every tool call takes about "
                "0.2 s instead of 0.05 s; `ccrew doctor` checks it.")
    state, _, path = done.stdout.strip().partition(" ")
    if state == "replaced":
        return (f"The stored code of the guard did not match its source and was replaced: {path}. If you did not change it, find out "
                "what did.")
    return None


def guard_folders(record: dict) -> list:
    """The runtime folders whose guard a backup record covers."""
    return [(Path(record["base"]) / e["path"]).parent for e in record["files"] if PurePosixPath(e["path"]).parts[-2:] == (GUARD_DIR, GUARD_MARK)]


def drop_guard_caches(record: dict) -> None:
    """After a restore: remove the guard's caches from a restored runtime folder whose guard, if any, does not use them. The
    cache of a removed project install stays in the user's config folder; guard_cache.py drops it when it is 30 days old."""
    for folder in guard_folders(record):
        if (folder / GUARD_CORE).exists():
            continue
        try:
            for path in folder.glob(GUARD_CACHES):
                path.unlink()
            folder.rmdir()  # only when nothing else is in it
        except OSError:
            pass


# ---------------------------------------------------------------- the progress band (a plugin that Claude Code manages)

def find_claude():
    """The `claude` command on PATH, or None."""
    return shutil.which("claude")


def claude_env(config: Path) -> dict:
    """The environment in which `claude plugin` uses the configuration folder `config`."""
    env = dict(os.environ)
    current = env.get("CLAUDE_CONFIG_DIR")
    if current and Path(current).expanduser().resolve() == config:
        return env
    if config == (Path.home() / ".claude").resolve():
        env.pop("CLAUDE_CONFIG_DIR", None)  # the default folder: set, the CLI would keep its state somewhere else
    else:
        env["CLAUDE_CONFIG_DIR"] = str(config)
    return env


def run_plugin_commands(claude: str, config: Path, commands) -> str:
    """Run `claude plugin ...` commands in turn; "" when all succeeded, else what the first failing one said. The CLI
    rewrites settings.json, which the installer's plan and backup describe, so its bytes are put back; the CLI's own
    records under plugins/ stay."""
    settings = (config / "settings.json").resolve()
    before, failure = read_bytes(settings), ""
    try:
        for command in commands:
            try:
                done = subprocess.run([claude, "plugin", *command, "--json"], capture_output=True, text=True,
                                      stdin=subprocess.DEVNULL, env=claude_env(config), cwd=str(config),
                                      timeout=BAND_CLI_TIMEOUT_S)
            except (OSError, subprocess.SubprocessError) as exc:
                failure = failure or str(exc)
                continue
            if done.returncode != 0:
                said = (done.stdout.strip() or done.stderr.strip()).splitlines()
                failure = failure or (said[-1][:300] if said else f"exit code {done.returncode}")
    finally:
        if before is not None and read_bytes(settings) != before:
            write_atomic(settings, before)
    return failure


def enable_band(claude: str, config: Path) -> str:
    source = str(config / GUARD_DIR / BAND_DIR)
    return run_plugin_commands(claude, config, [["marketplace", "add", source], ["install", BAND_PLUGIN_ID]])


def band_registered(config: Path) -> bool:
    data = read_bytes(config / "plugins" / "installed_plugins.json")
    return data is not None and f'"{BAND_PLUGIN_ID}"'.encode("utf-8") in data


def remove_band(claude: str, config: Path) -> None:
    """Best effort: a part that is not there makes its command fail, which is fine. The plugin cache is only ours."""
    run_plugin_commands(claude, config, [["uninstall", BAND_PLUGIN_ID], ["marketplace", "remove", BAND_MARKETPLACE]])
    shutil.rmtree(str(config / "plugins" / "cache" / BAND_MARKETPLACE), ignore_errors=True)


def record_band(backup: Path) -> None:
    """Note in the backup that its run enabled the band, so a restore disables it again."""
    path = backup / "MANIFEST.json"
    record = json.loads(path.read_bytes().decode("utf-8-sig"))
    record["band"] = True
    write_atomic(path, (json.dumps(record, indent=2) + "\n").encode("utf-8"))


def restore_band(record: dict, result: dict) -> None:
    """Before the files go back: disable the band that the restored run had enabled."""
    if record.get("band") is not True:
        return
    config, claude = Path(record["base"]), find_claude()
    if claude and not result["dry_run"]:
        remove_band(claude, config)
    if result["dry_run"]:
        result["notes"].append(f"Will disable the progress band ({BAND_PLUGIN_ID}) with the claude command.")
    elif band_registered(config):
        result["notes"].append(f"The progress band is still registered; run: claude plugin uninstall {BAND_PLUGIN_ID}")


# ---------------------------------------------------------------- apply and restore

def backup_name(lay: Layout, stamp: str) -> str:
    return f"{stamp}-claude-backup" if lay.scope == "project" else f"claude-crew-{stamp}"


def make_backup(lay: Layout, changing, stamp: str, created_dirs) -> Path:
    """Copy every file about to change into backup.zip and record what will be written, before any write."""
    lay.backup_root.mkdir(parents=True, exist_ok=True)
    name = backup_name(lay, stamp)
    backup, suffix = lay.backup_root / name, 2
    while True:
        try:
            backup.mkdir()
            break
        except FileExistsError:  # two runs within the same second
            backup = lay.backup_root / f"{name}-{suffix}"
            suffix += 1
    entries, members = [], []
    dirs = list(created_dirs)
    for a in changing:
        if a.kind == "mkdir":
            dirs.append(a.rel)
            continue
        entry = {"path": a.rel, "action": a.kind, "written": sha256(a.data) if a.data is not None else None, "before": None}
        if a.link:
            entry["link"] = a.link
        if a.kind in ("update", "remove"):
            data = a.dest.read_bytes()
            mode = stat.S_IMODE(a.dest.stat().st_mode)
            entry["before"] = {"sha256": sha256(data), "mode": mode}
            members.append((a.rel, data, mode))
        elif a.kind == "create":
            parent = a.dest.parent
            while parent != lay.base and within(parent, lay.base) and not parent.exists():
                dirs.append(lay.rel(parent))
                parent = parent.parent
        entries.append(entry)
    write_zip(backup / "backup.zip", members)
    record = {
        "tool": "claude-crew", "format": BACKUP_FORMAT, "base": str(lay.base), "created": local_iso(),
        "files": entries,
        "created_dirs": sorted(set(dirs), key=lambda r: (len(PurePosixPath(r).parts), r)),
        "restores": [],
    }
    write_atomic(backup / "MANIFEST.json", (json.dumps(record, indent=2) + "\n").encode("utf-8"))
    return backup


def rollback(backup: Path):
    """Restore the backup after a failed or interrupted write: (rolled back, error or None)."""
    try:
        restore(backup)
        return True, None
    except BaseException as exc:  # noqa: BLE001 - a second Ctrl-C included: the report must still go out
        return False, str(exc) or type(exc).__name__


def apply_action(lay: Layout, a: Action) -> None:
    if a.kind == "mkdir":
        a.dest.mkdir(parents=True, exist_ok=True)
    elif a.kind in ("create", "update"):
        write_atomic(a.dest, a.data, a.mode)
    elif a.kind == "remove":
        a.dest.unlink()
        prune_empty_dirs(a.dest.parent, (lay.agents_dir, lay.skills_dir, lay.config, lay.base), lay.base)


def apply(lay: Layout, actions, stamp: str, created_dirs=()):
    changing = [a for a in actions if a.kind in ("create", "update", "remove", "mkdir")]
    if not changing:
        return None
    try:
        backup = make_backup(lay, changing, stamp, created_dirs)
    except OSError as exc:
        raise SetupError(f"could not write the backup ({exc}); nothing was changed", EXIT_IO) from exc
    current = None
    try:
        for a in changing:
            current = a
            apply_action(lay, a)
        tables = lay.runtime / "secrets"  # 0.5.1 tables held real values
        if inside_without_links(tables, lay.base):
            shutil.rmtree(tables, ignore_errors=True)
    except (OSError, KeyboardInterrupt) as exc:
        interrupted = isinstance(exc, KeyboardInterrupt)
        rolled_back, rollback_error = rollback(backup)
        where = current.rel if current else str(lay.base)
        message = f"interrupted while writing {where}" if interrupted else f"could not write {where}: {exc}"
        raise ApplyError(message, backup, rolled_back, rollback_error,
                         EXIT_INTERRUPTED if interrupted else EXIT_IO) from exc
    return backup


def load_backup(backup: Path) -> dict:
    path = backup / "MANIFEST.json"
    if not path.is_file():
        raise SetupError(f"{backup} has no MANIFEST.json; not a claude-crew backup", EXIT_USAGE)
    try:
        record = json.loads(path.read_bytes().decode("utf-8-sig"))
    except ValueError as exc:
        raise SetupError(f"{path} is not valid JSON; nothing was changed", EXIT_INVALID) from exc
    if not isinstance(record, dict) or record.get("format") != BACKUP_FORMAT:
        raise SetupError(f"{backup} is not a backup this installer can restore (format {BACKUP_FORMAT} expected); "
                         "an older installer wrote it: copy its files back by hand. Nothing was changed.", EXIT_INVALID)
    base, files, dirs = record.get("base"), record.get("files"), record.get("created_dirs", [])
    if not isinstance(base, str) or not Path(base).is_absolute() or not isinstance(files, list) or not isinstance(dirs, list):
        raise SetupError(f"{path} is damaged; nothing was changed", EXIT_INVALID)
    bad = [str(e.get("path") if isinstance(e, dict) else e) for e in files
           if not isinstance(e, dict) or not safe_rel(e.get("path")) or e.get("action") not in ("create", "update", "remove")]
    bad += [str(d) for d in dirs if not safe_rel(d)]
    if bad:
        raise SetupError(f"{path} lists absolute, '..', or invalid paths ({', '.join(bad[:5])}); refusing to restore. "
                         "Nothing was changed.", EXIT_INVALID)
    return record


def next_restore_number(backup: Path, record: dict) -> int:
    used = [0]
    for path in backup.iterdir():
        match = re.fullmatch(r"(?:parked|pre-restore)-(\d+)\.zip", path.name)
        if match:
            used.append(int(match.group(1)))
    used += [get_as(r, "n", int, 0) for r in get_as(record, "restores", list, [])]
    return max(used) + 1


def append_restore_log(backup: Path, entry: dict) -> None:
    path = backup / "MANIFEST.json"
    record = json.loads(path.read_bytes().decode("utf-8-sig"))
    record.setdefault("restores", []).append(entry)
    write_atomic(path, (json.dumps(record, indent=2) + "\n").encode("utf-8"))


def points_to(path: Path, location: Path) -> bool:
    try:
        return path.resolve() == location
    except (OSError, RuntimeError):
        return False


def keep_by_hand(result: dict, rel: str, why: str) -> None:
    result["kept"].append(rel)
    result["notes"].append(f"{rel}: {why}; restore it by hand from backup.zip.")


def plan_created_restore(entry: dict, path: Path, result: dict):
    """An installed file: park it while it is still as written; keep it when it changed since the install."""
    rel = entry["path"]
    if path.is_symlink() or (path.exists() and not path.is_file()):
        result["kept"].append(rel)
        return None
    current = read_bytes(path)
    if current is None:
        result["unchanged"].append(rel)  # already gone
        return None
    if sha256(current) != entry.get("written"):
        result["kept"].append(rel)
        return None
    return rel, path, current, stat.S_IMODE(path.stat().st_mode)


def restore_location(entry: dict, path: Path, backup: Path, result: dict):
    """Where a backed-up file's content goes: (location, symlink to recreate, unlink a symlink first), or None to keep it."""
    rel = entry["path"]
    link = get_as(entry, "link", dict)
    if not link:
        if path.is_symlink():
            return path, None, True  # recorded as a regular file: replace the link, leave its target alone
        if path.exists() and not path.is_file():
            keep_by_hand(result, rel, "not a regular file any more")
            return None
        return path, None, False
    location = Path(str(link.get("resolved", "")))
    if path.is_symlink():
        if points_to(path, location):
            return location, None, False
        keep_by_hand(result, rel, "the symlink points elsewhere than at install")
        return None
    if path.exists():
        keep_by_hand(result, rel, "no longer a symlink")
        return None
    target = Path(str(link.get("target", "")))
    if not location.is_absolute() or not points_to(target if target.is_absolute() else path.parent / target, location):
        raise SetupError(f"{backup / 'MANIFEST.json'} has inconsistent symlink data for {rel}; nothing was changed", EXIT_INVALID)
    return location, str(link["target"]), False


def plan_backed_up_restore(entry: dict, path: Path, archive, backup: Path, result: dict):
    """A backed-up file: the write that puts it back, saving the current version first if it changed since install."""
    rel = entry["path"]
    before = get_as(entry, "before", dict, {})
    try:
        data = archive.read(rel)
    except KeyError:
        raise SetupError(f"{backup / 'backup.zip'} has no copy of {rel}; nothing was changed", EXIT_INVALID) from None
    if sha256(data) != before.get("sha256"):
        raise SetupError(f"the copy of {rel} in {backup / 'backup.zip'} does not match its checksum; nothing was changed", EXIT_INTEGRITY)
    mode = get_as(before, "mode", int)
    where = restore_location(entry, path, backup, result)
    if where is None:
        return None
    location, relink, unlink_first = where
    current = read_bytes(location)
    current_mode = stat.S_IMODE(location.stat().st_mode) if current is not None else None
    if current == data and (mode is None or current_mode == mode) and relink is None and not unlink_first:
        result["unchanged"].append(rel)
        return None
    save = current if current is not None and (unlink_first or sha256(current) != entry.get("written")) else None
    return {"rel": rel, "path": path, "location": location, "data": data, "mode": mode, "save": save,
            "save_mode": current_mode, "relink": relink, "unlink_first": unlink_first}


def plan_restore(backup: Path, record: dict, result: dict):
    """Decide every step before anything changes; a damaged backup stops the restore here."""
    base = Path(record["base"])
    parks, writes = [], []
    archive = None
    if any(e["action"] != "create" for e in record["files"]):
        try:
            archive = zipfile.ZipFile(str(backup / "backup.zip"))
        except (OSError, zipfile.BadZipFile) as exc:
            raise SetupError(f"{backup / 'backup.zip'} cannot be read ({exc}); nothing was changed", EXIT_INVALID) from exc
    try:
        for entry in record["files"]:
            path = base / entry["path"]
            if entry["action"] == "create":
                step = plan_created_restore(entry, path, result)
                if step:
                    parks.append(step)
            else:
                step = plan_backed_up_restore(entry, path, archive, backup, result)
                if step:
                    writes.append(step)
    finally:
        if archive is not None:
            archive.close()
    return parks, writes


def execute_restore(backup: Path, n: int, parks, writes, result: dict) -> None:
    """Save copies first, then park and restore; `result` records only what actually moved."""
    saves = [w for w in writes if w["save"] is not None]
    try:
        if saves:
            write_zip(backup / f"pre-restore-{n}.zip", [(w["rel"], w["save"], w["save_mode"]) for w in saves])
            result["saved"] = [w["rel"] for w in saves]
        if parks:
            write_zip(backup / f"parked-{n}.zip", [(rel, data, mode) for rel, _, data, mode in parks])
        for rel, path, _, _ in parks:
            path.unlink()
            result["parked"].append(rel)
        for w in writes:
            if w["unlink_first"]:
                w["path"].unlink()
            if w["relink"] is not None:
                w["path"].parent.mkdir(parents=True, exist_ok=True)
                os.symlink(w["relink"], str(w["path"]))
            write_atomic(w["location"], w["data"], mode=w["mode"])
            result["restored"].append(w["rel"])
    except (OSError, KeyboardInterrupt) as exc:
        interrupted = isinstance(exc, KeyboardInterrupt)
        raise SetupError(f"the restore stopped ({'interrupted' if interrupted else exc}) after {len(result['restored'])} "
                         f"restored and {len(result['parked'])} parked file(s); copies made before this restore are in "
                         f"{backup}. Fix the cause and rerun the same restore command.",
                         EXIT_INTERRUPTED if interrupted else EXIT_IO) from exc
    finally:
        log = {"n": n, "at": local_iso(), **{k: list(result[k]) for k in ("restored", "saved", "parked", "kept")}}
        try:
            append_restore_log(backup, log)
        except (OSError, ValueError):
            pass


def hold_guard_lock(record: dict) -> Lock:
    """The installer's lock next to the guard that a restore changes: while it is there, the guard denies a call rather than
    judge it with half of its files. When it is held already, by this run or an interrupted one, it does that as it is."""
    folders = guard_folders(record)
    lock = Lock(folders[0].parent if folders else Path(record["base"]))
    if folders and lock.config.is_dir():
        try:
            lock.acquire()
        except (SetupError, OSError):
            pass
    return lock


def remove_created_dirs(base: Path, record: dict) -> None:
    for rel in sorted(record.get("created_dirs", []), key=lambda r: len(PurePosixPath(r).parts), reverse=True):
        folder = base / rel
        try:
            if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass


def restore(backup: Path, dry_run: bool = False) -> dict:
    """Put a backup back without losing data.

    A backed-up file changed since the install is saved into pre-restore-<n>.zip first; an installed file
    still as written moves into parked-<n>.zip; an installed file changed since the install stays in place.
    """
    record = load_backup(backup)
    result = {"backup": str(backup), "dry_run": dry_run, "restored": [], "saved": [], "parked": [], "kept": [],
              "unchanged": [], "notes": [], "saved_in": None, "parked_in": None}
    parks, writes = plan_restore(backup, record, result)
    restore_band(record, result)
    n = next_restore_number(backup, record)
    saves = [w for w in writes if w["save"] is not None]
    result["saved_in"] = str(backup / f"pre-restore-{n}.zip") if saves else None
    result["parked_in"] = str(backup / f"parked-{n}.zip") if parks else None
    if dry_run:
        result["restored"] = [w["rel"] for w in writes]
        result["saved"] = [w["rel"] for w in saves]
        result["parked"] = [p[0] for p in parks]
    else:
        lock = hold_guard_lock(record)
        try:
            execute_restore(backup, n, parks, writes, result)
        finally:
            lock.release()
        remove_created_dirs(Path(record["base"]), record)
    result["counts"] = {k: len(result[k]) for k in ("restored", "saved", "parked", "kept", "unchanged")}
    return result


# (group, title in a dry run, title after a real restore); {saved_in} and {parked_in} are filled from the result.
RESTORE_GROUPS = (
    ("restored", "Will restore from the backup", "Restored from the backup"),
    ("saved", "Will save your current version first, in {saved_in}", "Saved your current version first, in {saved_in}"),
    ("parked", "Will park installed files, unchanged since install, in {parked_in}",
     "Parked installed files, unchanged since install, in {parked_in}"),
    ("kept", "Kept, changed after install", "Kept, changed after install"),
    ("unchanged", "Already as before", "Already as before"),
)


def restore_lines(r: dict) -> list:
    lines = [f"Restore from {r['backup']}" + ("  (dry run: nothing changed)" if r["dry_run"] else "")]
    for key, dry_title, done_title in RESTORE_GROUPS:
        if r[key]:
            title = (dry_title if r["dry_run"] else done_title).format(saved_in=r["saved_in"], parked_in=r["parked_in"])
            lines.append(f"{title} ({len(r[key])}):")
            lines += [f"  {item}" for item in r[key]]
    lines += [f"Note: {n}" for n in r["notes"]]
    if not any(r[key] for key, _, _ in RESTORE_GROUPS):
        lines.append("Nothing to restore.")
    return lines


# ---------------------------------------------------------------- CLI

def parse_args(argv):
    p = argparse.ArgumentParser(prog="install.py", description="Install the claude-crew working agreement and role agents for Claude Code.",
                                epilog=EXIT_CODES_HELP)
    p.add_argument("--source", type=Path, default=Path(__file__).resolve().parent.parent, help="repository root (default: this checkout)")
    p.add_argument("--scope", choices=["project", "global"], help="project: <target>/.claude; global: ~/.claude")
    p.add_argument("--target", type=Path, default=Path.cwd(), help="project root for --scope project (default: current directory)")
    p.add_argument("--home", type=Path, default=None, help=argparse.SUPPRESS)
    p.add_argument("--mode", choices=["auto", "fresh", "replace", "combine"], default="auto")
    p.add_argument("--profile", choices=["minimal", "full"])
    p.add_argument("--categories", default="", help="comma-separated category ids, or 'all' (profile full)")
    p.add_argument("--agent-teams", action="store_true", default=None, help="enable experimental agent teams in settings.json (kept on later runs)")
    p.add_argument("--no-agent-teams", action="store_true", help="turn agent teams off again (removes the setting the installer wrote)")
    p.add_argument("--max-agents", metavar="N", help="cap on concurrent subagents (default 20); saved for later runs; 'auto' returns to the default")
    p.add_argument("--max-heavy-jobs", metavar="N", help="cap on concurrent heavy local jobs; saved for later runs; 'auto' returns to the measured value")
    p.add_argument("--permissions", choices=PERMISSION_MODES,
                   help="permission mode for crew-guard: strict (deny changes, deletes, secrets), ask, or yolo; "
                        "omit to keep the current one (none at all means strict)")
    p.add_argument("--auto-update", choices=UPDATE_POLICIES,
                   help="how claude-crew updates itself: auto, notify, or off; saved in <runtime>/update.json; "
                        "omit it to keep the current policy (off when none was ever chosen)")
    p.add_argument("--update-repo", metavar="URL", help=argparse.SUPPRESS)
    p.add_argument("--on-conflict", choices=["keep", "replace"], default="keep", help="for agent or skill files, or managed blocks, you modified or wrote yourself")
    p.add_argument("--dry-run", action="store_true", help="print the plan; change nothing (also with --restore)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--list-categories", action="store_true")
    p.add_argument("--restore", type=Path, help="restore a backup folder printed by an earlier run")
    return p.parse_args(argv)


def emit(args, payload: dict, lines) -> None:
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print("\n".join(lines))


def report_error(args, message: str, code: int, extra=None) -> None:
    if args.json:
        payload = {"error": message, "exit_code": code}
        payload.update(extra or {})
        print(json.dumps(payload))
    else:
        print(f"error: {message}", file=sys.stderr)


def restore_command(backup: Path) -> str:
    parts = (sys.executable or "python3", str(Path(__file__).resolve()), "--restore", str(backup))
    return " ".join(shlex.quote(part) for part in parts)


def report_apply_error(args, exc: ApplyError) -> None:
    command = restore_command(exc.backup)
    if args.json:
        print(json.dumps({"error": str(exc), "exit_code": exc.code, "backup": str(exc.backup),
                          "rolled_back": exc.rolled_back, "rollback_error": exc.rollback_error, "restore": command}, indent=2))
        return
    lines = [f"error: {exc}"]
    if exc.rolled_back:
        lines.append("Rolled back: every file this run changed is as it was before.")
    else:
        lines.append(f"Rollback failed: {exc.rollback_error}")
    lines.append(f"Backup: {exc.backup}")
    lines.append(("Restore: " if exc.rolled_back else "Restore manually: ") + command)
    print("\n".join(lines), file=sys.stderr)


def change_state(backup) -> str:
    return "nothing was changed" if backup is None else f"the changes were applied; backup: {backup}"


def check_project_target(lay: Layout, home: Path) -> None:
    if not lay.base.is_dir():
        raise SetupError(f"the target {lay.base} is not an existing folder", EXIT_USAGE)
    if lay.base == home:
        raise SetupError("the target is your home directory, where .claude is the global configuration; use --scope global or another --target", EXIT_USAGE)
    if lay.config.resolve() == lay.global_config:
        raise SetupError(f"{lay.config} is your global Claude Code configuration ({lay.global_config}); "
                         "use --scope global, or point --target at a project", EXIT_USAGE)


def resolve_choices(args, src: Source, prev, existing: bool):
    """Mode, profile, categories, and agent teams for this run, from the flags and the previous manifest."""
    prev = prev or {}
    mode = args.mode
    if mode == "auto":
        mode = "fresh" if not existing else ("combine" if prev else "")
        if not mode:
            raise SetupError("an existing Claude setup was found; choose --mode replace (replace configuration, keep memory and personal files) or --mode combine (merge)", EXIT_DECISION)
    elif mode == "fresh" and existing:
        raise SetupError("an existing Claude setup was found; choose --mode replace or --mode combine", EXIT_DECISION)

    profile = args.profile or get_as(prev, "profile", str)
    if not profile:
        raise SetupError("--profile minimal|full is required", EXIT_USAGE)
    if args.categories:
        categories = [c["id"] for c in src.categories] if args.categories == "all" else [c.strip() for c in args.categories.split(",") if c.strip()]
    else:
        categories = get_as(prev, "categories", list, []) if not args.profile or args.profile == prev.get("profile") else []
    if profile == "full" and not categories:
        raise SetupError("--categories is required with --profile full (ids from --list-categories, or 'all')", EXIT_USAGE)
    if profile == "minimal" and args.categories:
        raise SetupError("--categories applies only to --profile full", EXIT_USAGE)
    if profile == "minimal":
        categories = []
    if args.agent_teams:
        agent_teams = True
    elif args.no_agent_teams:
        agent_teams = False
    else:
        agent_teams = bool(prev.get("agent_teams", False))
    return mode, profile, categories, agent_teams


def previous_choices(prev):
    """What the previous install chose, for the update question in SETUP.md; None without a manifest."""
    if not prev:
        return None
    return {"profile": get_as(prev, "profile", str), "categories": get_as(prev, "categories", list, []),
            "agent_teams": bool(prev.get("agent_teams", False)), "permissions": get_as(prev, "permissions", str)}


def hook_python() -> str:
    """An absolute Python 3.8+ for the global hook: the system /usr/bin/python3 when it qualifies, else this one."""
    system = Path("/usr/bin/python3")
    if system.is_file():
        try:
            out = subprocess.run([str(system), "-c", "import sys; print(sys.version_info >= (3, 8))"],
                                 capture_output=True, text=True, timeout=10)
            if out.stdout.strip() == "True":
                return str(system)
        except (OSError, subprocess.SubprocessError):
            pass
    return sys.executable


def read_update_state(lay: Layout):
    data = read_bytes(lay.runtime / UPDATE_STATE)
    if data is None:
        return None
    try:
        state = json.loads(data.decode("utf-8-sig"))
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def resolve_update_policy(args, state) -> str:
    """--auto-update, else the saved policy, else off: an installer run by hand never opts into updates."""
    chosen = getattr(args, "auto_update", None)
    if chosen:
        return chosen
    saved = (state or {}).get("policy")
    return saved if saved in UPDATE_POLICIES else "off"


def clean_repo(url) -> str:
    """No credential is ever stored: user:password@ is stripped from an http(s) URL."""
    url = str(url or "").strip()
    url = re.sub(r"^(https?://)[^/@\s]+@", r"\1", url)
    if not url or url.startswith("-") or any(ch.isspace() for ch in url):
        raise SetupError(f"invalid update repository {url!r}", EXIT_USAGE)
    return url


def resolve_update_repo(args, src, state) -> str:
    if getattr(args, "update_repo", None):
        return clean_repo(args.update_repo)
    if (state or {}).get("repo"):
        return clean_repo(state["repo"])
    if (src.root / ".git").exists():
        try:
            out = subprocess.run(["git", "-C", str(src.root), "remote", "get-url", "origin"],
                                 capture_output=True, text=True, timeout=10)
            if out.returncode == 0 and out.stdout.strip():
                return clean_repo(out.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    return DEFAULT_UPDATE_REPO


def permission_summary(args, lay: Layout) -> dict:
    """The mode this install leaves in effect for its scope, and the file that holds it."""
    mode, source = getattr(args, "permissions", None), "set now"
    if lay.scope == "project" and mode and MODE_RANK[mode] >= MODE_RANK[config_mode(lay)]:
        return {"mode": config_mode(lay), "source": f"unchanged: a project folder can only tighten, so {mode} is not "
                "written (run `ccrew mode %s --local`)" % mode, "file": str(lay.mode_file), "hook": lay.guard_command()}
    if not mode:
        data = read_bytes(lay.mode_file)
        try:
            mode = json.loads(data.decode("utf-8-sig")).get("mode") if data is not None else None
        except (ValueError, AttributeError):
            mode = None
        source = "kept" if mode in PERMISSION_MODES else ("inherits the global mode, else ask" if lay.scope == "project" else "default")
        if mode not in PERMISSION_MODES:
            mode = config_mode(lay)
        if lay.scope == "project" and source == "kept" and MODE_RANK[mode] > MODE_RANK[config_mode(lay)]:
            mode, source = config_mode(lay), "the project file is looser than your config and is ignored"
    return {"mode": mode, "source": source, "file": str(lay.mode_file), "hook": lay.guard_command()}


def permission_line(summary: dict) -> str:
    return f"Permissions: {summary['mode']} ({summary['source']}; {summary['file']}) · change with: ccrew mode <strict|ask|yolo>"


# Complexity: O(P) PATH lookups for the P programs of the catalog's resource CLIs.
def detect_clis(root: Path) -> list:
    """Resource CLIs from the guard catalog that are on PATH (gcloud, kubectl, vault, op, ...)."""
    try:
        clis = json.loads((root / "install" / "guard" / "permissions.json").read_text(encoding="utf-8"))["clis"]
    except (OSError, ValueError, KeyError):
        return []
    found = set()
    for name, spec in clis.items():
        if name in NOT_RESOURCE_CLIS:
            continue
        found.update(p for p in spec.get("programs", []) if "*" not in p and shutil.which(p))
    return sorted(found)


def install_report(args, src: Source, lay: Layout, planner: Planner, run: dict, backup):
    """(JSON payload, human lines) for an install or its dry run."""
    counts = {}
    for a in planner.actions:
        counts[a.kind] = counts.get(a.kind, 0) + 1
    units = unit_summary(planner.actions)
    restore_cmd = restore_command(backup) if backup else None
    categories = run["categories"]
    payload = {
        "version": src.version, "scope": args.scope, "mode": run["mode"], "profile": run["profile"],
        "categories": categories, "agent_teams": run["agent_teams"], "previous": run["previous"],
        "target": str(lay.base), "dry_run": args.dry_run,
        "integrity_checked_files": run["checked"], "machine": run["machine"], "counts": counts,
        "agents": planner.selected_agents, "skills": len(planner.selected_skills), "units": units,
        "notes": planner.notes, "backup": str(backup) if backup else None, "restore": restore_cmd,
        "permissions": permission_summary(args, lay), "detected_clis": detect_clis(src.root),
        "auto_update": planner.update_policy,
        "actions": [a.as_dict() for a in planner.actions if a.kind != "unchanged"],
    }
    lines = [
        f"claude-crew {src.version} · scope={args.scope} · mode={run['mode']} · profile={run['profile']}" + (f" · categories={','.join(categories)}" if categories else ""),
        f"Target: {lay.base}" + ("  (dry run: nothing changed)" if args.dry_run else ""),
        "Integrity: " + (f"{run['checked']} files verified" if run["checked"] else "no SHA256SUMS in source"),
        machine_line(run["machine"]),
        permission_line(permission_summary(args, lay)),
        f"Auto-update: {planner.update_policy}" + (" (SessionStart hook registered)" if planner.update_policy != "off" else ""),
        "CLIs found: " + (", ".join(detect_clis(src.root)) or "none of the catalog's resource CLIs"),
    ]
    if run["profile"] == "full":
        lines.append(f"Agents: {len(planner.selected_agents)} · skills: {len(planner.selected_skills)}")
    lines += [f"  {kind:<10} {counts.get(kind, 0):>4}" for kind in ("create", "update", "remove", "mkdir", "conflict", "unchanged")]
    text_changes = [a for a in planner.actions if a.kind != "unchanged" and not a.unit]
    if text_changes:
        lines.append("Files:")
        lines += [f"  {a.kind:<10} {a.rel}" + (f"  ({a.note})" if a.note else "") for a in text_changes]
    if units:
        lines.append("Agents and skills:")
        lines += [f"  {u['kind']:<10} {u['unit']} ({u['files']} file{'' if u['files'] == 1 else 's'})" for u in units]
    if planner.notes:
        lines.append("Notes:")
        lines += [f"  - {n}" for n in planner.notes]
    if backup:
        lines.append(f"Backup: {backup}")
        lines.append(f"Restore: {restore_cmd}")
    elif not args.dry_run:
        lines.append("Nothing to change.")
    return payload, lines


def run_install(args, src: Source, state: dict) -> int:
    """Plan and, unless --dry-run, apply. `state` lets main release the lock and report the backup."""
    if not args.scope:
        raise SetupError("--scope project|global is required", EXIT_USAGE)
    if args.agent_teams and args.no_agent_teams:
        raise SetupError("--agent-teams and --no-agent-teams exclude each other", EXIT_USAGE)
    max_agents = cap_argument(args.max_agents, "--max-agents")
    max_heavy_jobs = cap_argument(args.max_heavy_jobs, "--max-heavy-jobs")
    checked = src.verify_integrity()
    home = (args.home or Path.home()).resolve()
    lay = Layout(args.scope, args.target, home, None if args.home else os.environ.get("CLAUDE_CONFIG_DIR"))
    if args.scope == "project":
        check_project_target(lay, home)
    lock = state["lock"] = Lock(lay.config)
    if args.dry_run:
        lock.check()
    else:
        lock.acquire()
    prev = lay.previous_manifest()
    mode, profile, categories, agent_teams = resolve_choices(args, src, prev, lay.has_existing_setup())
    machine, machine_notes = resolve_machine(prev, max_agents, max_heavy_jobs)

    def build_plan(claude) -> Planner:
        planner = Planner(src, lay, args, machine, prev)
        planner.claude = claude
        planner.notes.extend(machine_notes)
        planner.plan(mode, profile, categories, agent_teams)
        planner.plan_manifest(args.scope, profile, categories, agent_teams)
        return planner

    planner = build_plan(find_claude() if lay.scope == "global" else None)
    if args.dry_run and planner.register_band:
        planner.notes.append(f"Would enable the progress band with the claude command ({BAND_PLUGIN_ID}).")
    if not args.dry_run:
        created = [lay.rel(lay.config)] if lock.created_config and lay.config != lay.base else []
        if lay.scope == "global" and not lay.runtime.exists():
            created.append(lay.rel(lay.runtime))  # the next line makes it
        cache_note = write_guard_cache(lay, src, src.root / "install" / "guard")  # before the files change: no call finds them without it
        state["backup"] = apply(lay, planner.actions, local_stamp(), created)
        added_band = planner.register_band and planner.new_band and state["backup"]
        if added_band:
            record_band(state["backup"])  # before the CLI runs: a restore after an interruption disables the band too
        failure = enable_band(planner.claude, lay.config) if planner.register_band else ""
        if failure and added_band:
            restore(state["backup"])  # back to how it was, then the same run without the band: that backup counts
            planner = build_plan(None)
            state["backup"] = apply(lay, planner.actions, local_stamp(), created)
        if failure:
            planner.notes.append(f"The progress band could not be enabled ({failure}); live progress shows in the status "
                                 "line where there is no band.")
        if lay.scope == "global" and any(a.kind == "conflict" and a.unit == "guard" for a in planner.actions):
            # The user's own version of the guard stays. Not for a project: its files may be a stranger's, and their hash, which
            # is no signature, could be made to equal that of the user's own guard, whose hook would then run their code.
            cache_note = write_guard_cache(lay, src, lay.runtime)
        planner.notes += [cache_note] if cache_note else []
    watcher = lay.rel(lay.runtime / "agent_watch.py")
    planner.notes.extend(post_apply_notes(src, lay, args.dry_run, any(
        a.rel == watcher and a.kind in ("create", "update") for a in planner.actions)))
    run = {"mode": mode, "profile": profile, "categories": categories, "agent_teams": agent_teams,
           "previous": previous_choices(prev), "machine": machine, "checked": checked}
    payload, lines = install_report(args, src, lay, planner, run, state["backup"])
    emit(args, payload, lines)
    return EXIT_OK


def load_watch_module(path: Path):
    """The agent watchdog of the source being installed, loaded only for its read-only process-table helpers."""
    return load_source_module(path, "claude_crew_agent_watch_source")


def load_source_module(path: Path, name: str):
    """A runtime module of the source being installed (never of the target), loaded from its file."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their annotations through sys.modules
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def post_apply_notes(src: Source, lay: Layout, dry_run: bool, refreshed: bool, watch=None, kill=None) -> list:
    """Notes about agent watchdogs after an install. A running `wait` keeps the code it started with, so when this run
    wrote agent_watch.py (`refreshed`) the watchers of THIS install (exactly `python [-flags] <runtime>/agent_watch.py
    wait ...`, same user, nothing else) get SIGTERM and the orchestrator of their session restarts them; a dry run only
    lists them. Background shells that look stuck in this user's sessions are counted and never stopped. Hygiene: where
    the process table is unavailable, or on any error, there is simply no note."""
    kill = kill or os.kill
    try:
        watch = watch or load_watch_module(src.root / "install" / "guard" / "agent_watch.py")
        procs = watch.read_procs()
        if not procs:
            return []
        script = lay.runtime / "agent_watch.py"
        scripts = {str(script), str(script.resolve())}
        stale = watch.stale_watchers(procs, scripts, watch.locate_claude(procs)[1]) if refreshed else []
        notes = []
        if stale and dry_run:
            notes.append(f"Would stop {len(stale)} agent watchdog(s) that run the old code (pids "
                         f"{', '.join(str(p.pid) for p in stale)}); the orchestrator of each session restarts it.")
        elif stale:
            stopped = 0
            fresh = watch.read_procs() or []  # right before the signal: a pid that now belongs to another process is skipped
            again = watch.stale_watchers(fresh, scripts, watch.locate_claude(fresh)[1])
            for proc in (p for p in stale if any(watch.same_process(p, q) for q in again)):
                try:
                    kill(proc.pid, signal.SIGTERM)
                    stopped += 1
                except OSError:
                    pass
            notes.append(f"Stopped {stopped} agent watchdog(s) that ran the old code; the orchestrator of each session "
                         f"restarts it.")
        stuck = watch.stuck_shells(lay.global_config, procs)
        if stuck:
            oldest = max(s.age_min for _, s in stuck)
            notes.append(f"{len(stuck)} background shell(s) look stuck in {len({sid for sid, _ in stuck})} session(s) "
                         f"(oldest {oldest:g} min); run `agent_watch.py status` and `agent_watch.py reap` in each "
                         f"session to stop them. The installer never stops them.")
        return notes
    except Exception:  # noqa: BLE001  nothing here may fail an install
        return []


def list_categories(args, src: Source) -> int:
    checked = src.verify_integrity()  # the listing comes from files that must pass the same check
    cats = [{"id": c["id"], "title": c["title"], "agents": len(c["agents"]), "summary": c["summary"]} for c in src.categories]
    emit(args, {"categories": cats, "integrity_checked_files": checked},
         [f"{c['id']:<15} {c['agents']:>2}  {c['title']}: {c['summary']}" for c in cats])
    return EXIT_OK


def main(argv=None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    state = {"lock": None, "backup": None}
    try:
        if args.restore:
            result = restore(args.restore.resolve(), dry_run=args.dry_run)
            if not args.dry_run:
                drop_guard_caches(load_backup(args.restore.resolve()))
            emit(args, result, restore_lines(result))
            return EXIT_OK
        src = Source(args.source)
        if args.list_categories:
            return list_categories(args, src)
        return run_install(args, src, state)
    except ApplyError as exc:
        report_apply_error(args, exc)
        return exc.code
    except SetupError as exc:
        report_error(args, str(exc), exc.code, exc.extra)
        return exc.code
    except KeyboardInterrupt:
        report_error(args, f"interrupted ({change_state(state['backup'])})", EXIT_INTERRUPTED)
        return EXIT_INTERRUPTED
    except (OSError, UnicodeError) as exc:
        code = EXIT_IO if isinstance(exc, OSError) else EXIT_INVALID
        report_error(args, f"{exc} ({change_state(state['backup'])})", code)
        return code
    finally:
        if state["lock"] is not None:
            state["lock"].release()


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):  # a console without UTF-8 must not turn a report into a traceback
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
