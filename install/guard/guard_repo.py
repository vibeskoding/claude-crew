"""The one exception to the delete hard limit on a repository (a folder holding .git): while the user's own config says
confirmation yolo and agent decision auto, `rm` may delete a repository whose work is all on a remote. Everything here
answers "no" on any error, timeout, or doubt, and then the hard limit stands.

Whether work is pushed is asked of the remotes themselves (`git ls-remote`); when one cannot be asked, the answer is no.

A repository's own config can run code (core.fsmonitor, filters, hooks, includes), so it is read here first, as text,
and a config with any key outside SAFE_KEYS is refused before git runs. git then runs with no system or user config, an
empty environment, hooks and fsmonitor off, no optional writes, and no network except that one question.

Complexity: O(E) stat calls for E entries under the targets (at most MAX_ENTRIES) and six git calls plus one per remote
for each repository (at most MAX_REPOS), all within TOTAL_TIMEOUT_S. Standard library only; Python 3.8+.
"""
import json
import os
import signal
import stat
import time

from guard_lazy import re, subprocess

# The whole command: one rm, literal absolute paths, nothing before or after it, so nothing can change what is checked.
COMMAND = re.compile(r"[ \t]*rm((?:[ \t]+(?:-[rRfvd]+|--recursive|--force|--verbose))*)(?:[ \t]+--)?"
                     r"((?:[ \t]+/[A-Za-z0-9_./+@%=:,-]*)+)[ \t]*")
GIT_PROGRAMS = ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git")  # never the one a PATH names
GIT_OPTIONS = ("core.fsmonitor=false", "core.untrackedCache=false","core.hooksPath=/dev/null", "core.attributesFile=/dev/null",
               "core.excludesFile=/dev/null")
GIT_ENV = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "XDG_CONFIG_HOME": "/nonexistent", "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1",
           "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "none"}
SAFE_KEYS = {"core": {"repositoryformatversion", "filemode", "bare", "logallrefupdates", "ignorecase",
                      "precomposeunicode", "symlinks", "autocrlf", "eol", "safecrlf", "quotepath"},
             "remote": {"url", "pushurl", "fetch", "prune", "tagopt"},
             "branch": {"remote", "merge", "rebase", "vscode-merge-base"},
             "user": {"name", "email"}, "pull": {"rebase"}, "init": {"defaultbranch"}, "gc": {"auto"}}
SECTION = re.compile(r'\[([A-Za-z0-9-]+)(?:[ \t]+"([^"\\\]]*)")?\]')
ENTRY = re.compile(r"([A-Za-z][A-Za-z0-9-]*)(?:[ \t]*=[ \t]*(.*))?")
NETWORK_URL = re.compile(r"(?:https?|ssh|git)://[^\s:]+(?::[0-9]+)?(?:/\S*)?|(?:[\w.-]+@)?[\w.-]{2,}:(?![:/])\S+")
# What inside .git means work or objects that the checks below do not cover
UNCOVERED = ("modules", "worktrees", "lfs", "commondir", "config.worktree", "objects/info/alternates", "info/grafts",
             # an operation in progress holds work that status and the stash ref do not show
             "rebase-merge", "rebase-apply", "MERGE_AUTOSTASH", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer",
             "BISECT_LOG")
MAX_CONFIG_BYTES = 64 * 1024
MAX_ENTRIES = 50_000
MAX_REPOS = 20
GIT_TIMEOUT_S = 3
TOTAL_TIMEOUT_S = 6  # well inside the hook's own timeout (10 s), asking the remotes included
OFF_VALUES = ("", "0")


def targets_of(command) -> list:
    """The operands of a command that is exactly one `rm` of literal absolute paths without `..`, else []."""
    match = COMMAND.fullmatch(command) if isinstance(command, str) else None
    if match is None:
        return []
    paths = match.group(2).split()
    return [] if any(".." in path.split("/") for path in paths) else paths


def read_object(path: str) -> dict:
    """The JSON object in a file; {} when there is no file. Raises when it cannot be read or is not an object."""
    if not os.path.lexists(path):
        return {}
    with open(path, encoding="utf-8-sig") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def agent_decides(runtime: str, key: str, local, session, env: dict) -> bool:
    """True when the user's decide.json says auto for this project, no project file asks for manual, and the crew is not
    switched off (the decision mode is part of the crew). Raises on an unreadable file."""
    data = read_object(os.path.join(runtime, "decide.json"))
    projects = data.get("projects", {})
    entry = projects.get(key, {})
    if not isinstance(data.get("approvals", []), list) or not isinstance(entry.get("approvals", []), list):
        return False
    mode = entry.get("mode")
    if (data.get("mode") if mode is None else mode) != "auto":
        return False
    project_file = read_object(str(local)) if local else {}
    asks = project_file.get("decide", {}).get("mode") in ("ask", "manual")
    if asks or "crew" in project_file or env.get("CLAUDE_CREW_OFF", "") not in OFF_VALUES:
        return False
    switch = read_object(os.path.join(runtime, "crewoff.json"))
    states = [switch.get("state"), switch.get("projects", {}).get(key, {}).get("state")]
    if isinstance(session, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", session):
        states.append(read_object(os.path.join(runtime, f"crewoff-{session}.json")).get("state"))
    return all(state in (None, "on") for state in states)


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def covered_by_limits(target: str, folders, secrets) -> bool:
    """True when another hard limit holds for the target: /, home, a config folder, the project root or above, a secret
    folder or inside or above one, or .git itself or anything in it. `folders` and `secrets` are casefolded."""
    low = target.casefold()
    return (".git" in low.split("/") or any(inside(root, low) for root in folders)
            or any(inside(low, secret) or inside(secret, low) for secret in secrets))


def repositories(target: str, deadline: float):
    """Every repository at or under the target, or None when the tree cannot be vouched for: the walk is over its bounds,
    another file system is mounted inside, or it holds a .git that is not a plain folder or a bare repository."""
    device, pending, found, seen = os.lstat(target).st_dev, [target], [], 0
    while pending:
        folder = pending.pop()
        with os.scandir(folder) as listing:
            entries = list(listing)
        seen += len(entries)
        if seen > MAX_ENTRIES or len(found) > MAX_REPOS or time.monotonic() > deadline:
            return None
        names = {entry.name for entry in entries}
        if {"HEAD", "objects", "refs"} <= names:
            return None
        for entry in entries:
            is_folder = entry.is_dir(follow_symlinks=False)
            if entry.name.casefold() == ".git":
                if entry.name != ".git" or not is_folder:
                    return None
                found.append(folder)
            elif is_folder:
                if entry.stat(follow_symlinks=False).st_dev != device:
                    return None
                pending.append(entry.path)
    return found


def config_remotes(text: str):
    """The remote URLs of a config that holds only SAFE_KEYS, else None. A line this reader does not fully understand,
    such as a continuation or a key on a section's line, refuses the whole file."""
    section, urls = None, []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.endswith("\\"):
            return None
        head = SECTION.fullmatch(line)
        if head:
            section = head.group(1).lower()
            continue
        entry = ENTRY.fullmatch(line)
        name = entry.group(1).lower() if entry else None
        if name not in SAFE_KEYS.get(section, ()):
            return None
        value = (entry.group(2) or "").strip()
        if (name == "repositoryformatversion" and value != "0") or (name == "bare" and value.lower() != "false"):
            return None
        if section == "remote" and name in ("url", "pushurl"):
            urls.append(value)
    return urls


def is_remote(url: str, repo: str, targets: list) -> bool:
    """A network address, or a local folder that exists and is deleted by none of the targets."""
    if NETWORK_URL.fullmatch(url):
        return True
    path = url[len("file://"):] if url.startswith("file://") else url
    if "::" in path or '"' in path or not path:
        return False
    real = os.path.realpath(os.path.join(repo, path))
    return os.path.isdir(real) and not any(inside(real, target) for target in targets)


def safe_config(repo: str, targets: list) -> list:
    """The remote URLs, read without git, when nothing in the config can run code, it names a remote, and .git holds
    nothing uncovered; else []."""
    git_dir = os.path.join(repo, ".git")
    if os.lstat(git_dir).st_uid != os.geteuid() or any(os.path.lexists(os.path.join(git_dir, n)) for n in UNCOVERED):
        return []
    path = os.path.join(git_dir, "config")
    state = os.lstat(path)
    if not stat.S_ISREG(state.st_mode) or state.st_size > MAX_CONFIG_BYTES:  # a FIFO there would hang the read
        return []
    with open(path, "rb") as file:
        urls = config_remotes(file.read().decode("utf-8"))
    return urls if urls and all(is_remote(url, repo, targets) for url in urls) else []


def local_store(path: str, targets: list) -> bool:
    """A repository on this machine whose objects survive the delete: not inside a target, and borrowing none."""
    git_dir = os.path.join(path, ".git") if os.path.isdir(os.path.join(path, ".git")) else path
    objects = os.path.realpath(os.path.join(git_dir, "objects"))
    return (os.path.isfile(os.path.join(git_dir, "HEAD")) and os.path.isdir(objects)
            and not any(inside(objects, target) for target in targets)
            and not os.path.lexists(os.path.join(objects, "info", "alternates")))


def bounded(argv: list, env: dict, timeout: float):
    """The output of a command that ends well in time, else None; its whole process group (ssh too) is killed."""
    process = subprocess.Popen(argv, cwd="/", env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        out = process.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        return None
    return out if process.returncode == 0 else None


def remote_tips(urls: list, repo: str, targets: list, program: str, deadline: float):
    """Every object name the remotes hold a ref to, asked now with `git ls-remote`; None when one cannot be asked."""
    options = [part for option in GIT_OPTIONS for part in ("-c", option)]
    tips = set()
    for url in urls:
        left = min(GIT_TIMEOUT_S, deadline - time.monotonic())
        if left <= 0 or url.startswith("-"):
            return None
        env = dict(GIT_ENV, GIT_SSH_COMMAND="ssh -oBatchMode=yes -oConnectTimeout=3", GIT_ALLOW_PROTOCOL="https:ssh:git")
        if os.environ.get("SSH_AUTH_SOCK"):
            env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
        if not NETWORK_URL.fullmatch(url):
            url = os.path.realpath(os.path.join(repo, url[len("file://"):] if url.startswith("file://") else url))
            if not local_store(url, targets):
                return None
            env["GIT_ALLOW_PROTOCOL"] = "file"
        out = bounded([program, *options, "ls-remote", "--", url], env, left)
        if out is None:
            return None
        tips.update(line.split(b"\t")[0] for line in out.splitlines())
    return tips


def all_pushed(repo: str, program: str, deadline: float, urls: list, targets: list) -> bool:
    """Nothing uncommitted, hidden from status, or stashed; every local branch, HEAD, and tag is held by a remote as the
    remote itself answers now (a remote-tracking ref only says what was true at the last fetch)."""
    def git(*args, data=None):
        options = [part for option in GIT_OPTIONS for part in ("-c", option)]
        left = min(GIT_TIMEOUT_S, max(0.1, deadline - time.monotonic()))
        return subprocess.run([program, f"--git-dir={repo}/.git", f"--work-tree={repo}", *options, *args], cwd=repo,
                              env=GIT_ENV, capture_output=True, timeout=left, check=False,
                              **({"stdin": subprocess.DEVNULL} if data is None else {"input": data}))

    status = git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=dirty")
    if status.returncode != 0 or status.stdout.strip():
        return False
    listed = git("ls-files", "-v")  # a lower-case tag is assume-unchanged, S is skip-worktree: status hides their changes
    if listed.returncode != 0 or any(line[:1].islower() or line[:1] == b"S" for line in listed.stdout.split(b"\n")):
        return False
    if git("rev-parse", "-q", "--verify", "refs/stash").returncode != 1:
        return False
    tips = remote_tips(urls, repo, targets, program, deadline)
    if not tips:
        return False
    tags = git("for-each-ref", "--format=%(objectname)", "refs/tags")
    if tags.returncode != 0 or not set(tags.stdout.split()) <= tips:
        return False
    held = b"".join(b"^" + tip + b"\n" for tip in sorted(tips))  # tips this clone lacks are ignored
    ahead = git("rev-list", "-n", "1", "--ignore-missing", "--exclude=refs/remotes/*", "--all", "HEAD", "--stdin",
                data=held)
    return ahead.returncode == 0 and not ahead.stdout.strip() and time.monotonic() <= deadline


def safe_to_delete(targets: list, folders, secrets, is_secret) -> bool:
    """True when every target is a repository that may be deleted. Static checks of all repositories come first, so git
    never runs where a nested repository's config was not read."""
    deadline = time.monotonic() + TOTAL_TIMEOUT_S
    program = next((p for p in GIT_PROGRAMS if os.path.isfile(p)), None)
    paths = [target.rstrip("/") or "/" for target in targets]
    if program is None or not paths:
        return False
    found = []
    for path in paths:
        if (os.path.realpath(path) != path or is_secret(path) or covered_by_limits(path, folders, secrets)
                or not os.path.isdir(os.path.join(path, ".git"))):
            return False
        repos = repositories(path, deadline)
        if not repos:
            return False
        found += repos
    if len(found) > MAX_REPOS:
        return False
    remotes = [safe_config(repo, paths) for repo in found]
    return all(remotes) and all(all_pushed(repo, program, deadline, urls, paths) for repo, urls in zip(found, remotes))
