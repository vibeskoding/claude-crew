#!/usr/bin/env python3
"""claude-crew self-update: find the newest release tag, and update an install to it.

    update.py latest-tag REPO     print "<tag> <commit sha>" of the newest vX.Y.Z release (exit 1 when there is none)
    update.py now                 update this install to the newest release now, print a summary
    update.py now --check         only look: record whether a newer release exists
    update.py status              policy, last check, last result
    update.py policy auto|notify|off
    update.py --hook              SessionStart hook: report the last background run, start the next one when due

Only release tags `vMAJOR.MINOR.PATCH` count; pre-releases, junk tags, and branches never do. State lives next to
this file, in `update.json` (policy, repository, last check, last result); `update.lock` is the single-run lock
and `update.log` the output of the last background runs. A stored repository that is the pre-move default
(github.com/ifundeasy/claude-crew) is rewritten once to DEFAULT_REPO, and `now` prints that move. Nothing here
deletes a file. The update itself is the installer of the downloaded release (`install.py --mode combine`), which
verifies SHA256SUMS, backs up first, and keeps files the user changed. The installer's notes (the first 5, sanitized;
the rest as a count) are kept in the result and shown by `now` and the SessionStart report. Standard library only;
Python 3.8+.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_REPO = "https://github.com/vibeskoding/claude-crew.git"
# The repository moved from github.com/ifundeasy to github.com/vibeskoding. A stored repo that is the old default, in
# any form the installer could have written (HTTPS with or without .git or a trailing slash, or SSH), is rewritten to
# DEFAULT_REPO once; any other URL, such as a fork, is left as it is. Matched with fullmatch; GitHub names ignore case.
MOVED_REPO_RE = re.compile(r"(?:https://github\.com/|git@github\.com:)ifundeasy/claude-crew(?:\.git)?/?", re.IGNORECASE | re.ASCII)
TAG_RE = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)")  # matched with fullmatch: no suffix, no newline
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
POLICIES = ("auto", "notify", "off")
STATE_FILE, LOCK_FILE, LOG_FILE, MANIFEST = "update.json", "update.lock", "update.log", ".claude-crew.json"
CHECK_INTERVAL = datetime.timedelta(hours=24)
LS_REMOTE_TIMEOUT_S = 15
CLONE_TIMEOUT_S = 300
INSTALL_TIMEOUT_S = 600
LOG_MAX_BYTES = 256 * 1024
MESSAGE_MAX_CHARS = 400
STORED_TIME_MAX = 25     # characters shown of a stored time that cannot be read
MAX_NAMES = 5
MAX_NOTES = 5            # installer notes kept and shown; the rest count as "+M more"
NOTE_MAX_CHARS = 300
EXIT_INTEGRITY = 4  # install.py: the source failed its SHA256SUMS check
REPORTED = ("updated", "available", "failed")  # results the SessionStart hook tells the user about, once
QUIET = ("current", "unreachable", "skipped")  # results that never replace an unreported one


# ---------------------------------------------------------------- versions and tags

def parse_version(tag):
    """(major, minor, patch) for a tag shaped exactly `vX.Y.Z`, else None. O(len(tag)) time, O(1) space.

    Pre-releases (`v1.0.0-rc1`), a missing `v`, a trailing newline, and non-ASCII digits are rejected.
    """
    if not isinstance(tag, str):
        return None
    match = TAG_RE.fullmatch(tag)
    return tuple(int(part) for part in match.groups()) if match else None


def valid_repo(repo) -> bool:
    """A non-empty repository location with no whitespace or control characters that cannot be read as a git option."""
    return isinstance(repo, str) and bool(repo) and not repo.startswith("-") and all(ch > " " and ch != "\x7f" for ch in repo)


def git_env() -> dict:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"  # an update must never wait for a password
    return env


def git(args, timeout: float, cwd=None):
    """Run git; the CompletedProcess, or None when git is missing or the call times out."""
    try:
        return subprocess.run(["git"] + list(args), capture_output=True, text=True, timeout=timeout, cwd=cwd,
                              env=git_env(), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def latest_tag(repo, timeout: float = LS_REMOTE_TIMEOUT_S):
    """(tag, commit sha) of the highest `vX.Y.Z` release tag at `repo`, or None; never raises.

    None covers an unreachable or invalid remote, a missing git, and a remote without release tags. An annotated
    tag resolves to the commit it points at (its peeled `^{}` line), not to the tag object. One ls-remote call;
    O(n) time and space in the number n of tags the remote lists.
    """
    if not valid_repo(repo):
        return None
    proc = git(["ls-remote", "--tags", "--", repo, "v*"], timeout)
    if proc is None or proc.returncode != 0:
        return None
    direct, peeled = {}, {}
    for line in proc.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if not SHA_RE.fullmatch(sha) or not ref.startswith("refs/tags/"):
            continue
        name = ref[len("refs/tags/"):]
        if name.endswith("^{}"):
            peeled[name[:-3]] = sha
        else:
            direct[name] = sha
    best = None
    for name, sha in direct.items():
        version = parse_version(name)
        if version is not None and (best is None or (version, name) > best[0]):
            best = ((version, name), peeled.get(name, sha))
    return (best[0][1], best[1]) if best else None


# ---------------------------------------------------------------- state

def default_runtime() -> Path:
    return Path(__file__).resolve().parent


def default_cache() -> Path:
    env = os.environ.get("CLAUDE_CREW_CACHE")
    return Path(env) if env else Path.home() / ".cache" / "claude-crew"


def now_local() -> datetime.datetime:
    return datetime.datetime.now().astimezone().replace(microsecond=0)


def iso(moment: datetime.datetime) -> str:
    return moment.astimezone().isoformat(timespec="seconds")


def parse_time(text):
    """An aware datetime from an ISO 8601 string, else None; a naive time is read as local time."""
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return moment.astimezone() if moment.tzinfo is None else moment
    except (ValueError, OverflowError, OSError):
        return None


def shown_time(stored) -> str:
    """A stored time as people read it: 24-hour local time without a zone, "never" for None, other text printable and cut."""
    moment = parse_time(stored)
    if moment is not None:
        with contextlib.suppress(ValueError, OverflowError, OSError):
            return f"{moment.astimezone():%Y-%m-%d %H:%M}"
    return "never" if stored is None else one_line(stored, STORED_TIME_MAX)


def one_line(text, limit: int = MESSAGE_MAX_CHARS) -> str:
    """Printable single line, whitespace collapsed, cut at `limit` characters. O(len(text))."""
    clean = re.sub(r"[\x00-\x1f\x7f\s]+", " ", str(text)).strip()
    return clean if len(clean) <= limit else clean[:limit - 1] + "…"


def clean_notes(raw) -> tuple:
    """(the first MAX_NOTES non-empty string notes as single printable lines, how many more there were).

    `raw` is the installer's notes list, or whatever a state file holds. O(N) time for N notes, O(1) space kept."""
    if not isinstance(raw, list):
        return [], 0
    notes = [one_line(n, NOTE_MAX_CHARS) for n in raw if isinstance(n, str) and n.strip()]
    return notes[:MAX_NOTES], max(0, len(notes) - MAX_NOTES)


def stored_notes(result: dict) -> tuple:
    """(notes, more) of a stored result, re-sanitized: update.json is a plain file anyone may have edited."""
    notes, more = clean_notes(result.get("notes"))
    extra = result.get("notes_more")
    return notes, more + (extra if isinstance(extra, int) and not isinstance(extra, bool) and extra > 0 else 0)


def notes_summary(result: dict, budget: int) -> str:
    """The notes as one line of at most `budget` characters: whole notes while they fit, then "+M more"."""
    notes, more = stored_notes(result)
    shown, used = [], 0
    for note in notes:
        if used + len(note) + 3 > budget:
            break
        shown.append(note)
        used += len(note) + 3
    left = more + len(notes) - len(shown)
    return " | ".join(shown + ([f"+{left} more"] if left else []))


def new_state() -> dict:
    return {"policy": "off", "repo": DEFAULT_REPO, "last_check": None, "last_result": None}


def load_state(runtime: Path):
    """The state dict, or None when update.json is missing, unreadable, or not a JSON object."""
    try:
        data = json.loads((runtime / STATE_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("policy") not in POLICIES:
        data["policy"] = "off"
    return data


def save_state(runtime: Path, state: dict) -> None:
    """Write update.json atomically (temp file, then replace)."""
    path = runtime / STATE_FILE
    tmp = runtime / f".{STATE_FILE}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def migrate_repo(runtime: Path, state: dict):
    """Rewrite a stored repo that is the pre-move default to DEFAULT_REPO and save the state atomically.

    Returns the old URL when it rewrote it, else None (another URL, a missing or non-string repo). O(len(repo)) time.
    """
    old = state.get("repo")
    if not isinstance(old, str) or not MOVED_REPO_RE.fullmatch(old):
        return None
    state["repo"] = DEFAULT_REPO
    save_state(runtime, state)
    return old


def read_manifest(runtime: Path):
    try:
        data = json.loads((runtime.parent / MANIFEST).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def due(state: dict, now: datetime.datetime) -> bool:
    """True when the last check is at least 24 h old, missing or unreadable, or lies in the future (clock skew). O(1)."""
    last = parse_time(state.get("last_check"))
    if last is None:
        return True
    elapsed = now - last
    return elapsed < datetime.timedelta(0) or elapsed >= CHECK_INTERVAL


def record(runtime: Path, result: dict, now: datetime.datetime) -> None:
    """Store `result` as the last result and `now` as the last check.

    A quiet result (current, unreachable, skipped) never replaces one the user has not been told about yet. A result
    equal to one already reported stays reported, so a pending update does not nag every day.
    """
    state = load_state(runtime) or new_state()
    prev = state.get("last_result") if isinstance(state.get("last_result"), dict) else None
    unreported = prev is not None and prev.get("status") in REPORTED and not prev.get("reported")
    if unreported and result.get("status") in QUIET:
        result = prev
    else:
        same = prev is not None and prev.get("status") == result.get("status") and prev.get("to") == result.get("to")
        result = dict(result, reported=bool(same and prev.get("reported")))
    state["last_check"] = iso(now)
    state["last_result"] = result
    save_state(runtime, state)


# ---------------------------------------------------------------- single-run lock

def _try_lock(handle) -> bool:
    try:
        if os.name == "nt":  # pragma: no cover - not exercised on Linux
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def single_run(runtime: Path):
    """Yield True when this process holds the update lock, False when another run does.

    An advisory lock on update.lock: the system drops it when the process ends, so a crash leaves nothing to clean up.
    """
    with open(runtime / LOCK_FILE, "a+b") as handle:
        yield _try_lock(handle)


# ---------------------------------------------------------------- the update

def clone_release(repo: str, tag: str, cache: Path, now: datetime.datetime):
    """Shallow-clone `tag` into <cache>/<YYYYMMDD>_<tag> (numeric suffix when taken); (folder, error). O(size of the release)."""
    cache.mkdir(parents=True, exist_ok=True)
    base = f"{now:%Y%m%d}_{tag}"
    dest, n = cache / base, 2
    while dest.exists():
        dest = cache / f"{base}_{n}"
        n += 1
    proc = git(["clone", "-c", "core.autocrlf=false", "--depth", "1", "--branch", tag, "--", repo, str(dest)], CLONE_TIMEOUT_S)
    if proc is None or proc.returncode != 0:
        detail = one_line(proc.stderr.strip().splitlines()[-1], 200) if proc is not None and proc.stderr.strip() else "git failed or timed out"
        return dest, f"clone of {tag} failed: {detail}"
    return dest, None


def installer_command(runtime: Path, scope: str, clone: Path) -> list:
    cmd = [sys.executable, "-I", str(clone / "install" / "install.py"), "--scope", scope]
    if scope == "project":
        cmd += ["--target", str(runtime.parent.parent)]
    return cmd + ["--mode", "combine", "--json"]


def run_installer(runtime: Path, scope: str, clone: Path) -> dict:
    """Run the clone's installer in combine mode and turn its exit code and JSON into a result dict (no status/from/to)."""
    env = dict(os.environ)
    if scope == "global":
        env["CLAUDE_CONFIG_DIR"] = str(runtime.parent)
    try:
        proc = subprocess.run(installer_command(runtime, scope, clone), capture_output=True, text=True, env=env,
                              timeout=INSTALL_TIMEOUT_S, cwd=str(clone), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "failed", "error": f"installer did not finish ({exc.__class__.__name__}); see the backup it printed, if any"}
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        payload = None
    payload = payload if isinstance(payload, dict) else None
    extra = {key: payload[key] for key in ("backup", "restore") if payload and isinstance(payload.get(key), str)}
    if proc.returncode == EXIT_INTEGRITY:
        reason = one_line(payload.get("error", "")) if payload else ""
        return dict(extra, status="failed", error="integrity check of the downloaded release failed; nothing was changed" + (f" ({reason})" if reason else ""))
    if proc.returncode == 0 and payload is not None:
        actions = payload.get("actions") if isinstance(payload.get("actions"), list) else []
        counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
        kept = [a["path"] for a in actions if isinstance(a, dict) and a.get("kind") == "conflict" and isinstance(a.get("path"), str)]
        notes, more = clean_notes(payload.get("notes"))
        return dict(extra, status="updated", counts=counts, conflicts=kept, version=str(payload.get("version", "")),
                    notes=notes, notes_more=more)
    if payload is None:
        return dict(extra, status="failed", error=f"installer exited {proc.returncode} with output that is not JSON; run `ccrew status` and check the backup")
    return dict(extra, status="failed", error=f"installer exited {proc.returncode}: {one_line(payload.get('error', 'no error given'))}")


def attempt(runtime: Path, repo: str, cache: Path, now: datetime.datetime, apply: bool) -> dict:
    """The update, under the lock. Returns a result dict with `status`: updated, available, current, unreachable, skipped, failed."""
    manifest = read_manifest(runtime)
    if manifest is None:
        return {"status": "failed", "error": f"no claude-crew manifest next to {runtime}"}
    scope = manifest.get("scope")
    installed = str(manifest.get("version", ""))
    if scope not in ("project", "global") or parse_version("v" + installed) is None:
        return {"status": "skipped", "from": installed, "error": "installed version or scope unknown; update by running SETUP.md again"}
    latest = latest_tag(repo)
    if latest is None:
        return {"status": "unreachable", "from": installed, "error": f"no release tag at {repo} (offline, invalid remote, or none yet)"}
    tag, sha = latest
    base = {"from": installed, "to": tag[1:], "tag": tag, "sha": sha}
    state = load_state(runtime) or {}
    last = state.get("last_result") if isinstance(state.get("last_result"), dict) else {}
    already = last.get("status") == "updated" and last.get("tag") == tag  # the release's own version says older: do not loop
    if parse_version(tag) <= parse_version("v" + installed) or already:
        return dict(base, status="current")
    if not apply:
        return dict(base, status="available")
    clone, error = clone_release(repo, tag, cache, now)
    if error:
        return dict(base, status="failed", error=error)
    head = git(["-C", str(clone), "rev-parse", "HEAD"], 30)
    head_sha = head.stdout.strip() if head is not None and head.returncode == 0 else ""
    if head_sha != sha:
        return dict(base, status="failed", error=f"refused: {tag} at {repo} resolved to {head_sha[:12] or 'nothing'}, expected {sha[:12]}; nothing was changed")
    if not (clone / "install" / "install.py").is_file():
        return dict(base, status="failed", error=f"{tag} has no install/install.py; nothing was changed")
    outcome = run_installer(runtime, scope, clone)
    version = outcome.pop("version", "")
    result = dict(base, **outcome)
    if version:
        result["to"] = version
    return result


def run_update(runtime: Path, cache=None, now=None, apply: bool = True) -> dict:
    """Update (or only check) this install and record the result; never raises.

    Returns the result dict; `{"status": "busy"}` (not recorded) when another run holds the lock.
    """
    now = now or now_local()
    cache = cache or default_cache()
    try:
        with single_run(runtime) as held:
            if not held:
                return {"status": "busy"}
            state = load_state(runtime)
            moved = migrate_repo(runtime, state) if state is not None else None
            state = state or new_state()
            repo = state.get("repo") if valid_repo(state.get("repo")) else DEFAULT_REPO
            result = attempt(runtime, repo, cache, now, apply)
            if moved:
                result["repo_moved"] = {"from": moved, "to": DEFAULT_REPO}
            result["at"] = iso(now)
            record(runtime, result, now)
            return result
    except Exception as exc:  # an update check must not crash its caller
        return {"status": "failed", "error": f"{exc.__class__.__name__}: {one_line(exc, 200)}", "at": iso(now)}


# ---------------------------------------------------------------- messages

def hook_message(result: dict):
    """One line telling the user what the last background run did, or None when there is nothing to tell."""
    status, old, new = result.get("status"), result.get("from", "?"), result.get("to", "?")
    if status == "updated":
        text = f"claude-crew updated {old} → {new}"
        kept = [str(p) for p in result.get("conflicts") or []]
        if kept:
            more = f" and {len(kept) - MAX_NAMES} more" if len(kept) > MAX_NAMES else ""
            text += f"; {len(kept)} file{'' if len(kept) == 1 else 's'} kept because you changed them: {', '.join(kept[:MAX_NAMES])}{more}"
        tail = ". Restart running sessions to load it."
        notes = notes_summary(result, MESSAGE_MAX_CHARS - len(text) - len(tail) - len("; notes: "))
        text += (f"; notes: {notes}" if notes else "") + tail
    elif status == "available":
        text = f"claude-crew {new} is available (installed {old}); run: ccrew update"
    elif status == "failed":
        text = f"claude-crew update to {new} failed: {result.get('error', 'unknown error')}. Retry with: ccrew update"
    else:
        return None
    return one_line(text)


def describe(result: dict) -> str:
    """Human summary of a result for `now` and `status`."""
    status, old, new = result.get("status"), result.get("from", "?"), result.get("to", "?")
    if status == "updated":
        counts = result.get("counts") or {}
        lines = [f"Updated claude-crew {old} → {new}: " + (", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "no changes")]
        kept = result.get("conflicts") or []
        if kept:
            lines.append(f"Kept {len(kept)} file(s) you changed: " + ", ".join(str(p) for p in kept))
        notes, more = stored_notes(result)
        lines += [f"Note: {note}" for note in notes] + ([f"+{more} more"] if more else [])
        for key, label in (("backup", "Backup"), ("restore", "Restore")):
            if result.get(key):
                lines.append(f"{label}: {result[key]}")
        return "\n".join(lines)
    if status == "available":
        return f"claude-crew {new} is available (installed {old}). Run: ccrew update"
    if status == "current":
        return f"claude-crew {old} is up to date (newest release: {result.get('tag', '?')})."
    if status == "busy":
        return "Another claude-crew update is running; try again in a minute."
    return f"claude-crew update {status}: {result.get('error', 'no details')}"


# ---------------------------------------------------------------- hook

def spawn_background(runtime: Path, check_only: bool) -> None:
    """Start `update.py now [--check]` detached: its own process group, stdio to update.log. Returns at once."""
    log = runtime / LOG_FILE
    try:
        trim = log.stat().st_size > LOG_MAX_BYTES
    except OSError:
        trim = False
    cmd = [sys.executable, "-I", str(Path(__file__).resolve()), "--runtime", str(runtime), "now"] + (["--check"] if check_only else [])
    if os.name == "nt":  # pragma: no cover - not exercised on Linux
        detach = {"creationflags": getattr(subprocess, "DETACHED_PROCESS", 8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512)}
    else:
        detach = {"start_new_session": True}
    with open(log, "wb" if trim else "ab") as out:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True, **detach)


def run_hook(runtime: Path, now=None, spawn=spawn_background, quiet: bool = False):
    """SessionStart logic: the JSON line reporting the previous run (or None), and the next run started when due.

    Does only local file I/O and one process spawn, so it returns in milliseconds. policy off or no update.json: nothing.
    `quiet` (the crew switch is off) keeps the report back, unmarked, for the next session; the check still runs.
    """
    now = now or now_local()
    state = load_state(runtime)
    if state is None or state["policy"] == "off":
        return None
    line, dirty = None, False
    result = state.get("last_result")
    if isinstance(result, dict) and not result.get("reported") and not quiet:
        message = hook_message(result)
        if message:
            line = json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": message}})
            result["reported"], dirty = True, True
    start = due(state, now)
    if start:  # claim the slot before spawning, so a second session starting now sees a fresh last_check
        state["last_check"], dirty = iso(now), True
    if dirty:
        save_state(runtime, state)
    if start:
        spawn(runtime, state["policy"] == "notify")
    return line


# ---------------------------------------------------------------- command line

def hook_registered(runtime: Path) -> bool:
    """True when settings.json next to the runtime folder has a SessionStart hook that runs update.py."""
    try:
        settings = json.loads((runtime.parent / "settings.json").read_text(encoding="utf-8-sig"))
        entries = settings["hooks"]["SessionStart"]
        return any("update.py" in str(h.get("command", "")) for e in entries for h in e.get("hooks", []))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def cmd_latest_tag(args) -> int:
    found = latest_tag(args.repo)
    if found is None:
        print(f"update.py: no release tag (vX.Y.Z) found at {args.repo}: offline, invalid remote, or no release yet", file=sys.stderr)
        return 1
    print(f"{found[0]} {found[1]}")
    return 0


def moved_line(result: dict):
    """The one line naming a rewritten update source, or None. Shown by `now`, so update.log records it once."""
    moved = result.get("repo_moved")
    if not isinstance(moved, dict):
        return None
    return one_line(f"Update source moved: {moved.get('from', '?')} → {moved.get('to', '?')}")


def cmd_now(args) -> int:
    result = run_update(args.runtime, args.cache, apply=not args.check)
    print(describe(result))
    moved = moved_line(result)
    if moved:
        print(moved)
    return {"busy": 3}.get(result["status"], 1 if result["status"] in ("failed", "unreachable", "skipped") else 0)


def cmd_status(args) -> int:
    state = load_state(args.runtime)
    manifest = read_manifest(args.runtime) or {}
    print(f"installed: {manifest.get('version', 'unknown')} ({manifest.get('scope', '?')})")
    if state is None:
        print("policy: off (no update.json)")
        return 0
    print(f"policy: {state['policy']}  repo: {state.get('repo')}  last check: {shown_time(state.get('last_check'))}")
    if isinstance(state.get("last_result"), dict):
        print("last result: " + describe(state["last_result"]).splitlines()[0])
    return 0


def cmd_policy(args) -> int:
    state = load_state(args.runtime) or new_state()
    state["policy"] = args.policy
    save_state(args.runtime, state)
    print(f"update policy: {args.policy}")
    if args.policy != "off" and not hook_registered(args.runtime):
        print("note: the SessionStart hook is not registered; run the installer with --auto-update " + args.policy)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="update.py", description="claude-crew self-update")
    parser.add_argument("--runtime", type=Path, default=default_runtime(), help=argparse.SUPPRESS)
    parser.add_argument("--cache", type=Path, default=None, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    tag = sub.add_parser("latest-tag", help="newest release tag and its commit")
    tag.add_argument("repo")
    tag.set_defaults(func=cmd_latest_tag)
    now = sub.add_parser("now", help="update to the newest release")
    now.add_argument("--check", action="store_true", help="only record whether a newer release exists")
    now.set_defaults(func=cmd_now)
    sub.add_parser("status", help="policy and last result").set_defaults(func=cmd_status)
    policy = sub.add_parser("policy", help="set the update policy")
    policy.add_argument("policy", choices=POLICIES)
    policy.set_defaults(func=cmd_policy)
    return parser


def crew_is_off() -> bool:
    """True while the crew switch (crewoff.py) is off: the hook's input is the SessionStart JSON. Any error means on."""
    try:
        sys.path.insert(0, str(default_runtime()))
        import crewoff  # noqa: E402  (next to this file)
        return crewoff.is_off_from_stdin(dict(os.environ), os.getcwd())
    except Exception:  # noqa: BLE001
        return False


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--hook" in argv:  # a SessionStart hook must never fail the session
        try:
            runtime = Path(argv[argv.index("--runtime") + 1]) if "--runtime" in argv[:-1] else default_runtime()
            line = run_hook(runtime, quiet=crew_is_off())
            if line:
                sys.stdout.write(line + "\n")
        except Exception:  # noqa: BLE001
            pass
        return 0
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
