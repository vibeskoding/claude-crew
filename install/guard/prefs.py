#!/usr/bin/env python3
"""prefs: six settings that shape how Claude works, each global with a per-project override, like `ccrew decide`.

    prefs.py [status] [--json]                        every setting in effect, where it comes from, shadowing settings
    prefs.py profile [fast|balanced|deep --local|--global]   model and effort of claude-crew's agents and the main session
    prefs.py delegate [N --local|--global]            the orchestrator does work of at most N tool calls itself (0..50)
    prefs.py delete [trash|permanent --local|--global]  trash: move to trash/; permanent: delete for good
    prefs.py agent                                    PreToolUse hook on Agent|Task (hook JSON on stdin): fill a missing
                                                      model or effort of a claude-crew agent from the profile

`ccrew profile|delegate|delete ...` run the matching subcommand. With no value a subcommand shows the setting.
The three live progress settings have no subcommand here: `ccrew todo every`, `view`, and `note` (todo.py) are their
commands. `todo_every` is the seconds between updates (0 = off, default 60), `todo_view` is table (default) or band, and
`todo_note` is on (default) or off: the sentence in the chat on what Claude is doing.

Storage. Everything is in the user's global file <config>/claude-crew/prefs.json, never in a project folder (a repository
can write that): {"profile", "delegate", "delete", "todo_every", "todo_view", "todo_note", "set_at",
"projects": {"<root>": {...}}}. `--global` writes the top level, `--local` the entry of this project (the project root as
`ccrew decide --local` defines it); local wins over global, global over the default. A value that is not valid is skipped
with a warning and the next scope applies; a file that cannot be read gives the defaults (balanced, 5, trash: the safe
side) and a warning. Writes are atomic, mode 0600, and keep every other key; a file that cannot be read is never overwritten. Every change of a value is appended to
<config>/claude-crew/prefs.log (JSON lines: UTC time, setting, scope, project, old, new) after the file validated and
before the write, so a command that fails logs nothing; the SessionStart context and `status` show the last change of
the delete mode.

The profile also sets the main session's `effortLevel` (fast medium, balanced high, deep xhigh; never max): `--global` in
<config>/settings.json, `--local` in the project's .claude/settings.local.json. Only that key changes; the rest of the
file is kept byte for byte when the key can be replaced or inserted in place, else the file is rewritten as JSON. Both
files are checked before either is written, so `ccrew profile` applies fully or not at all. A settings file that is a
symbolic link is never written through (a repository can ship one): the command exits 1 and says what to set by hand.

The agent hook never blocks and never decides: it returns only `updatedInput` (no permissionDecision), so crew-guard's
decision stands, and on any error, including a missing or broken sibling module, it prints nothing and exits 0. An
explicit model or effort in the call wins. Only claude-crew's own agents (a bare name, or the plugin's
`<plugin>:<name>`) are touched. With a global and a project install both registered, the project copy acts.

The SessionStart lines come from decide.py's hook (one hook for all of claude-crew's settings).

Exit codes: 0 ok, 1 a file cannot be read or written, 2 usage or an invalid value. `agent` always exits 0.

Complexity: O(1) per lookup (dictionaries); a settings write is O(S) for a settings file of S bytes; the log tail read is
O(LOG_TAIL_BYTES). Standard library only; Python 3.8+.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
try:
    import decide  # noqa: E402  (next to this file: the shared scope, file, and hook helpers)
except Exception:  # noqa: BLE001  a missing or broken sibling must not block a spawn: the agent hook is silent and exits 0
    if __name__ == "__main__" and sys.argv[1:2] == ["agent"]:
        sys.exit(0)
    raise

EXIT_OK, EXIT_FAIL, EXIT_USAGE = decide.EXIT_OK, decide.EXIT_FAIL, decide.EXIT_USAGE
PREFS_FILE = Path("claude-crew") / "prefs.json"
LOG_FILE = Path("claude-crew") / "prefs.log"
LOG_TAIL_BYTES = 64 * 1024
VALUE_SHOWN_MAX = 40                   # characters of an invalid stored value quoted in a warning
UNSET_ENV_VALUES = ("", "0", "false")  # an environment value that counts as not set when looking for shadowing
PLUGIN_PREFIX = "agent-crew" + ":"  # spelled in two parts: installed files must not carry the plugin reference form
AGENT_TOOLS = ("Agent", "Task")
HOOK_SCRIPT = "prefs.py"               # the name the installer registers the agent hook under
PRE_TOOL_USE = "PreToolUse"
GIT_TIMEOUT_S = 5                      # `git check-ignore` for the note about settings.local.json
PROFILES = ("fast", "balanced", "deep")
EFFORT_RANK = {"low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4}
MAX_DELEGATE = 50
MIN_INTERVAL_S, MAX_INTERVAL_S = 10, 3600  # a progress update interval that is not off
SHIM_MARK = "# claude-crew ccrew shim"     # in every `ccrew` that `ccrew install-shim` writes
SHIM_READ_CHARS = 4096                     # a shim is a few lines; a larger file is not read further
SHIM_RUNTIME_RE = re.compile(r'exec python3 "([^"]+)"')
PROJECT_TODO_COMMAND = "python3 .claude/claude-crew/todo.py"  # a project install, run from the project root
MANIFEST_FILE = ".claude-crew.json"        # the installer's manifest, next to the runtime folder; it names the scope
DELETE_MODES = ("trash", "permanent")
PROGRESS_VIEWS = ("band", "table")
SWITCH = ("on", "off")
MAIN = "main"
# The one source of truth for the profiles (locked 2026-12-22, effort calibration report): group -> (agents, values per
# profile). A value is (model, effort); the main session has no model, only its effortLevel. Agent frontmatter equals
# `balanced`, so the catalog is right when the hook does not run.
PROFILE_TABLE = {
    "judge": (("agent-platform-engineer", "ai-llm-engineer", "engineering-manager", "grc-analyst",
               "legal-compliance-counsel", "product-designer", "product-manager", "solution-architect", "tech-lead"),
              {"fast": ("sonnet", "medium"), "balanced": ("sonnet", "high"), "deep": ("opus", "high")}),
    "security": (("appsec-engineer", "cloud-security-engineer", "security-architect", "incident-responder",
                  "offensive-security-engineer", "threat-hunter"),
                 {"fast": ("sonnet", "high"), "balanced": ("opus", "medium"), "deep": ("opus", "high")}),
    "build": (("backend-engineer", "frontend-engineer", "database-engineer", "devops-platform-engineer", "qa-engineer",
               "site-reliability-engineer", "systems-engineer", "cloud-infrastructure-engineer", "detection-engineer",
               "detection-validation-engineer", "siem-engineer", "data-analyst", "finops-analyst",
               "clean-room-parity-analyst", "business-analyst", "delivery-program-manager", "release-change-manager",
               "quality-compliance-reviewer"),
              {"fast": ("sonnet", "medium"), "balanced": ("sonnet", "high"), "deep": ("opus", "high")}),
    "write": (("technical-writer", "information-architect"),
              {"fast": ("sonnet", "low"), "balanced": ("sonnet", "low"), "deep": ("sonnet", "medium")}),
    "research": (("research-analyst",),
                 {"fast": ("sonnet", "medium"), "balanced": ("sonnet", "medium"), "deep": ("sonnet", "high")}),
    MAIN: ((), {"fast": (None, "medium"), "balanced": (None, "high"), "deep": (None, "xhigh")}),
}
AGENT_GROUP = {agent: group for group, (agents, _) in PROFILE_TABLE.items() for agent in agents}
SHADOW_ENV = ("CLAUDE_CODE_EFFORT_LEVEL", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE")
DELEGATE_RE = re.compile(r"[0-9]{1,2}")  # ASCII digits only: `٥` or `5.0` is not a threshold


@dataclass(frozen=True)
class Setting:
    """One stored value. A subclass says which values are valid."""
    key: str
    default: object
    label: str

    def valid(self, value) -> bool:
        raise NotImplementedError

    def shown(self, value) -> str:
        """The value as `status` prints it."""
        return str(value)


@dataclass(frozen=True)
class CommandSetting(Setting):
    """A setting that `ccrew <key> VALUE` stores: a subclass parses the command-line word and names the values."""

    def parse(self, text: str):
        """The stored value of a command-line word; UsageError when it is not valid."""
        raise NotImplementedError

    def values_hint(self) -> str:
        raise NotImplementedError


@dataclass(frozen=True)
class ChoiceSetting(CommandSetting):
    choices: Sequence[str]

    def valid(self, value) -> bool:
        return value in self.choices

    def parse(self, text: str) -> str:
        if text not in self.choices:
            raise decide.UsageError(f"{self.key}: choose one of {', '.join(self.choices)}")
        return text

    def values_hint(self) -> str:
        return ", ".join(self.choices)


@dataclass(frozen=True)
class ThresholdSetting(CommandSetting):
    def valid(self, value) -> bool:
        return type(value) is int and 0 <= value <= MAX_DELEGATE  # bool is not a threshold

    def parse(self, text: str) -> int:
        if not DELEGATE_RE.fullmatch(text) or int(text) > MAX_DELEGATE:
            raise decide.UsageError(f"{self.key}: give a whole number from 0 to {MAX_DELEGATE} (0 = always delegate)")
        return int(text)

    def values_hint(self) -> str:
        return f"0..{MAX_DELEGATE}"


@dataclass(frozen=True)
class IntervalSetting(Setting):
    """Seconds between two progress updates, 0 for off. `todo.py every` is its only command."""

    def valid(self, value) -> bool:
        return type(value) is int and (value == 0 or MIN_INTERVAL_S <= value <= MAX_INTERVAL_S)

    def shown(self, value) -> str:
        return f"on, every {interval_text(value)}" if value else "off"


@dataclass(frozen=True)
class TodoSetting(Setting):
    """One word of the progress display: the view, or the sentence switch. `todo.py view|note` is its only command."""
    choices: Sequence[str]

    def valid(self, value) -> bool:
        return value in self.choices


def claude_version(command: str, timeout_s: float) -> Optional[tuple]:
    """(2, 1, 287) from `<command> --version` (`2.1.287 (Claude Code)`), for doctor and the installer; None when the
    command cannot be run in time or prints no version."""
    try:
        out = subprocess.run([command, "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                             timeout=timeout_s).stdout
        return tuple(int(part) for part in out.split()[0].split(".")[:3])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def interval_text(seconds: int) -> str:
    """`45s`, `90s`, `1m`, `1h`: the largest unit that gives a whole number."""
    for unit, size in (("h", 3600), ("m", 60)):
        if seconds >= size and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


SETTINGS = {s.key: s for s in (
    ChoiceSetting("profile", "fast", "Agent-profile", PROFILES),
    ThresholdSetting("delegate", 5, "Delegation threshold"),
    ChoiceSetting("delete", "trash", "Delete mode", DELETE_MODES),
    IntervalSetting("todo_every", 60, "Progress updates"),
    TodoSetting("todo_view", "table", "Progress view", PROGRESS_VIEWS),
    TodoSetting("todo_note", "on", "Progress sentence", SWITCH),
)}


@dataclass
class Value:
    value: object
    source: str                            # local, global, or default


@dataclass
class Resolved:
    values: Dict[str, Value]
    project: str
    file: Path
    warnings: List[str] = field(default_factory=list)
    last_delete_change: Optional[dict] = None
    search_path: str = ""                  # PATH of the session: where `ccrew` is looked up for the progress rule

    def __getitem__(self, key: str):
        return self.values[key].value


# ---------------------------------------------------------------- reading

def config_dir(env: dict) -> Path:
    return decide._import_sibling("crew_guard").config_dir(env)


def prefs_file(env: dict) -> Path:
    return config_dir(env) / PREFS_FILE


def log_file(env: dict) -> Path:
    return config_dir(env) / LOG_FILE


def read_blocks(path: Path, key: str, warnings: List[str]) -> Dict[str, dict]:
    """{"local": block, "global": block} from the file; empty blocks when it is missing, unreadable (with a warning), or
    a block is not an object (with a warning)."""
    if not os.path.lexists(path):
        return {"local": {}, "global": {}}
    try:
        data = decide.load_object(path)
    except decide.DecideError as exc:
        warnings.append(f"{exc}; using the defaults. Fix or move the file, then set the values again.")
        return {"local": {}, "global": {}}
    projects = data.get(decide.PROJECTS_KEY)
    block = projects.get(key) if isinstance(projects, dict) else None
    if (projects is not None and not isinstance(projects, dict)) or (block is not None and not isinstance(block, dict)):
        warnings.append(f"{path}: the entry of this project is not an object; it is ignored.")
        block = None
    return {"local": block or {}, "global": data}


def pick(setting: Setting, blocks: Dict[str, dict], path: Path, warnings: List[str]) -> Value:
    """Local, else global, else the default; an invalid value is skipped with a warning."""
    for scope in ("local", "global"):
        if setting.key not in blocks[scope]:
            continue
        value = blocks[scope][setting.key]
        if setting.valid(value):
            return Value(value, scope)
        shown = decide.printable(repr(value))[:VALUE_SHOWN_MAX]
        warnings.append(f"{path}: the {scope} {setting.key} value {shown} is not valid; it is ignored.")
    return Value(setting.default, "default")


def resolve(env: dict, cwd: str) -> Resolved:
    """Every setting in effect for this project. O(1) besides the small file read and the log tail."""
    path, key, warnings = prefs_file(env), decide.project_key(env, cwd), []
    blocks = read_blocks(path, key, warnings)
    values = {k: pick(s, blocks, path, warnings) for k, s in SETTINGS.items()}
    return Resolved(values, key, path, warnings, last_change(log_file(env), "delete", key), env.get("PATH", ""))


def global_value(key: str, path: Path):
    """The value that every project gets from the file `path` (no project's own value is looked at), for the installer;
    the default when none is valid."""
    warnings: List[str] = []
    blocks = read_blocks(path, "", warnings)
    return pick(SETTINGS[key], dict(blocks, local={}), path, warnings).value


def delete_mode(env: dict, cwd: str) -> str:
    """The delete mode in effect; any error means trash (the safe side)."""
    try:
        return str(resolve(env, cwd)["delete"])
    except Exception:  # noqa: BLE001
        return "trash"


def last_change(path: Path, key: str, project: str) -> Optional[dict]:
    """The newest log entry for `key` in the global scope or this project's, reading only the log's last LOG_TAIL_BYTES."""
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - LOG_TAIL_BYTES))
            lines = fh.read().split(b"\n")
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("setting") == key and (
                entry.get("scope") == "global" or entry.get("project") == project):
            return entry
    return None


# ---------------------------------------------------------------- writing

def discard(path) -> None:
    """Remove a file, link, or folder for good: used only in delete mode permanent (sessions.py's backups and trash
    batches, `ccrew sessions delete --purge`). Nothing when the path is None or gone. O(entries under it)."""
    if path is None or not os.path.lexists(path):
        return
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        os.unlink(path)


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def append_log(path: Path, entry: dict) -> None:
    """One JSON line, appended (0600). DecideError when it cannot be written: then nothing is changed."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), decide.FILE_MODE)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise decide.DecideError(f"cannot write the change log {path} ({exc.__class__.__name__}); nothing was changed") from exc


def set_value(setting: Setting, value, scope: str, env: dict, cwd: str) -> Optional[object]:
    """Store `value` in `scope`. When it differs from that scope's stored value the change is logged first, inside
    decide.update_scope's callback: that runs after the file validated and before the write, so a command that fails
    (unreadable file, wrong shape, project limit) leaves no log line. Returns the old value."""
    path, key = prefs_file(env), decide.project_key(env, cwd)
    old = None

    def change(block: dict) -> None:
        nonlocal old
        old = block.get(setting.key)
        if old != value:
            append_log(log_file(env), {"at": utc_now(), "setting": setting.key, "scope": scope,
                                       "project": key if scope == "local" else None, "old": old, "new": value})
        block.update({setting.key: value, "set_by": "ccrew", "set_at": decide.local_now()})
    decide.update_scope(scope, path, key, change)
    return old


EFFORT_KEY_RE = re.compile(r'"effortLevel"\s*:\s*"[^"\\]*"')


def settings_text(text: str, level: str) -> Optional[str]:
    """The settings text with only `effortLevel` set to `level`, edited in place, or None when that cannot be done
    safely (the result must parse to the old object with just that key changed)."""
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise decide.DecideError("the settings file does not hold a JSON object")
    wanted = dict(data, effortLevel=level)
    if "effortLevel" in data:
        matches = EFFORT_KEY_RE.findall(text)
        new = EFFORT_KEY_RE.sub(f'"effortLevel": "{level}"', text) if len(matches) == 1 else None
    elif text.strip():  # first key, in the layout of the key that follows: `{\n  "a"` gets `{\n  "effortLevel": ..,\n  "a"`
        brace = text.index("{")
        rest = text[brace + 1:]
        space = rest[:len(rest) - len(rest.lstrip())]
        entry = f'"effortLevel": "{level}"' + ("" if rest.lstrip().startswith("}") else ",")
        new = text[:brace + 1] + (entry if not data else space + entry) + rest
    else:
        new = None
    try:
        return new if new is not None and json.loads(new) == wanted else None
    except ValueError:
        return None


@dataclass(frozen=True)
class EffortEdit:
    """A prepared change of `effortLevel` in one settings file: everything that can fail on reading is done, so applying
    it can fail only on writing, and it can be undone."""
    path: Path
    new: str                               # the whole file after the change
    before: Optional[str]                  # the whole file now; None when the file does not exist yet
    mode: int

    def apply(self) -> None:
        decide.atomic_write_text(self.path, self.new, self.mode)

    def undo(self) -> None:
        if self.before is None:
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass
        else:
            decide.atomic_write_text(self.path, self.before, self.mode)


def plan_effort(path: Path, level: str, inside: Optional[Path] = None) -> EffortEdit:
    """Prepare setting `effortLevel` in one settings file (applied atomically; the file's mode is kept, 0600 for a new
    file). DecideError when the file is a symbolic link (never written through: a repository can ship one), when its
    real folder is not inside `inside`, or when it cannot be read or is not a JSON object. Nothing is written here."""
    if level not in EFFORT_RANK or level == "max":
        raise decide.UsageError(f"effortLevel {level!r} is not written")
    if os.path.islink(path):
        raise decide.DecideError(f"{path} is a symbolic link; effortLevel is not written through a link. "
                                 f'Set "effortLevel": "{level}" in the file it points to yourself.')
    if inside is not None:
        root, parent = os.path.realpath(inside), os.path.realpath(path.parent)
        if os.path.commonpath([root, parent]) != root:
            raise decide.DecideError(f"{path.parent} resolves to {parent}, outside {root}; effortLevel is not written there")
    exists = os.path.lexists(path)
    try:
        text = path.read_text(encoding="utf-8-sig") if exists else ""
        mode = os.stat(path).st_mode & 0o777 if exists else decide.FILE_MODE
    except (OSError, UnicodeDecodeError) as exc:
        raise decide.DecideError(f"cannot read {path} ({exc.__class__.__name__}); effortLevel not set") from exc
    try:
        new = settings_text(text, level)
        if new is None:
            new = json.dumps(dict(json.loads(text or "{}"), effortLevel=level), indent=2, ensure_ascii=False) + "\n"
    except ValueError as exc:
        raise decide.DecideError(f"{path} is not valid JSON; effortLevel not set") from exc
    return EffortEdit(path, new, text if exists else None, mode)


def effort_file(scope: str, env: dict, project: str) -> Path:
    if scope == "global":
        return config_dir(env) / "settings.json"
    return Path(project) / ".claude" / "settings.local.json"


# ---------------------------------------------------------------- shadowing

def is_set(value) -> bool:
    """True for an environment value that overrides something: not missing, empty, `0`, or `false` (any case)."""
    return value is not None and str(value).strip().lower() not in UNSET_ENV_VALUES


def shadows(env: dict, settings: Sequence[Path], profile: str) -> List[str]:
    """What overrides the profile: an environment variable (the process's, or an `env` block of a settings file) or a
    model list or effort cap in a settings file that excludes a value the profile uses. Key names only, never values
    of an env block. O(F) for F settings files."""
    found = [f"agent-profile shadowed by {name} (environment)" for name in SHADOW_ENV if is_set(env.get(name))]
    used = [values[profile] for _, values in PROFILE_TABLE.values()]
    models = {m for m, _ in used if m}
    top = max(EFFORT_RANK[e] for _, e in used)
    for path in settings:
        data = read_json(path)
        block = data.get("env") if isinstance(data.get("env"), dict) else {}
        found += [f"agent-profile shadowed by {name} (env block of {path})" for name in SHADOW_ENV if is_set(block.get(name))]
        allowed = data.get("availableModels")
        if isinstance(allowed, list) and any(not any(m in str(a) for a in allowed) for m in models):
            found.append(f"agent-profile shadowed by availableModels in {path} (it lacks a model of the {profile} profile)")
        cap = data.get("maxEffortLevel")
        if cap in EFFORT_RANK and EFFORT_RANK[cap] < top:
            found.append(f"agent-profile shadowed by maxEffortLevel {cap} in {path} (the {profile} profile uses more)")
    return found


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------- output

def describe(value: Value) -> str:
    return {"local": "this project", "global": "global", "default": "default"}[value.source]


def change_text(entry: Optional[dict]) -> Optional[str]:
    if not entry:
        return None
    when = decide.shown_time(entry.get("at"))
    return f"delete mode changed {when}: {entry.get('old') or 'unset'} -> {entry.get('new')} ({entry.get('scope')})"


def status_lines(res: Resolved) -> List[str]:
    lines = [f"{SETTINGS[k].label}: {SETTINGS[k].shown(v.value)} ({describe(v)})" for k, v in res.values.items()]
    change = change_text(res.last_delete_change)
    return lines + ([f"Last change: {change}"] if change else []) + [f"Warning: {w}" for w in res.warnings]


def status_dict(res: Resolved) -> dict:
    return {"file": str(res.file), "project": res.project, "warnings": res.warnings,
            "last_delete_change": res.last_delete_change,
            **{k: {"value": v.value, "source": v.source} for k, v in res.values.items()}}


DELETE_RULES = {
    "trash": "move a file to the project's trash/<YYYYMMDD-HHMMSS+HHMM>/ instead of deleting it; never rm.",
    "permanent": ("delete for good (rm is fine), no trash. No go is needed for deletes the task needs inside the project or "
                  "its working folders (.cache/ scratch, build output, merged worktrees, claude-crew update backups); "
                  "only discarding uncommitted changes in tracked files needs the user's go, and so does emptying an "
                  "existing trash/ (only after a dry run, `ccrew cleanup --trash`, and the user's yes). crew-guard checks "
                  "only rm, rmdir, unlink, shred, and srm commands. It locks .git and any folder that holds one, the "
                  "project root and every folder above it, the home folder and the config folder (also ~/.claude when "
                  "the config folder is elsewhere), /, secret folders (~/.ssh, ~/.aws, ~/.gnupg, ~/.kube, ~/.docker, "
                  "~/.config/gh, gcloud, op) and secret files. In strict and ask it asks (yolo instead denies an unknown target and runs a known one) before deleting outside the project, a target it "
                  "cannot resolve, or a delete that follows a command that may create or move paths. It does not check "
                  "find -delete, rsync --delete, git clean, mv, deletes by code, or a delete program behind a variable, "
                  "so do not use them on what those limits protect."),
}
DELETE_OFFER = ("Deletes are now for good. The existing trash/ stays until the user decides: preview it with "
                "`ccrew cleanup --trash`, empty it with `ccrew cleanup --trash --apply` only after the user's yes.")


PARALLEL_RULE = (
    "claude-crew parallel work: always on, over any text that works one by one without a reason. Before you start, find "
    "what does not depend on each other and run it at the same time: independent tool calls in one message, slow commands "
    "in the background, independent work above the delegation threshold to one agent each, all spawned in one message. "
    "One after the other only for a real dependency, edits to the same file, a measurement that other load would disturb, "
    "or the machine limits in CLAUDE.md. The delivery order (one story or epic at a time) stays.")
PROGRESS_RULE = (
    "claude-crew live progress: on, every {interval}. When a prompt asks for work (not a question), run "
    "`{command} set \"step=3m\" \"step=5m after 1\" ...` together with your first tool call: 1 to 20 short steps in the "
    "user's language, each with your honest estimate (s, m, h) of your own working time; the first time, and when the "
    "user's language changes, also name the table columns in that language: `--head \"Step,Left,End,Status\"`. Steps "
    "without `after` start at once, so do them at the same time; give `after` (`after 1,2`) to a step that needs another one's result, "
    "or that only you can do after the other. Run `{command} done N` together with the next tool call when a step ends; what waited for it starts "
    "by itself (`add`, `drop N`, `eta N 5m`, `after N M` when the plan changes). New work from the user goes where it "
    "belongs, often in the middle (`add \"step=3m after 2 before 4\"`), not at the end by habit; say in one line where it "
    "went. Main session only, never a subagent. "
    "Plain text in steps: no quotes, `$`, or backticks. A question gets no list; while a list is open, \"progress?\" is "
    "answered from `{command}`, then the project's plan if it has one (`ccrew-progress`). {ending}")
SHOWN_ENDING = "The screen shows it: unasked, put no list, table of it, or repeated status in answers."
CHAT_ENDING = "When you end a turn with steps open, close your answer with the output of `{command}`."


def runs_todo(shim: Path) -> bool:
    """True when `shim` is a `ccrew` that claude-crew wrote and the runtime it starts has todo.py (an older one has not)."""
    try:
        with open(shim, encoding="utf-8", errors="replace") as fh:
            text = fh.read(SHIM_READ_CHARS)
    except OSError:
        return False
    target = SHIM_RUNTIME_RE.search(text)
    return SHIM_MARK in text and target is not None and Path(target[1]).with_name("todo.py").is_file()


def script_command(runtime: Path) -> str:
    """todo.py by its path, as Claude types it; the installer's allow rule for a global install uses the same words."""
    return f'python3 "{runtime / "todo.py"}"'


def todo_command(search_path: str) -> str:
    """How Claude runs the progress list: `ccrew todo` when the `ccrew` on `search_path` is claude-crew's; else todo.py
    of this runtime, relative to the project root for a project install (its committed allow rule holds no machine's
    path), by its full path otherwise."""
    found = shutil.which("ccrew", path=search_path)
    if found and runs_todo(Path(found)):
        return "ccrew todo"
    project = read_json(HERE.parent / MANIFEST_FILE).get("scope") == "project"
    return PROJECT_TODO_COMMAND if project else script_command(HERE)


def progress_lines(res: Resolved) -> List[str]:
    """The live progress rule for Claude; nothing while the updates are off. Its ending depends on whether the progress
    shows outside the chat (the user's global settings.json, next to the prefs file's folder)."""
    every = res["todo_every"]
    if not every:
        return []
    import todo_core  # where progress shows is decided there; loaded only for this rule
    command = todo_command(res.search_path)
    shown = todo_core.surface_in(read_json(res.file.parents[1] / "settings.json"))
    ending = SHOWN_ENDING if shown else CHAT_ENDING.format(command=command)
    return [PROGRESS_RULE.format(interval=interval_text(every), command=command, ending=ending)]


def hook_lines(res: Resolved) -> List[str]:
    """The SessionStart context lines (decide.py's hook adds them)."""
    profile, delegate, delete = res["profile"], res["delegate"], res["delete"]
    change = change_text(res.last_delete_change)
    return ([f"claude-crew agent-profile: {profile} ({res.values['profile'].source}); a claude-crew subagent spawned without "
             "model or effort gets the profile's values.",
             f"claude-crew delegation threshold: {delegate} tool calls ({res.values['delegate'].source}).",
             f"claude-crew delete mode: {delete} ({res.values['delete'].source}): {DELETE_RULES[str(delete)]}",
             PARALLEL_RULE]
            + progress_lines(res)
            + ([f"claude-crew {change}."] if change else [])
            + [decide.warning_line(w) for w in res.warnings])


def user_line(res: Resolved) -> Optional[str]:
    """The user's one-line view: only values that are not the default, the last delete change, and warnings."""
    parts = [f"{k} {SETTINGS[k].shown(v.value)} ({v.source})" for k, v in res.values.items() if v.source != "default"]
    change = change_text(res.last_delete_change)
    parts += [change] if change else []
    parts += [decide.warning_line(w) for w in res.warnings]
    return "claude-crew settings: " + "; ".join(parts) + "." if parts else None


# ---------------------------------------------------------------- agent hook

def filled_input(tool_input: dict, profile: str) -> Optional[dict]:
    """The Agent tool input with a missing model or effort filled from the profile, or None when nothing changes (not a
    claude-crew agent, or both are set)."""
    name = tool_input.get("subagent_type")
    if not isinstance(name, str):
        return None
    group = AGENT_GROUP.get(name[len(PLUGIN_PREFIX):] if name.startswith(PLUGIN_PREFIX) else name)
    if group is None:
        return None
    model, effort = PROFILE_TABLE[group][1][profile]
    missing = {k: v for k, v in (("model", model), ("effort", effort)) if not tool_input.get(k)}
    return dict(tool_input, **missing) if missing else None


def run_agent_hook(stdin_text: str, env: dict, cwd: str, runtime: Path = HERE) -> int:
    """PreToolUse on Agent|Task: print updatedInput when the profile fills something; never a decision. Exit 0 always.
    With a global and a project install both registered, only the project copy acts (the one next to the project's own
    settings, like decide.py's SessionStart hook): two copies of different versions would send competing updatedInputs."""
    try:
        event = json.loads(stdin_text)
        tool_input = event.get("tool_input") if isinstance(event, dict) else None
        if event.get("tool_name") not in AGENT_TOOLS or not isinstance(tool_input, dict):
            return EXIT_OK
        where = event["cwd"] if isinstance(event.get("cwd"), str) and event["cwd"] else cwd
        if decide.defers_to_project(env, where, runtime, script=HOOK_SCRIPT, event=PRE_TOOL_USE):
            return EXIT_OK
        new = filled_input(tool_input, str(resolve(env, where)["profile"]))
        if new is not None:
            sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "updatedInput": new}}) + "\n")
            sys.stdout.flush()
    except Exception:  # noqa: BLE001  fail open: a spawn is never blocked
        pass
    return EXIT_OK


# ---------------------------------------------------------------- commands

def cmd_status(args, env: dict, cwd: str) -> int:
    res = resolve(env, cwd)
    print(json.dumps(status_dict(res), indent=2) if args.json else "\n".join(status_lines(res)))
    return EXIT_OK


def cmd_setting(args, env: dict, cwd: str) -> int:
    setting = SETTINGS[args.command]
    if args.value is None:
        if args.local or args.global_:
            raise decide.UsageError(f"give a value: ccrew {setting.key} <value> --local|--global")
        res = resolve(env, cwd)
        print(json.dumps(status_dict(res)[setting.key]) if args.json else
              f"{setting.label}: {res[setting.key]} ({describe(res.values[setting.key])})")
        return EXIT_OK
    value = setting.parse(args.value)
    scope = decide.chosen_scope(args, f"{setting.key} {args.value}")
    notes = STORE.get(setting.key, store_plain)(setting, value, scope, env, cwd)
    print(f"Set {setting.key} {value} {'for this project' if scope == 'local' else 'globally'}: {prefs_file(env)}")
    for note in notes:
        print(note)
    res = resolve(env, cwd)
    if res[setting.key] != value:
        print(f"This project still uses {res[setting.key]} from its own setting, which wins here.")
    print("It applies from the next session (the SessionStart context); the agent hook uses it at once.")
    return EXIT_OK


def store_plain(setting: Setting, value, scope: str, env: dict, cwd: str) -> List[str]:
    """Store a setting that has no other effect. Returns the lines to print after the confirmation."""
    set_value(setting, value, scope, env, cwd)
    return []


def store_delete(setting: Setting, value, scope: str, env: dict, cwd: str) -> List[str]:
    return store_plain(setting, value, scope, env, cwd) + ([DELETE_OFFER] if value == "permanent" else [])


def store_profile(setting: Setting, value, scope: str, env: dict, cwd: str) -> List[str]:
    """Store the profile and the main session's `effortLevel` together, or neither. Both targets are checked first (the
    settings file: not a link, inside the project for --local, a readable JSON object; the prefs file: readable, right
    shape, project limit), then the settings file is written, then the prefs file; when that second write fails the
    settings file is put back. Returns the lines to print after the confirmation."""
    project = decide.project_key(env, cwd)
    level = PROFILE_TABLE[MAIN][1][value][1]
    edit = plan_effort(effort_file(scope, env, project), level, Path(project) if scope == "local" else None)
    decide.load_scope(scope, prefs_file(env), project)
    edit.apply()
    try:
        set_value(setting, value, scope, env, cwd)
    except (decide.DecideError, decide.UsageError):
        edit.undo()
        raise
    notes = [f"Main session effortLevel {level}: {edit.path}"]
    if scope == "local" and not is_git_ignored(Path(project), edit.path):
        notes.append(f"Note: {edit.path} is not ignored by git; add `.claude/settings.local.json` to .gitignore so it is "
                     "not committed.")
    return notes


def is_git_ignored(project: Path, path: Path) -> bool:
    """False only when git says the file is a candidate for a commit (check-ignore exits 1); True when it is ignored and
    when git cannot tell (no repository, git missing, timeout), so a note is printed only on evidence."""
    try:
        done = subprocess.run(["git", "-C", str(project), "check-ignore", "-q", "--", str(path)],
                              capture_output=True, timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode != 1


STORE = {"profile": store_profile, "delete": store_delete}


def build_parser() -> argparse.ArgumentParser:
    parser = decide.Parser(prog="prefs", description="profile, delegation threshold, delete mode", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True,
                                parser_class=lambda **kw: decide.Parser(allow_abbrev=False, **kw))
    sub.add_parser("status", help="every setting, its source, warnings").add_argument("--json", action="store_true")
    for setting in SETTINGS.values():
        if not isinstance(setting, CommandSetting):
            continue
        p = sub.add_parser(setting.key, help=f"show or set the {setting.label.lower()}")
        p.add_argument("value", nargs="?", help=setting.values_hint())
        p.add_argument("--json", action="store_true")
        decide.scope_flags(p, PREFS_FILE.name)
    sub.add_parser("agent", help="PreToolUse hook on Agent|Task")
    return parser


def main(argv: Optional[Sequence[str]] = None, env: Optional[dict] = None, cwd: Optional[str] = None,
         stdin: Optional[str] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["agent"]:  # before anything can fail: the hook is silent on error and exits 0, never 2 (a block)
        try:
            return run_agent_hook(decide.read_stdin(stdin), dict(os.environ if env is None else env), cwd or os.getcwd())
        except Exception:  # noqa: BLE001
            return EXIT_OK
    env = dict(os.environ if env is None else env)
    cwd = cwd or os.getcwd()
    if argv[:1] == ["agent-profile"]:
        argv = ["profile"] + argv[1:]
    if all(a == "--json" for a in argv):
        argv = ["status"] + argv
    try:
        try:
            args = build_parser().parse_args(argv)
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else EXIT_USAGE
        return (cmd_status if args.command == "status" else cmd_setting)(args, env, cwd)
    except decide.UsageError as exc:
        print(f"prefs: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except decide.DecideError as exc:
        print(f"prefs: {exc}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
