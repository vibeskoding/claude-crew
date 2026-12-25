#!/usr/bin/env python3
"""The compiled code of crew-guard, so that the hook does not compile 8,000 lines for every tool call.

    guard_cache.py write FOLDER CACHES   store the compiled code of the guard in FOLDER in the folder CACHES
    guard_cache.py check FOLDER CACHES   compare the stored code with the source; exit 1 when it differs

FOLDER is only read: its files are hashed and compiled, never run, and stored code is compared as bytes, never loaded. The
name, the format, and the rules for using a cache come from the crew_guard.py next to this file.

The cache is one file for each Python and each state of the guard's files. It lies in the user's config folder also for a
project install, because a repository can write the project folder. The installer writes it before it replaces the guard's
files, and the session-start hook of decide.py when there is none (another Python, a cloned project). The PreToolUse hook
only reads it. A cache that cannot be written costs time and nothing else. Standard library only; Python 3.8+.
"""
from __future__ import annotations

import marshal
import os
import subprocess
import sys
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
DAY_S = 86400
UNUSED_AFTER_S = 30 * DAY_S  # a cache of another version or Python is dropped after this; its session start writes a new one
TEMPORARY = "guard--"  # then hex digits and .cache, so that the guard locks the name like that of a cache
STORE_TIMEOUT_S = 8  # below the time limit of the session-start hook
STABLE_SINCE = (3, 11)  # from here on Python gives the same bytes for the same source; before, the order in a set varies
SAME, WRITTEN, REPLACED = "same", "written", "replaced"
MISSING, DAMAGED, OPEN, UNCOMPARED, DIFFERENT = "missing", "damaged", "open", "uncompared", "different"


def load_entry():
    """The functions of the crew_guard.py next to this file, without the guard itself. Not through the import system, which
    could take a planted .pyc."""
    path = HERE / "crew_guard.py"
    entry = types.ModuleType("crew_guard_entry")
    entry.__file__ = str(path)
    exec(compile(path.read_bytes(), str(path), "exec", dont_inherit=True), entry.__dict__)
    return entry


def compiled(entry, sources: dict) -> bytes:
    """The body of a cache: {module name: its marshalled code}. Every caller is a new process of this script, because the
    bytes also depend on what else the process has loaded."""
    return marshal.dumps({name: marshal.dumps(compile(sources[f"{name}.py"], f"{name}.py", "exec", dont_inherit=True))
                          for name in entry.MODULES})


def state_of(entry, path: str, body: bytes) -> str:
    """SAME; MISSING, DAMAGED, or OPEN to other users: the hook reads the source instead; DIFFERENT: the hook runs other code
    than the source; UNCOMPARED: this Python cannot tell. O(size)."""
    try:
        found = entry.stored_body(path)
    except FileNotFoundError:
        return MISSING
    except PermissionError:
        return OPEN
    except (OSError, ValueError):
        return DAMAGED
    if found == body:
        return SAME
    return DIFFERENT if sys.version_info >= STABLE_SINCE else UNCOMPARED


def close_to_others(entry, folder: Path) -> None:
    """The hook uses no cache from a folder that others may write; a umask of 002 makes such folders."""
    mode = folder.stat().st_mode
    if mode & entry.OTHERS_WRITE:
        folder.chmod(mode & 0o7777 & ~entry.OTHERS_WRITE)


def write(entry, path: Path, body: bytes) -> str:
    """Store `body`: SAME, WRITTEN, or REPLACED when a cache with other code was there. The file appears whole or not at
    all, whether this process is killed or another one writes the same file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    close_to_others(entry, path.parent)
    state = state_of(entry, str(path), body)
    if state == SAME:
        return SAME
    temporary = str(path.parent / f"{TEMPORARY}{os.urandom(8).hex()}.cache")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(entry.CACHE_FORMAT + entry.hashed(body) + body)
        os.replace(temporary, str(path))
    except BaseException:
        os.unlink(temporary)
        raise
    drop_unused(path)
    return REPLACED if state == DIFFERENT else WRITTEN


def drop_unused(current: Path) -> None:
    """Remove old caches of other versions, and what an interrupted write left. An install that still uses one gets a new
    one at its next session start."""
    now = time.time()
    for path in current.parent.glob("guard-*.cache"):
        try:
            if path != current and now - path.lstat().st_mtime > (DAY_S if path.name.startswith(TEMPORARY) else UNUSED_AFTER_S):
                path.unlink()
        except OSError:
            pass


def write_when_missing() -> None:
    """For a session start: store the code of the guard next to this file when the hook has none that it can use, and no
    installer is replacing the files."""
    entry = load_entry()
    sources, is_changing = entry.read_sources()
    if is_changing:
        return
    folder = entry.cache_folder()
    try:
        entry.stored_body(entry.cache_path(sources, folder))
    except (OSError, ValueError):
        subprocess.run([sys.executable, "-I", str(HERE / "guard_cache.py"), "write", str(HERE), folder], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=STORE_TIMEOUT_S)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3 or argv[0] not in ("write", "check"):
        print("Usage: guard_cache.py write|check FOLDER CACHES", file=sys.stderr)
        return 2
    try:
        entry = load_entry()
        sources, _ = entry.read_sources(argv[1])
        path, body = entry.cache_path(sources, argv[2]), compiled(entry, sources)
        state = write(entry, Path(path), body) if argv[0] == "write" else state_of(entry, path, body)
    except Exception as exc:  # noqa: BLE001 - the caller shows one line
        print(f"guard_cache.py: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(state, path)
    return 1 if state == DIFFERENT else 0


if __name__ == "__main__":
    sys.exit(main())
