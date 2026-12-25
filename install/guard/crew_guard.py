#!/usr/bin/env python3
"""crew-guard's entry: Claude Code runs this file as `python3 -I` before every tool call. It loads the guard's modules and
runs guard_core.py, the guard itself, in its own namespace: to an importer `crew_guard` is the guard.

This file is small because Python compiles the script it is given on every run. The other files come compiled from a cache,
`claude-crew/guard-<hash>.cache` in the user's config folder. The hash covers the Python and every file of the guard as it is on
the disk now, so a cache is only used for exactly these files and this Python. It is no signature: code in a cache is trusted
like the .py files next to it, because only this user can write there (stored_body) and the guard locks the name for Claude.
Without a cache that can be used, the source is compiled. Files that no cache knows while an installer runs may be half old
and half new: the call is denied, and the next one is judged as usual. This hook never writes a cache (see guard_cache.py).
Standard library only; Python 3.8+.
"""
import _imp
import marshal
import os
import sys
from _frozen_importlib_external import MAGIC_NUMBER

# The guard's own modules, next to this file, in load order: a module may import the ones before it. To add one: its name
# here (which also makes it a protected runtime file), its file in GUARD_FILES of install.py, and its import in guard_core.py.
SIBLINGS = ("guard_lazy", "guard_lexer", "guard_paths", "guard_options", "guard_vars", "guard_moves", "guard_repo")
MODULES = (*SIBLINGS, "guard_core")
FOLDER = os.path.dirname(os.path.realpath(__file__))
INSTALLER_LOCK = ".claude-crew.lock"  # LOCK in install.py, in the folder above the guard's
ENTRY_ONLY = "crew_guard_entry"  # guard_cache.py loads this file under this name: the functions here, and none of the guard
SOURCE_ONLY = "CREW_GUARD_SOURCE"  # set in the environment: compile the source and use no cache (ccrew does)
CACHE_FORMAT = b"crew-guard cache 1\n"
HASH_BYTES = 8
OTHERS_WRITE = 0o022
stored_codes = {}  # module name -> marshalled code, from the cache


class FilesChanging(Exception):
    """An installer is replacing the guard's files."""


def read_sources(folder: str = FOLDER) -> tuple:
    """({file name: its bytes} of everything the guard is made of, whether an installer was at work meanwhile)."""
    lock = os.path.join(os.path.dirname(folder), INSTALLER_LOCK)
    was_locked, sources = os.path.lexists(lock), {}
    for name in ("crew_guard.py", *[f"{module}.py" for module in MODULES], "permissions.json"):
        with open(os.path.join(folder, name), "rb") as file:
            sources[name] = file.read()
    return sources, was_locked or os.path.lexists(lock)


def hashed(data: bytes) -> bytes:
    """Python's own hash of a source file (PEP 552). It finds changed and damaged files; it is no signature. O(len(data))."""
    return _imp.source_hash(int.from_bytes(MAGIC_NUMBER, "little"), data)


def is_inside(folder: str, top: str) -> bool:
    """Compares the folders themselves: a link or, on macOS, another case spells the same folder. O(depth of the path)."""
    top_state = os.stat(top)
    while not os.path.samestat(os.stat(folder), top_state):
        if folder == os.path.dirname(folder):
            return False
        folder = os.path.dirname(folder)
    return True


def cache_folder() -> str:
    """The folder whose cache this entry may run; an exception when there is none. A checkout must not bring one. So it is
    the entry's own folder, or for an entry in a project the user's config folder, and neither inside the project: a
    repository can set the variables that name the config folder. Only the config folder of the home that the system names
    for this user counts wherever it is, for a session in the home folder and for a call without CLAUDE_PROJECT_DIR."""
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.environ.get("HOME", ""), ".claude")
    project = os.path.realpath(os.environ["CLAUDE_PROJECT_DIR"]) if os.path.isabs(os.environ.get("CLAUDE_PROJECT_DIR", "")) else ""
    folders = [FOLDER] + [os.path.realpath(os.path.join(config, "claude-crew"))] * os.path.isabs(config)
    for folder in folders:
        if project and os.path.isdir(folder) and not is_inside(folder, project):
            return folder
    import pwd
    own = os.path.realpath(os.path.join(pwd.getpwuid(os.geteuid()).pw_dir, ".claude", "claude-crew"))
    if own not in folders:
        raise LookupError("no folder that is certainly not part of a project")
    return own


def cache_path(sources: dict, folder: str) -> str:
    """One name for each Python and each state of the files. Only hex digits vary in it: guard_moves.py counts on that (MADE_UP)."""
    python = f"{sys.implementation.cache_tag} {sys.flags.optimize}".encode()
    return os.path.join(folder, f"guard-{hashed(b''.join([b'%d:%b' % (len(text), text) for text in (python, *sources.values())])).hex()}.cache")


def stored_body(path: str) -> bytes:
    """What a cache file holds, still marshalled. An exception when it, or its folder, belongs to another user or others may
    write there, or when it is damaged: marshal may crash on damaged data, so the hash is checked before it reads any."""
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:  # a FIFO there must not hang the call
        for state in (os.fstat(file.fileno()), os.stat(os.path.dirname(path))):
            if state.st_uid != os.geteuid() or state.st_mode & OTHERS_WRITE:
                raise PermissionError("another user owns it or may write there")
        form, checksum, body = file.read(len(CACHE_FORMAT)), file.read(HASH_BYTES), file.read()
    if form != CACHE_FORMAT or checksum != hashed(body):
        raise ValueError("damaged")
    return body


def run_module(name: str, sources: dict, namespace: dict) -> None:
    code = marshal.loads(stored_codes[name]) if name in stored_codes else compile(
        sources[f"{name}.py"], os.path.join(FOLDER, f"{name}.py"), "exec", dont_inherit=True)
    exec(code, namespace)
    sys.modules["guard_lazy"].settle(namespace)


def load_guard() -> None:
    """Run every module by its exact path and register it, so `from <name> import ...` finds it. The folder never joins
    sys.path, because a planted `<name>/` package or a .pyc there would replace the real module."""
    sources, is_changing = read_sources()
    try:
        if not os.environ.get(SOURCE_ONLY):
            stored_codes.update(marshal.loads(stored_body(cache_path(sources, cache_folder()))))
    except Exception:  # noqa: BLE001 - whatever is wrong with the cache, the source decides
        stored_codes.clear()
    if is_changing and not stored_codes and __name__ == "__main__":
        raise FilesChanging
    for name in SIBLINGS:
        module = sys.modules[name] = type(sys)(name)
        module.__file__ = os.path.join(FOLDER, f"{name}.py")
        run_module(name, sources, module.__dict__)
    run_module("guard_core", sources, globals())
    if not callable(globals().get("main")):
        raise ImportError("guard_core.py is cut off")  # without main() the hook would exit without an answer


def refuse_call(exc: BaseException) -> int:
    """The hook's answer when the guard cannot be loaded: deny, so a partial install never lets a call through."""
    import json
    sys.stdin.buffer.read()  # take the event, so Claude Code never writes into a closed pipe
    bypass = "bypass hooks for one session with `claude --settings '{\"disableAllHooks\": true}'`."
    if isinstance(exc, FilesChanging):
        reason = ("crew-guard: claude-crew's files are being installed or updated right now, so this call is blocked. Try it again in a few "
                  "seconds. If this message stays, an installer run was interrupted: move "
                  f"{os.path.join(os.path.dirname(FOLDER), INSTALLER_LOCK)} to the trash and run claude-crew's installer again, or {bypass}")
    else:
        reason = (f"crew-guard cannot load one of its own modules ({type(exc).__name__}: {exc}), so every call is blocked. If "
                  f"claude-crew is being updated, try again in a few seconds; else run claude-crew's installer again, or {bypass}")
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                        "permissionDecisionReason": reason}}) + "\n")
    return 0


if __name__ != ENTRY_ONLY:
    try:
        load_guard()
    except BaseException as exc:  # SystemExit too: whatever a broken module does, the hook answers deny
        if __name__ != "__main__":
            raise
        sys.exit(refuse_call(exc))

if __name__ == "__main__":
    sys.exit(main())  # noqa: F821 - guard_core.py defines it
