#!/usr/bin/env python3
"""ccrew: switch and inspect claude-crew's permission mode, list the CLIs the guard knows, and check the guard.

    ccrew confirmation [strict|ask|yolo]    confirmation level, default ask (`mode` is an alias)
    ccrew agent-decision [manual|auto]      who decides, default manual (`decide` and `ask` are aliases)
    ccrew agent-profile [fast|balanced|deep]  default fast (`profile` is an alias)
    ccrew mode                              show the mode in effect here and where it comes from
    ccrew mode strict|ask|yolo --local      set it for this project: kept in your config (mode.json, keyed by project root),
                                            or in .claude/claude-crew.local.json when it is stricter than your config's mode
    ccrew mode strict|ask|yolo --global     set it for every project (your config's mode.json)
    ccrew status                            mode, guard registration, detected CLIs
    ccrew detect [--json]                   catalog CLIs found on PATH
    ccrew doctor                            check the guard end to end; exit 1 on a problem
    ccrew update [--check]                  update claude-crew to the newest release now (or only look)
    ccrew update policy auto|notify|off     how claude-crew updates itself
    ccrew sessions list|move|delete|restore ...   move or delete Claude Code sessions between project folders
    ccrew sessions delete ID --from DIR --purge   delete for good: no backup, no trash (only when asked)
    ccrew cleanup [--only ...] [--apply]    remove build output, stale .cache scratch, merged worktrees and branches,
                                            language caches, unused Docker objects (dry run without --apply)
    ccrew progress [ID] [--dir DIR] [--json]  read-only roll-up of the project plan: milestones, programs, progress
                                            bars, estimates, what is in flight (git cross-check)
    ccrew gpu probe|options|util            GPU for browser e2e runs, decided by a probe (CLAUDE_CREW_GPU=auto|on|off)
    ccrew todo [set|done|add|drop|eta ...]  live progress: the steps of the current work, the time left, and the end time
    ccrew todo every [30s|5m|on|off --local|--global]   how often it shows (default every 1m)
    ccrew todo view [band|table --local|--global]       how it is drawn (default table)
    ccrew todo note [on|off --local|--global]           the sentence in the chat on what Claude does (default on)
    ccrew decide [status] [--json]          the decision mode (ask or auto) and the standing approvals
    ccrew decide auto|ask --local|--global  set the decision mode; it never changes what the guard allows
    ccrew decide approve "TEXT" --local|--global   add a standing approval (only you: run it as `! ccrew decide approve ...`)
    ccrew decide revoke N|all --local|--global     remove standing approvals
    ccrew profile [fast|balanced|deep --local|--global]   model and effort of the agents and the main session
    ccrew delegate [N --local|--global]     the orchestrator does work of at most N tool calls itself (0..50, default 5)
    ccrew delete [trash|permanent --local|--global]   trash (default) or delete for good; crew-guard's hard limits stay
    ccrew cleanup --trash [--apply]         empty this project's trash/ once (dry run without --apply)
    ccrew off --local|--session ID          Claude uses none of claude-crew's agents and skills here (crew-guard stays on); a
                                            session also switches with your words "ccrew off" / "ccrew on" as a prompt
    ccrew on|off --global                   every project; `on` in any scope is yours: run it as `! ccrew on --local`
    CLAUDE_CREW_OFF=1 claude                      one run with the crew off
    ccrew install-shim [--bin DIR]          put a `ccrew` command in ~/.local/bin

The guard lets Claude tighten the mode but never loosen it: run a looser `ccrew mode` yourself, in a terminal or
as `! ccrew mode ...` inside Claude Code. Claude can never add a standing approval: `ccrew decide approve` is yours.
Standard library only; Python 3.8+.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ["CREW_GUARD_SOURCE"] = "1"  # while the next line runs: `ccrew doctor` judges the stored code, so it must not run it
import crew_guard as guard  # noqa: E402
del os.environ["CREW_GUARD_SOURCE"]

MIN_CLAUDE = (2, 1, 295)  # PreToolUse hooks with onFailure "block"
CLAUDE_VERSION_TIMEOUT_S = 10
NOT_RESOURCE = {"core-read", "rm", "dd", "find", "sed", "chmod", "kill", "sudo", "perl", "crontab", "systemctl", "ccrew"}


def local_now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def project_root(start: Path) -> Path:
    """The git work tree root, else the folder itself (where Claude Code keeps settings.local.json too)."""
    try:
        out = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return start


def session_env(project: Path) -> dict:
    env = dict(os.environ)
    env["CLAUDE_PROJECT_DIR"] = str(project)
    return env


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def settings_files(project: Path, env: dict) -> list:
    config = guard.config_dir(env)
    return [("user", config / "settings.json"), ("project", project / ".claude" / "settings.json"),
            ("local", project / ".claude" / "settings.local.json"),
            ("managed", Path("/etc/claude-code/managed-settings.json")),
            ("managed", Path("/Library/Application Support/ClaudeCode/managed-settings.json"))]


def guard_hooks(project: Path, env: dict) -> list:
    """(scope, file, hook) for every registered crew-guard PreToolUse hook that applies to this project."""
    found = []
    for scope, path in settings_files(project, env):
        data = load_json(path)
        if not isinstance(data, dict):
            continue
        for entry in (data.get("hooks") or {}).get("PreToolUse") or []:
            for hook in (entry.get("hooks") or []) if isinstance(entry, dict) else []:
                if isinstance(hook, dict) and "crew_guard.py" in str(hook.get("command", "")):
                    found.append((scope, path, hook))
    return found


def user_rules(project: Path, env: dict) -> list:
    """deny and ask rules in the user's settings files: they apply in every mode, whatever the guard decides."""
    rules = []
    for scope, path in settings_files(project, env):
        data = load_json(path)
        perms = data.get("permissions") if isinstance(data, dict) else None
        for kind in ("deny", "ask"):
            for rule in (perms or {}).get(kind) or []:
                rules.append((scope, kind, str(rule)))
    return rules


def describe(project: Path) -> dict:
    env = session_env(project)
    mode, source, warning, ignored = guard.resolve_all(env, str(project))
    local = guard.find_local(env, str(project))
    global_file = guard.config_dir(env) / guard.GLOBAL_MODE_FILE
    config_mode, config_source, _, config_file = guard.global_mode(env, str(project))
    from_config = source == "global" or (source == "local" and config_source == "local" and mode == config_mode)
    file = (config_file or global_file) if from_config else (local if source == "local" else None)
    return {"project": str(project), "mode": mode, "source": source, "file": str(file) if file else None,
            "warning": warning, "ignored": ignored, "global_file": str(global_file),
            "local_file": str(project / guard.LOCAL_MODE_FILE)}


def print_mode(info: dict) -> None:
    where = {"local": "this project", "global": "global", "default": "no mode file, so the default"}[info["source"]]
    print(f"Confirmation: {info['mode']} ({where}{': ' + info['file'] if info['file'] else ''})")
    for key in ("warning", "ignored"):
        if info.get(key):
            print(f"Warning: {info[key]}")


def write_mode(path: Path, mode: str) -> None:
    """Set the mode; other keys of the file (the `decide` settings of the local file) are kept."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_json(path) if path.exists() else None
    body = dict(existing) if isinstance(existing, dict) else {}
    body.update(mode=mode, set_by="ccrew", set_at=local_now())
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def write_project_mode(path: Path, key: str, mode: str) -> None:
    """Store a mode for one project in the user's config (mode.json `projects`, keyed by project root); everything else in
    the file, the global mode included, is kept. A file that cannot be read is replaced only when it holds no object."""
    existing = load_json(path) if path.exists() else None
    body = dict(existing) if isinstance(existing, dict) else {}
    projects = dict(body["projects"]) if isinstance(body.get("projects"), dict) else {}
    projects[key] = {"mode": mode, "set_by": "ccrew", "set_at": local_now()}
    body["projects"] = projects
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def ensure_ignored(project: Path, rel: str) -> str:
    """Keep the personal mode file out of git through .git/info/exclude (local, never committed)."""
    try:
        check = subprocess.run(["git", "-C", str(project), "check-ignore", "-q", rel], capture_output=True, timeout=5)
        if check.returncode == 0:
            return ""
        if check.returncode != 1:
            return ""  # not a git repository
        out = subprocess.run(["git", "-C", str(project), "rev-parse", "--git-path", "info/exclude"],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    exclude = Path(out.stdout.strip())
    if not exclude.is_absolute():
        exclude = project / exclude
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as fh:
        fh.write(f"\n{rel}\n")
    return f"Added {rel} to {exclude} so git ignores it."


def cmd_mode(args) -> int:
    project = project_root(Path(args.project or os.getcwd()).resolve())
    if not args.mode:
        if args.local or args.global_:
            print("Give a mode to set: ccrew mode strict|ask|yolo --local|--global", file=sys.stderr)
            return 2
        info = describe(project)
        print_mode(info)
        report_conflicts(project)
        return 0
    if args.local == args.global_:
        print("Choose where the mode applies: --local (this project) or --global (every project).",
              file=sys.stderr)
        return 2
    env = session_env(project)
    global_path = guard.config_dir(env) / guard.GLOBAL_MODE_FILE
    key = guard.project_key(env, str(project))
    if args.global_:
        write_mode(global_path, args.mode)
        print(f"Set {args.mode} globally: {global_path}")
    elif guard.MODE_RANK[args.mode] < guard.MODE_RANK[guard.global_mode(env, str(project))[0]]:
        path = project / guard.LOCAL_MODE_FILE  # stricter than your config: a project folder may only tighten
        write_mode(path, args.mode)
        print(f"Set {args.mode} for this project: {path}")
        note = ensure_ignored(project, guard.LOCAL_MODE_FILE.as_posix())
        if note:
            print(note)
    else:
        write_project_mode(global_path, key, args.mode)
        print(f"Set {args.mode} for this project ({key}) in your config: {global_path}")
    info = describe(project)
    if info["mode"] != args.mode:
        print(f"This project still uses {info['mode']} from {info['file']}, which wins here. "
              f"Other projects use {args.mode} where nothing else says otherwise.")
    else:
        print_mode(info)
    if not guard_hooks(project, env):
        print("WARNING: crew-guard is not registered in any settings file that applies here, so no mode is enforced. "
              "Install claude-crew (globally or in this project) first.")
    report_conflicts(project)
    return 0


def report_conflicts(project: Path) -> None:
    rules = user_rules(project, session_env(project))
    if rules:
        print("Your own deny rules always apply; your ask rules apply except when confirmation is yolo and agent decision is "
              "auto:")
        for scope, kind, rule in rules[:30]:
            print(f"  {scope:<8} {kind:<5} {rule}")
        if len(rules) > 30:
            print(f"  ... and {len(rules) - 30} more")


def detect() -> dict:
    exact, _ = guard.catalog()
    data = json.loads(guard.CATALOG_PATH.read_text(encoding="utf-8"))["clis"]
    found = {}
    for name, spec in data.items():
        hits = [{"program": p, "path": shutil.which(p)} for p in spec["programs"] if "*" not in p and shutil.which(p)]
        if hits:
            found[name] = hits
    return found


def cmd_detect(args) -> int:
    found = detect()
    if args.json:
        print(json.dumps(found, indent=2))
        return 0
    resource = {k: v for k, v in found.items() if k not in NOT_RESOURCE}
    print(f"Resource CLIs the guard classifies, found on PATH ({sum(len(v) for v in resource.values())}):")
    for name, hits in sorted(resource.items()):
        print(f"  {name:<16} " + ", ".join(f"{h['program']} ({h['path']})" for h in hits))
    print("Shell commands (rm, find, sed, kill, ...) are classified whether or not they are listed.")
    return 0


def cmd_status(args) -> int:
    import crewoff  # noqa: E402  (next to this file)
    project = project_root(Path(os.getcwd()).resolve())
    env = session_env(project)
    info = describe(project)
    hooks = guard_hooks(project, env)
    crew = crewoff.resolve(env, str(project))
    if args.json:
        res = prefs_module().resolve(env, str(project))
        print(json.dumps(dict(info, hooks=[{"scope": s, "file": str(p)} for s, p, _ in hooks],
                              crew=crewoff.status_dict(crew, env),
                              prefs=dict(prefs_module().status_dict(res), shadows=profile_shadows(project, env, res)),
                              clis=sorted(k for k in detect() if k not in NOT_RESOURCE)), indent=2))
        return 0
    print_mode(info)
    print("\n".join(crewoff.status_lines(crew)))
    print("\n".join(prefs_lines(project, env)))
    print("Guard: " + (", ".join(f"{s} ({p})" for s, p, _ in hooks) if hooks else "NOT registered here, so nothing is enforced"))
    resource = sorted(k for k in detect() if k not in NOT_RESOURCE)
    print("CLIs found: " + (", ".join(resource) or "none of the catalog's resource CLIs"))
    return 0


def claude_version():
    return prefs_module().claude_version("claude", CLAUDE_VERSION_TIMEOUT_S)


# What `guard_cache.py check` says -> how doctor reports it
CODE_REPORTS = {
    "same": ("ok", "the guard's stored code matches its source ({path})"),
    "missing": ("warn", "no stored code for the guard and its Python ({path}): each tool call takes about 0.2 s instead of 0.05 s. "
                        "The next session start stores it; if it does not, check that the folder is writable"),
    "damaged": ("warn", "the guard's stored code is damaged and not used ({path}): each tool call takes about 0.2 s instead of "
                        "0.05 s. The next session start replaces it"),
    "open": ("warn", "the guard's stored code is not used, because another user owns it or may write it or its folder, or it cannot be "
                     "read ({path}): each tool call takes about 0.2 s instead of 0.05 s. The next session start closes the folder to "
                     "others and stores it again"),
    "uncompared": ("note", "the guard's stored code belongs to its source by its hash ({path}). Its content was not compared: that needs "
                           "Python 3.11 or later. Running claude-crew's installer again writes it anew"),
    "different": ("FAIL", "the guard's stored code does not match its source, and the hook runs it: {path}. Delete that file (the "
                          "guard then reads its source), run claude-crew's installer again, and find out what changed it"),
}


def stored_code_report(scope: str, quoted: list, target: str):
    """(kind, line) about the compiled code that the user's own hook runs; None for a guard of an older version, which has
    none. The guard_cache.py next to this file checks it, with the hook's Python: it reads the inspected folder and runs
    nothing from it. A project's hook is not checked: a repository can write its settings and its files."""
    if scope in ("project", "local"):
        return "note", f"{scope} hook: the stored code of a project's guard is not checked, because a repository can write that guard"
    folder = os.path.dirname(os.path.realpath(target))
    if not os.path.isfile(os.path.join(folder, "guard_core.py")):
        return None
    python = quoted[0] if quoted[0] != target else sys.executable
    try:
        done = subprocess.run([python, "-I", str(HERE / "guard_cache.py"), "check", folder, folder], capture_output=True, text=True,
                              timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return "warn", f"the guard's stored code could not be checked: {exc}"
    state, _, path = done.stdout.strip().partition(" ")
    if state not in CODE_REPORTS:
        return "warn", f"the guard's stored code could not be checked: {(done.stderr.strip().splitlines() or ['no answer'])[-1]}"
    kind, line = CODE_REPORTS[state]
    return kind, line.format(path=path)


def progress_surface_warnings(project: Path, env: dict, hooks: list) -> list:
    """A global install shows live progress in the band mod, or, where that cannot be enabled, in the user's status line:
    say so when the progress updates are on and neither is set up."""
    if not any(scope == "user" for scope, _, _ in hooks) or not prefs_module().resolve(env, str(project))["todo_every"]:
        return []
    import todo_core  # noqa: E402  (next to this file)
    settings = guard.config_dir(env) / "settings.json"
    data = load_json(settings)
    data = data if isinstance(data, dict) else {}
    if todo_core.surface_in(data):
        return []
    return [f"live progress is on, but {settings} neither enables the progress band nor has a status line that runs "
            "todo.py, so focus view shows no progress; fix: ! ccrew todo every on --global"]


def cmd_doctor(args) -> int:
    project = project_root(Path(os.getcwd()).resolve())
    env = session_env(project)
    problems, warnings, notes, ok = [], [], [], []
    try:
        guard.catalog()
        ok.append("catalog loads")
    except Exception as exc:  # noqa: BLE001 - report any failure
        problems.append(f"the catalog {guard.CATALOG_PATH} does not load: {exc}")
    probes = {"kubectl delete pod x": "destroy", "kubectl get pods": "read", "cat .env": "secret"}
    for command, expected in probes.items():
        got = guard.classify_bash(command)
        (ok if got == expected else problems).append(f"classifies `{command}` as {got}" + ("" if got == expected else f", expected {expected}"))
    info = describe(project)
    if info["warning"]:
        problems.append(info["warning"])
    hooks = guard_hooks(project, env)
    if not hooks:
        problems.append("crew-guard is not registered in any settings file that applies here")
    for scope, path, hook in hooks:
        command = str(hook.get("command", "")).replace("$CLAUDE_PROJECT_DIR", str(project))
        quoted = command.split('"')[1::2]
        for target in [q for q in quoted if q.endswith("crew_guard.py") or q.startswith("/")]:
            if not Path(os.path.expanduser(target)).is_file():
                problems.append(f"{scope} hook in {path} points to a missing file: {target}")
            elif target.endswith("crew_guard.py"):
                kind, line = stored_code_report(scope, quoted, os.path.expanduser(target)) or ("", "")
                {"ok": ok, "note": notes, "warn": warnings, "FAIL": problems}.get(kind, []).append(line)
        if hook.get("onFailure") != "block":
            problems.append(f"{scope} hook in {path} lacks onFailure \"block\": a broken guard would let calls through")
    version = claude_version()
    if version is not None and version < MIN_CLAUDE:
        problems.append(f"Claude Code {'.'.join(map(str, version))} is older than {'.'.join(map(str, MIN_CLAUDE))}, "
                        "which the guard's onFailure setting needs")
    warnings += progress_surface_warnings(project, env, hooks)
    for line in ok:
        print(f"ok   {line}")
    for line in notes:
        print(f"note {line}")
    for line in warnings + profile_shadows(project, env, prefs_module().resolve(env, str(project))):
        print(f"warn {line}")
    for line in problems:
        print(f"FAIL {line}")
    print_mode(info)
    if problems:
        print("If the guard blocks every call: start one session with "
              "claude --settings '{\"disableAllHooks\": true}', fix the problem, then run ccrew doctor again.")
    return 1 if problems else 0


def cmd_install_shim(args) -> int:
    folder = Path(os.path.expanduser(args.bin))
    shim = folder / "ccrew"
    mark = prefs_module().SHIM_MARK
    if shim.exists() and mark not in shim.read_text(encoding="utf-8", errors="replace"):
        print(f"{shim} exists and is not claude-crew's; it was left alone.", file=sys.stderr)
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    shim.write_text(f"#!/bin/sh\n{mark}\nexec python3 \"{HERE / 'ccrew.py'}\" \"$@\"\n", encoding="utf-8")
    shim.chmod(0o755)
    print(f"Wrote {shim}")
    if str(folder) not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"{folder} is not on PATH; add it to use `ccrew` directly.")
    return 0


def cmd_update(args) -> int:
    import update  # noqa: E402  (next to this file)
    if args.policy:
        if args.policy[0] != "policy" or len(args.policy) != 2:
            print("Usage: ccrew update [--check] | ccrew update policy auto|notify|off", file=sys.stderr)
            return 2
        return update.main(["policy", args.policy[1]])
    return update.main(["now"] + (["--check"] if args.check else []))


def cmd_sessions(args) -> int:
    """Pass-through to sessions.py. `delete --purge` also removes that delete's backup and trash batch for good."""
    import contextlib
    import io
    import sessions  # noqa: E402  (next to this file)
    rest = list(args.rest)
    if "--purge" not in rest:
        return sessions.main(rest)
    rest = [a for a in rest if a != "--purge"]
    if rest[:1] != ["delete"] or "--dry-run" in rest:
        print("--purge applies only to `ccrew sessions delete` without --dry-run.", file=sys.stderr)
        return 2
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = sessions.main(rest + ([] if "--json" in rest else ["--json"]))
    if code != 0:
        print(buf.getvalue(), end="")
        return code
    result = json.loads(buf.getvalue())
    for key in ("trash", "backup"):
        prefs_module().discard(result.get(key))
    print(f"Deleted for good: {', '.join(result.get('sessions') or [])} (no backup, no trash).")
    return 0


def cmd_cleanup(args) -> int:
    """Pass-through to cleanup.py."""
    import cleanup  # noqa: E402  (next to this file)
    return cleanup.main(list(args.rest))


def cmd_progress(args) -> int:
    """Pass-through to progress.py."""
    import progress  # noqa: E402  (next to this file)
    return progress.main(list(args.rest))


def cmd_todo(args) -> int:
    """Pass-through to todo.py."""
    import todo  # noqa: E402  (next to this file)
    return todo.main(list(args.rest))


def cmd_gpu(args) -> int:
    """Pass-through to gpu.py."""
    import gpu  # noqa: E402  (next to this file)
    return gpu.main(list(args.rest))


def cmd_decide(args) -> int:
    """Pass-through to decide.py. Only reached for an argument list main() did not intercept, which never runs it."""
    print("Usage: ccrew decide [status] [--json] | auto|ask --local|--global | approve \"TEXT\" --local|--global | "
          "revoke N|all --local|--global (the subcommand comes first)", file=sys.stderr)
    return 2


def prefs_module():
    import prefs  # noqa: E402  (next to this file)
    return prefs


def profile_shadows(project: Path, env: dict, res) -> list:
    """Warnings for what overrides the profile here (environment variables, model lists, effort caps)."""
    return prefs_module().shadows(env, [path for _, path in settings_files(project, env)], str(res["profile"]))


def prefs_lines(project: Path, env: dict) -> list:
    res = prefs_module().resolve(env, str(project))
    return prefs_module().status_lines(res) + [f"Warning: {s}" for s in profile_shadows(project, env, res)]


def cmd_prefs(args) -> int:
    """Only reached for an argument list main() did not intercept, which never runs it."""
    print("Usage: ccrew profile|delegate|delete [VALUE --local|--global] (the subcommand comes first)", file=sys.stderr)
    return 2


def cmd_crew_switch(args) -> int:
    """Only reached for an argument list main() did not intercept (a leading option), which never runs it."""
    print("Usage: ccrew off|on --local | --global | --session ID (the subcommand comes first)", file=sys.stderr)
    return 2


def parse_args(argv):
    p = argparse.ArgumentParser(prog="ccrew", description="claude-crew: confirmation, CLI detection, guard checks.")
    sub = p.add_subparsers(dest="command", required=True)
    m = sub.add_parser("confirmation", aliases=["mode"], help="show or set the confirmation level (strict, ask, yolo)")
    m.add_argument("mode", nargs="?", choices=guard.MODES)
    m.add_argument("--local", action="store_true", help="this project only")
    m.add_argument("--global", dest="global_", action="store_true", help="every project without a local mode")
    m.add_argument("--project", help="project folder (default: the current git work tree)")
    s = sub.add_parser("status", help="mode, guard registration, and detected CLIs")
    s.add_argument("--json", action="store_true")
    d = sub.add_parser("detect", help="catalog CLIs found on PATH")
    d.add_argument("--json", action="store_true")
    sub.add_parser("doctor", help="check the guard; exit 1 on a problem")
    u = sub.add_parser("update", help="update claude-crew to the newest release now, or change the update policy")
    u.add_argument("--check", action="store_true", help="only look for a newer release")
    u.add_argument("policy", nargs="*", help="`policy auto|notify|off` changes the update policy")
    ss = sub.add_parser("sessions", help="move or delete sessions (see `ccrew sessions --help`)", add_help=False)
    ss.add_argument("rest", nargs=argparse.REMAINDER)
    c = sub.add_parser("cleanup", help="remove build output, scratch, merged worktrees, unused Docker objects "
                                       "(see `ccrew cleanup --help`)", add_help=False)
    c.add_argument("rest", nargs=argparse.REMAINDER)
    pr = sub.add_parser("progress", help="read-only roll-up of the project plan (see `ccrew progress --help`)",
                        add_help=False)
    pr.add_argument("rest", nargs=argparse.REMAINDER)
    gp = sub.add_parser("gpu", help="GPU for browser end-to-end runs, decided by a probe (see `ccrew gpu --help`)",
                        add_help=False)
    gp.add_argument("rest", nargs=argparse.REMAINDER)
    td = sub.add_parser("todo", help="live progress: the steps, the time left, and how often they show (see `ccrew todo --help`)",
                        add_help=False)
    td.add_argument("rest", nargs=argparse.REMAINDER)
    dc = sub.add_parser("decide", help="agent-decision and standing approvals (see `ccrew decide --help`)", add_help=False)
    dc.add_argument("rest", nargs=argparse.REMAINDER)
    for key, text in (("agent-decision", "agent decision (manual or auto) and standing approvals"),
                      ("agent-profile", "agent profile: fast, balanced, deep"),
                      ("profile","model and effort of the agents and the main session: fast, balanced, deep"),
                      ("delegate", "delegation threshold: work of at most N tool calls the orchestrator does itself"),
                      ("delete", "delete mode: trash or permanent")):
        sub.add_parser(key, help=text, add_help=False).add_argument("rest", nargs=argparse.REMAINDER)
    for state in ("off", "on"):
        sub.add_parser(state, help=f"turn the crew {state}: ccrew {state} --local|--global|--session ID", add_help=False
                       ).add_argument("rest", nargs=argparse.REMAINDER)
    i = sub.add_parser("install-shim", help="write a `ccrew` command")
    i.add_argument("--bin", default="~/.local/bin")
    return p.parse_args(argv)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["cleanup"]:  # its options come first, which argparse.REMAINDER does not capture
        return cmd_cleanup(argparse.Namespace(rest=argv[1:]))
    if argv[:1] == ["progress"]:  # same: `ccrew progress --json` must reach progress.py
        return cmd_progress(argparse.Namespace(rest=argv[1:]))
    if argv[:1] == ["gpu"]:  # same: `ccrew gpu options --json` must reach gpu.py
        return cmd_gpu(argparse.Namespace(rest=argv[1:]))
    if argv[:1] == ["todo"]:  # same; the guard reads this first word too
        return cmd_todo(argparse.Namespace(rest=argv[1:]))
    if argv[:1] in (["agent-decision"], ["decide"]):  # the guard reads this first word: decide.py runs only when it is first
        import decide  # noqa: E402  (next to this file)
        return decide.main(argv[1:])
    if argv[:1] in (["agent-profile"], ["profile"], ["delegate"], ["delete"]):  # the guard's catalog reads this first word
        return prefs_module().main(argv)
    if argv[:1] in (["off"], ["on"]):  # the crew switch: the guard reads this first word too
        import crewoff  # noqa: E402  (next to this file)
        return crewoff.main(argv)
    args = parse_args(argv)
    handler = {"confirmation": cmd_mode, "agent-decision": cmd_decide, "agent-profile": cmd_prefs, "mode": cmd_mode,"status": cmd_status, "detect": cmd_detect, "doctor": cmd_doctor,
               "install-shim": cmd_install_shim, "update": cmd_update, "sessions": cmd_sessions,
               "gpu": cmd_gpu, "todo": cmd_todo, "decide": cmd_decide, "off": cmd_crew_switch, "on": cmd_crew_switch,
               "profile": cmd_prefs, "delegate": cmd_prefs, "delete": cmd_prefs}[args.command]
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
