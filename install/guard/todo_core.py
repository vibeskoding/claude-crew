#!/usr/bin/env python3
"""todo_core: everything behind todo.py (its docstring is the command line), in a module so the compiled copy is reused:
every hook is a new process. For the same reason only json, os, sys, and time are imported here; prefs, decide, and the
rest are imported by the functions that need them.

Steps may wait for others (`after`, `before`), without circles; the list is kept in dependency order, numbers go up
along it, and every step that waits for nothing open runs. The time left of the list is the longest path through the open steps: finish = latest finish of the open steps it waits for, plus its own rest
(estimate times k, less the time run). k is the median of actual/estimate in the history, clamped to 0.25..4, and 1 with
fewer than 5 pairs. Paused time never counts.

Complexity: O(S * (S + L)) per command or hook for S <= 20 steps of at most L = 80 characters, besides reading the hook
input (O(its size)) and, for `line`, the output of the user's own command. Standard library only; Python 3.8+.
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
SCRIPT = "todo.py"
SETTING = "todo_every"
DEFAULT_EVERY = 60
ON_WORDS = {"on": DEFAULT_EVERY, "off": 0}
UNITS = {"s": 1, "m": 60, "h": 3600}
MAX_ESTIMATE_S = 24 * 3600
MAX_STEPS = 20
MAX_TEXT = 80
WAITING, RUNNING, DONE = "waiting", "running", "done"
STATES = (WAITING, RUNNING, DONE)
BAND_ROWS = 6                           # lines of the band view: row 1 and at most five rows of steps
GROUP_WIDTH = 30                        # a group's names take the widest single step's cells, at least these
MIN_NAME_WIDTH = 4                      # cells the table's step names keep at least
MARK_WIDTH = 2                          # terminal cells of a status emoji
DONE_MARK, RUNNING_MARK, WAITING_MARK, PAUSED_MARK = "\u2705", "\U0001f504", "\u23f3", "\U0001f4a4"
RUNNING_FIRST = {RUNNING: 0, WAITING: 1, DONE: 2}  # which rows stay when not even grouping makes them fit
NO_HEAD = ("",) * 4                     # the column names after `#`, until someone gives them in the user's language
HEAD_TEXT = 20
STATUS_MARGIN = 4                       # the status line gets COLUMNS less this (Claude Code's limit)
VIEW_SETTING, NOTE_SETTING = "todo_view", "todo_note"
BAND, TABLE = "band", "table"
TABLE_MIN_WIDTH = 50                    # narrower than this the table gives way to the band view
LINE_TABLE_ROWS = 6                     # table rows in the status line
TABLE_CHROME = 3                        # band lines of a table besides 2 per row (measured at 90 and 170 columns)
SUMMARY = "summary"                     # the table's last row, among the states of the others
MARKDOWN_ESCAPES = str.maketrans({char: "\\" + char for char in "\\|[]<>*_`"})
NUMBER_HEADER, NAME_COLUMN, RIGHT_ALIGNED = "#", 1, (0, 2)
CLAUSES = ("after", "before")
VALUED_OPTIONS = ("--session", "--max-rows", "--head")
BOLD, DIM, PLAIN = "\x1b[1m", "\x1b[2m", "\x1b[0m"
PROMPT_NAMES, PROMPT_TEXT = 3, 40      # running steps named in the prompt's one line, and how much of each
DEFAULT_COLUMNS = 120
HISTORY_FILE, HEAD_FILE = "history.json", "head.json"
STATE_FILES = (HISTORY_FILE, HEAD_FILE)  # in the state folder, but no session's list: never pruned
HISTORY_PAIRS = 20
HISTORY_MINIMUM = 5
FACTOR_MIN, FACTOR_MAX = 0.25, 4.0
LOCK_FILE = "lock"
LOCK_ATTEMPTS = 200                     # with LOCK_WAIT_S: a caller waits about 2 s for another one, then gives up
LOCK_WAIT_S = 0.01
READ_MAX_BYTES = 256 * 1024
NEW_KEYS = {"note", "asks", "told"}       # since 0.7.3: the state of an older version has none of them
NUMBER_LIMIT = 1e12                     # a stored number beyond this (or NaN) is a broken file
MAX_AGE_S = 2 * 24 * 3600
PRUNE_LIMIT = 200
STDIN_WAIT_S = 2
NUDGE_AFTER_BATCHES = 3
FIRST_SENTENCE_S = 15                   # the first request for a sentence comes this long after the prompt
SERIAL_BATCHES = 4                      # one-call batches in a row while several steps run: say so
WORK_TOOLS = ("Edit", "Write", "NotebookEdit", "Agent")
AGENT_TOOLS = ("Agent", "Task")
JOINERS = "\u200c\u200d"                # zero-width joiner and non-joiner: part of words and emoji, kept
PROMPT_EVENT, TICK_EVENT = "UserPromptSubmit", "PostToolBatch"
STATUS_FILE = "statusline.json"
BAND_PLUGIN = "ccrew-progress"          # the mod that draws the progress above the prompt
JOB = "CLAUDE_JOB_DIR"                  # set in a background session
HOST, TERMINAL = "CLAUDE_CODE_ENTRYPOINT", "cli"  # what Claude Code runs in
NESTED = "CLAUDE_CREW_TODO_LINE"        # set for the user's own status line, so a wrapper around `line` cannot loop
FILE_TYPE, REGULAR_FILE = 0o170000, 0o100000
SHARED_ACCESS = 0o066                   # read or write by group or others
ORIGINAL_TIMEOUT_S = 5
TERMINATE_WAIT_S = 0.2
USAGE = "todo.py [show|set|done|add|drop|eta|after|head|every|view|note|rows] ... (ccrew todo); see `ccrew todo --help`"


class TodoError(Exception):
    """A file cannot be read or written: exit 1."""


class UsageError(Exception):
    """A wrong argument: exit 2."""


class _Keep:
    def __repr__(self) -> str:
        return "KEEP"


KEEP = _Keep()                          # wrapped_statusline: leave the stored original as it is


def now() -> float:
    return time.time()


def load_modules():
    """(prefs, decide) from this folder (python -I leaves the script folder off sys.path)."""
    folder = os.path.dirname(os.path.realpath(__file__))
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import decide
    import prefs
    return prefs, decide


def format_interval(seconds: int) -> str:
    """60 -> "1m", 90 -> "90s" (prefs.py's spelling)."""
    return load_modules()[0].interval_text(seconds)


# ---------------------------------------------------------------- files

def state_folder(env: dict) -> str:
    base = env.get("CLAUDE_CREW_CACHE") or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".cache", "claude-crew")
    folder = os.path.join(os.path.expanduser(base), "todo")
    if os.path.islink(folder):
        raise TodoError(f"{folder} is a symbolic link; it is not used")
    return folder


def valid_id(text) -> bool:
    return (isinstance(text, str) and 0 < len(text) <= 128 and text.isascii() and text[0].isalnum()
            and all(c.isalnum() or c in "_-" for c in text) and f"{text}.json" not in STATE_FILES)


def state_path(env: dict, session: str) -> str:
    return os.path.join(state_folder(env), f"{session}.json")


def read_json(path: str):
    """The JSON value of a regular file, None when there is none; TodoError for a link or anything unreadable."""
    if os.path.islink(path):
        raise TodoError(f"{path} is a symbolic link; it is not used")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(READ_MAX_BYTES + 1)
        if len(data) > READ_MAX_BYTES:
            raise ValueError("too large")
        return json.loads(data.decode("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        raise TodoError(f"cannot read {path} ({exc.__class__.__name__})") from exc


def write_json(path: str, data) -> None:
    """Write to a new file with mode 0600, then rename it over the target, so a reader never sees half a file."""
    if os.path.islink(path):
        raise TodoError(f"{path} is a symbolic link; it is not written")
    temporary = f"{path}.{os.getpid()}.tmp"
    try:
        if os.path.lexists(temporary):
            os.unlink(temporary)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(temporary, path)
    except OSError as exc:
        raise TodoError(f"cannot write {path} ({exc.__class__.__name__})") from exc


def lock_file(fd: int) -> None:
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def make_folder(folder: str) -> None:
    """Create the state folder with mode 0700. One that exists keeps its mode: CLAUDE_CREW_CACHE may name any folder."""
    os.makedirs(os.path.dirname(folder), exist_ok=True)
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        return
    os.chmod(folder, 0o700)  # the umask may have narrowed it


class Lock:
    """One writer at a time for the state folder, so parallel commands and hooks lose nothing. The system frees
    the lock when its holder dies; a caller waits a bounded time for it."""

    def __init__(self, folder: str) -> None:
        self.folder = folder

    def __enter__(self):
        try:
            make_folder(self.folder)
            self.fd = os.open(os.path.join(self.folder, LOCK_FILE),
                              os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as exc:
            raise TodoError(f"cannot use {self.folder} ({exc.__class__.__name__})") from exc
        for _ in range(LOCK_ATTEMPTS):
            try:
                lock_file(self.fd)
                return self
            except OSError:
                time.sleep(LOCK_WAIT_S)
        os.close(self.fd)
        raise TodoError("the list is busy; try again")

    def __exit__(self, *exc) -> None:
        os.close(self.fd)


# ---------------------------------------------------------------- state

def new_state() -> dict:
    return {"steps": [], "next": 1, "spent": 0.0, "since": None, "paused": False, "fresh": False, "ended": False,
            "shown": 0.0, "factor": 1.0, "every": DEFAULT_EVERY, "view": TABLE, "off": False, "owner": "", "command": "",
            "surface": False, "nudged": False, "batches": 0, "singles": 0, "fanned": False, "serial_told": False,
            "head": list(NO_HEAD), "note": "on", "asks": True, "told": 0.0}


def is_number(value) -> bool:
    return type(value) in (int, float) and -NUMBER_LIMIT < value < NUMBER_LIMIT


def is_printable(value) -> bool:
    return isinstance(value, str) and value.replace("\u200c", "").replace("\u200d", "").isprintable()


def valid_step(step) -> bool:
    return (isinstance(step, dict) and type(step.get("n")) is int and is_printable(step.get("text"))
            and type(step.get("est")) is int and 0 < step["est"] <= MAX_ESTIMATE_S and step.get("state") in STATES
            and type(step.get("after")) is list and all(type(n) is int for n in step["after"])
            and is_number(step.get("spent")) and is_number(step.get("ended_at")) and type(step.get("warned")) is bool
            and (step.get("since") is None or is_number(step["since"])))


def valid_state(data) -> bool:
    if not isinstance(data, dict):
        return False
    for key, default in new_state().items():
        value = data.get(key, default)
        if key == "since":
            good = value is None or is_number(value)
        elif type(default) is float:
            good = is_number(value)
        else:
            good = type(value) is type(default)
        if not good:
            return False
    steps, command = data.get("steps", []), data.get("command", "")
    return (len(steps) <= MAX_STEPS and all(map(valid_step, steps)) and (not command or is_printable(command))
            and ("head" not in data or is_head(data["head"])))


def is_head(value) -> bool:
    return (type(value) is list and len(value) == len(NO_HEAD)
            and all(is_printable(name) and len(name) <= HEAD_TEXT for name in value))


def stored_head(folder: str) -> list:
    """The column names given last; empty names when there are none that can be read."""
    try:
        names = read_json(os.path.join(folder, HEAD_FILE))
    except TodoError:
        names = None
    return names if is_head(names) and all(names) else list(NO_HEAD)


def save_head(folder: str, names: list) -> None:
    with Lock(folder):
        write_json(os.path.join(folder, HEAD_FILE), names)


def read_state(path: str) -> dict | None:
    data = read_json(path)
    if data is None:
        return None
    if not valid_state(data):
        raise TodoError(f"{path} does not hold a progress list")
    return dict(new_state(), **data)


def update_state(env: dict, session: str, change, create: bool = False) -> dict | None:
    """Read, change, and write one session's state under the lock; written only when `change` changed it. Without a
    state: None, or with `create` a new one (which also replaces a broken file)."""
    path, folder = state_path(env, session), state_folder(env)
    if not create and not os.path.lexists(path):
        return None
    with Lock(folder):
        try:
            state = read_state(path)
        except TodoError:
            if not create:
                raise
            state = None
        before = None if state is None else json.dumps(state)
        if state is None:
            if not create:
                return None
            state = new_state()
        change(state)
        if json.dumps(state) != before:
            write_json(path, state)
    return state


def is_own_file(entry) -> bool:
    """True for a session's state, known by its name and content, and for the temporary file of a write of ours. Anything
    else in the folder is someone's: it is never removed."""
    name = entry.name
    if name.endswith(".tmp"):
        target, _, writer = name[:-len(".tmp")].rpartition(".")
        return writer.isdigit() and target.endswith(".json") and (target in STATE_FILES or valid_id(target[:-5]))
    if not (name.endswith(".json") and valid_id(name[:-5])):
        return False
    try:
        data = read_json(entry.path)
    except TodoError:
        return False
    return valid_state(data) and set(new_state()) - NEW_KEYS <= set(data)


def prune(folder: str, at: float) -> None:
    """Remove states older than two days, at most PRUNE_LIMIT per call. Best effort."""
    removed = 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if removed >= PRUNE_LIMIT:
                    return
                if (entry.is_file(follow_symlinks=False)
                        and entry.stat(follow_symlinks=False).st_mtime < at - MAX_AGE_S and is_own_file(entry)):
                    os.unlink(entry.path)
                    removed += 1
    except OSError:
        pass


# ---------------------------------------------------------------- clocks and estimates

def elapsed(clock: dict, at: float) -> float:
    """Active seconds of a step, or of the whole list (both hold `spent` and `since`)."""
    return clock["spent"] + (max(0.0, at - clock["since"]) if clock["since"] is not None else 0.0)


def start_clock(clock: dict, at: float) -> None:
    if clock["since"] is None:
        clock["since"] = at


def stop_clock(clock: dict, at: float) -> None:
    clock["spent"], clock["since"] = elapsed(clock, at), None


def steps_in(state: dict, *states: str) -> list:
    return [step for step in state["steps"] if step["state"] in states]


def open_steps(state: dict) -> list:
    return steps_in(state, WAITING, RUNNING)


def numbers_of(steps: list) -> str:
    return ", ".join(str(step["n"]) for step in steps)


def pause(state: dict, at: float) -> None:
    if not state["paused"]:
        for clock in [state] + steps_in(state, RUNNING):
            stop_clock(clock, at)
        state["paused"] = True


def resume(state: dict, at: float) -> None:
    if state["paused"]:
        state["paused"] = False
        for clock in steps_in(state, RUNNING) + ([state] if open_steps(state) else []):
            start_clock(clock, at)


def read_history(folder: str) -> list:
    """The stored [estimate, actual] pairs; TodoError when the file cannot be read."""
    data = read_json(os.path.join(folder, HISTORY_FILE))
    pairs = data if isinstance(data, list) else []
    return [p for p in pairs if isinstance(p, list) and len(p) == 2 and all(is_number(v) and v > 0 for v in p)]


def factor(pairs: list) -> float:
    if len(pairs) < HISTORY_MINIMUM:
        return 1.0
    ratios = sorted(actual / estimate for estimate, actual in pairs)
    middle = len(ratios) // 2
    median = ratios[middle] if len(ratios) % 2 else (ratios[middle - 1] + ratios[middle]) / 2
    return float(min(FACTOR_MAX, max(FACTOR_MIN, median)))


def record(folder: str, samples: list) -> float:
    """Add finished steps to the history (call under the lock) and return the factor in effect."""
    try:
        pairs = read_history(folder)
    except TodoError:
        if os.path.islink(os.path.join(folder, HISTORY_FILE)):
            return 1.0
        pairs = []
    if samples:
        pairs = (pairs + samples)[-HISTORY_PAIRS:]
        write_json(os.path.join(folder, HISTORY_FILE), pairs)
    return factor(pairs[-HISTORY_PAIRS:])


def current_factor(folder: str) -> float:
    try:
        return factor(read_history(folder)[-HISTORY_PAIRS:])
    except TodoError:
        return 1.0


def remaining(state: dict, step: dict, at: float) -> tuple:
    """(seconds of work left, seconds over or None) of an open step, against its corrected estimate."""
    spent, expected = elapsed(step, at), step["est"] * state["factor"]
    return (0.0, spent - expected) if spent >= expected else (expected - spent, None)


def finishes(state: dict, at: float) -> dict:
    """{number: seconds until it ends} of the open steps. One forward pass, O(S + D): the list is in dependency order."""
    ends = {}
    for step in open_steps(state):
        ends[step["n"]] = max((ends.get(n, 0.0) for n in step["after"]), default=0.0) + remaining(state, step, at)[0]
    return ends


def total_left(state: dict, at: float) -> float:
    return max(finishes(state, at).values(), default=0.0)


# ---------------------------------------------------------------- text

def clean_text(text: str) -> str:
    """Step text for a terminal: no escape sequences, control or invisible characters; one line, at most MAX_TEXT."""
    import re
    import unicodedata
    escapes = (r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
               r"|\x1b[P^_X][^\x1b]*(?:\x1b\\)?|\x1b[ -/]*[0-~]")
    invisible = ("Cc", "Cf", "Co", "Cn", "Cs", "Zl", "Zp")
    kept = "".join(c for c in re.sub(escapes, "", text)
                   if c.isspace() or c in JOINERS or unicodedata.category(c) not in invisible)
    return " ".join(kept.split())[:MAX_TEXT].rstrip()


def char_width(char: str) -> int:
    if char < "\u0300":
        return 1
    import unicodedata
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def text_width(text: str) -> int:
    return len(text) if text.isascii() else sum(map(char_width, text))


def cut(text: str, room: int) -> str:
    """The text in at most `room` terminal columns, ending in an ellipsis when cut."""
    if text_width(text) <= room:
        return text
    used, kept = 1, []
    for char in text:
        used += char_width(char)
        if used > room:
            break
        kept.append(char)
    return "".join(kept).rstrip() + "\u2026"


def duration(seconds: float) -> str:
    whole = int(seconds)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m"
    return f"{whole // 3600}h {whole % 3600 // 60:02d}m"


def about(seconds: float) -> str:
    """Time left: to the nearest minute from one minute on."""
    whole = int(seconds + 0.5)
    return "~" + duration(whole if whole < 60 else (whole + 30) // 60 * 60)


def year_days(year: int) -> int:
    return 366 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 365


def clock_text(end: float, at: float) -> str:
    """Local HH:MM, with `+Nd` or `-Nd` on another day (less than a year away)."""
    then, today = time.localtime(end), time.localtime(at)
    days = then.tm_yday - today.tm_yday
    if then.tm_year > today.tm_year:
        days += year_days(today.tm_year)
    elif then.tm_year < today.tm_year:  # a step finished before New Year
        days -= year_days(then.tm_year)
    return f"{then.tm_hour:02d}:{then.tm_min:02d}" + (f" {days:+d}d" if days else "")


# ---------------------------------------------------------------- drawing

def columns(env: dict) -> int:
    value = str(env.get("COLUMNS", ""))
    return int(value) if value.isdigit() and int(value) > 0 else DEFAULT_COLUMNS


def headline(state: dict, at: float) -> str:
    """Row 1 of every view, without a word: `1/5 · 20% · ~20m → 12:41`, `1/5 · 20% · 💤`, or `✅ 5/5 · 14m`."""
    total, done = len(state["steps"]), len(steps_in(state, DONE))
    if done == total:
        return f"{DONE_MARK} {done}/{total} \u00b7 {duration(elapsed(state, at))}"
    head = f"{done}/{total} \u00b7 {100 * done // total}% \u00b7 "
    if state["paused"]:
        return head + PAUSED_MARK
    left = total_left(state, at)
    return head + f"{about(left)} \u2192 {clock_text(at + left, at)}"


def mark_of(state: dict, kind: str) -> str:
    if kind == DONE:
        return DONE_MARK
    if kind == WAITING:
        return WAITING_MARK
    return PAUSED_MARK if state["paused"] else RUNNING_MARK


def row_groups(state: dict, at: float, allowed: int | None) -> list:
    """(state, steps) per row, in list order. Only neighbours in the same state share a row: finished steps, and waiting
    ones after the next one. Where more than `allowed` rows would come (None: no limit), neighbouring running steps that
    end first share a row too, then the next waiting one joins; what still does not fit is left out, finished first.
    O(S * S) for S <= 20 steps."""
    groups, next_waiting = [], next(iter(steps_in(state, WAITING)), None)
    for step in state["steps"]:
        kind = step["state"]
        joins = groups and groups[-1][0] == kind and kind != RUNNING and groups[-1][1][-1] is not next_waiting
        if joins:
            groups[-1][1].append(step)
        else:
            groups.append((kind, [step]))
    return groups if allowed is None or len(groups) <= allowed else squeezed(groups, finishes(state, at), allowed)


def squeezed(groups: list, ends: dict, allowed: int) -> list:
    while len(groups) > allowed:
        pairs = [index for index in range(len(groups) - 1) if groups[index][0] == groups[index + 1][0]]
        if not pairs:
            break
        first = min(pairs, key=lambda index: (groups[index][0] != RUNNING,
                                              max(ends[step["n"]] for step in groups[index][1] + groups[index + 1][1])))
        groups[first:first + 2] = [(groups[first][0], groups[first][1] + groups[first + 1][1])]
    stay = sorted(range(len(groups)), key=lambda index: RUNNING_FIRST[groups[index][0]])[:allowed]
    return [groups[index] for index in sorted(stay)]


def rows_of(state: dict, at: float, allowed: int | None, every: bool) -> list:
    """The rows of a view: grouped, or with `every` one per step in list order."""
    return [(step["state"], [step]) for step in state["steps"]] if every else row_groups(state, at, allowed)


def row_names(rows: list) -> list:
    """(name, suffix) per row: a step's text, or a group's texts joined, cut to the widest single step, and their count."""
    room = max([GROUP_WIDTH] + [text_width(steps[0]["text"]) for _, steps in rows if len(steps) == 1])
    return [(steps[0]["text"], "") if len(steps) == 1 else
            (cut(", ".join(step["text"] for step in steps), room), f" ({len(steps)})") for _, steps in rows]


def cut_name(name: str, suffix: str, room: int) -> str:
    return cut(name, max(1, room - len(suffix))) + suffix


def row_numbers(steps: list) -> str:
    """`7`, or `1-6` for neighbours: numbers go up along the list."""
    return str(steps[0]["n"]) if len(steps) == 1 else f"{steps[0]['n']}-{steps[-1]['n']}"


def row_times(state: dict, steps: list, at: float, ends: dict) -> tuple:
    """(time left or over, end) of a row: its steps' time added up and the latest end. A finished row shows its real end;
    while paused, and for a step over its estimate, there is no expected end."""
    if steps[0]["state"] == DONE:
        return "0m", clock_text(max(step["ended_at"] for step in steps), at)
    rests = [remaining(state, step, at) for step in steps]
    if len(steps) == 1 and rests[0][1] is not None:
        return f"+{duration(rests[0][1])}", ""
    expected = [ends[step["n"]] for step, (_, over) in zip(steps, rests) if over is None]
    end = "" if state["paused"] or not expected else clock_text(at + max(expected), at)
    return about(sum(left for left, _ in rests)), end


def draw(rows: list, width: int) -> list:
    """Lines of (mark, name, suffix, time, end) rows in aligned columns. Names are cut to fit `width`, numbers never."""
    if not rows:
        return []
    time_width = max(len(row[3]) for row in rows)
    end_width = max(len(row[4]) for row in rows)
    fixed = MARK_WIDTH + 1 + (2 + time_width if time_width else 0) + (2 + end_width if end_width else 0)
    column = max(1, min(max(text_width(row[1] + row[2]) for row in rows), width - fixed))
    lines = []
    for mark, name, suffix, time_left, end in rows:
        if time_left:
            name = cut_name(name, suffix, column)
            line = f"{mark} {name}{' ' * (column - text_width(name))}  {time_left:>{time_width}}"
            lines.append(line + (f"  {end}" if end else ""))
        else:
            lines.append(f"{mark} {cut_name(name, suffix, max(1, width - MARK_WIDTH - 1))}")
    return lines


def band_rows(state: dict, at: float, width: int, allowed: int | None, every: bool = False) -> list:
    """(state, line) per row under row 1 of the band view: `mark name  left  end`; finished rows have no times."""
    if not (every or open_steps(state)):
        return []
    ends, rows = finishes(state, at), rows_of(state, at, allowed, every)
    cells = []
    for (kind, steps), (name, suffix) in zip(rows, row_names(rows)):
        left, end = ("", "") if kind == DONE else row_times(state, steps, at, ends)
        cells.append((mark_of(state, kind), name, suffix, left, end))
    return list(zip((kind for kind, _ in rows), draw(cells, width)))


def in_table(state: dict, width: int) -> bool:
    return state["view"] == TABLE and width >= TABLE_MIN_WIDTH


def summary_cells(state: dict, at: float) -> list:
    """The table's last row: no number; steps per state and percent; time left / whole time of the list (working time
    since the start plus what is left); end; the list's state."""
    total, done = len(state["steps"]), len(steps_in(state, DONE))
    counts = [f"{mark_of(state, kind)} {len(steps_in(state, kind))}" for kind in (DONE, RUNNING, WAITING)
              if steps_in(state, kind)]
    left = total_left(state, at)
    whole = about(elapsed(state, at) + left)[1:]
    if done == total:
        time_left, end = "0m", clock_text(max(step["ended_at"] for step in state["steps"]), at)
        mark = DONE_MARK
    else:
        time_left = about(left)
        end = "" if state["paused"] else clock_text(at + left, at)
        mark = mark_of(state, RUNNING if done or steps_in(state, RUNNING) else WAITING)
    return ["", " \u00b7 ".join(counts + [f"{100 * done // total}%"]), f"{time_left}/{whole}", end, mark]


def table(state: dict, at: float, width: int, allowed: int | None = None, every: bool = False) -> tuple:
    """(column names, [(state, cells)]) of the table, its summary row last, the step names cut so that it is at most
    `width` wide. Time left and the whole time carry the history correction and are rounded alike, so what is left never
    reads more than the whole."""
    ends, rows = finishes(state, at), rows_of(state, at, allowed, every)
    body = []
    for (kind, steps), (name, suffix) in zip(rows, row_names(rows)):
        left, end = row_times(state, steps, at, ends)
        whole = about(sum(step["est"] for step in steps) * state["factor"])[1:]
        body.append((kind, [row_numbers(steps), name, f"{left}/{whole}", end, mark_of(state, kind)], suffix))
    header = [NUMBER_HEADER] + state["head"]
    return header, fit_names(header, body, (SUMMARY, summary_cells(state, at)), width)


def column_widths(header: list, rows: list) -> list:
    return [max(map(text_width, column)) for column in zip(header, *(cells for _, cells in rows))]


def fit_names(header: list, body: list, summary: tuple, width: int) -> list:
    """(state, cells) of the (state, cells, suffix) rows and the summary. Only step names are cut; a group keeps its
    count, and the summary is never cut."""
    whole = [(kind, [cells[0], cells[NAME_COLUMN] + suffix, *cells[2:]]) for kind, cells, suffix in body]
    widths = column_widths(header, whole + [summary])
    frame = 3 * len(widths) + 1  # a border and two spaces per column, and the closing border
    least = max(MIN_NAME_WIDTH, text_width(header[NAME_COLUMN]), text_width(summary[1][NAME_COLUMN]))
    room = max(least, width - frame - sum(widths) + widths[NAME_COLUMN])
    return [(kind, [cells[0], cut_name(cells[NAME_COLUMN], suffix, room), *cells[2:]])
            for kind, cells, suffix in body] + [summary]


def markdown_table(header: list, rows: list) -> list:
    """The table for a renderer of Markdown, the summary in bold. What Markdown would read in a name (a cell border, a
    disguised link, markup) is escaped; names hold no line break."""
    def line(cells: list, bold: bool = False) -> str:
        escaped = [cell.translate(MARKDOWN_ESCAPES) for cell in cells]
        if bold:  # the list's state, the last cell, is an emoji and stays as it is
            escaped[:-1] = [f"**{cell}**" if cell else "" for cell in escaped[:-1]]
        return "|" + "|".join(f" {cell} " if cell else " " for cell in escaped) + "|"

    lines = [line(header), "|" + "---|" * len(header)]
    return lines + [line(cells, kind == SUMMARY) for kind, cells in rows]


def grid_table(header: list, rows: list, colour: bool = False) -> list:
    """The same table as text, with a full grid and a line between all rows."""
    widths = column_widths(header, rows)

    def border(left: str, middle: str, right: str) -> str:
        return left + middle.join("\u2500" * (size + 2) for size in widths) + right

    def line(cells: list) -> str:
        padded = []
        for column, (cell, size) in enumerate(zip(cells, widths)):
            space = " " * (size - text_width(cell))
            padded.append(space + cell if column in RIGHT_ALIGNED else cell + space)
        return "".join(f"\u2502 {cell} " for cell in padded) + "\u2502"

    lines = [border("\u250c", "\u252c", "\u2510"), line(header)]
    styles = {RUNNING: BOLD, WAITING: DIM, SUMMARY: BOLD} if colour else {}
    for kind, cells in rows:
        text = line(cells)
        lines += [border("\u251c", "\u253c", "\u2524"), styles[kind] + text + PLAIN if kind in styles else text]
    return lines + [border("\u2514", "\u2534", "\u2518")]


def view_lines(state: dict, at: float, width: int, allowed: int | None = None, colour: bool = False,
               every: bool = False) -> list:
    """The progress as terminal text. Table view: the grid. Band view: row 1 and its rows. `allowed` limits the rows of
    steps (None: no limit)."""
    if in_table(state, width):
        return grid_table(*table(state, at, width, allowed, every), colour)
    lines = [headline(state, at)]
    for kind, line in band_rows(state, at, width, allowed, every):
        style = {RUNNING: BOLD, WAITING: DIM}.get(kind) if colour else None
        lines.append(style + line + PLAIN if style else line)
    return lines


def block(state: dict, at: float, width: int) -> str:
    """The chat block: every running step in the table view; at most BAND_ROWS lines in the band view."""
    return "\n".join(view_lines(state, at, width, None if in_table(state, width) else BAND_ROWS - 1))


def status_rows(state: dict, at: float, width: int, colour: bool = False) -> list:
    """The status line: the band view's rows, or the grid with at most LINE_TABLE_ROWS rows above the summary."""
    return view_lines(state, at, width, LINE_TABLE_ROWS if in_table(state, width) else BAND_ROWS - 1, colour)


def shown_text(state: dict, at: float, width: int, every: bool = False) -> str:
    """What `show` prints: in the table view Markdown, so that an answer holding it draws a real table. `every` gives
    each step its own row."""
    if in_table(state, width):
        return "\n".join(markdown_table(*table(state, at, width, None, every)))
    return "\n".join(view_lines(state, at, width, BAND_ROWS - 1, every=every))


def band_answer(state: dict, at: float, width: int, max_lines: int | None) -> dict:
    """What the band draws: {"view", "text"}, within `max_lines` (None: no limit). The table is Markdown and takes two
    lines per row, the summary included, besides TABLE_CHROME lines."""
    if not in_table(state, width):
        allowed = BAND_ROWS - 1 if max_lines is None else max(0, min(BAND_ROWS, max_lines) - 1)
        return {"view": BAND, "text": "\n".join(view_lines(state, at, width, allowed))}
    allowed = None if max_lines is None else max(0, (max_lines - TABLE_CHROME) // 2 - 1)
    return {"view": TABLE, "text": "\n".join(markdown_table(*table(state, at, width, allowed)))}


def iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def json_view(state: dict, at: float) -> dict:
    """The state plus, per step and for the list, the seconds left and the end time (UTC; null while paused or over).
    An open step ends after the open steps it waits for."""
    clock, ends = not state["paused"], finishes(state, at)
    steps = []
    for step in state["steps"]:
        left, over, end = 0.0, None, step["ended_at"]
        if step["state"] != DONE:
            left, over = remaining(state, step, at)
            end = at + ends[step["n"]] if clock and over is None else None
        steps.append(dict(step, left_s=round(left), over_s=None if over is None else round(over),
                          ends_at=None if end is None else iso(end)))
    left = total_left(state, at)
    return dict(state, steps=steps, done=len(steps_in(state, DONE)), total=len(steps), left_s=round(left),
                elapsed_s=round(elapsed(state, at)),
                ends_at=iso(at + left) if clock and open_steps(state) else None)


# ---------------------------------------------------------------- changing the list

def parse_duration(text: str) -> int | None:
    number, unit = text[:-1], text[-1:]
    if unit not in UNITS or not (number.isascii() and number.isdigit()) or len(number) > 6:
        return None
    seconds = int(number) * UNITS[unit]
    return seconds if 0 < seconds <= MAX_ESTIMATE_S else None


def parse_estimate(text: str) -> int:
    seconds = parse_duration(text.strip())
    if seconds is None:
        raise UsageError(f"an estimate is a whole number with s, m, or h, at most 24h (90s, 3m, 2h), not {clean_text(text)!r}")
    return seconds


def parse_number(text: str) -> int:
    if not (text.isascii() and text.isdigit() and len(text) <= 6):
        raise UsageError(f"give a step number, not {clean_text(text)!r}")
    return int(text)


def parse_numbers(text: str) -> list:
    """`1,2`, `1, 2`, `1 2`, or `1 and 2` as sorted numbers without repeats: Claude writes them in all these ways."""
    parts = [part for part in text.replace(",", " ").split() if part not in ("and", "&")]
    if not parts:
        raise UsageError("give one or more step numbers, such as 1,2")
    return sorted({parse_number(part) for part in parts})


def parse_step(argument: str) -> tuple:
    """(text, estimate, numbers it waits for, numbers that wait for it) of `text=3m after 1,2 before 4`; the last `=`
    separates, and both clauses are optional, in either order."""
    text, separator, rest = argument.rpartition("=")
    text = clean_text(text)
    if not separator or not text:
        raise UsageError(f"give each step as text=estimate (\"Write tests=3m\"), not {clean_text(argument)!r}")
    words = rest.split()
    clauses, keyword = {}, None
    for word in words[1:]:
        if word in CLAUSES and word not in clauses:
            keyword = word
            clauses[keyword] = []
        elif keyword:
            clauses[keyword].append(word)
        else:
            raise UsageError(f"after the estimate only `after N,M` and `before N,M` may follow, not {clean_text(rest)!r}")
    after, before = (parse_numbers(" ".join(clauses[name])) if name in clauses else [] for name in CLAUSES)
    return text, parse_estimate(words[0] if words else ""), after, before


def find_step(state: dict, number: int) -> dict:
    for step in state["steps"]:
        if step["n"] == number:
            return step
    raise UsageError(f"there is no step {number}")


def circle_in(steps: list) -> list:
    """The numbers of one circle among steps that each wait for another of them."""
    waits = {step["n"]: step["after"] for step in steps}
    seen, number = [], steps[0]["n"]
    while number not in seen:
        seen.append(number)
        number = next(n for n in waits[number] if n in waits)
    return seen[seen.index(number):]


def in_order(steps: list) -> list:
    """The steps, each behind everything it waits for and otherwise as they were: a step that stood before one it waits
    for moves right behind it. UsageError names the steps of a circle. O(S * (S + D)) for S <= 20 steps, D numbers."""
    unplaced, ordered = {step["n"] for step in steps}, []
    pending = list(steps)
    while pending:
        ready = next((step for step in pending if not unplaced.intersection(step["after"])), None)
        if ready is None:
            circle = ", ".join(str(number) for number in sorted(circle_in(pending)))
            raise UsageError(f"that would make a circle: steps {circle} would wait for each other")
        pending.remove(ready)
        unplaced.discard(ready["n"])
        ordered.append(ready)
    return ordered


def renumber(state: dict) -> None:
    """Numbers go up from top to bottom: those in use are handed out again in list order, and `after` follows. So a step
    put in the middle takes its place's number, later ones move up, and a dropped number stays a gap."""
    numbers = sorted(step["n"] for step in state["steps"])
    moved = {step["n"]: number for step, number in zip(state["steps"], numbers)}
    for step in state["steps"]:
        step.update(n=moved[step["n"]], after=sorted(moved[n] for n in step["after"]))


def new_step(state: dict, text: str, estimate: int, after: list) -> dict:
    """A waiting step under a number no step of this list has had; `renumber` then gives it the number of its place."""
    if len(state["steps"]) >= MAX_STEPS:
        raise UsageError(f"a list holds at most {MAX_STEPS} steps")
    number = state["next"]
    state["next"] = number + 1
    return {"n": number, "text": text, "est": estimate, "state": WAITING, "after": after, "spent": 0.0, "since": None,
            "warned": False, "ended_at": 0.0}


def fill_list(state: dict, parsed: list) -> None:
    """The steps of `set`, named by their position there; any may wait for any other, without a circle."""
    for text, estimate, after, before in parsed:
        if before:
            raise UsageError("`before` is for `add`; in `set`, give `after` to the step that waits")
        state["steps"].append(new_step(state, text, estimate, after))
    for step in state["steps"]:
        for number in step["after"]:
            find_step(state, number)
    state["steps"] = in_order(state["steps"])
    renumber(state)


def place(steps: list, after: list, before: list) -> int:
    """Where a new step goes: before the first step that waits for it, else behind the last one it waits for, else behind
    the last one that runs or is done."""
    numbers = [step["n"] for step in steps]
    if before:
        return min(numbers.index(number) for number in before)
    if after:
        return max(numbers.index(number) for number in after) + 1
    return max((index for index, step in enumerate(steps) if step["state"] != WAITING), default=len(steps) - 1) + 1


def hold_back(state: dict, step: dict) -> None:
    """A running step that now waits for an open one waits again, its clock at zero."""
    unfinished = {other["n"] for other in open_steps(state)}
    if step["state"] == RUNNING and unfinished.intersection(step["after"]):
        step.update(state=WAITING, spent=0.0, since=None, warned=False)


def insert_step(state: dict, text: str, estimate: int, after: list, before: list) -> None:
    for number in after:
        find_step(state, number)
    waiting_for_it = [find_step(state, number) for number in before]
    step = new_step(state, text, estimate, after)
    for other in waiting_for_it:
        if other["state"] == DONE:
            raise UsageError(f"step {other['n']} is finished; nothing can come before it")
        other["after"] = sorted(other["after"] + [step["n"]])
    state["steps"].insert(place(state["steps"], after, before), step)
    state["steps"] = in_order(state["steps"])
    for other in waiting_for_it:
        hold_back(state, other)


def start_step(step: dict, at: float) -> None:
    step["state"] = RUNNING
    start_clock(step, at)


def settle(state: dict, at: float) -> None:
    """After a change: start every step that waits for nothing open; run the list's clock while steps are open."""
    unfinished = {step["n"] for step in open_steps(state)}
    for step in steps_in(state, WAITING):
        if not unfinished.intersection(step["after"]):
            start_step(step, at)
    if unfinished:
        state["ended"] = False
        start_clock(state, at)
    else:
        stop_clock(state, at)


def clear_list(state: dict) -> None:
    state.update(steps=[], next=1, spent=0.0, since=None, fresh=False, ended=False, shown=0.0, singles=0, fanned=False)


def owner_folder(env: dict, cwd: str) -> str:
    """The copy whose hooks act: this one, or the project's own registered copy when this is the global one."""
    decide = load_modules()[1]
    if not decide.defers_to_project(env, cwd, HERE, script=SCRIPT, event=PROMPT_EVENT):
        return HERE
    return os.path.realpath(os.path.join(env.get("CLAUDE_PROJECT_DIR") or cwd, ".claude", "claude-crew"))


def refresh_settings(state: dict, env: dict, cwd: str, session: str, owner: str) -> None:
    """Resolve once what the hooks read from the state: the interval, the view, the crew switch, the owner, the command,
    whether the progress already shows outside the chat, and whether the hooks ask Claude for the sentence."""
    prefs, decide = load_modules()
    settings, user = prefs.resolve(env, cwd), user_settings(env)
    state.update(every=settings[SETTING], view=settings[VIEW_SETTING], off=decide.crew_is_off(env, cwd, session),
                 owner=owner, command=prefs.todo_command(env.get("PATH", "")), surface=surface_in(user),
                 note=settings[NOTE_SETTING], asks=not band_alone(env, user))


# ---------------------------------------------------------------- hooks

def read_input(stdin: str | None) -> bytes:
    """The hook or status line JSON on stdin; empty for a terminal or when nothing comes within STDIN_WAIT_S."""
    if stdin is not None:
        return stdin.encode("utf-8", "replace")
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return b""
        import select
        try:
            ready = select.select([sys.stdin], [], [], STDIN_WAIT_S)[0]
        except (OSError, ValueError):  # a stream select cannot watch (Windows pipes): read it
            ready = [sys.stdin]
        return sys.stdin.buffer.read() if ready else b""
    except Exception:  # noqa: BLE001
        return b""


def parse_event(raw: bytes) -> dict:
    try:
        event = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return event if isinstance(event, dict) else {}


def main_session(event: dict) -> str | None:
    """The session id of a hook event of the main session; None for a subagent's or without a valid id."""
    session = event.get("session_id")
    return session if not event.get("agent_id") and valid_id(session) else None


def emit(data: bytes) -> None:
    stream = getattr(sys.stdout, "buffer", None)
    sys.stdout.flush()
    if stream is None:
        sys.stdout.write(data.decode("utf-8", "replace"))
    else:
        stream.write(data)
    sys.stdout.flush()


def say(text: str) -> None:
    emit((text + "\n").encode("utf-8", "replace"))


def hook_output(event: str, context: str, message: str = "") -> None:
    output = {"systemMessage": message} if message else {}
    if context:
        output["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    if output:
        say(json.dumps(output))


def prompt_line(state: dict) -> str:
    command = state["command"]
    set_call = f'`{command} set "step=3m" "step=5m after 1" ...`'
    if not open_steps(state):
        return (f"claude-crew live progress: if this prompt asks for work (not a question), run {set_call} with your "
                "first tool call.")
    running = steps_in(state, RUNNING)
    names = ", ".join(f'{step["n"]} "{cut(step["text"], PROMPT_TEXT)}"' for step in running[:PROMPT_NAMES])
    more = f" +{len(running) - PROMPT_NAMES}" if len(running) > PROMPT_NAMES else ""
    return (f"claude-crew live progress: open list {len(steps_in(state, DONE))}/{len(state['steps'])}, running "
            f"{names}{more}; close steps with `{command} done N`, or {set_call} for new work. If this message adds, "
            "changes, or cancels work, update the list now: put a new step where it belongs "
            f'(`{command} add "text=3m after 2 before 4"`), not at the end by habit, drop what it replaces, and tell the '
            "user in one short line where it went.")


def run_prompt(event: dict, env: dict, cwd: str, at: float) -> None:
    session = main_session(event)
    if session is None:
        return
    where = event["cwd"] if isinstance(event.get("cwd"), str) and event["cwd"] else cwd
    owner = owner_folder(env, where)
    if owner != HERE:
        return
    folder = state_folder(env)
    prune(folder, at)

    def change(state: dict) -> None:
        if state["steps"] and not open_steps(state):
            clear_list(state)
        resume(state, at)
        refresh_settings(state, env, where, session, owner)
        if at - state["told"] >= state["every"] + FIRST_SENTENCE_S:  # long overdue: not in the first seconds of a prompt
            state["told"] = at - state["every"] + FIRST_SENTENCE_S
        state.update(nudged=False, batches=0, serial_told=False, factor=current_factor(folder))

    state = update_state(env, session, change, create=True)
    if not state["off"] and state["every"] > 0:
        hook_output(PROMPT_EVENT, prompt_line(state))


def hook_silent(state: dict) -> bool:
    return state["off"] or state["every"] <= 0 or state["owner"] not in ("", HERE)


def tool_calls(event: dict) -> list:
    calls = event.get("tool_calls")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def nudge(state: dict, calls: list) -> str:
    """Once per prompt without a list: after the first batch that changes something, else after the third batch."""
    if state["nudged"]:
        return ""
    state["batches"] += 1
    if state["batches"] < NUDGE_AFTER_BATCHES and not any(call.get("tool_name") in WORK_TOOLS for call in calls):
        return ""
    state["nudged"] = True
    return (f"claude-crew live progress: no step list yet. If this prompt is work (not a question), run "
            f'`{state["command"] or "ccrew todo"} set "step=3m" "step=5m after 1" ...` with your next tool call.')


def overrun(state: dict, at: float) -> str:
    """Once per step that runs over twice its estimate."""
    command, lines = state["command"] or "ccrew todo", []
    for step in steps_in(state, RUNNING):
        if not step["warned"] and elapsed(step, at) > 2 * step["est"]:
            step["warned"] = True
            lines.append(f"claude-crew live progress: step {step['n']} runs over twice its estimate; change it "
                         f"(`{command} eta {step['n']} 10m`) or close it (`{command} done {step['n']}`).")
    return " ".join(lines)


def sentence_due(state: dict, at: float) -> str:
    """Once per interval, where the hooks ask for it: Claude tells the person in the chat what it is doing."""
    if state["note"] != "on" or not state["asks"] or at - state["told"] < state["every"]:
        return ""
    state["told"] = at
    return ("claude-crew live progress: an update is due. In your next message, before its tool call, write one short, "
            "natural sentence in the user's language on what you are doing now and why: no list, times, or step counts. "
            "The user wants these updates and sees them in the chat, also where you otherwise stay quiet between tool "
            "calls. With no tool call left, just answer.")


def fans_out(call: dict) -> bool:
    """True for a call that hands work to an agent or runs it in the background."""
    arguments = call.get("tool_input")
    return (call.get("tool_name") in AGENT_TOOLS
            or call.get("tool_name") == "Bash" and isinstance(arguments, dict)
            and arguments.get("run_in_background") is True)


def serial_work(state: dict, calls: list) -> str:
    """Once per prompt: several steps run, but the calls went one by one and nothing was handed off."""
    state["singles"] = min(state["singles"] + 1, SERIAL_BATCHES) if len(calls) == 1 else 0
    state["fanned"] = state["fanned"] or any(map(fans_out, calls))
    running = steps_in(state, RUNNING)
    if state["serial_told"] or state["fanned"] or len(running) < 2 or state["singles"] < SERIAL_BATCHES:
        return ""
    state["serial_told"] = True
    return (f"Steps {numbers_of(running)} run at the same time, but the last {SERIAL_BATCHES} tool calls went one by one. "
            "Send independent calls in one message, run slow commands in the background, or give a step to an agent; "
            f"if the order is real, say so: {state['command'] or 'ccrew todo'} after {running[1]['n']} {running[0]['n']}.")


def due_block(state: dict, at: float, width: int) -> str:
    """The chat block, only where nothing else shows the progress: when the list is new or finished (shown once), and
    when the interval has passed."""
    finished = not open_steps(state)
    if state["surface"] or finished and state["ended"]:
        return ""
    interval_passed = at - state["shown"] >= state["every"]
    if not (state["fresh"] or finished or interval_passed):
        return ""
    state.update(shown=at, fresh=False, ended=finished)
    return block(state, at, width)


def run_tick(event: dict, env: dict, cwd: str, at: float) -> None:
    session = main_session(event)
    if session is None:
        return
    message, context = [], []

    def change(state: dict) -> None:
        if hook_silent(state):
            return
        resume(state, at)
        calls = tool_calls(event)
        if state["steps"]:
            message.append(due_block(state, at, columns(env)))
            context.extend((overrun(state, at), serial_work(state, calls)))
        else:
            context.append(nudge(state, calls))
        context.append(sentence_due(state, at))

    update_state(env, session, change)
    hook_output(TICK_EVENT, " ".join(filter(None, context)), "".join(message))


def works_in_background(event: dict) -> bool:
    """True while a background task of the session (an agent, a shell command) is still running."""
    tasks = event.get("background_tasks")
    return isinstance(tasks, list) and any(isinstance(task, dict) and task.get("status") == "running" for task in tasks)


def run_stop(event: dict, env: dict, cwd: str, at: float) -> None:
    """The turn ends: the clock pauses, unless work goes on in the background. That may also be a server nobody waits for,
    so the time of a step that stays open then is shown but never learned from."""
    session, goes_on = main_session(event), works_in_background(event)

    def change(state: dict) -> None:
        if hook_silent(state):
            return
        if goes_on:
            for step in steps_in(state, RUNNING):
                step["unattended"] = True
        else:
            pause(state, at)

    if session is not None:
        update_state(env, session, change)


HOOKS = {"prompt": run_prompt, "tick": run_tick, "stop": run_stop}


# ---------------------------------------------------------------- status line

def runs_todo(current) -> bool:
    """True when a statusLine object runs claude-crew's `todo.py line`."""
    import re
    command = current.get("command") if isinstance(current, dict) else None
    return isinstance(command, str) and bool(re.search(r"claude-crew[/\\]todo\.py[\"']?\s+line\b", command))


def wrapped_statusline(current, command: str, seconds: int, stored=None) -> tuple:
    """(new statusLine object, the original to store or KEEP) for `current` (None: there is none). `stored` is the
    stored original, read when `current` already runs todo.py: the refresh interval is the smaller of its own and
    `seconds`. Nothing changes for seconds <= 0 (surface_sync undoes the wrapping) or a current of another type."""
    if seconds <= 0 or not (current is None or isinstance(current, dict)):
        return current, KEEP
    wrapped = runs_todo(current)
    source = stored if wrapped else current
    own = source.get("refreshInterval") if isinstance(source, dict) else None
    refresh = min(own, seconds) if is_number(own) and own > 0 else seconds
    new = dict(current or {}, type="command", command=command, refreshInterval=refresh)
    return new, KEEP if wrapped else current


def stored_original(path: str):
    """The user's own statusLine object, None when there was none, KEEP when the file is missing or unusable."""
    try:
        data = read_json(path)
    except TodoError:
        return KEEP
    if not isinstance(data, dict) or "original" not in data:
        return KEEP
    original = data["original"]
    return original if original is None or isinstance(original, dict) else KEEP


def hook_interpreter(settings: dict, script: str) -> str:
    """The interpreter the installer chose: the one of the registered prompt hook, else the system's."""
    marker = f'" -I "{script}"'
    try:
        for entry in settings["hooks"][PROMPT_EVENT]:
            for hook in entry["hooks"]:
                command = str(hook.get("command", ""))
                if command.startswith('"') and marker in command:
                    return command[1:command.index(marker)]
    except (KeyError, TypeError, AttributeError):
        pass
    return "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable


def band_present(settings) -> bool:
    """True when the user's settings enable the band mod: progress then shows there, never also in the status line."""
    plugins = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    return isinstance(plugins, dict) and any(name.partition("@")[0] == BAND_PLUGIN and enabled is True
                                             for name, enabled in plugins.items())


def surface_in(settings: dict) -> bool:
    """True when these user settings show the progress outside the chat: a band or a wrapped status line."""
    return band_present(settings) or runs_todo(settings.get("statusLine"))


def band_alone(env: dict, settings: dict) -> bool:
    """True where only the band's mod writes the sentence: in a terminal, whose focus view hides what Claude writes between
    tool calls. A background session is followed through a program that shows it, and other hosts may draw no band."""
    return band_present(settings) and env.get(HOST) == TERMINAL and not env.get(JOB)


def user_settings(env: dict) -> dict:
    """The user's settings.json, empty when it cannot be read."""
    prefs, decide = load_modules()
    try:
        return decide.load_object(prefs.config_dir(env) / "settings.json")
    except decide.DecideError:
        return {}


def surface_sync(env: dict, seconds: int) -> str | None:
    """Keep the user's global status line in step with where progress shows: wrapped when updates are on and there is no
    band, their own otherwise. Returns what changed, or None; nothing happens without a global install. TodoError when a
    file cannot be used."""
    prefs, decide = load_modules()
    config = prefs.config_dir(env)
    runtime, path = config / "claude-crew", config / "settings.json"
    script, store = runtime / SCRIPT, str(runtime / STATUS_FILE)
    if not script.is_file():
        return None
    try:
        settings = decide.load_object(path) if path.exists() else {}
        mode = os.stat(path).st_mode & 0o777 if path.exists() else 0o600
        current = settings.get("statusLine")
        original = stored_original(store)
        if seconds > 0 and not band_present(settings):
            command = current["command"] if runs_todo(current) else \
                f'"{hook_interpreter(settings, str(script))}" -I "{script}" line'
            new, keep = wrapped_statusline(current, command, seconds, original)
            if keep is not KEEP:
                write_json(store, {"original": keep})
        elif not runs_todo(current):
            return None
        elif original is KEEP:
            raise TodoError(f"{store} is missing or broken; set statusLine in {path} yourself")
        else:
            new = original
        if new == current:
            return None
        if new is None:
            del settings["statusLine"]
        else:
            settings["statusLine"] = new
        # a linked settings.json stays a link: its target is written, as the installer does
        decide.atomic_write_text(path.resolve(), json.dumps(settings, indent=2, ensure_ascii=False) + "\n", mode)
    except (decide.DecideError, OSError) as exc:
        raise TodoError(str(exc)) from exc
    return "Status line: progress rows added." if runs_todo(new) else "Status line: your own one is back."


def is_private(path: str) -> bool:
    """A regular file of this user that group and others can neither read nor write. A checkout or an archive does not
    make one (git writes 0644), so a repository cannot ship a command for `line` to run. Windows has no such bits."""
    try:
        found = os.lstat(path)
    except OSError:
        return False
    if found.st_mode & FILE_TYPE != REGULAR_FILE:
        return False
    return not hasattr(os, "geteuid") or (found.st_uid == os.geteuid() and not found.st_mode & SHARED_ACCESS)


def original_command() -> str:
    """The user's own status line command, from the private file next to this script and nowhere else."""
    path = os.path.join(HERE, STATUS_FILE)
    original = stored_original(path) if is_private(path) else KEEP
    command = original.get("command") if isinstance(original, dict) else None
    return command if isinstance(command, str) else ""


def end_group(process) -> None:
    """End the command and everything it started, reap it, and close its pipes."""
    import signal
    import subprocess
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=TERMINATE_WAIT_S)
            except subprocess.TimeoutExpired:
                pass
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except OSError:  # the group is gone
        pass
    try:
        process.wait(timeout=TERMINATE_WAIT_S)
        process.stdout.close()
        process.stdin.close()
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_original(command: str, payload: bytes, env: dict) -> bytes:
    """The user's command through the shell (it is a shell command line in their settings) with the same stdin: its
    stdout, or nothing when it fails to start or takes too long. No process is left behind, also when Claude Code cancels
    the status line (SIGTERM)."""
    import signal
    import subprocess

    def cancelled(signum, frame):
        raise SystemExit(EXIT_OK)

    previous = signal.signal(signal.SIGTERM, cancelled)
    process, finished = None, False
    try:
        process = subprocess.Popen(command, shell=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=dict(env, **{NESTED: "1"}), start_new_session=True)
        output = process.communicate(payload, timeout=ORIGINAL_TIMEOUT_S)[0]
        finished = True
        return output
    except (OSError, ValueError, subprocess.SubprocessError):  # ValueError: a NUL in the command
        return b""
    finally:
        if process is not None and not finished:
            end_group(process)
        signal.signal(signal.SIGTERM, previous)


def progress_enabled(state: dict, env: dict, cwd: str, session: str) -> bool:
    """The settings and the crew switch as they are now (`line` may run long after the last prompt): True when there is
    progress to show, with the state's view brought up to date."""
    try:
        prefs, decide = load_modules()
        settings = prefs.resolve(env, cwd)
        state["view"] = settings[VIEW_SETTING]
        return settings[SETTING] > 0 and not decide.crew_is_off(env, cwd, session)
    except Exception:  # noqa: BLE001
        return not state["off"] and state["every"] > 0


def visible_state(session: str | None, env: dict, cwd: str) -> dict | None:
    """The session's list when there is one to show: it has steps, updates are on, and so is the crew."""
    if not valid_id(session):
        return None
    state = read_state(state_path(env, session))
    if state is None or not state["steps"] or not progress_enabled(state, env, cwd, session):
        return None
    return state


def line_rows(event: dict, env: dict, cwd: str) -> list:
    workspace = event.get("workspace")
    if isinstance(workspace, dict) and isinstance(workspace.get("project_dir"), str):
        env = dict({"CLAUDE_PROJECT_DIR": workspace["project_dir"]}, **env)
    where = event["cwd"] if isinstance(event.get("cwd"), str) and event["cwd"] else cwd
    state = visible_state(main_session(event), env, where)
    return status_rows(state, now(), columns(env) - STATUS_MARGIN, not env.get("NO_COLOR")) if state else []


def run_rows(arguments: list, env: dict, cwd: str) -> None:
    """The progress for the band, which passes its width in COLUMNS and its height in --max-rows: the text, or with
    --json {"view", "text", "line", "running"}: also row 1 of the band view and the texts of the running steps."""
    _, options, values = parse_arguments(arguments)
    state = visible_state(values.get("--session") or env.get("CLAUDE_CODE_SESSION_ID"), env, cwd)
    if not state:
        return
    height, at = values.get("--max-rows", ""), now()
    answer = band_answer(state, at, columns(env), int(height) if height.isdigit() else None)
    if "--json" not in options:
        say(answer["text"])
        return
    running = [step["text"] for step in steps_in(state, RUNNING)]
    say(json.dumps(dict(answer, line=headline(state, at), running=running), ensure_ascii=False))


def run_settings(arguments: list, env: dict, cwd: str) -> None:
    """What the band asks at each turn start and end, also without a list: {"every", "sentence", "shared"}. `every` is 0
    while the updates are off, or the crew is off for this project or session; `shared`: Claude writes sentences too."""
    prefs, decide = load_modules()
    values = parse_arguments(arguments)[2]
    settings = prefs.resolve(env, cwd)
    session = values.get("--session") or env.get("CLAUDE_CODE_SESSION_ID")
    state = read_state(state_path(env, session)) if valid_id(session) else None
    say(json.dumps({"every": 0 if decide.crew_is_off(env, cwd, session) else settings[SETTING],
                    "sentence": settings[NOTE_SETTING] == "on", "shared": bool(state and state["asks"])}))


def run_line(raw: bytes, env: dict, cwd: str) -> None:
    if env.get(NESTED):
        return
    command, output, rows = original_command(), b"", []
    if command:
        output = run_original(command, raw, env)
    try:
        rows = line_rows(parse_event(raw), env, cwd)
    except Exception:  # noqa: BLE001  the progress never hides the user's own line
        pass
    if rows:
        separator = b"\n" if output and not output.endswith(b"\n") else b""
        output += separator + ("\n".join(rows) + "\n").encode("utf-8", "replace")
    if output:
        emit(output)


# ---------------------------------------------------------------- commands

def parse_arguments(arguments: list) -> tuple:
    """(words, options without a value, {option: value}) of the arguments after the verb."""
    words, options, values = [], set(), {}
    rest = iter(arguments)
    for argument in rest:
        name, separator, value = argument.partition("=")
        if name in VALUED_OPTIONS:
            values[name] = value if separator else next(rest, "")
        elif argument.startswith("--") and not separator:
            options.add(argument)
        else:
            words.append(argument)
    return words, options, values


def need_session(session: str | None) -> str:
    if not valid_id(session):
        raise UsageError("no valid session id: give --session ID or set CLAUDE_CODE_SESSION_ID")
    return session


def whole_list(state: dict, at: float) -> str:
    """Row 1 and every step with its number, in list order, so `add` shows where the new work went."""
    return "\n".join([headline(state, at)]
                     + [f"{step['n']} {mark_of(state, step['state'])} {step['text']}" for step in state["steps"]])


def edit_list(env: dict, session: str, at: float, edit, create: bool = False, answer=headline) -> None:
    """Apply `edit` to the list (the clock runs again: work goes on), start what is free, and print `answer`."""
    def change(state: dict) -> None:
        if not state["steps"] and not create:
            raise UsageError("no list; use `set` first")
        resume(state, at)
        edit(state)
        settle(state, at)

    state = update_state(env, session, change, create=create)
    if state is None:
        raise UsageError("no list; use `set` first")
    say(answer(state, at) if state["steps"] else "no list")


def cmd_show(words: list, options: set, session: str, env: dict, cwd: str, at: float) -> None:
    if words:
        raise UsageError("the verb comes first; `show` takes no words")
    state = read_state(state_path(env, session))
    if state is None or not state["steps"]:
        say("no list")
    elif "--json" in options:
        say(json.dumps(json_view(state, at), ensure_ascii=False))
    else:
        say(shown_text(state, at, columns(env), "--all" in options))


def parse_head(text: str) -> list:
    names = [clean_text(name) for name in text.split(",")]
    if len(names) != len(NO_HEAD) or not all(0 < len(name) <= HEAD_TEXT for name in names):
        raise UsageError(f"give {len(NO_HEAD)} column names of 1 to {HEAD_TEXT} characters: \"Step,Left,End,Status\"")
    return names


def cmd_head(words: list, session: str, env: dict, at: float) -> None:
    """The column names for the open list and, kept in HEAD_FILE, for later ones."""
    if len(words) != 1:
        raise UsageError("give the column names as one argument: head \"Step,Left,End,Status\"")
    names = parse_head(words[0])
    state = update_state(env, session, lambda state: state.update(head=names))
    save_head(state_folder(env), names)
    if state and state["steps"]:
        say(headline(state, at))


def cmd_set(words: list, head: str | None, session: str, env: dict, cwd: str, at: float) -> None:
    if not words:
        raise UsageError(f"give 1 to {MAX_STEPS} steps as text=estimate")
    names = None if head is None else parse_head(head)
    parsed, folder = [parse_step(word) for word in words], state_folder(env)

    def edit(state: dict) -> None:
        clear_list(state)
        fill_list(state, parsed)
        state.update(fresh=True, factor=current_factor(folder), head=names or stored_head(folder))
        if not state["owner"]:  # no prompt hook has run in this session
            try:
                refresh_settings(state, env, cwd, session, owner_folder(env, cwd))
            except Exception:  # noqa: BLE001  the defaults stand; the list matters more
                pass

    def answer(state: dict, at: float) -> str:  # the list with its numbers when a dependency moved a step
        moved = [step["text"] for step in state["steps"]] != [text for text, *_ in parsed]
        return whole_list(state, at) if moved else headline(state, at)

    edit_list(env, session, at, edit, create=True, answer=answer)
    if names:
        save_head(folder, names)


def cmd_done(words: list, session: str, env: dict, at: float) -> None:
    numbers, folder = parse_numbers(" ".join(words)) if words else [], state_folder(env)

    def edit(state: dict) -> None:
        targets = [find_step(state, n) for n in dict.fromkeys(numbers)] if numbers else steps_in(state, RUNNING)
        if not numbers and len(targets) > 1:
            raise UsageError(f"steps {numbers_of(targets)} run; say which: done N")
        samples, pending = [], [step for step in targets if step["state"] != DONE]
        as_it_was = whole_list(state, at)
        while pending:  # one step finished may start the next one named
            running = [step for step in pending if step["state"] == RUNNING]
            if not running:  # an old number of a step that has moved would finish the wrong one
                say(as_it_was)
                raise UsageError(f"still waiting, so nothing was done: {numbers_of(pending)}")
            for step in running:
                stop_clock(step, at)
                if round(step["spent"]) >= 1 and not step.get("unattended"):
                    samples.append([step["est"], round(step["spent"])])
                step.update(state=DONE, ended_at=at)
            pending = [step for step in pending if step not in running]
            settle(state, at)
        state["factor"] = record(folder, samples)

    edit_list(env, session, at, edit)


def cmd_add(words: list, session: str, env: dict, at: float) -> None:
    if not words:
        raise UsageError("give the steps to add as text=estimate")
    parsed = [parse_step(word) for word in words]

    def edit(state: dict) -> None:
        for step in parsed:
            insert_step(state, *step)
        renumber(state)  # once: every number in the call is one the caller has seen

    edit_list(env, session, at, edit, answer=whole_list)


def cmd_drop(words: list, session: str, env: dict, at: float) -> None:
    if not words:
        raise UsageError("give the numbers of the steps to drop")
    numbers = parse_numbers(" ".join(words)) if words else []

    def edit(state: dict) -> None:
        dropped = {find_step(state, n)["n"] for n in numbers}
        state["steps"] = [step for step in state["steps"] if step["n"] not in dropped]
        for step in state["steps"]:
            step["after"] = [n for n in step["after"] if n not in dropped]
        if not state["steps"]:
            clear_list(state)

    edit_list(env, session, at, edit)


def cmd_eta(words: list, session: str, env: dict, at: float) -> None:
    if len(words) != 2:
        raise UsageError("give a step number and an estimate: eta 2 5m")
    number, estimate = parse_number(words[0]), parse_estimate(words[1])

    def edit(state: dict) -> None:
        step = find_step(state, number)
        if step["state"] == DONE:
            raise UsageError(f"step {number} is finished")
        step.update(est=estimate, warned=False)

    edit_list(env, session, at, edit)


def cmd_after(words: list, session: str, env: dict, at: float) -> None:
    if len(words) < 2:
        raise UsageError("give a step and what it waits for: after 3 1,2 (or after 3 -)")
    number = parse_number(words[0])
    after = [] if words[1:] == ["-"] else parse_numbers(",".join(words[1:]))

    def edit(state: dict) -> None:
        step = find_step(state, number)
        if step["state"] == DONE:
            raise UsageError(f"step {number} is finished")
        for other in after:
            find_step(state, other)
        step["after"] = after
        state["steps"] = in_order(state["steps"])
        hold_back(state, step)
        renumber(state)

    edit_list(env, session, at, edit, answer=whole_list)


def parse_interval(text: str) -> int:
    if text in ON_WORDS:
        return ON_WORDS[text]
    number, unit = (text[:-1], text[-1]) if text[-1:] in UNITS else (text, "s")
    if not (number.isascii() and number.isdigit() and len(number) <= 5):
        raise UsageError(f"give on, off, or a time like 30s, 1m, 5m, not {clean_text(text)!r}")
    return int(number) * UNITS[unit]


# verb -> (setting, its key in the state, parser of the word, the values it takes)
SETTING_VERBS = {"every": (SETTING, "every", parse_interval, "off or 10s to 60m"),
                 "view": (VIEW_SETTING, "view", str, "band or table"),
                 "note": (NOTE_SETTING, "note", str, "on or off")}


def store_setting(verb: str, word: str, options: set, session: str | None, env: dict, cwd: str) -> None:
    """Store the value, and apply what is then in effect to the running session (and, for `every`, the status line)."""
    prefs = load_modules()[0]
    key, field, parse, allowed = SETTING_VERBS[verb]
    setting, value = prefs.SETTINGS[key], parse(word)
    if not setting.valid(value):
        raise UsageError(f"{verb} takes {allowed}, not {clean_text(word)!r}")
    if ("--local" in options) == ("--global" in options):
        raise UsageError(f"choose where it applies: {verb} {word} --local (this project) or --global (every project)")
    scope = "local" if "--local" in options else "global"
    prefs.set_value(setting, value, scope, env, cwd)
    say(f"{setting.label}: {setting.shown(value)}, {'for this project' if scope == 'local' else 'globally'}.")
    effective = prefs.resolve(env, cwd)[key]
    if effective != value:
        say(f"This project still uses its own setting: {setting.shown(effective)}.")
    if valid_id(session):
        update_state(env, session, lambda state: state.update({field: effective}))
    if verb == "every" and scope == "global":
        note = surface_sync(env, value)
        if note:
            say(note)


def show_setting(verb: str, options: set, env: dict, cwd: str) -> None:
    prefs, key = load_modules()[0], SETTING_VERBS[verb][0]
    if options & {"--local", "--global"}:
        raise UsageError(f"give a value: {verb} <value> --local|--global")
    setting, value = prefs.SETTINGS[key], prefs.resolve(env, cwd).values[key]
    say(json.dumps({"value": value.value, "source": value.source}) if "--json" in options else
        f"{setting.label}: {setting.shown(value.value)} ({prefs.describe(value)})")


def cmd_setting(verb: str, words: list, options: set, session: str | None, env: dict, cwd: str) -> None:
    decide = load_modules()[1]
    if len(words) > 1:
        raise UsageError(f"{verb} takes one value")
    try:
        if words:
            store_setting(verb, words[0], options, session, env, cwd)
        else:
            show_setting(verb, options, env, cwd)
    except decide.UsageError as exc:
        raise UsageError(str(exc)) from exc
    except decide.DecideError as exc:
        raise TodoError(str(exc)) from exc


OPTIONS = {"show": {"--json", "--all"}, "set": {"--head"}, "done": set(), "add": set(), "drop": set(), "eta": set(),
           "after": set(), "head": set(), "every": {"--local", "--global", "--json"},
           "view": {"--local", "--global", "--json"}, "note": {"--local", "--global", "--json"}}
LIST_COMMANDS = {"done": cmd_done, "add": cmd_add, "drop": cmd_drop, "eta": cmd_eta, "after": cmd_after}


def help_text() -> str:
    """The command table in the docstring of todo.py, the one place that lists every form."""
    try:
        with open(os.path.join(HERE, SCRIPT), encoding="utf-8") as fh:
            return fh.read().split('"""')[1].partition("\nState:")[0].strip()
    except (OSError, IndexError):
        return USAGE


def run_command(argv: list, env: dict, cwd: str, at: float) -> int:
    if any(word in ("--help", "-h") for word in argv):  # `view --help` too: nobody needs to read the files for it
        say(help_text())
        return EXIT_OK
    verb, arguments = (argv[0], argv[1:]) if argv and not argv[0].startswith("-") else ("show", argv)
    if verb not in OPTIONS:
        raise UsageError(f"unknown verb {clean_text(verb)!r}; one of {', '.join(OPTIONS)}")
    words, options, values = parse_arguments(arguments)
    unknown = (options | set(values)) - OPTIONS[verb] - {"--session"}
    if unknown:
        raise UsageError(f"{verb} does not take {clean_text(' '.join(sorted(unknown)))}")
    session = values.get("--session", env.get("CLAUDE_CODE_SESSION_ID"))
    if verb in SETTING_VERBS:
        cmd_setting(verb, words, options, session, env, cwd)
        return EXIT_OK
    session = need_session(session)
    if verb == "show":
        cmd_show(words, options, session, env, cwd, at)
    elif verb == "set":
        cmd_set(words, values.get("--head"), session, env, cwd, at)
    elif verb == "head":
        cmd_head(words, session, env, at)
    else:
        LIST_COMMANDS[verb](words, session, env, at)
    return EXIT_OK


def main(argv=None, env: dict | None = None, cwd: str | None = None, stdin: str | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    env = dict(os.environ if env is None else env)
    cwd = cwd or os.getcwd()
    verb = argv[0] if argv else ""
    if verb in HOOKS or verb in ("line", "rows", "settings"):
        try:
            if verb == "rows":
                run_rows(argv[1:], env, cwd)
            elif verb == "settings":
                run_settings(argv[1:], env, cwd)
            elif verb == "line":
                run_line(read_input(stdin), env, cwd)
            else:
                HOOKS[verb](parse_event(read_input(stdin)), env, cwd, now())
        except Exception:  # noqa: BLE001  a hook never fails, blocks, or prints half an answer
            pass
        return EXIT_OK
    try:
        return run_command(argv, env, cwd, now())
    except UsageError as exc:
        print(f"todo: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (TodoError, OSError) as exc:
        print(f"todo: {exc}", file=sys.stderr)
        return EXIT_FAIL
