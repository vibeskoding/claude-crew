#!/usr/bin/env python3
"""crew-guard: claude-crew's PreToolUse hook. One decision point for the user's permission mode.

The mode (strict, ask, or yolo) comes from the user's config (claude-crew/mode.json: this project's entry, else
the top level), else strict; a project's .claude/claude-crew.local.json counts only when it is stricter. Each tool call is classified as read, unknown, change, destroy, or secret
(permissions.json holds the CLI catalog). strict and ask only ever restrict: they deny or ask, and leave
everything else to Claude Code's own rules, so a classification mistake can never make Claude Code looser than it
is without the guard. Only yolo allows. Anything the guard cannot parse, and anything that hides its target
behind an unresolved variable, is treated as the dangerous case; an internal error denies the call (fail closed).
The hook runs as `python3 -I`, so nothing planted next to it can be imported. Standard library only; Python 3.8+.
"""
from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import time
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
CATALOG_PATH = HERE / "permissions.json"
MODES = ("strict", "ask", "yolo")
DEFAULT_MODE = "strict"
MODE_RANK = {"strict": 0, "ask": 1, "yolo": 2}  # a request for a looser mode than the current one is the model loosening itself
# locked: what only the user may do (adding a standing approval). The user's own `!` commands never reach this hook.
SEVERITY = {"read": 0, "unknown": 1, "change": 2, "destroy": 3, "secret": 4, "locked": 5}
# strict and ask never allow: reads follow Claude Code's normal rules, so a misread command is never auto-approved.
# locked is denied in every mode, yolo included.
DECISIONS = {
    "strict": {"read": None, "unknown": None, "change": "deny", "destroy": "deny", "secret": "deny", "locked": "deny"},
    "ask": {"read": None, "unknown": None, "change": "ask", "destroy": "ask", "secret": "deny", "locked": "deny"},
    "yolo": {"read": "allow", "unknown": "allow", "change": "allow", "destroy": "allow", "secret": "allow", "locked": "deny"},
}
LOCAL_MODE_FILE = Path(".claude") / "claude-crew.local.json"
GLOBAL_MODE_FILE = Path("claude-crew") / "mode.json"
MAX_DEPTH = 128  # nesting deeper than this is treated as destroy; each level costs O(n), so the bound keeps it linear
MAX_COMMAND_CHARS = 200_000
SUBST = "\x00subst\x00"  # stands in for $(...), `...`, <(...) inside a word
SQ_DOLLAR = "\x01"  # a "$" inside single quotes: literal, never an expansion
PSUBST = "\x05psubst\x05"  # <(...) or >(...): a /dev/fd path, classified on its own, not a hidden argument
QUOTED_BRACE = {"{": "\x02", ",": "\x03", "}": "\x04"}  # braces and commas inside quotes are never expanded

SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish", "busybox"}
INTERPRETERS = {"python", "python3", "node", "deno", "perl", "ruby", "php", "lua"}
INTERPRETER_NAME = re.compile(r"^(python[0-9]*(\.[0-9]+)*|pypy[0-9]*(\.[0-9]+)*|node|deno|perl|ruby|php|lua)$")
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "esac", "coproc"}
HEADERS = {"for", "case", "select", "function"}
# Programs that print what they read. A secret path argument makes them secret.
READERS = {"cat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "sed", "awk", "gawk", "mawk",
           "nawk", "cut", "strings", "xxd", "od", "hexdump", "base64", "source", ".", "cp", "scp", "sftp", "rsync",
           "tac", "nl", "sort", "uniq", "wc", "diff", "diff3", "sdiff", "cmp", "comm", "join", "paste", "fold", "rev",
           "column", "split", "csplit", "zcat", "zgrep", "bzcat", "xzcat", "jq", "yq", "md5sum", "sha1sum",
           "sha256sum", "sha512sum", "b2sum", "bat", "batcat", "view", "vim", "vi", "nano", "emacs", "curl", "wget", "http",
           "https", "xh", "gsutil", "aws", "dd", "install", "openssl", "gpg", "iconv", "tr", "expand", "unexpand",
           "fmt", "pr", "look", "tee", "git"}
GIT_READERS = {"show", "diff", "cat-file", "grep", "blame", "log", "archive"}
GIT_OUTPUT_COMMANDS = {"log", "show", "diff", "whatchanged", "range-diff", "format-patch", "diff-tree", "diff-index", "diff-files",
                       "reflog"}  # read commands with an option that makes git write the result to a file
AWKS = {"awk", "gawk", "mawk", "nawk"}
ECHOS = {"echo", "printf", "print"}
ENV_DUMPERS = {"export", "declare", "typeset", "readonly", "set", "local"}
SECRET_VAR = re.compile(r"\$\{?[A-Za-z0-9_]*(TOKEN|SECRET|PASSW|API_?KEY|PRIVATE|CREDENTIAL)[A-Za-z0-9_]*", re.I)
SECRETISH = re.compile(r"env|secret|token|cred|passw|\.pem|\.key|id_rsa|id_ed25519|\.ssh|netrc|npmrc|tfstate", re.I)
SAFE_ENV_SUFFIXES = {"example", "sample", "template", "dist", "defaults", "schema"}
PRIVATE_KEY_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
SSH_PUBLIC = {"known_hosts", "known_hosts.old", "config", "authorized_keys", "environment"}
SECRET_SUFFIXES = (".aws/credentials", ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".vault-token",
                   ".docker/config.json", ".kube/config", ".config/gcloud/credentials.db",
                   ".config/gcloud/application_default_credentials.json", ".config/gh/hosts.yml",
                   ".claude/.credentials.json", ".pgpass", ".my.cnf", ".s3cfg", ".boto", ".terraformrc",
                   ".config/op/config", ".htpasswd")
SECRET_EXTENSIONS = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".tfstate", ".tfstate.backup", ".kdbx",
                     ".ovpn", ".asc", ".gpg")
# A glob is a secret read only when it can reach a secret: dotfile patterns against dotfile secrets (the shell's `*`
# never matches a leading dot), plain patterns only inside a secret folder or when the pattern names a secret.
DOT_PROBES = (".env", ".env.local", ".env.production", ".envrc", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
              ".vault-token", ".pgpass", ".credentials.json", ".my.cnf", ".s3cfg", ".boto")
PLAIN_PROBES = ("id_rsa", "id_ed25519", "id_ecdsa", "x.pem", "x.key", "credentials", "terraform.tfstate", "environ",
                "config.json", "hosts.yml", "x.p12", "x.kdbx")
SECRET_DIRS = (".ssh", ".aws", ".kube", ".docker", ".gnupg", "gh", "gcloud", "op")
SECRET_NAME_HINT = re.compile(r"env|secret|cred|key|pem|token|tfstate|id_|passw|p12|pfx|kdbx", re.I)
SAFE_VAR_VALUE = "/safe-var"  # what a well-known variable ($HOME, $PWD, $TMPDIR, ...) stands for once resolved: /safe-var.NAME.
SAFE_VAR_MARK = re.compile(re.escape(SAFE_VAR_VALUE) + r"\.([A-Za-z_][A-Za-z0-9_]*)\.")
SAFE_VARS = {"HOME", "PWD", "OLDPWD", "USER", "LOGNAME", "TMPDIR", "TMP", "TEMP", "SHELL", "CLAUDE_PROJECT_DIR",
             "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "HOSTNAME"}
RISKY_ASSIGNMENT = re.compile(r"^(GIT_\w+|\w*PAGER|EDITOR|VISUAL|LD_\w+|DYLD_\w+|PYTHON\w*|NODE_OPTIONS|BASH_ENV|ENV|"
                              r"PROMPT_COMMAND|PERL5OPT|PERL5LIB|RUBYOPT|LESSOPEN|LESSCLOSE|IFS|PATH|RIPGREP_CONFIG_PATH)=")
SQL_DESTROY = re.compile(r"\b(drop|truncate|delete|dropdatabase|deleteone|deletemany|findoneanddelete|remove)\b", re.I)
SQL_CHANGE = re.compile(r"\b(insert|insertone|insertmany|update|updateone|updatemany|alter|create|createindex|"
                        r"createcollection|grant|revoke|merge|replace|replaceone|upsert|copy|findoneandupdate|"
                        r"bulkwrite|renamecollection)\b", re.I)
SQL_SHELL_ESCAPE = re.compile(r"\\(!|i\s|ir\s|o\s|copy\b|g\s*\||include)|\bsystem\s*\(|\bsource\s", re.I)
AWK_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
# Checked after string literals become S: a pipe to or from a command, output to a file, system(), getline from a file.
AWK_EXEC = re.compile(r"system\s*\(|S\s*\|\s*getline|getline\s*<|\|\s*&|\|\s*S|>\s*>?\s*S|fflush\s*\(\s*S")
MAX_SED_SCRIPT = 8000  # longer sed scripts are not inspected: destroy
MCP_READ = {"get", "list", "search", "fetch", "read", "query", "find", "describe", "show", "status", "view", "lookup",
            "count", "snapshot", "take", "navigate", "wait", "hover", "console", "network", "tabs", "resize"}
MCP_DESTROY = {"delete", "remove", "destroy", "purge", "drop", "revoke", "uninstall", "wipe", "truncate", "archive"}
MCP_SECRET_WORDS = {"secret", "secrets", "token", "tokens", "credential", "credentials", "password", "passwords",
                    "passphrase", "apikey", "privatekey"}
MCP_SQL_HINTS = ("sql", "query", "statement")
MCP_COMMAND_KEYS = {"command", "cmd", "script", "cli_command", "shell_command", "commandline", "command_line"}
MCP_PATH_HINTS = ("path", "file", "uri", "dir", "filename")
NON_PROMPTING_MODES = {"bypassPermissions", "acceptEdits", "auto", "dontAsk"}  # Claude Code itself will not ask
REASSIGNS = re.compile(r"\b(for|read|readarray|mapfile|getopts|let|declare|typeset|local|export|eval|source|unset)\b|"
                       r"printf\s+(-\w+\s+)*-v|\(\(|\]=")
EXEC_CONFIG_KEY = re.compile(r"^(core\.(sshcommand|fsmonitor|pager|editor|askpass|hookspath|gitproxy)|alias\..+|"
                             r"diff\.(.+\.)?(command|textconv|external)|credential\.(.+\.)?helper|sequence\.editor|"
                             r"gpg\.(.+\.)?program|pager\..+|merge\..+\.driver|filter\..+\.(clean|smudge|process)|"
                             r"(uploadpack|receivepack)\..+|remote\..+\.(uploadpack|receivepack|proxy)|"
                             r"protocol\..+|url\..+\.insteadof|http\.proxy|include\.path|includeif\..+)=", re.I)
EXEC_ASSIGNMENT = re.compile(r"^(GIT_SSH_COMMAND|GIT_PAGER|GIT_EDITOR|GIT_ASKPASS|GIT_EXTERNAL_DIFF|GIT_PROXY_COMMAND|"
                             r"GIT_SSH|PAGER|EDITOR|VISUAL|SSH_ASKPASS|BROWSER|LESSOPEN|LESSCLOSE|PROMPT_COMMAND|BASH_ENV|"
                             r"ENV)=(.*)$")
# Launchers run the command that follows them: name -> (subcommands that launch, value options, positionals to skip).
LAUNCHERS = {
    ("npx", None): ({"-p", "--package", "--registry", "--cache", "--userconfig"}, 0),
    ("pnpx", None): ({"-p", "--package"}, 0), ("bunx", None): ({"-p", "--package"}, 0),
    ("uvx", None): ({"--from", "--with", "--python", "-p"}, 0),
    ("npm", "exec"): ({"-p", "--package", "-w", "--workspace"}, 0), ("npm", "x"): ({"-p", "--package"}, 0),
    ("pnpm", "dlx"): ({"-p", "--package"}, 0), ("pnpm", "exec"): (set(), 0), ("yarn", "dlx"): ({"-p", "--package"}, 0),
    ("yarn", "exec"): (set(), 0), ("bun", "x"): (set(), 0),
    ("uv", "run"): ({"--with", "--python", "-p", "--project", "--directory", "--env-file", "--extra", "--group",
                     "--package", "--with-requirements", "--index"}, 0),
    ("pipx", "run"): ({"--spec", "--python", "--index-url"}, 0), ("poetry", "run"): (set(), 0),
    ("pipenv", "run"): (set(), 0), ("hatch", "run"): (set(), 0), ("pdm", "run"): (set(), 0), ("rye", "run"): (set(), 0),
    ("conda", "run"): ({"-n", "--name", "-p", "--prefix", "--cwd"}, 0), ("mamba", "run"): ({"-n", "--name", "-p"}, 0),
    ("aws-vault", "exec"): ({"--duration", "-d", "--region", "--mfa-token", "-t"}, 1),
    ("doppler", "run"): ({"-p", "--project", "-c", "--config", "--mount", "--token", "--name-transformer"}, 0),
    ("direnv", "exec"): (set(), 1), ("mise", "exec"): (set(), 0), ("mise", "x"): (set(), 0),
    ("rtx", "exec"): (set(), 0), ("asdf", "exec"): (set(), 0), ("devbox", "run"): ({"-c", "--config"}, 0),
    ("chamber", "exec"): (set(), 0), ("infisical", "run"): ({"--env", "--path", "--projectId"}, 0),
    ("teller", "run"): (set(), 0), ("dotenv", None): ({"-e", "-c", "-v", "-p"}, 0),
    ("env-cmd", None): ({"-f", "--file", "-e", "--environments", "-r", "--rc-file"}, 0), ("cross-env", None): (set(), 0),
}
LAUNCHER_NEEDS_DASHDASH = {("mise", "exec"), ("mise", "x"), ("rtx", "exec"), ("chamber", "exec"), ("teller", "run")}
SECRET_SERVER = re.compile(r"vault|warden|1password|onepassword|bitwarden|keychain|keepass|secret|pass|"
                           r"(^|[_\-.])(op|bw)($|[_\-.])", re.I)
# Wrappers: name -> (options that take a value, positional words to skip before the wrapped command)
WRAPPERS = {
    "sudo": ({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "--user", "--group", "--host", "--prompt",
              "--close-from", "--chdir", "--role", "--type", "--other-user", "--command-timeout"}, 0),
    "doas": ({"-u", "-C"}, 0),
    "pkexec": ({"--user"}, 0),
    "nice": ({"-n", "--adjustment"}, 0),
    "ionice": ({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata", "--pid", "--pgid", "--uid"}, 0),
    "timeout": ({"-s", "-k", "--signal", "--kill-after"}, 1),
    "time": ({"-f", "--format", "-o", "--output"}, 0),
    "nohup": (set(), 0), "setsid": (set(), 0), "unbuffer": (set(), 0), "chronic": (set(), 0), "builtin": (set(), 0),
    "exec": ({"-a"}, 0),
    "stdbuf": ({"-i", "-o", "-e", "--input", "--output", "--error"}, 0),
    "taskset": ({"--cpu-list"}, 1),
    "flock": ({"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"}, 1),
    "xargs": ({"-n", "-I", "-P", "-d", "-E", "-L", "-s", "-a", "--max-args", "--replace", "--max-procs", "--delimiter",
               "--eof", "--max-lines", "--max-chars", "--arg-file", "--process-slot-var"}, 0),
    "parallel": ({"-j", "--jobs", "-S", "--sshlogin", "--joblog", "-a", "--arg-file", "--delay", "--timeout"}, 0),
}
SSH_VALUE_OPTS = {"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R",
                  "-S", "-W", "-w", "-B"}
DOCKER_VALUE_OPTS = {"-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file", "--detach-keys", "-v", "--volume",
                     "-p", "--publish", "--name", "--network", "--net", "--mount", "--entrypoint", "-l", "--label",
                     "--platform", "-h", "--hostname", "--add-host", "--cpus", "-m", "--memory", "--gpus", "--pull",
                     "--restart", "--log-driver", "--log-opt", "--cap-add", "--cap-drop", "--device", "--ulimit",
                     "--shm-size", "--tmpfs", "--dns", "--expose", "--ipc", "--pid", "--security-opt", "--runtime",
                     "--stop-signal", "--stop-timeout", "--health-cmd", "--cidfile", "--group-add", "--link"}
GIT_EXEC_OPTIONS = ("--upload-pack", "--receive-pack", "--exec", "-O", "--open-files-in-pager", "--ext-diff",
                    "--textconv", "--config-env", "--exec-path")
DRY_RUN_VALUES = {"", "client", "server", "true", "all"}
# The mode and the guard itself: the model must not change them (only the user, through ccrew).
RUNTIME_FILES = {"crew_guard.py", "ccrew.py", "permissions.json", "mode.json", "update.py", "sessions.py",
                 "agent_watch.py", "cleanup.py", "progress.py", "decide.py", "gpu.py", "gpu_probe.mjs", "decide.json",
                 "update.json", "update.lock", "update.log", "crewoff.py", "crewoff.json", "prefs.py", "prefs.json",
                 "prefs.log"}
RUNTIME_TOOLS = {"ccrew", "ccrew.py", "update.py", "sessions.py", "agent_watch.py", "cleanup.py", "progress.py",
                 "decide.py", "gpu.py", "crewoff.py", "prefs.py"}
RUNTIME_SCRIPTS = RUNTIME_TOOLS - {"ccrew"}
SCRIPT_NAMES = RUNTIME_SCRIPTS | {"install.py"}
PY_FLAGS = re.compile(r"^-[IuBEsSOqbdvRP]+$")  # interpreter flags without a value, allowed before the script
CHANGES_DIR = re.compile(r"(^|[\s;&|(`{])(cd|pushd|popd)(\s|$|[;&|)])")
# The runtime folder is matched as exact path parts: `.claude/claude-crew` (project) or <config>/claude-crew, never a name
# that only starts with claude-crew (`claude-crew-<stamp>` backups, `claude-crew.json`, a checkout called claude-crew).
RUNTIME_FOLDER = re.compile(r"(?:^|/)\.claude/claude-crew(?:/|$)")
CREW_COMPONENT = re.compile(r"(?:^|/)claude-crew(?:/|$)")
DATA_WRITERS = {"cat", "tee", "printf", "echo"}  # what they write is data (a heredoc of prose); the target decides
# `ccrew decide <verb>`: the decision mode and the standing approvals. Claude reads them, so only the user writes them.
DECIDE_READ_VERBS = {"status", "hook", "ask-gate", "ask", "revoke"}  # `approve` adds a standing approval, `auto` loosens
DECIDE_READ_OPTIONS = {"--json", "--help", "-h"}
# Names a write into the guard's folders or to the local file may hit; used for targets with a glob or an expansion.
# The specific ways code or a command names the decide tool. The bare word `decide` never matches: it is ordinary prose.
NAMES_DECIDE = re.compile(
    r"(?<![A-Za-z0-9_])decide\.(?:py|json|main|run_module)(?![A-Za-z0-9_])"             # decide.py, decide.json, decide.main
    r"|(?<![A-Za-z0-9_])(?:import|from|use|require)\s+(?:decide|crewoff)(?![A-Za-z0-9_])"  # import decide, from crewoff import
    r"|[\"']decide[\"']"                                                              # 'decide' inside code: import_module("decide")
    r"|(?<![A-Za-z0-9_])decide(?![A-Za-z0-9_])\W+approve(?![A-Za-z0-9_])")              # decide approve
UNIQUE_GUARDED = frozenset({"crew_guard.py", "agent_watch.py", "decide.json", "claude-crew.local.json", "crewoff.py"})  # only claude-crew uses these
GENERIC_GUARDED = frozenset(RUNTIME_FILES) - UNIQUE_GUARDED  # update.py, permissions.json, mode.json, ... also names in other projects
GUARDED_NAMES = frozenset(RUNTIME_FILES | {"claude-crew.local.json"})
DECISION_FILES = frozenset({"decide.json", "decide.py", "claude-crew.local.json"})  # where standing approvals live
SWITCH_STATE = "crewoff*.json"  # the crew switch's state: crewoff.json and one crewoff-<session id>.json per session (generic names)


def is_guarded_name(name: str) -> bool:
    """True when a lower-cased last path part is a guarded file name: one of GUARDED_NAMES or a crew-switch state file."""
    return name in GUARDED_NAMES or fnmatch.fnmatchcase(name, SWITCH_STATE)


def glob_may_name_switch_state(last: str) -> bool:
    """True when a glob (the last path part) could match a crew-switch state file: its literal head, up to the first glob
    character, is a prefix of `crewoff` or starts with it. Fails closed (`cre*.json`, `crewoff-a*`, `*`)."""
    head = re.split(r"[*?\[]", last, maxsplit=1)[0]
    return "crewoff".startswith(head) or head.startswith("crewoff")
CONFIG_SPELLINGS = ("$claude_config_dir", "${claude_config_dir}", "$home/.claude", "${home}/.claude", "~/.claude")
SETTINGS_MARKS = (".claude/settings", "managed-settings")
READ_ONLY = {"cat", "less", "more", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "ag", "jq", "ls", "stat",
             "file", "diff", "cmp", "md5sum", "sha1sum", "sha256sum", "sha512sum", "b2sum", "bat", "batcat", "view",
             "test", "[", "[[", "readlink", "realpath", "basename", "dirname"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
HARMLESS_OUTPUTS = {"/dev/null", "/dev/stdout", "/dev/stderr", "-"}


class ParseError(Exception):
    """The command cannot be read reliably; the caller treats it as destroy."""


# ---------------------------------------------------------------- catalog

class Rule:
    __slots__ = ("cls", "words", "conds", "unless")

    def __init__(self, raw):
        self.cls = raw[0]
        self.words = raw[1].lower().split() if raw[1] else []
        conds = list(raw[2]) if len(raw) > 2 else []
        self.conds = [c for c in conds if not c.startswith("!")]  # any of these must hold
        self.unless = [c[1:] for c in conds if c.startswith("!")]  # none of these may hold


_CATALOG = None


def catalog():
    """(exact program -> entry, [(glob, entry)]), loaded once."""
    global _CATALOG
    if _CATALOG is None:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        exact, globs = {}, []
        for name, spec in data["clis"].items():
            entry = {"name": name, "rules": [Rule(r) for r in spec.get("rules", [])],
                     "unknown_verb": spec.get("unknown_verb", "unknown"), "sql_options": spec.get("sql_options"),
                     "value_flags": set(spec.get("value_flags", [])), "verb_at_start": spec.get("verb_at_start", False),
                     "resource": spec.get("unknown_verb", "unknown") == "change"}
            for prog in spec["programs"]:
                if any(ch in prog for ch in "*?["):
                    globs.append((prog, entry))
                else:
                    exact[prog] = entry
        _CATALOG = (exact, globs)
    return _CATALOG


def lookup(prog: str):
    exact, globs = catalog()
    if prog in exact:
        return exact[prog]
    for pattern, entry in globs:
        if fnmatch.fnmatchcase(prog, pattern):
            return entry
    return None


# ---------------------------------------------------------------- helpers

def worst(classes) -> str:
    result = "read"
    for cls in classes:
        if SEVERITY.get(cls, SEVERITY["destroy"]) > SEVERITY[result]:
            result = cls if cls in SEVERITY else "destroy"
    return result


def has_glob(text: str) -> bool:
    return any(ch in text for ch in "*?[")


def is_secret_path(path) -> bool:
    if not isinstance(path, str) or not path.strip():
        return False
    norm = path.strip().strip("'\"").replace("\\", "/").rstrip("/")
    if "/proc/" in norm and norm.endswith("environ"):
        return True
    parts = norm.split("/")
    name = parts[-1].lower()
    if has_glob(name):
        return secret_glob(name, [p.lower() for p in parts[:-1]])
    if name in (".env", ".envrc") or name.startswith(PRIVATE_KEY_PREFIXES) and not name.endswith(".pub"):
        return True
    if name.startswith(".env."):
        return name.rsplit(".", 1)[-1] not in SAFE_ENV_SUFFIXES
    if name.endswith(SECRET_EXTENSIONS) and not name.endswith(".pub"):
        return True
    if len(parts) > 1 and parts[-2] == ".ssh" and name not in SSH_PUBLIC and not name.endswith(".pub"):
        return True
    low = norm.lower()
    return any(low == s or low.endswith("/" + s) for s in SECRET_SUFFIXES)


def secret_glob(name: str, folders) -> bool:
    """A glob that can match a secret file: the shell's * never matches a leading dot."""
    if name.startswith("."):
        return any(fnmatch.fnmatchcase(probe, name) for probe in DOT_PROBES)
    in_secret_folder = bool(folders) and (folders[-1] in SECRET_DIRS or ".ssh" in folders or ".aws" in folders)
    if in_secret_folder:
        return True
    if SECRET_NAME_HINT.search(name.replace("*", "").replace("?", "")):
        return any(fnmatch.fnmatchcase(probe, name) for probe in PLAIN_PROBES + DOT_PROBES)
    return False


def path_candidates(token: str):
    """A token may carry a path after '@' or '=@' (curl -d @.env), after '=' (dd if=.env), or after ':' (scp, git show)."""
    yield token
    if token.startswith("@"):
        yield token[1:]
    for sep in ("=@", "=", ":"):
        if sep in token:
            yield token.split(sep, 1)[1]


def has_expansion(token: str) -> bool:
    return "$" in token or SUBST in token or "`" in token


def split_flags(args, value_flags=frozenset()):
    """(flag tokens, positional words) before a lone '--'; a value flag's next token is not positional."""
    flags, positional, i = [], [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if a.startswith("-") and len(a) > 1:
            flags.append(a)
            if a in value_flags and i + 1 < len(args):
                i += 1
        else:
            positional.append(a)
        i += 1
    return flags, positional


def flag_matches(pattern: str, token: str) -> bool:
    if not token.startswith("-") or len(token) < 2:
        return False
    if len(pattern) == 2 and pattern[0] == "-" and pattern[1] != "-":  # single letter: also grouped short flags
        if token.startswith("--"):
            return False
        letter = pattern[1]
        return token[1] == letter or (token[1:].isalpha() and letter in token[1:])
    name = token.split("=", 1)[0]
    return fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(token, pattern)


def option_values(args, names):
    """Values of the named options: '-X VAL', '-XVAL', '-X=VAL', '--name=VAL', '--name VAL', and a short option that
    ends a group ('-tAc VAL')."""
    values = []
    for i, a in enumerate(args):
        if a == "--":
            break
        nxt = args[i + 1] if i + 1 < len(args) else None
        for name in names:
            if a == name and nxt is not None:
                values.append(nxt)
            elif a.startswith(name + "="):
                values.append(a[len(name) + 1:])
            elif len(name) == 2 and name[1] != "-" and a.startswith("-") and not a.startswith("--") and len(a) > 2:
                # a short option inside a group: -XVAL, -qO-, -tAc VAL (the letters before it are flags)
                idx = a.find(name[1], 1)
                if idx == 1 or (idx > 1 and a[1:idx].isalpha()):
                    rest = a[idx + 1:]
                    if rest:
                        values.append(rest)
                    elif nxt is not None:
                        values.append(nxt)
    return values


def condition_holds(cond: str, after, args) -> bool:
    if cond == "nopos":
        return not after
    if cond == "pos2":
        return len(after) >= 2
    if cond.startswith("arg:"):
        return any(fnmatch.fnmatchcase(w.lower(), cond[4:].lower()) for w in after)
    if cond.startswith("opt:"):
        names, _, pattern = cond[4:].partition("=")
        return any(fnmatch.fnmatchcase(v.upper(), pattern.upper()) for v in option_values(args, names.split(",")))
    head = args[:args.index("--")] if "--" in args else args
    if cond.startswith("="):  # '=-l': this exact token, never a letter inside a word like -KILL
        return cond[1:] in head
    return any(flag_matches(cond, t) for t in head)


def phrase_at(words, positional, pos) -> bool:
    if pos + len(words) > len(positional):
        return False
    return all(fnmatch.fnmatchcase(positional[pos + k].lower(), w) for k, w in enumerate(words))


def rule_holds(rule: Rule, after, args) -> bool:
    if rule.conds and not any(condition_holds(c, after, args) for c in rule.conds):
        return False
    return not any(condition_holds(c, after, args) for c in rule.unless)


GLOB_TOKEN = re.compile(r"[*?\[]")


def glob_flags(entry):
    """The literal flags an entry's rules test (`--apply`, `-d`), computed once per entry."""
    if "glob_flags" not in entry:
        entry["glob_flags"] = sorted({c.lstrip("=") for r in entry["rules"] for c in r.conds + r.unless
                                      if c.lstrip("=").startswith("-") and not GLOB_TOKEN.search(c)})
    return entry["glob_flags"]


def match_rules(entry, args):
    """The rule class for a catalog program, as match_literal_rules, with globs resolved to the worst case.

    The shell expands an unquoted glob against file names, so `*pply` or `[-]-apply` becomes `--apply` when a
    file of that name exists. Each flag the rules test that a glob token can match is tried in its place, and the
    most severe result wins. O(G * F) extra matches for G glob tokens and F tested flags.
    """
    def severity(c):
        return SEVERITY.get(entry["unknown_verb"] if c is None else c, 1)

    cls, after = match_literal_rules(entry, args)
    for i, token in enumerate(args):
        if token == "--":
            break
        if not GLOB_TOKEN.search(token):
            continue
        # Fail closed: the literal head before the first wildcard decides. `--pr?`, `--pre?sh`, `--pr[=]sh`, and
        # `--pre*sh` can all expand to `--pre` or `--pre=...`, so a flag the head is a prefix of (or a head that
        # already spells `flag=`) counts as matched.
        head = re.split(r"[*?\[]", token, maxsplit=1)[0]
        name = token.split("=", 1)[0] if "=" in token else token  # `*=sh` or `--pr*=sh` can spell `--pre=sh`
        for flag in glob_flags(entry):
            if not (fnmatch.fnmatchcase(flag, token) or fnmatch.fnmatchcase(flag, name)
                    or (head.lstrip("-") and head.startswith("-")
                        and (flag.startswith(head) or head.startswith(flag + "=")))):
                continue
            alt, alt_after = match_literal_rules(entry, args[:i] + [flag] + args[i + 1:])
            if alt != "sql" and severity(alt) > severity(cls):
                cls, after = alt, alt_after
    return cls, after


def match_literal_rules(entry, args):
    """The rule class for a catalog program, or None when no rule applies.

    At the earliest position where a phrase matches, rules are tried longest phrase first, then rules with
    conditions before unconditional fallbacks, then the most severe; the first that holds wins. A CLI whose verb
    always comes first (verb_at_start) is matched at that position only.
    """
    _, positional = split_flags(args, entry["value_flags"])
    last = 0 if entry["verb_at_start"] else len(positional)
    for pos in range(0, last + 1):
        candidates = [r for r in entry["rules"]
                      if (r.words and phrase_at(r.words, positional, pos)) or (not r.words and pos == 0)]
        candidates.sort(key=lambda r: (-len(r.words), not (r.conds or r.unless), -SEVERITY.get(r.cls, 3)))
        for rule in candidates:
            after = positional[pos + len(rule.words):]
            if rule_holds(rule, after, args):
                return rule.cls, after
    return None, positional


def downgrade(cls: str, args) -> str:
    """--help, and a --dry-run that really is dry, turn change or destroy into read; secret never changes."""
    if cls not in ("change", "destroy"):
        return cls
    head = args[:args.index("--")] if "--" in args else args
    for t in head:
        if t == "--help":
            return "read"
        if t == "--dry-run" or t.startswith("--dry-run="):
            if t.partition("=")[2].lower() in DRY_RUN_VALUES:
                return "read"
    return cls


def classify_sql(text: str) -> str:
    if SQL_SHELL_ESCAPE.search(text) or SQL_DESTROY.search(text):
        return "destroy"
    if SQL_CHANGE.search(text):
        return "change"
    return "read"


def expand_braces(word: str):
    """Unquoted brace expansion: '-{delete,print}' -> ['-delete', '-print'], 'x{1..3}' -> ['x1', 'x2', 'x3'].
    A range it cannot expand marks the word as an expansion."""
    rng = re.search(r"\{(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(\.\.-?\d+)?\}", word)
    if rng and not re.search(r"\{([^{}]*,[^{}]*)\}", word[:rng.start()]):
        a, b = rng.group(1), rng.group(2)
        if a.lstrip("-").isdigit() and b.lstrip("-").isdigit():
            lo, hi = int(a), int(b)
            items = [str(v) for v in (range(lo, hi + 1) if lo <= hi else range(lo, hi - 1, -1))]
        elif a.isalpha() and b.isalpha():
            lo, hi = ord(a), ord(b)
            items = [chr(v) for v in (range(lo, hi + 1) if lo <= hi else range(lo, hi - 1, -1))]
        else:
            return [word + SUBST]
        if len(items) > 256:
            raise ParseError("brace expansion too large")
        out = []
        for item in items:
            out.extend(expand_braces(word[:rng.start()] + item + word[rng.end():]))
        return out
    if re.search(r"\{[^{}]*\.\.[^{}]*\}", word):
        return [word + SUBST]
    match = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    if not match:
        return [word]
    head, tail = word[:match.start()], word[match.end():]
    out = []
    for option in match.group(1).split(","):
        out.extend(expand_braces(head + option + tail))
        if len(out) > 256:
            raise ParseError("brace expansion too large")
    return out


def decode_ansi_c(body: str) -> str:
    """The value of $'...' (ANSI-C quoting)."""
    simple = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v",
              "\\": "\\", "'": "'", '"': '"', "?": "?"}
    out, i = [], 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 >= len(body):
            out.append(ch)
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in simple:
            out.append(simple[nxt])
            i += 2
        elif nxt == "x":
            m = re.match(r"[0-9a-fA-F]{1,2}", body[i + 2:])
            out.append(chr(int(m.group(0), 16)) if m else "x")
            i += 2 + (len(m.group(0)) if m else 0)
        elif nxt in "01234567":
            m = re.match(r"[0-7]{1,3}", body[i + 1:])
            out.append(chr(int(m.group(0), 8)))
            i += 1 + len(m.group(0))
        elif nxt in "uU":
            m = re.match(r"[0-9a-fA-F]{1,8}", body[i + 2:])
            out.append(chr(int(m.group(0), 16)) if m and int(m.group(0), 16) < 0x110000 else nxt)
            i += 2 + (len(m.group(0)) if m else 0)
        else:
            out.append("\\" + nxt)
            i += 2
    return "".join(out)


# ---------------------------------------------------------------- lexer

class Segment:
    __slots__ = ("words", "plain", "inputs", "outputs", "heredocs", "expanded_heredocs", "herestrings", "piped",
                 "writes_table")

    def __init__(self):
        self.words, self.inputs, self.outputs = [], [], []
        self.plain = []  # per word: written as bare letters, digits, "+", "=", "-" only (no quote, escape, expansion, brace)
        self.heredocs, self.expanded_heredocs, self.herestrings = [], [], []
        self.piped = False  # stdin comes from the previous command in a pipeline
        self.writes_table = False  # a word or expansion names a command table (aliases[x]=, ${commands[x]:=...}): destroy

    def empty(self) -> bool:
        return not (self.words or self.inputs or self.outputs or self.heredocs or self.herestrings)


def match_paren(text: str, i: int) -> int:
    """Index of the ')' closing the '(' at text[i], honouring quotes and nesting."""
    depth, n, j = 0, len(text), i
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "'":
            k = text.find("'", j + 1)
            if k < 0:
                raise ParseError("unterminated quote")
            j = k + 1
            continue
        if ch == '"':
            j = end_double_quote(text, j)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    raise ParseError("unbalanced parenthesis")


def end_double_quote(text: str, i: int) -> int:
    """Index after the '"' that closes the one at text[i]."""
    j, n = i + 1, len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "$" and text.startswith("$(", j):
            j = match_paren(text, j + 1) + 1
            continue
        if ch == "`":
            j = closing_backtick(text, j) + 1
            continue
        if ch == '"':
            return j + 1
        j += 1
    raise ParseError("unterminated quote")


def closing_backtick(text: str, i: int) -> int:
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == "`":
            return j
        j += 1
    raise ParseError("unterminated backtick")


def substitutions(body: str):
    """$(...), $((...)) contents, and `...` inside text the shell expands (a heredoc body, an arithmetic expression)."""
    found, j = [], 0
    while j < len(body):
        if body.startswith("$((", j):
            end = match_paren(body, j + 1)
            found.extend(substitutions(body[j + 3:end]))
            j = end + 1
            continue
        if body.startswith("$(", j):
            end = match_paren(body, j + 1)
            found.append(body[j + 2:end])
            j = end + 1
            continue
        if body[j] == "`":
            end = closing_backtick(body, j)
            found.append(body[j + 1:end])
            j = end + 1
            continue
        j += 1
    return found


class Lexer:
    """Splits a shell command into simple-command segments and the nested commands it runs."""

    def __init__(self, text: str):
        self.text, self.i = text, 0
        self.segs, self.nested, self.pending = [Segment()], [], []
        self.word, self.in_word, self.quoted, self.target = [], False, False, None
        self.word_plain = True
        self.heredoc_strip = False

    def new_segment(self):
        self.end_word()
        if not self.segs[-1].empty():
            self.segs.append(Segment())

    def end_word(self):
        if not self.in_word:
            return
        raw, quoted, target = "".join(self.word), self.quoted, self.target
        plain = self.word_plain and not quoted
        self.word, self.in_word, self.quoted, self.target = [], False, False, None
        self.word_plain = True
        words = expand_braces(raw)
        braced = words != [raw]  # brace expansion can build `${!n}` out of `{$,}{!n}`: the new words are checked
        restore = str.maketrans({v: k for k, v in QUOTED_BRACE.items()})
        words = [w.translate(restore) for w in words]
        seg = self.segs[-1]
        if any(TABLE_REF.search(w) or ((quoted or braced) and hazardous_expansion(w)) for w in words):
            seg.writes_table = True  # an unbraced, unquoted ${...} is checked where it is read, over its whole span
        if target == "in":
            seg.inputs.extend(words)
        elif target == "heredoc":
            self.pending.append((seg, words[0], self.heredoc_strip, quoted))
        elif target == "out":
            seg.outputs.extend(words)
        elif target == "herestring":
            seg.herestrings.extend(words)
            if any(SECRET_VAR.search(w) for w in words):
                seg.inputs.extend(words)  # a here-string of a secret variable reveals it
        elif target == "dup":
            pass
        elif not quoted and raw in ("{", "}"):
            self.new_segment()
        else:
            seg.words.extend(words)
            seg.plain.extend([plain and words == [raw]] * len(words))

    def add(self, s: str, quoted: bool = False, plain: bool = False):
        self.word_plain = self.word_plain and plain
        if quoted:
            s = s.translate(str.maketrans(QUOTED_BRACE))
        self.word.append(s)
        self.in_word = True

    def read_heredocs(self):
        text = self.text
        for seg, delim, strip, quoted in self.pending:
            lines = []
            while self.i < len(text):
                end = text.find("\n", self.i)
                line = text[self.i:] if end < 0 else text[self.i:end]
                self.i = len(text) if end < 0 else end + 1
                if (line.lstrip("\t") if strip else line) == delim:
                    break
                lines.append(line)
            body = "\n".join(lines)
            seg.heredocs.append(body)
            if not quoted:
                seg.writes_table = seg.writes_table or bool(TABLE_REF.search(body) or hazardous_expansion(body))
                seg.expanded_heredocs.append(body)
                self.nested.extend(substitutions(body))
        self.pending = []

    def redirect(self):
        text, i = self.text, self.i
        if self.in_word and "".join(self.word).isdigit() and not self.quoted:
            self.word, self.in_word, self.word_plain = [], False, True  # a file-descriptor number, not an argument
        self.end_word()
        for op, target, strip in (("<<<", "herestring", False), ("<<-", "heredoc", True), ("<<", "heredoc", False),
                                  ("<&", "dup", False), ("<>", "out", False), ("<", "in", False),
                                  (">>", "out", False), (">|", "out", False), (">&", "dup", False), (">", "out", False)):
            if text.startswith(op, i):
                self.i = i + len(op)
                self.target, self.heredoc_strip = target, strip
                if target == "dup" and not re.match(r"\s*[0-9-]", text[self.i:]):
                    self.target = "out"  # '>& file' writes to a file
                return

    def run(self):
        text, n = self.text, len(self.text)
        while self.i < n:
            ch = text[self.i]
            if ch == "#" and not self.in_word:
                end = text.find("\n", self.i)
                self.i = n if end < 0 else end
                continue
            if ch in " \t\r":
                self.end_word()
                self.i += 1
                continue
            if ch == "\n":
                self.new_segment()
                self.i += 1
                if self.pending:
                    self.read_heredocs()
                continue
            if ch == "\\":
                if self.i + 1 < n and text[self.i + 1] == "\n":
                    self.i += 2
                    continue
                if self.i + 1 < n:
                    self.add(text[self.i + 1], quoted=True)
                self.i += 2
                continue
            if ch == "$" and text.startswith("$'", self.i):
                end = self.i + 2
                while end < n and text[end] != "'":
                    end += 2 if text[end] == "\\" else 1
                if end >= n:
                    raise ParseError("unterminated quote")
                self.add(decode_ansi_c(text[self.i + 2:end]).replace("$", SQ_DOLLAR), quoted=True)
                self.quoted = True
                self.i = end + 1
                continue
            if ch == "'":
                end = text.find("'", self.i + 1)
                if end < 0:
                    raise ParseError("unterminated quote")
                self.add(text[self.i + 1:end].replace("$", SQ_DOLLAR), quoted=True)
                self.quoted = True
                self.i = end + 1
                continue
            if ch == '"':
                self.double_quote()
                continue
            if ch == "$" and text.startswith("$((", self.i):
                end = match_paren(text, self.i + 1)
                self.nested.extend(substitutions(text[self.i + 3:end]))
                self.add("0")
                self.i = end + 1
                continue
            if ch == "$" and text.startswith("$(", self.i):
                end = match_paren(text, self.i + 1)
                self.nested.append(text[self.i + 2:end])
                self.add(SUBST)
                self.i = end + 1
                continue
            if ch == "$" and text.startswith("${", self.i):
                end = text.find("}", self.i)
                if end < 0:
                    raise ParseError("unterminated parameter expansion")
                inner = text[self.i:end + 1]
                if TABLE_REF.search(inner) or hazardous_expansion(text, self.i, end + 1):
                    self.segs[-1].writes_table = True
                self.nested.extend(substitutions(inner))
                self.add(inner if ":" not in inner and "/" not in inner else SUBST)
                self.i = end + 1
                continue
            if ch == "`":
                end = closing_backtick(text, self.i)
                self.nested.append(text[self.i + 1:end])
                self.add(SUBST)
                self.i = end + 1
                continue
            if ch in "<>" and text.startswith("(", self.i + 1) and not self.in_word:
                end = match_paren(text, self.i + 1)
                self.nested.append(text[self.i + 2:end])
                self.add(PSUBST)
                self.i = end + 1
                continue
            if ch == "&":
                if text.startswith("&&", self.i):
                    self.new_segment()
                    self.i += 2
                elif text.startswith("&>", self.i):
                    self.end_word()
                    self.i += 3 if text.startswith("&>>", self.i) else 2
                    self.target = "out"
                else:
                    self.new_segment()
                    self.i += 1
                continue
            if ch in "|;()":
                op = text[self.i:self.i + 2]
                self.new_segment()
                self.i += 2 if op in ("||", "|&", ";;", ";&") else 1
                if ch == "|" and op != "||":
                    self.segs[-1].piped = True
                continue
            if ch in "<>":
                self.redirect()
                continue
            self.add(ch, plain=(ch.isascii() and ch.isalnum()) or ch in "+=-")
            self.i += 1
        self.end_word()
        return [s for s in self.segs if not s.empty()], self.nested

    def double_quote(self):
        text, j, n = self.text, self.i + 1, len(self.text)
        self.quoted, self.in_word = True, True
        while j < n:
            ch = text[j]
            if ch == "\\" and j + 1 < n and text[j + 1] in '$`"\\\n':
                if text[j + 1] != "\n":
                    self.add(text[j + 1], quoted=True)
                j += 2
                continue
            if ch == "$" and text.startswith("$((", j):
                end = match_paren(text, j + 1)
                self.nested.extend(substitutions(text[j + 3:end]))
                self.add("0")
                j = end + 1
                continue
            if ch == "$" and text.startswith("$(", j):
                end = match_paren(text, j + 1)
                self.nested.append(text[j + 2:end])
                self.add(SUBST)
                j = end + 1
                continue
            if ch == "`":
                end = closing_backtick(text, j)
                self.nested.append(text[j + 1:end])
                self.add(SUBST)
                j = end + 1
                continue
            if ch == '"':
                self.i = j + 1
                return
            self.add(ch, quoted=True)
            j += 1
        raise ParseError("unterminated quote")


# ---------------------------------------------------------------- Bash classification

_CURRENT_MODE = None  # set by run(); without it every request for a mode other than strict counts as loosening
_ENV = {}  # the hook's environment, set by run(): CLAUDE_CONFIG_DIR locates the settings it protects
_CWD = ""  # the tool call's working directory, set by run()
_CMD_REFERS = False  # the whole command being classified refers to the config or runtime (refers_to_guard)
_LOCK_BY_VARIABLE = False  # set while classifying: a write was locked only because a variable or glob may name the guard's files
_CMD_CHANGES_DIR = False  # the command being classified changes directory: relative script paths cannot be trusted
_LOCKED_FILES = []  # set while classifying: claude-crew files a locked write or edit names (for the deny reason)
_HARD_LIMIT = []  # set while classifying: what a delete would remove that no mode or setting allows (.git, home, /, ...)
_UNRESOLVED = []  # set while classifying: deletes whose target cannot be known before the command runs
_ASK_DELETE = []  # set while classifying: deletes outside the project and its additional directories (asked in every mode)
_MKDIRS = []  # set while classifying: folders an earlier literal mkdir in the top-level list creates
_INSIDE_DELETES = []  # set while classifying: delete operands judged inside the project (asked when _MAY_RELINK)
_MAY_RELINK = False  # set while classifying: a segment other than a delete may create, move, or relink paths (H5)
_DELETES_SEEN = 0  # delete programs checked so far in this command: tells a delete segment from any other
_RELINK_BEFORE = False  # H5: a segment earlier in the top-level list may create or relink paths
_CMD_MENTIONS_CDPATH = False  # the command names CDPATH or may set variables out of sight (see classify_bash)
SETS_VARS = re.compile(r"(^|[\s;&|(`{])(readonly|set|\.|alias|enable|builtin)(\s|$)|(?<![A-Za-z_\"'\\])[A-Za-z_]+[\"'\\][A-Za-z_\"'\\]*=")  # O(n)
_CMD_REPEATS = False  # the command has a loop or a function, so list order is not run order
REPEATS = re.compile(r"(^|[\s;&|(`{])(for|while|until|select|function)(\s|$)|\(\)\s*\{")
_SEG_CWD = None  # the folder the current segment runs in, tracked through literal cd/pushd; None when unknown
# Programs that make links or move paths over others (H5): a later delete through such a path may land elsewhere.
# Redirects create regular files; interpreters and scripts could delete the target themselves, so they are not counted.
LINKERS = frozenset({"ln", "link", "mv", "cp", "rsync", "install", "rename", "tar", "bsdtar", "unzip", "7z", "7za",
                     "cpio", "pax", "ditto", "busybox", "toybox", "patch", "rclone", "unrar", "ar", "dpkg-deb"})
GIT_WRITES_TREE = frozenset({"checkout", "switch", "restore", "reset", "stash", "pull", "merge", "rebase", "clone",
                             "worktree", "apply", "am", "cherry-pick", "revert", "mv", "submodule", "read-tree"})
CD_WORDS = frozenset({"cd", "pushd", "popd"})
_DELETE_PATHS = None  # per command: (allowed roots, protected folders, secret folders), read once (delete_paths)


def is_interpreter(name: str) -> bool:
    """A program name that runs code: python, python3, python3.12, pypy3, node, deno, perl, ruby, php, lua."""
    return name in INTERPRETERS or INTERPRETER_NAME.match(name) is not None


def script_index(args) -> int:
    """Index of the script an interpreter runs (after flags like -I or -u), or -1 for -c, -m, or anything else."""
    for index, arg in enumerate(args):
        if PY_FLAGS.match(arg):
            continue
        return -1 if arg.startswith("-") else index
    return -1


def installed_runtime_dirs() -> set:
    """The runtime folders of an install: <config>/claude-crew and <project>/.claude/claude-crew."""
    home = _ENV.get("HOME") or os.path.expanduser("~")
    config = _ENV.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
    dirs = {os.path.join(os.path.expanduser(config), "claude-crew")}
    if _ENV.get("CLAUDE_PROJECT_DIR"):
        dirs.add(os.path.join(_ENV["CLAUDE_PROJECT_DIR"], ".claude", "claude-crew"))
    return {os.path.realpath(d) for d in dirs}


def trusted_runtime_dirs() -> set:
    """Where claude-crew's runtime really lives: next to this guard, <config>/claude-crew, <project>/.claude/claude-crew."""
    return installed_runtime_dirs() | {os.path.dirname(os.path.realpath(__file__))}


def own_tool(token: str) -> bool:
    """True when a claude-crew tool name means the real runtime, not a same-named file elsewhere (CWE-427):
    a bare `ccrew` found on PATH, the file PATH would run for `ccrew`, or a script inside a trusted runtime folder."""
    if has_expansion(token):
        return False
    name = os.path.basename(token).lower()
    if name == "ccrew":
        if "/" not in token:
            return True
        found = shutil.which("ccrew", path=_ENV.get("PATH") or os.environ.get("PATH"))
        return bool(found) and os.path.realpath(os.path.expanduser(token)) == os.path.realpath(found)
    if name not in RUNTIME_SCRIPTS:
        return False
    path = os.path.expanduser(token)
    if not os.path.isabs(path):
        if _CMD_CHANGES_DIR:
            return False
        path = os.path.join(_CWD or os.getcwd(), path)
    return os.path.dirname(os.path.realpath(path)) in trusted_runtime_dirs()


def classify_bash(command, depth: int = 0) -> str:
    if not isinstance(command, str):
        return "destroy"
    if depth == 0:
        reset_delete_state()
    if depth > MAX_DEPTH or len(command) > MAX_COMMAND_CHARS:
        return unreadable(command)
    if not command.strip():
        return "unknown"
    command = command.replace(SQ_DOLLAR, "$")  # a string handed to sh -c, eval, or ssh is expanded there
    global _CMD_CHANGES_DIR, _CMD_REFERS, _CMD_REPEATS, _CMD_MENTIONS_CDPATH
    if depth == 0:
        _CMD_REPEATS = bool(REPEATS.search(command)) or delete_runs_concurrently(command)
        # CDPATH can send `cd name` elsewhere; it may be set out of sight (export CDP""ATH=/, source, set -a, readonly,
        # `.`), so any construct that can set a variable counts, not only the literal name
        _CMD_MENTIONS_CDPATH = "CDPATH" in command or bool(REASSIGNS.search(command) or SETS_VARS.search(command))
        _CMD_CHANGES_DIR = bool(CHANGES_DIR.search(command))
        _CMD_REFERS = refers_to_guard([command.lower()])
    if DELETE_GROUP.search(command):
        _UNRESOLVED.append("a glob group crew-guard cannot read")  # `rm -rf @(.git)`, zsh `.gi(t)`: the lexer splits them
    try:
        segments, nested = Lexer(command).run()
        variables, raw_values, classes = {}, [], []
        stable = not REASSIGNS.search(command)  # for, read, printf -v, export...: a value can change out of sight
        upstream = []
        global _SEG_CWD
        if depth == 0:
            _SEG_CWD = posixpath.normpath(_CWD or os.getcwd())
        start_cwd = _SEG_CWD
        for seg in segments:
            track_cd(seg.words)
            if depth == 0 and not _CMD_REPEATS:
                track_mkdir(seg.words)
            if seg.writes_table:
                classes.append("destroy")
            if seg.words and all(re.match(r"^[A-Za-z_][A-Za-z0-9_]*\+?=", w) for w in seg.words):
                remember(seg.words, variables, raw_values)
                classes.append(assignment_class(seg.words, depth))
                continue
            seg.words = [resolve(w, variables, stable) for w in seg.words]
            seg.inputs = [resolve(w, variables, stable) for w in seg.inputs]
            seg.outputs = [resolve(w, variables, stable) for w in seg.outputs]
            classes.append(classify_segment(seg, depth))
            if feeds_reader(seg.words) and SECRETISH.search(" ".join(upstream)):
                classes.append("secret")  # names chosen upstream and read by xargs or while-read: assume a secret
            upstream.extend(seg.words)
        for inner in nested:  # classified after the list, so the folder at their position is not known once it moved
            if _SEG_CWD != start_cwd:
                _SEG_CWD = None
            before = _SEG_CWD
            classes.append(classify_bash(inner, depth + 1))
            if _SEG_CWD != before:
                _SEG_CWD = None
        if ("((" in command or "$[" in command) and any("$(" in v or "`" in v for v in raw_values):
            classes.append("destroy")  # arithmetic evaluates a stored $(...)
    except (ParseError, ValueError, RecursionError):
        classes = [unreadable(command)]
    if depth == 0:
        settle_deletes()
    return worst(classes)


def unreadable(command: str) -> str:
    """A command the guard cannot read is destroy; one that may run a delete program is also asked about (fail closed)."""
    if DELETE_WORD.search(command):
        _UNRESOLVED.append("a command crew-guard cannot parse")
    return "destroy"


def remember(words, variables: dict, raw_values: list) -> None:
    for w in words:
        name, _, value = w.partition("=")
        appended = name.endswith("+")
        name = name.rstrip("+")
        raw_values.append(value.replace(SQ_DOLLAR, "$"))
        variables[name] = None if appended or has_expansion(value) or name in variables else value


def assignment_class(words, depth: int) -> str:
    """VAR=value alone: a risky name (GIT_SSH_COMMAND, PAGER, LD_PRELOAD...) is unknown, or what its value runs."""
    classes = []
    for w in words:
        m = EXEC_ASSIGNMENT.match(w)
        if m:
            classes += ["unknown", classify_bash(m.group(2).replace(SQ_DOLLAR, "$"), depth + 1)]
        elif RISKY_ASSIGNMENT.match(w):
            classes.append("unknown")
        elif TABLE_ASSIGNED.match(w):
            classes.append("destroy")  # aliases=(cat rm): the values are in the words that follow
    return worst(classes)


def resolve(word: str, variables: dict, stable: bool = True) -> str:
    """Substitute variables set earlier in the same command, and the harmless well-known ones; leave the rest.
    Nothing is resolved when the command can reassign variables in other ways (stable is False)."""
    if not stable:
        return word

    def sub(m):
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name] if variables[name] is not None else m.group(0)
        if name in SAFE_VARS:
            return f"{SAFE_VAR_VALUE}.{name}."  # which variable stays readable: $HOME is resolved for deletes, and shown
        return m.group(0)
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", sub, word)


def feeds_reader(words) -> bool:
    """xargs <reader> or `while read`: the names come from upstream, out of sight."""
    names = [os.path.basename(w).lower() for w in words]
    if names[:1] == ["xargs"]:
        return any(n in READERS for n in names[1:])
    return names[:2] == ["while", "read"] or names[:1] == ["read"]


def classify_segment(seg: Segment, depth: int) -> str:
    inputs_cls = "secret" if any(is_secret_path(t) or SECRET_VAR.search(t) for t in seg.inputs) else "read"
    heredoc_cls = "secret" if any(SECRET_VAR.search(b) for b in seg.expanded_heredocs) else "read"
    # Writing a file through a redirect is never auto-allowed: Claude Code's own write checks decide it.
    outputs_cls = "unknown" if any(t not in HARMLESS_OUTPUTS for t in seg.outputs) else "read"
    prefix = seg.words[:len(seg.words) - len(drop_assignments(seg.words))]
    risky = assignment_class(prefix, depth) if prefix else "read"
    global _MAY_RELINK, _RELINK_BEFORE
    deletes_before = _DELETES_SEEN
    cls = worst([inputs_cls, heredoc_cls, outputs_cls, risky, tamper_class(seg), classify_words(seg.words, seg, depth)])
    if cls != "read" and _DELETES_SEEN == deletes_before and not cannot_relink(seg.words):
        # it may create or relink a path a later delete names (ln -s ~ h && rm -rf h/*). In the top-level list order is
        # known, so only deletes after it are affected; inside $(...) or sh -c the order is not, so all are (settle).
        if depth == 0 and not _CMD_REPEATS:
            _RELINK_BEFORE = True
        else:
            _MAY_RELINK = True
    return cls


def cannot_relink(words) -> bool:
    """True unless the segment runs a program that makes links or moves paths over others (LINKERS), anywhere in its
    words so wrappers count (`sudo ln`, `timeout 5 mv`). An interpreter or unknown script is not counted: it could delete
    the target itself, so H5 adds nothing against it, and counting it made every `node -e ...; rm x` ask.
    O(len(words))."""
    rest = drop_assignments(words)
    for i, word in enumerate(rest):
        if i == 0 and (has_expansion(word) or SUBST in word or PSUBST in word):
            return False  # `$X h ~`: the program is unknown, so it may be ln
        name = os.path.basename(word).lower()
        if name.startswith("g") and name[1:] in LINKERS:
            name = name[1:]  # GNU coreutils names on macOS/BSD: gln, gmv, gcp, gtar
        if name == "git":  # only subcommands that write the work tree can make links (checkout of a symlink, ...)
            verb = next((w for w in rest[i + 1:] if not w.startswith("-")), "")
            if verb in GIT_WRITES_TREE:
                return False
        elif name in LINKERS:
            return False
    return True


def cwd_reaches_guard() -> bool:
    """True when the call's working folder, as a real path, is a claude-crew runtime folder, inside one, the folder that
    holds one, a folder named `.claude`, or the folder that holds the claude-crew.local.json the mode lookup (find_local)
    would pick. A folder that merely has `claude-crew` in its name, such as a checkout of the repository, is not it.
    O(number of runtime folders + depth)."""
    here = os.path.realpath(_CWD or os.getcwd())
    if any(here == folder or here.startswith(folder + os.sep) or os.path.dirname(folder) == here
           for folder in installed_runtime_dirs()):  # not the checkout this guard runs from: its parent is a source folder
        return True
    found = find_local({}, here)  # the claude-crew.local.json the mode lookup would pick from here
    return os.path.basename(here) == ".claude" or (found is not None and os.path.dirname(found) == here)


def may_reach_guard(text: str) -> bool:
    """True when a write target with a glob, an expansion, or a variable could name a file of the runtime folder, the
    local file claude-crew.local.json, or decide.json: its last part could be such a name and its folder part could be
    the guard's (an expansion, a glob that can match `.claude` or `claude-crew`, or those names), or it is bare and the working folder is the guard's.
    `text` is lower-cased. A literal path is not judged here. Fail closed. O(len(text) * len(GUARDED_NAMES))."""
    if not (has_glob(text) or has_expansion(text)):
        return False
    head, _, last = text.rpartition("/")
    if has_expansion(last):
        named = True
    elif has_glob(last):
        named = any(fnmatch.fnmatchcase(name, last) for name in GUARDED_NAMES) or glob_may_name_switch_state(last)
    else:
        named = is_guarded_name(last)
    if not named:
        return False
    if not head:
        return cwd_reaches_guard() or _CMD_CHANGES_DIR  # after cd or pushd the folder cannot be known
    if has_expansion(head) or any(part in (".claude", "claude-crew") for part in head.split("/")):
        return True
    return any(has_glob(part) and any(fnmatch.fnmatchcase(folder, part) for folder in (".claude", "claude-crew"))
               for part in head.split("/"))


def names_guard_under_config(text: str) -> bool:
    """True when a lower-cased write target names the config folder by variable or by ~ and also the claude-crew folder
    (an exact `claude-crew` path part) or a runtime file name: `$CLAUDE_CONFIG_DIR/claude-crew/x`, `$HOME/.claude/crew_guard.py`.
    `~/.claude/backups/claude-crew-<stamp>` is neither."""
    return any(spelling in text for spelling in CONFIG_SPELLINGS) and (
        CREW_COMPONENT.search(text) is not None or text.rpartition("/")[2] in RUNTIME_FILES
        or fnmatch.fnmatchcase(text.rpartition("/")[2], SWITCH_STATE))


def names_runtime_folder(text: str) -> bool:
    """True when a lower-cased word has the project runtime folder (`.claude/claude-crew`) as exact path parts, or names
    the local file claude-crew.local.json."""
    return RUNTIME_FOLDER.search(text) is not None or "claude-crew.local" in text


def resolves_into_guard(word: str) -> bool:
    """True when a literal path word, resolved against the call's folder and through links, lies in a trusted runtime
    folder (which holds decide.json) or is a claude-crew.local.json. A word with a glob or an expansion, or a relative one
    after a directory change, cannot be resolved here and is judged by its text."""
    if has_glob(word) or has_expansion(word) or not (("/" in word) or word.startswith((".", "~"))):
        return False
    path = os.path.expanduser(word)
    if not os.path.isabs(path):
        if _CMD_CHANGES_DIR:
            return False
        path = os.path.join(_CWD or os.getcwd(), path)
    real = os.path.realpath(path)
    return os.path.basename(real).lower() == "claude-crew.local.json" or any(
        real == folder or real.startswith(folder + os.sep) for folder in trusted_runtime_dirs())


UNIQUE_SUFFIX = re.compile("(" + "|".join(re.escape(name) for name in sorted(UNIQUE_GUARDED)) + ")$")
# crewoff-<session id>.json is generic like mode.json: a state file only inside the runtime folders (or after a `cd`)
GENERIC_SUFFIX = re.compile("(" + "|".join([re.escape(name) for name in sorted(GENERIC_GUARDED)] + [r"crewoff-[^/]*\.json"]) + ")$")


def names_guarded_file(text: str, changes_dir: bool = False) -> bool:
    """True when a lower-cased operand ends with the name of a guarded file, whatever comes before it: a folder, `=`
    (`of=decide.json`), an option letter (`-tdecide.json`), or anything else. A name only claude-crew uses (decide.json,
    claude-crew.local.json, crew_guard.py, agent_watch.py) always counts. A generic name (update.py, mode.json,
    permissions.json, ...) counts only where it can be claude-crew's: a path with a `claude-crew` part or a config-folder
    reference, or a bare or relative name in a command that changes directory, where the folder cannot be known.
    `black app/update.py` is not it. O(len(text))."""
    if UNIQUE_SUFFIX.search(text):
        return True
    if GENERIC_SUFFIX.search(text) is None:
        return False
    return names_runtime_folder(text) or names_guard_under_config(text) or (
        changes_dir and not text.startswith(("/", "~")))


def refers_to_guard(texts) -> bool:
    """True when the lower-cased words of a command refer to claude-crew's config or runtime: `.claude`, `claude-crew`,
    CLAUDE_CONFIG_DIR, a name only claude-crew uses, or `decide` in a path-like word. An unresolved variable or glob as a
    target is locked only then; without it (`rm $f`, `kill $pid`, `for f in *.log; do rm "$f"; done`) the command keeps
    its normal class, because the guard cannot be stronger than code the user lets run."""
    return any(".claude" in t or "claude-crew" in t or "claude_config_dir" in t or any(name in t for name in UNIQUE_GUARDED)
               or ("decide" in t and ("/" in t or "." in t)) for t in texts)


def visible_guarded_last(text: str) -> bool:
    """True when the last path part of a lower-cased word is written out (no glob, no expansion) and is a guarded name."""
    last = text.rpartition("/")[2]
    return is_guarded_name(last) and not (has_glob(last) or has_expansion(last))


def bare_unresolved(text: str) -> bool:
    """A word with no folder part and a glob or expansion in it: `$f`, `*.log`, `"$f"`."""
    return "/" not in text and (has_glob(text) or has_expansion(text))


def tamper_class(seg: Segment) -> str:
    """Writing the mode, the guard, or settings from Bash. Read-only programs may look at them. A write to the runtime
    folder or to claude-crew.local.json is locked, denied in every mode: Claude changes them only through `ccrew mode`,
    `ccrew decide`, and `ccrew update`, which are commands with their own classes."""
    words = drop_assignments(seg.words)
    prog = os.path.basename(words[0]).lower() if words else ""
    token = words[0] if words else ""
    at = script_index(words[1:]) if is_interpreter(prog) else -1
    if at >= 0 and os.path.basename(words[1 + at]).lower() in RUNTIME_TOOLS:
        token = words[1 + at]
        prog = os.path.basename(token).lower()
    if prog in RUNTIME_TOOLS and not own_tool(token):
        prog = "untrusted-" + prog  # a same-named file elsewhere: arbitrary code, checked like any program
    candidates = with_option_values(seg.words + seg.outputs)
    texts = [posixpath.normpath(w.replace("\\", "/")).lower() if "/" in w else w.lower() for w in candidates]
    git_read = prog == "git" and bool(set(split_flags(words[1:], {"-C", "-c"})[1][:1]) & (GIT_READERS | {"status", "ls-files"})
                                      ) and not git_writes_output(words[1:])
    writes = bool(seg.outputs) or (prog not in READ_ONLY and not git_read and prog not in ECHOS)
    if not writes or prog in RUNTIME_TOOLS:
        return "read"  # claude-crew's own tools: their subcommands are classified by the catalog
    operands = words[1:]  # not the program, and not the script an interpreter runs
    if at >= 0:
        operands = operands[:at] + operands[at + 1:]
    named = [posixpath.normpath(w.replace("\\", "/")).lower() if "/" in w else w.lower()
             for w in with_option_values(operands + seg.outputs)]
    global _LOCK_BY_VARIABLE
    here = cwd_reaches_guard()
    literal = (any(names_runtime_folder(t) for t in texts) or any(names_guard_under_config(t) for t in texts)
               or any(resolves_into_guard(w) for w in candidates)
               or any(names_guarded_file(t, _CMD_CHANGES_DIR or here) for t in named))
    # an unresolved target: with a guarded name in plain sight, or bare in the guard's own folder, always; otherwise only
    # when the command also names the config or runtime (`rm $f` and `kill $pid` keep their class, even in yolo)
    opaque = not literal and (
        any(visible_guarded_last(t) and may_reach_guard(t) for t in texts)
        or (here and any(bare_unresolved(t) for t in texts))
        or ((_CMD_REFERS or refers_to_guard(texts)) and any(may_reach_guard(t) for t in texts)))
    if opaque:
        _LOCK_BY_VARIABLE = True
    if literal:
        _LOCKED_FILES.extend(t for t in texts if names_runtime_folder(t) or names_guard_under_config(t)
                             or is_guarded_name(t.rpartition("/")[2]))
    if literal or opaque:
        return "locked"
    if prog in ("ln", "cp", "mv", "rsync") and any(t.rstrip("/").endswith(".claude") for t in texts[1:]):
        return "change"  # a link or copy of the whole config folder sidesteps path checks
    if any("$claude_config_dir" in t or "${claude_config_dir}" in t for t in texts):
        return "change"
    if any(mark in t for t in texts for mark in SETTINGS_MARKS):
        return "change"
    return "read"


def with_option_values(words) -> list:
    """The words plus every path an option or assignment can carry, with no cap that could drop the real target:
    each part between `=`, `,`, and `:` (`of=X`, `--out=a=X`, `x,X`, `host:X`), and in a short-option cluster the
    text from its first `.`, `/`, or `~` plus the text after the option letter (`-tX`, `-vt.claude/...`). Later path
    parts are still found, because the runtime-folder checks also anchor on `/`. O(L) extra text per word of length L."""
    out = list(words)
    for w in words:
        if not isinstance(w, str):
            continue
        parts = re.split(r"[=,:]", w)
        if len(parts) > 1:
            out.extend(p for p in parts if p)
            if "=" in w:
                out.append(w.split("=", 1)[1])  # a path that itself holds `,` or `:`
            seps = [i for i, c in enumerate(w) if c in "=,:"]
            out.extend((w[seps[0] + 1:], w[seps[-1] + 1:]))  # the whole rest after the first and the last separator
        if w.startswith("-") and not w.startswith("--") and len(w) > 2:
            out.append(w[2:])
            start = next((i for i in range(2, len(w)) if w[i] in "./~"), None)
            if start is not None:
                out.append(w[start:])
    return out


def drop_assignments(words):
    i = 0
    while i < len(words) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*\+?=", words[i]):
        i += 1
    return words[i:]


def skip_options(args, value_opts):
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return args[i + 1:]
        if not a.startswith("-") or a == "-":
            break
        if a in value_opts:
            i += 2
            continue
        i += 1  # a flag, or a value attached to it: -oL, -n10, --user=x
    return args[i:]


def mode_request_class(key: str, args, via_xargs: bool):
    """`ccrew mode X` and `install.py --permissions X`: tightening is fine, loosening is the model raising itself."""
    if key in ("ccrew", "ccrew.py"):
        if args[:1] and args[0].startswith("-") and args[0] not in ("--help", "-h", "--version") and "mode" in args:
            args = args[args.index("mode"):]  # `ccrew -- mode yolo`, `ccrew --foo mode yolo`: an option hides the verb
        if "mode" not in args[:1] and not (via_xargs and not args):
            return None
        rest = args[1:]
        literal = [a for a in rest if a in MODES]
        if via_xargs or any(has_expansion(a) for a in rest) or (not literal and any(not a.startswith("-") for a in rest)):
            return "secret"
        wanted = literal[-1] if literal else None
    elif key == "install.py":
        values = option_values(args, ["--permissions"])
        if not values and not any(a.startswith("--permissions") for a in args):
            return None
        wanted = values[-1] if values else None
        if via_xargs or wanted not in MODES:
            return "secret"
    else:
        return None
    if wanted is None:
        return "read"
    current = _CURRENT_MODE if _CURRENT_MODE in MODES else DEFAULT_MODE
    return "secret" if MODE_RANK[wanted] > MODE_RANK[current] else "read"


def decide_request_class(key: str, args, via_xargs: bool):
    """`ccrew decide approve ...` (also `decide.py approve ...`) adds a standing approval: locked, denied in every mode,
    so only the user can run it (`! ccrew decide approve ...`). `auto` is secret: denied in strict and ask, allowed in yolo. Only a
    literal read verb, or no verb with read-only options, is read; a glob, a variable, an xargs feed, or an unknown word
    could be `approve` and is locked. None when the call is not decide."""
    if key in ("ccrew", "ccrew.py"):
        if via_xargs and not args:
            return "locked"  # `... | xargs ccrew`: the words come from upstream and may be `decide approve ...`
        if args and (has_expansion(args[0]) or has_glob(args[0])):
            return "locked"  # `ccrew $X approve ...` may be `ccrew decide approve ...`
        if args[:1] != ["decide"]:
            return None
        rest = args[1:]
    elif key == "decide.py":
        rest = args
    else:
        return None
    if via_xargs:
        return "locked"
    if rest[:1] == ["auto"]:
        return "secret"  # switches the decision mode to auto, as a looser `ccrew mode` raises the mode: not for Claude
    if rest[:1] and rest[0] in DECIDE_READ_VERBS:
        return "read"
    return "read" if all(a in DECIDE_READ_OPTIONS for a in rest) else "locked"


# crewoff.py verbs that change no state: `hook` writes nothing, `gate` only O_EXCL markers (one per tool call). `prompt` is
# not here: it writes the session switch, so only Claude Code may run it, as a hook; run by hand with a made-up input it
# could switch the crew on, and it is locked like `on`.
CREWOFF_INFO_VERBS = {"status", "hook", "gate"}
CREWOFF_INFO_FLAGS = {"--json", "--help", "-h"}
CREWOFF_OFF_FLAGS = CREWOFF_INFO_FLAGS | {"--local", "--session"}
CREWOFF_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


PREFS_VERBS = {"profile", "delegate", "delete"}
PREFS_READ_WORDS = {"--json", "-h", "--help"}
PREFS_SCOPES = {"--local", "--global"}


def prefs_request_class(key: str, args, via_xargs: bool):
    """`ccrew profile|delegate|delete` and `prefs.py profile|delegate|delete`: read only when every word after the verb
    is --json, -h, --help, or one lone --local/--global (prefs.py then only prints, or stops with a usage error before
    any write); anything else is change: a value, a value after `--`, `--global=VALUE`, a variable, an option before
    the verb, an xargs feed. None when the call is not one of these. O(len(args))."""
    if key not in ("ccrew", "ccrew.py", "prefs.py") or not args:
        return None
    verb_at = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
    if verb_at is None or args[verb_at] not in PREFS_VERBS:
        return None
    rest = args[verb_at + 1:]
    read = (verb_at == 0 and not via_xargs and sum(a in PREFS_SCOPES for a in rest) <= 1
            and all(a in PREFS_READ_WORDS or a in PREFS_SCOPES for a in rest))
    return "read" if read else "change"


def crewoff_request_class(key: str, args, via_xargs: bool):
    """The crew switch (`ccrew off|on`, crewoff.py). Turning the crew off only reduces what Claude does, so `off --session ID`
    and `off --local` are read. `on` (any scope) and any `--global` change what Claude may do or what every project sees:
    locked, only the user's (`! ccrew on ...`; the session's own words "ccrew on" are the user's prompt, not a command), and
    so is a direct `crewoff.py prompt` (see CREWOFF_INFO_VERBS). Only
    literal flags and one literal session id are read; a glob, a variable, an xargs feed, or an unknown word is locked. None
    when the call is not the crew switch."""
    script = key == "crewoff.py"
    if not script and not (key in ("ccrew", "ccrew.py") and args[:1] in (["off"], ["on"])):
        return None
    if via_xargs:
        return "locked"
    verb, rest = (args[0] if args else None), args[1:]
    if script and (verb is None or verb in CREWOFF_INFO_VERBS or verb in CREWOFF_INFO_FLAGS):
        info_args = rest if verb in CREWOFF_INFO_VERBS else args
        return "read" if all(a in CREWOFF_INFO_FLAGS for a in info_args) else "locked"
    if verb != "off" or any(has_expansion(a) or has_glob(a) for a in rest):
        return "locked"
    sessions = {rest[i + 1] for i, a in enumerate(rest[:-1]) if a == "--session"}
    unknown = [a for a in rest if a not in CREWOFF_OFF_FLAGS and a not in sessions]
    return "read" if not unknown and all(CREWOFF_SESSION_ID.match(v) for v in sessions) else "locked"


def segment_command_words(seg: Segment):
    """The words of a segment from its program word on: after leading assignments and keywords, as classify_words
    strips them. A command that is not exactly this list was reached through a wrapper or an exec option.
    O(len(seg.words))."""
    words = drop_assignments(seg.words)
    while words and words[0] in KEYWORDS:
        words = words[1:]
    return words


def classify_words(words, seg: Segment, depth: int, floor: str = "read", via_xargs: bool = False) -> str:
    if depth > MAX_DEPTH:
        raise ParseError("too deep")
    words = drop_assignments(words)
    while words and words[0] in KEYWORDS:
        words = words[1:]
    if not words:
        return floor
    if words[0] in HEADERS or words[0].endswith("()"):
        return floor
    defined = definition_class(words, depth)
    if defined is not None:
        floor = worst([floor, defined])  # a rebinding never hides the program's own class (eval payload, secrets)
    prog_token, args = words[0], words[1:]
    if has_expansion(prog_token):
        # `$P decide approve x`: maybe ccrew; `$X -rf ~`, `$(printf rm) -rf ~`: maybe rm (hard limits; outside asks)
        return worst(["locked" if {"decide", "approve"} <= set(args) else "destroy",
                      delete_limit_class("rm", args, via_xargs, maybe=True)])
    prog = os.path.basename(prog_token) or prog_token
    key = prog.lower()
    at = script_index(args) if is_interpreter(key) else -1
    if key == "deno" and args[:1] == ["eval"]:
        at = -1  # `deno eval CODE`: the next word is code, not a script
    if at >= 0 and os.path.basename(args[at]).lower() in SCRIPT_NAMES:
        prog_token, key, args = args[at], os.path.basename(args[at]).lower(), args[at + 1:]
    requests = [r for r in (mode_request_class(key, args, via_xargs), decide_request_class(key, args, via_xargs),
                            crewoff_request_class(key, args, via_xargs), prefs_request_class(key, args, via_xargs))
                if r is not None]
    requested = worst(requests) if requests else None
    if requested is not None and (requested != "read" or own_tool(prog_token)):
        return worst([floor, requested])
    if key in RUNTIME_TOOLS and not own_tool(prog_token):
        return worst([floor, "unknown"])  # a same-named file elsewhere runs arbitrary code (CWE-427)

    # wrappers run the command that follows them
    if key == "env":
        return classify_env(args, seg, depth, floor, via_xargs)
    if key == "command" and any(a in ("-v", "-V") for a in args[:2]):
        return worst([floor, "read"])
    if key == "command":
        return classify_words(skip_options(args, set()), seg, depth, floor, via_xargs)
    if key == "watch":
        rest = skip_options(args, {"-n", "--interval", "-q", "--equexit"})
        if any(a in ("-x", "--exec") for a in args[:len(args) - len(rest)]):
            return classify_words(rest, seg, depth, floor, via_xargs)
        return worst([floor, classify_bash(" ".join(shlex.quote(r) for r in rest), depth + 1)]) if rest else floor
    if key == "trap":
        if args and args[0] not in ("-p", "-l") and not args[0].startswith("-"):
            return worst([floor, classify_bash(args[0], depth + 1)])
        return floor
    if key in ("script", "flock") and option_values(args, ["-c", "--command"]):
        return worst([floor, "unknown"] + [classify_bash(c, depth + 1) for c in option_values(args, ["-c", "--command"])])
    if key == "parallel":
        return classify_parallel(args, seg, depth, floor)
    launched = launcher_command(key, args)
    if launched is not None:
        command, nested_cmd = launched
        classes = [floor, "unknown"] + ([classify_bash(nested_cmd, depth + 1)] if nested_cmd else [])
        if command:
            classes.append(classify_words(command, seg, depth + 1, via_xargs=via_xargs))
        return worst(classes)
    if key in WRAPPERS:
        value_opts, skip = WRAPPERS[key]
        rest = skip_options(args, value_opts)
        options = args[:len(args) - len(rest)]
        # `sudo -iu root rm x`: a cluster that ends in an option taking a value also takes the next word; judge both
        # readings and keep the worse, so the extra reading can only tighten
        readings = [rest] + ([rest[1:]] if options and clustered_value(options[-1], value_opts) and rest else [])
        readings = [r[skip:] for r in readings if len(r) >= skip]
        new_floor = floor
        if key in ("sudo", "doas", "pkexec"):
            new_floor = worst([floor, "change"])
        if key in ("xargs", "parallel"):
            new_floor = worst([floor, "unknown"])  # the arguments come from stdin, out of sight
        readings = [r for r in readings if r]
        if not readings:
            return new_floor
        moved = wrapper_changes_dir(key, options)
        return worst(in_folder(moved, lambda: classify_words(r, seg, depth, new_floor, via_xargs or key in (
            "xargs", "parallel"))) for r in readings)
    if key == "su":
        commands = option_values(args, ["-c", "--command"])
        login = any(a in ("-", "--login") or re.match(r"^-[A-Za-z]*l", a) for a in args)  # a login shell starts in ~user
        inner = in_folder(login, lambda: [classify_bash(c, depth + 1) for c in commands])
        return worst([floor, "change"] + inner)

    direct = floor == "read" and not via_xargs and words == segment_command_words(seg)
    cls = worst([floor, decide_named_class(classify_program(key, args, seg, depth, direct), key, args, seg),
                 delete_limit_class(key, args, via_xargs)])
    if key in MULTI_CALL and args and not args[0].startswith("-"):
        cls = worst([cls, classify_words(args, seg, depth + 1, floor, via_xargs)])  # `busybox rm -rf ~` runs the applet rm
    return worst([cls, embedded_delete_class(key, args, seg, depth, via_xargs, cls)])


MULTI_CALL = {"busybox", "toybox"}  # one binary, many programs: the first word names the program it runs
NOT_RUNNING = {"read", "secret", "locked"}  # classes of programs the guard models as not running their arguments


def embedded_delete_class(key: str, args, seg, depth: int, via_xargs: bool, cls: str) -> str:
    """A program the guard does not model as harmless may run what follows (unshare, strace, chroot, systemd-run,
    nsenter, firejail, bwrap, run0, ...): a delete-program word in its arguments gets the hard-limit check on the words
    after it (protected operands lock, the rest outside the project asks). An unmodelled program's `-c`/`--command`
    string (`sg users -c '...'`) is classified as shell text. Programs in the catalog are modelled (`echo rm -rf ~`,
    `grep rm x`, `man rm` read; `git rm`, `docker rm` subcommands) and are not scanned. O(len(args)) plus the nested
    classification."""
    if cls in NOT_RUNNING or key in DELETE_PROGRAMS or lookup(key) is not None:
        return "read"
    # An unmodelled launcher may run its command in another folder or root (chroot /, systemd-run --working-directory,
    # nsenter --wd, bwrap --chdir): relative operands after it cannot be resolved and are asked; absolute ones keep the
    # hard limits.
    return in_folder(True, lambda: launched_classes(args, seg, depth, via_xargs))


def launched_classes(args, seg, depth: int, via_xargs: bool) -> str:
    """The classes of what an unmodelled launcher may run (see embedded_delete_class). O(len(args)) plus nesting."""
    classes = [classify_bash(c, depth + 1) for c in option_values(args, ["-c", "--command"])]
    at = next((i for i, a in enumerate(args) if os.path.basename(a).lower() in DELETE_PROGRAMS), None)
    if at is not None:  # destroy as well: strict denies `strace -f rm x` as it denies `rm x`
        classes += ["destroy", delete_limit_class(os.path.basename(args[at]).lower(), args[at + 1:], via_xargs)]
    words = [(i, a) for i, a in enumerate(args) if not a.startswith("-")]
    unresolved = next((i for i, a in words if has_expansion(a)), None)
    if unresolved is not None and args[unresolved + 1:unresolved + 2] and args[unresolved + 1].startswith("-"):
        # G1: `strace "$X" -rf /` may run rm: an unresolved word followed by options is read as a program, and only
        # the hard limits apply (`cp $f .` and `touch $f` have no options after the word and keep their class)
        classes.append(delete_limit_class("rm", args[unresolved + 1:], via_xargs, maybe=True, hard_only=True))
    known = next((i for i, a in words if not has_expansion(a) and modelled(a)), None)
    if known is not None:  # G3/G4: `strace xargs rm -rf`, `strace find ~ -delete` follow the normal rules
        classes.append(classify_words(args[known:], seg, depth + 1, via_xargs=via_xargs))
    return worst(classes)


def modelled(word: str) -> bool:
    """A program word the classifier has rules for: a catalog program, a wrapper, a shell, a multi-call binary."""
    name = os.path.basename(word).lower()
    return bool(name) and (lookup(name) is not None or name in WRAPPERS or name in SHELLS or name in MULTI_CALL
                           or name in ("env", "command", "eval", "su", "watch", "find", "fd", "fdfind"))
SUDO_VALUE_CHARS = set("ughpCDrtUT")  # sudo short options that take a value (the rest of a cluster is that value)


def wrapper_changes_dir(key: str, options) -> bool:
    """True when a wrapper's options run the command in another folder: `sudo -D DIR`, `sudo --chdir=DIR`, `sudo -i`
    (a login shell starts in the target user's home), and pkexec (it does not keep the folder unless --keep-cwd).
    O(len(options))."""
    if key == "pkexec":
        return "--keep-cwd" not in options
    if key != "sudo":
        return False
    for opt in options:
        if opt in ("--chdir", "--login") or opt.startswith("--chdir="):
            return True
        if opt.startswith("-") and not opt.startswith("--"):
            for ch in opt[1:]:
                if ch in "Di":
                    return True
                if ch in SUDO_VALUE_CHARS:
                    break  # `-uadmin`: the rest is the user name
    return False


def clustered_value(option: str, value_opts) -> bool:
    """`-iu`, `-iC`: a short-option cluster whose last letter is an option that takes a value (the next word)."""
    return len(option) > 2 and option[0] == "-" and option[1] != "-" and "-" + option[-1] in value_opts


LIST_SEPARATOR = re.compile(r"&&|\|\||;|\n|(?<![>&|])&(?![>&])")


def delete_runs_concurrently(command: str) -> bool:
    """True when a delete word sits in a pipeline (`rm x | y`) or a background job (`rm x &`): it then runs alongside
    the other parts, so list order is not run order (H5). Text-level, fail closed. O(len(command))."""
    bounds = [(m.start(), m.end(), m.group(0)) for m in LIST_SEPARATOR.finditer(command)]
    for hit in DELETE_WORD.finditer(command):
        left = max((e for s, e, _ in bounds if e <= hit.start()), default=0)
        right = next(((s, sep) for s, _, sep in bounds if s >= hit.end()), (len(command), ""))
        element = command[left:right[0]]
        if re.search(r"(?<![|>])\|(?![|&])", element) or right[1] == "&":
            return True
    return False


def made_by_mkdir(target: str) -> bool:
    """True when an earlier `mkdir` in the same top-level list creates the folder the target lies in: it is a real
    folder made by this command, not a link from elsewhere. O(M) for M folders made."""
    folder = posixpath.dirname(target) if not has_glob(target) else target.split("*")[0].rstrip("/")
    return any(folder == made or within(folder, made) for made in _MKDIRS)


def track_mkdir(words) -> None:
    """Remember the folders a literal `mkdir` segment creates (resolved like delete operands). O(len(words))."""
    rest = drop_assignments(words)
    if not rest or os.path.basename(rest[0]) != "mkdir":
        return
    for word in rest[1:]:
        if not word.startswith("-"):
            made = delete_target(word)
            if made is not None:
                _MKDIRS.append(made)


def track_cd(words) -> None:
    """Follow the folder through a segment that is `cd`, `pushd`, or `popd` (also after `builtin`/`command`, and quoted,
    since the lexer has removed quotes): a literal target that exists as a folder becomes the folder later relative
    delete operands resolve against; anything else (`cd -`, popd, a variable, a missing folder) makes it unknown. Any of
    them marks the command as changing folder. O(len(words)) plus one stat call."""
    global _SEG_CWD, _CMD_CHANGES_DIR
    rest = drop_assignments(list(words))
    prefixed = len(rest) != len(words)  # `CDPATH=/ cd home`: an assignment can steer cd
    while rest and rest[0] in ("builtin", "command"):
        rest = rest[1:]
    if not rest or os.path.basename(rest[0]) not in CD_WORDS:
        if any(os.path.basename(w) in CD_WORDS or CHANGES_DIR.search(w) for w in words):
            _CMD_CHANGES_DIR, _SEG_CWD = True, None  # `eval cd /`, `exec cd`, a cd inside an argument: not followed
        return
    _CMD_CHANGES_DIR = True
    args = [w for w in rest[1:] if w not in ("-L", "-P", "--")]
    if prefixed or rest[0] == "popd" or len(args) > 1 or _SEG_CWD is None:
        _SEG_CWD = None
        return
    target = args[0] if args else "~"
    if target == "-" or has_expansion(target) or has_glob(target) or SUBST in target or PSUBST in target:
        _SEG_CWD = None
        return
    if not target.startswith(("/", "~", "./", "../")) and target not in (".", "..") and (
            _ENV.get("CDPATH") or os.environ.get("CDPATH") or _CMD_MENTIONS_CDPATH):
        _SEG_CWD = None  # CDPATH may send a bare name elsewhere
        return
    if target.startswith("~"):
        target = expand_tilde(target)
        if target is None:
            _SEG_CWD = None
            return
    path = posixpath.normpath(posixpath.join(_SEG_CWD, target))
    _SEG_CWD = path if os.path.isdir(path) else None


def in_folder(changed: bool, classify_rest):
    """Run classify_rest with relative paths unknown when `changed` (env -C, sudo -D, find -execdir, su -): a relative
    delete operand there cannot be resolved, so it is asked about. The flags are restored afterwards."""
    global _CMD_CHANGES_DIR, _SEG_CWD
    if not changed:
        return classify_rest()
    saved, _CMD_CHANGES_DIR = _CMD_CHANGES_DIR, True
    saved_cwd, _SEG_CWD = _SEG_CWD, None
    try:
        return classify_rest()
    finally:
        _CMD_CHANGES_DIR, _SEG_CWD = saved, saved_cwd


def decide_named_class(cls: str, key: str, args, seg: Segment) -> str:
    """Deny by default: a program that is called decide, or whose arguments or heredocs name the decide tool (an import,
    a module, `decide.main`, `decide.json`, `decide approve`), is locked, whatever it is, unless its own class is read,
    which it keeps. This replaces a list of interpreter names, which can never be complete (ipython, graalpy,
    python3.12-dbg, a wrapper nobody listed). claude-crew's own tools never get here: they are classified earlier."""
    if cls != "read" and names_decide(key, args, seg.heredocs):
        return "locked"
    return cls


def names_decide(key: str, args, heredocs) -> bool:
    """True when a command or its heredocs name the decide tool in one of the specific forms (NAMES_DECIDE), or have the
    words `decide` and then `approve` in one argv. The bare word `decide` alone, as in a commit message, is not it."""
    words = [key] + list(args)
    if "decide" in words and "approve" in words[words.index("decide") + 1:]:
        return True
    if any(w in ("-mdecide", "-Mdecide", "-mcrewoff", "-Mcrewoff") or (w in ("-m", "-M") and nxt in ("decide", "crewoff"))
           for w, nxt in zip(words, words[1:] + [""])):
        return True  # `python3 -m decide`, `perl -Mdecide`, `python3 -m crewoff prompt`; as whole words, so `git commit -m "decide the plan"` is not it
    return NAMES_DECIDE.search(" ".join(words + list(heredocs))) is not None


# Hard limits on deleting, in every mode and whatever `ccrew delete` says (Claude may switch that setting itself): a
# delete program whose operand is a .git folder (any case or glob) or anything in one, the project root, a folder that
# holds a .git entry, the home folder (also `~name`), the config folder and ~/.claude, a secret folder (~/.ssh, ...) or
# anything in it, /, a folder above them, a glob that empties or can match one of those, or a secret file is locked.
# Any other operand outside the project and the user's or managed additionalDirectories, or one the guard cannot resolve
# (a variable, `~-`, find's `{}`, a relative path after `cd`/`env -C`/`sudo -D`/`-execdir`, an xargs feed, a path another
# part of the same command may create or relink), is asked about in strict and ask; yolo never asks. Only direct delete programs (also
# behind wrappers, busybox, and find -exec) are checked; code that deletes keeps its class.
DELETE_PROGRAMS = {"rm", "rmdir", "unlink", "shred", "srm"}
EMPTIES_FOLDER = re.compile(r"^[.*?]+$")  # a last part such as `*`, `.*`, or `*.*`: everything in the folder
HOME_PREFIX = re.compile(r"^(~|\$HOME|\$\{HOME\})(?=/|$)")


DELETE_WORD = re.compile(r"(?:^|[\s;&|(`{/\\])(?:rm|rmdir|unlink|shred|srm)(?=$|[\s;&|)`}])")
DELETE_GROUP = re.compile(DELETE_WORD.pattern + r"\s[^;&|\n]*?[^\s$<>=;&|()]\((?!\))")  # rm ... @(.git), .gi(t)
TILDE_WORD = re.compile(r"^~([^/]*)(.*)$", re.S)  # ~, ~/x, ~+, ~-, ~name, ~name/x
FIND_PLACEHOLDER = re.compile(r"\{[/.]*\}")  # find -exec {}, fd's {}, {/}, {//}, {.}, {/.}: the paths come later
HOME_SECRET_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".docker", ".config/gh", ".config/gcloud", ".config/op")
# Managed settings (code.claude.com/docs/en/managed-settings, 2026-12-22): managed-settings.json plus managed-settings.d/
MANAGED_SETTINGS_DIRS = ("/etc/claude-code", "/Library/Application Support/ClaudeCode")
MAX_MANAGED_DROPINS = 64  # managed-settings.d/*.json files read at most
MAX_SETTINGS_BYTES = 1 << 20  # a settings file larger than 1 MiB is not read for additionalDirectories


def reset_delete_state() -> None:
    """Forget what the previous command noted (called at the start of each top-level command)."""
    global _MAY_RELINK, _RELINK_BEFORE, _DELETES_SEEN, _DELETE_PATHS
    _INSIDE_DELETES.clear()
    _MKDIRS.clear()
    _MAY_RELINK, _RELINK_BEFORE, _DELETES_SEEN, _DELETE_PATHS = False, False, 0, None


def settle_deletes() -> None:
    """H5: when another part of the command may create, move, or relink paths (in any order: lists, loops, pipes, and
    background jobs reorder), a delete operand that looked inside the project may name a link made at run time: ask."""
    if _MAY_RELINK and _INSIDE_DELETES:
        _UNRESOLVED.extend(_INSIDE_DELETES)
        _INSIDE_DELETES.clear()


def delete_limit_class(key: str, args, via_xargs: bool, maybe: bool = False, hard_only: bool = False) -> str:
    """locked when a delete program would remove a protected path (_HARD_LIMIT names it); read otherwise, after noting in
    _ASK_DELETE what lies outside the project, cannot be resolved, or passes through a path part missing now (D5).
    `maybe`: the program word is unresolved (`$X -rf ~`), so it may be rm; in-project operands then stay as they were
    (no ask, no H5 bookkeeping). `hard_only`: only the hard limits apply (an unresolved word inside an unmodelled
    launcher, G1). O(A * (P * D + D)) for A operands, P protected folders, and D path depth (the settings files are read
    once per command)."""
    global _DELETES_SEEN
    if key not in DELETE_PROGRAMS:
        return "read"
    if not maybe:
        _DELETES_SEEN += 1
    if via_xargs and not hard_only:
        _UNRESOLVED.append("arguments from xargs")
    hits = []
    for word in delete_operands(args):
        target = delete_target(word)
        if hard_limited(word, target):
            hits.append(word)
        elif hard_only:
            continue
        elif target is None:
            _UNRESOLVED.append(word)  # a variable, `~-`, a relative path after an unknown cd or launcher
        elif not maybe and ((missing_part(word, target) and not made_by_mkdir(target))
                            or (_RELINK_BEFORE and follows_links(word))):
            # created or relinked before the delete runs (earlier in the list, another call): unknown now, inside the
            # project or outside it (`ln -s ~ /tmp/h && rm -rf /tmp/h/*`), so judged before the outside check
            _UNRESOLVED.append(word)
        else:
            if outside_roots(target) or outside_roots(real_target(word, target)):
                _ASK_DELETE.append(word)  # E1: also when a link makes the real path leave the project (`link_out/*`)
            if not maybe and follows_links(word):
                _INSIDE_DELETES.append(word)  # H5 bookkeeping for nested relinkers, inside or outside the project
    _HARD_LIMIT.extend(hits)
    return "locked" if hits else "read"


def follows_links(word: str) -> bool:
    """H5 applies only to operands rm resolves through a link made at run time: a glob (expanded inside the folder),
    a trailing `/` or `/.`, or a path with folders before its last part. `rm x` and `rm -rf x` on a link remove the link
    itself. O(len(word))."""
    text = word.replace("\\", "/").rstrip()
    return has_glob(text) or text.endswith("/") or text.endswith("/.") or "/" in text.strip("/")


def outside_roots(path: str) -> bool:
    """True when `path` lies in none of the allowed roots (the project and the user's or managed additional
    directories). O(R)."""
    return not (any(within(path, root) for root in delete_paths()[0]) or update_backup(path))


def update_backup(path: str) -> bool:
    """True for a claude-crew update backup or something in it (<config>/backups/claude-crew-<stamp>/...): regenerable,
    and the working agreement deletes it after a verified update. The backups folder itself is not one. O(D)."""
    backups = posixpath.join(os.path.realpath(config_dir(_ENV)), "backups")
    rest = posixpath.relpath(posixpath.normpath(path), backups) if path.startswith(backups + "/") else ""
    head = rest.split("/", 1)[0]
    return head.startswith("claude-crew-") and not has_glob(head) and head not in ("claude-crew-",)


def real_target(word: str, target: str) -> str:
    """The real path a delete reaches: for a glob, its literal head resolved; for `x/`, `x/.`, or `x/*`, x resolved (rm
    follows the link); otherwise only the parent resolved, so `rm -rf link` (which removes the link) stays where it is.
    O(D) stat calls."""
    text = word.replace("\\", "/")
    if has_glob(target):
        parts = target.split("/")
        at = next(i for i, p in enumerate(parts) if has_glob(p))
        head = "/".join(parts[:at]) or "/"
        return posixpath.join(os.path.realpath(head), *parts[at:])
    if has_glob(text) or text.endswith("/") or text.endswith("/."):
        return os.path.realpath(target)
    return posixpath.join(os.path.realpath(posixpath.dirname(target) or "/"), posixpath.basename(target))


def missing_part(word: str, target: str) -> bool:
    """D5: True when the operand passes through a path part that does not exist now: the folder a glob expands in, the
    parent of a plain name, or the name itself when a trailing `/` or `/.` follows it (rm then follows a link). A plain
    missing last name is not counted: rm of a missing name is a no-op, and a link made there is removed, not followed.
    O(D) stat calls."""
    text = word.replace("\\", "/")
    if has_glob(target):
        parts = target.split("/")
        head = "/".join(parts[:next(i for i, p in enumerate(parts) if has_glob(p))]) or "/"
        return not os.path.exists(head)
    if has_glob(text) or text.endswith("/") or text.endswith("/.") or text in (".", ".."):
        return not os.path.exists(target)  # `h/*` (reduced to h), `h/`, `h/.`
    return not os.path.exists(posixpath.dirname(target) or "/")


def hard_limited(word: str, target) -> bool:
    """A secret file, a .git folder (any case, any glob that matches it, or anything in it), a well-known variable or
    everything in it, or a target that is or reaches a protected folder."""
    if is_secret_path(word) or names_git(word) or empties_safe_var(word):
        return True
    if "[" in word and is_secret_path(fnmatch_pattern(word)):
        return True  # `rm .[[:alpha:]]nv`: the POSIX class as a character range
    if target is None:
        return False
    extra = tilde_user_home(word)
    return glob_reaches_protected(target, extra) if has_glob(target) else protected_path(target, extra)


def delete_operands(args) -> list:
    """The operands of rm-like programs: words that are not options, and every word after `--`."""
    if "--" in args:
        at = args.index("--")
        return [a for a in args[:at] if not a.startswith("-")] + list(args[at + 1:])
    return [a for a in args if not a.startswith("-") or a == "-"]


FD_EXEC_FLAGS = ("-x", "--exec", "-X", "--exec-batch")


def find_start_limit(key: str, args, tails) -> str:
    """A find or fd that runs a delete program: its search paths get the hard limits (a .git path, or a folder above a
    protected one such as / or /home, whose matches can be that folder: locked; the matches themselves are asked about
    through `{}`). fd appends each match when the command has no `{}` (`fd x /home -x rm -rf`): asked. An unresolved
    exec program (`-x $X`, `-exec "$X"`) may be rm (G2), and `find -delete` deletes its matches itself (N1): both are
    treated like a delete tail. A search path that is a protected folder other than the project root (`find ~ -delete`,
    a nested repository) is locked too. O(len(args) * P)."""
    deletes = [t for t in tails if t and (os.path.basename(t[0]).lower() in DELETE_PROGRAMS or has_expansion(t[0]))]
    self_delete = key == "find" and "-delete" in args
    if not deletes and not self_delete:
        return "read"
    if self_delete or any(not any(FIND_PLACEHOLDER.search(w) for w in t) for t in deletes):
        _UNRESOLVED.append("the paths find or fd deletes")
    if key == "find":
        starts = args[:next((i for i, a in enumerate(args) if a[:1] in "-(!"), len(args))] or ["."]
    else:
        before = args[:next((i for i, a in enumerate(args) if a in FD_EXEC_FLAGS), len(args))]
        starts = [a for a in before if not a.startswith("-")] + ["."]  # fd's pattern counts too (fail closed)
    hits = [a for a in starts if names_git(a) or start_protected(delete_target(a))]
    _HARD_LIMIT.extend(hits)
    return "locked" if hits else "read"


def start_protected(path) -> bool:
    """A search path at or above a protected folder: above one (`/`, `/home`), or itself protected (home, config, a
    secret folder or inside one, a folder holding .git), except the project root, which in-project cleanups search.
    O(P * D)."""
    if path is None or above_protected(path):
        return path is not None
    if has_glob(path):
        return False
    return protected_path(path) and os.path.realpath(path) != delete_paths()[0][0]


def above_protected(path) -> bool:
    """True when a protected or secret folder lies strictly inside `path` (as given or as the real path). O(P)."""
    if path is None or has_glob(path):
        return path is not None and glob_reaches_protected(path)
    _, folders, secrets = delete_paths()[:3]
    for candidate in {path, os.path.realpath(path)}:
        low = candidate.casefold()
        if any(root != low and within(root, low) for root in folders | secrets):
            return True
    return False


POSIX_CLASS = re.compile(r"\[:([a-z]+):\]|\[=(.)=\]|\[\.(.)\.\]")
POSIX_CLASS_CHARS = {"alpha": "a-zA-Z", "lower": "a-z", "upper": "A-Z", "digit": "0-9", "alnum": "a-zA-Z0-9",
                     "xdigit": "0-9A-Fa-f", "word": "a-zA-Z0-9_", "blank": " \t", "space": " \t\n\r\f\v"}
ANY_PRINTABLE = " -~"  # punct, graph, print, cntrl, and unknown classes: every printable ASCII character (fail closed)


def fnmatch_pattern(part: str, fold: bool = True) -> str:
    """A shell glob part as fnmatch reads it: POSIX classes inside brackets (`[[:alpha:]]`, `[[:lower:]]`) become
    character ranges, `[=c=]` and `[.c.]` become c, and `[^` becomes `[!` (fnmatch knows neither). With `fold`, the
    result is casefolded, so `[[:upper:]]` also matches lower case (case-insensitive file systems); a negated set
    (`[!G]`) then inverts for lower case, so callers also match the case-kept form (D2-R). O(len(part))."""
    def chars(m):
        if m.group(1):
            return POSIX_CLASS_CHARS.get(m.group(1), ANY_PRINTABLE)
        return m.group(2) or m.group(3)
    text = POSIX_CLASS.sub(chars, part).replace("[^", "[!")
    return text.casefold() if fold else text


def names_git(word: str) -> bool:
    """A path part that is `.git` in any case (case-insensitive file systems), or a glob that can match it (`.gi?`,
    `.[g]it`, `.[[:alpha:]]it`, `.[!G]it`, `*git`), matched case-kept and casefolded; a bare `*`, `.*`, `?` is judged by
    the folder it empties instead. O(parts)."""
    for part in word.replace("\\", "/").split("/"):
        if part.casefold() == ".git":
            return True
        if has_glob(part) and not EMPTIES_FOLDER.match(part) and any(
                fnmatch.fnmatchcase(".git", fnmatch_pattern(part, fold)) for fold in (False, True)):
            return True
    return False


def empties_safe_var(word: str) -> bool:
    """`rm -rf $PWD`, `$TMPDIR/`, `$PWD/*`, `$PWD/..`: a well-known variable (resolved to /safe-var.NAME., its value
    unknown here) or everything in it. $HOME is also resolved to the real home folder (delete_target)."""
    mark = SAFE_VAR_MARK.match(word)
    if mark is None:
        return False
    last = word[mark.end():].rstrip("/")
    return not last.strip("/") or (last.count("/") == 1 and EMPTIES_FOLDER.match(last.strip("/")) is not None)


def home_dir() -> str:
    return os.path.realpath(_ENV.get("HOME") or os.path.expanduser("~"))


def user_home(name: str):
    """The real home folder of a user name (`~name`), or None when the name is unknown or there is no user database."""
    try:
        import pwd
        return os.path.realpath(pwd.getpwnam(name).pw_dir)
    except (ImportError, KeyError, ValueError, OSError):
        return None


def os_user_home():
    """The home folder of the user running the guard, whatever HOME says (None without a user database)."""
    try:
        import pwd
        return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, ValueError, OSError, AttributeError):
        return None


def tilde_user_home(word: str):
    """For `~name` and `~name/...`: that user's home, which is then protected like the own home folder."""
    m = TILDE_WORD.match(word.replace("\\", "/"))
    return user_home(m.group(1)) if m and m.group(1) not in ("", "+", "-") else None


def expand_tilde(text: str):
    """Bash's tilde prefixes: ~ and ~/x (home), ~+ (the working folder, unknown after cd), ~- (the previous folder:
    unknown), ~name (that user's home, unknown when the user is unknown). None when the guard cannot know it."""
    m = TILDE_WORD.match(text)
    name, rest = m.group(1), m.group(2)
    if name == "":
        return home_dir() + rest
    if name == "+":
        return None if _CMD_CHANGES_DIR else (_CWD or os.getcwd()) + rest
    if name == "-":
        return None
    base = user_home(name)
    return None if base is None else base + rest


def delete_target(word: str):
    """The absolute, normalised path an operand names (for a glob that empties a folder, that folder), or None when the
    guard cannot know it: a variable other than HOME, a command substitution, find's `{}`, `~-`, an unknown `~name`, or
    a relative path after `cd`, `env -C`, `sudo -D`, or `find -execdir`. O(len(word))."""
    text = word.replace("\\", "/")
    if FIND_PLACEHOLDER.search(text):
        return None
    mark = SAFE_VAR_MARK.match(text)
    if mark is not None and mark.group(1) == "HOME":
        text = home_dir() + text[mark.end():]
    elif text.startswith("~"):
        text = expand_tilde(text)
        if text is None:
            return None
    else:
        text = HOME_PREFIX.sub(lambda m: home_dir(), text)  # `$HOME` left unresolved (the command can reassign it)
    if has_expansion(text) or SUBST in text or PSUBST in text or SAFE_VAR_VALUE in text:
        return None
    if not text.startswith("/"):
        base = _SEG_CWD if _CMD_CHANGES_DIR else (_CWD or os.getcwd())
        if base is None:
            return None
        text = posixpath.join(base, text)
    text = posixpath.normpath(text)
    if has_glob(text) and EMPTIES_FOLDER.match(posixpath.basename(text)):
        text = posixpath.dirname(text)
    return text


def protected_path(path: str, extra=None) -> bool:
    """True for /, the home folder, the config folder (and ~/.claude), the project root, a secret folder (~/.ssh, ...),
    a folder above any of them, anything inside a secret folder, a .git folder or anything in it, and a folder that holds
    a .git entry (a repository): as given or as the real path, compared case-insensitively. O(P * D) plus D stat calls."""
    _, folders, secrets = delete_paths()[:3]
    folders = folders | ({extra.casefold()} if extra else set())
    for candidate in {path, os.path.realpath(path)}:
        low = candidate.casefold()
        if any(within(root, low) for root in folders) or any(within(low, secret) for secret in secrets):
            return True
        if names_git(candidate) or os.path.lexists(os.path.join(candidate, ".git")):
            return True
    return False


def glob_reaches_protected(pattern: str, extra=None) -> bool:
    """A glob that can match a protected folder or a folder above one (`/ho*/me`, `/home/m?`), or anything inside a
    secret folder (`~/.ss?/id*`), matched part by part, case-insensitively; also with the real path of its literal
    head. Matched twice (D2-R): the case-kept pattern against the paths as they are, and the casefolded pattern against
    the casefolded paths, so a negated set (`[!A-Z]`) keeps its meaning. O(P * D) fnmatch calls."""
    _, _, _, raw_folders, raw_secrets = delete_paths()
    raw_folders = raw_folders | ({extra} if extra else set())
    parts = pattern.split("/")[1:]
    head = next(i for i, part in enumerate(parts) if has_glob(part))
    real = os.path.realpath("/" + "/".join(parts[:head])).split("/")[1:] if head else []
    for candidate in {tuple(parts), tuple([p for p in real if p] + parts[head:])}:
        for fold in (False, True):
            pats = [fnmatch_pattern(p, fold) for p in candidate]
            for root in raw_folders | raw_secrets:
                names = (root.casefold() if fold else root).split("/")[1:] if root != "/" else []
                inside = root in raw_secrets
                if (len(pats) <= len(names) or inside) and all(
                        fnmatch.fnmatchcase(n, p) for n, p in zip(names, pats)):
                    return True
    return False


def within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def delete_paths():
    """(allowed roots, protected folders, secret folders) for this command, computed once. Allowed: the project root and
    the additionalDirectories of the user's and managed settings. Protected (casefolded real paths): /, the home folder
    (HOME and the OS user's), the config folder and every ~/.claude, the project root. Secret: HOME_SECRET_DIRS."""
    global _DELETE_PATHS
    if _DELETE_PATHS is None:
        project = os.path.realpath(_ENV.get("CLAUDE_PROJECT_DIR") or project_key(_ENV, _CWD))
        homes = {h for h in (home_dir(), os_user_home()) if h}
        configs = {os.path.realpath(config_dir(_ENV))} | {os.path.realpath(os.path.join(h, ".claude")) for h in homes}
        raw_folders = homes | configs | {"/", project}
        raw_secrets = {os.path.realpath(os.path.join(h, d)) for h in homes for d in HOME_SECRET_DIRS}
        _DELETE_PATHS = ([project] + additional_directories(project), {p.casefold() for p in raw_folders},
                         {p.casefold() for p in raw_secrets}, raw_folders, raw_secrets)
    return _DELETE_PATHS


def settings_sources() -> list:
    """The settings files that may widen where deletes are allowed: the user's settings.json and the managed settings
    (managed-settings.json and up to MAX_MANAGED_DROPINS managed-settings.d/*.json). A project's .claude/settings.json and
    settings.local.json can only narrow what the user allows, so they never widen it (a cloned repository, or Claude
    writing its local file, cannot turn the outside-project ask off). O(MAX_MANAGED_DROPINS)."""
    paths = [config_dir(_ENV) / "settings.json"]
    for folder in MANAGED_SETTINGS_DIRS:
        paths.append(Path(folder) / "managed-settings.json")
        try:
            with os.scandir(Path(folder) / "managed-settings.d") as entries:
                names = sorted(e.name for e in entries if e.name.endswith(".json"))[:MAX_MANAGED_DROPINS]
        except OSError:
            continue
        paths += [Path(folder) / "managed-settings.d" / name for name in names]
    return paths


def additional_directories(project: str) -> list:
    """permissions.additionalDirectories of settings_sources(), as real paths (relative ones from the project); an entry
    that cannot be a path (a NUL byte, not a string) is ignored. O(F + E) for F files and E entries."""
    roots = []
    for path in settings_sources():
        try:
            if path.stat().st_size > MAX_SETTINGS_BYTES:
                continue
            extra = json.loads(path.read_text(encoding="utf-8-sig")).get("permissions", {}).get("additionalDirectories")
        except (OSError, ValueError, AttributeError):
            continue
        for item in extra if isinstance(extra, list) else []:
            if not isinstance(item, str) or not item:
                continue
            try:
                roots.append(os.path.realpath(os.path.join(project, HOME_PREFIX.sub(lambda m: home_dir(), item))))
            except (ValueError, OSError):
                continue  # `"a\u0000b"`: realpath refuses an embedded NUL
    return roots


# The zsh and bash tables that say what a command word runs. Rule T: a word, or a parameter expansion, that holds a
# table name immediately followed by `[`, `=`, or `+=`, or preceded by `${`, is a destroy in any program (the segment
# is flagged by the lexer); a bare table name as an operand of a builtin that writes variables is too. The spellings
# (assignment, name[k]=, ${name[k]:=v}, set -A, typeset, printf -v, read, mapfile, unset, eval, quotes) are too many
# to parse exactly, so a bare mention in an ordinary command (`grep functions README.md`) is the only thing let through.
# Names checked on 2026-12-06 against the zsh manual, module zsh/parameter
# (https://zsh.sourceforge.io/Doc/Release/Zsh-Modules.html: commands, functions, dis_functions, functions_source,
# dis_functions_source, builtins, dis_builtins, reswords, dis_reswords, aliases, dis_aliases, galiases, dis_galiases,
# saliases, dis_saliases, nameddirs, userdirs; options, patchars, parameters, history and the job tables do not
# rebind a command name) and the bash manual, Bash Variables
# (https://www.gnu.org/software/bash/manual/html_node/Bash-Variables.html: BASH_ALIASES, BASH_CMDS).
COMMAND_TABLES = ("BASH_ALIASES", "BASH_CMDS", "aliases", "galiases", "saliases", "dis_aliases", "dis_galiases",
                  "dis_saliases", "functions", "dis_functions", "functions_source", "dis_functions_source", "builtins",
                  "dis_builtins", "reswords", "dis_reswords", "commands", "nameddirs", "userdirs")
_TABLE_NAMES = "|".join(sorted(COMMAND_TABLES, key=len, reverse=True))
TABLE_REF = re.compile(r"(?:" + _TABLE_NAMES + r")(?:\[|\+?=)|\$\{!?(?:" + _TABLE_NAMES + r")", re.S)
TABLE_ASSIGNED = re.compile(r"^(?:" + _TABLE_NAMES + r")(?:\[.*\])?\+?=", re.S)  # aliases=..., aliases[x]=...
TABLE_OPERAND = re.compile(r"^(?:" + _TABLE_NAMES + r")(?:\[|\+?=|$)", re.S)  # aliases, aliases[x], aliases=
TABLE_WRITERS = {"set", "typeset", "declare", "local", "export", "readonly", "integer", "float", "print", "printf",
                 "read", "mapfile", "readarray", "unset", "unhash", "eval", ":", "let", "vared", "zparseopts", "getopts"}
DECLARERS = {"typeset", "declare", "local", "export", "readonly", "integer", "float"}  # `typeset -n ref=aliases`
NO_NAME_OPERAND = {":", "eval"}  # their operands are words and shell text, never variable names
NAME_WRITERS = TABLE_WRITERS - NO_NAME_OPERAND  # getopts, zparseopts, vared, let, read, mapfile, printf -v, set -A, declarers
ARRAY_FLAG = re.compile(r"^[-+][A-Za-z]*A[A-Za-z]*$")  # zsh `set -A name ...`
VERBOSE_FLAG = re.compile(r"^-[A-Za-z]*v[A-Za-z]*$")  # printf -v NAME, print -v NAME: the next word is written
HASH_READ_OPTION = re.compile(r"^-[rtlLv]+$")  # hash options that only list, clear, or look up


EXPANSION_HEAD = re.compile(r"\$\{(?P<pre>[!#^~=+]*)(?P<flags>\([^)]*\))?(?P<name>[A-Za-z_][A-Za-z0-9_]*)?(?P<sub>\[[^\]]*\])?")
NAMEREF_FLAG = re.compile(r"^-[A-Za-z]*n[A-Za-z]*$")  # typeset -n, declare -gn, local -nr
MAX_EXPANSION_SCAN = 256  # a `${...}` that does not close within this is refused when its name is not a plain identifier
EXPANDING_FLAGS = "Pe"  # zsh ${(P)name}: the value is a parameter name; ${(e)name}: the value is expanded as shell text


def expansion_body(text: str, start: int):
    """The text of the `${...}` that opens at text[start] up to its matching `}`, looking at most
    MAX_EXPANSION_SCAN characters ahead; None when it does not close within that. O(MAX_EXPANSION_SCAN)."""
    depth, end = 0, min(len(text), start + MAX_EXPANSION_SCAN)
    for i in range(start + 1, end):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 2:i]
    return None


def hazardous_expansion(text: str, start: int = 0, stop=None) -> bool:
    """True when `text` holds a parameter expansion that can run, or assign to, something the guard cannot name: an
    indirection (bash `${!ref}`, zsh `${(P)ref}`), the expanding flags (zsh `(e)`, bash `${x@P}`), or an assignment
    (`${n=v}`, `${n:=v}`, `${n::=v}`) whose parameter is not a plain identifier (`${$x:=1}`, `${${n}:=1}`, `${1:=x}`,
    anything that does not close within MAX_EXPANSION_SCAN) or is a command table. Plain `${FOO:=default}` and the name
    listings `${!prefix*}`, `${!array[@]}` are not. Every `${` head in text[start:stop] is examined, however far from
    the first one; the closing brace of a non-plain name is looked for in all of `text`. Single-quoted text never
    matches: the lexer hides its `$`. O((stop - start) * MAX_EXPANSION_SCAN) at worst, one bounded scan per head."""
    for found in EXPANSION_HEAD.finditer(text, start, len(text) if stop is None else stop):
        pre, flags, name, sub = found.group("pre"), found.group("flags") or "", found.group("name"), found.group("sub")
        rest = text[found.end():found.end() + 3]
        listing = pre == "!" and name and not flags and (
            (sub is None and rest[:2] in ("*}", "@}")) or (sub in ("[@]", "[*]") and rest[:1] == "}"))  # names and keys only
        if ("!" in pre and not listing) or any(f in flags for f in EXPANDING_FLAGS) or rest.startswith("@P"):
            return True
        if name is None:
            body = expansion_body(text, found.start())
            if body is None or "=" in body:
                return True
        elif rest.startswith(("=", ":=", "::=")) and (pre or flags or name in COMMAND_TABLES):
            return True
    return False


def writes_table(key: str, args) -> bool:
    """True when a builtin that can write variables has a command table as an operand (or, for typeset and friends,
    as the value of one: a nameref), or a written name the shell expands later and so may be one (`printf -v "$name"`,
    `typeset "$n[x]=rm"`). set only writes with -A or +A. O(len(args))."""
    targets = args
    if key in ("printf", "print"):
        targets = [a[2:] for a in args if a.startswith("-v") and len(a) > 2]
        targets += [args[i + 1] for i, a in enumerate(args[:-1]) if VERBOSE_FLAG.match(a)]
    operands = list(args)
    if key in DECLARERS:
        operands += [a.partition("=")[2] for a in args if "=" in a]
    names = [a.partition("=")[0] for a in targets if not a.startswith("-")]
    expands = key in NAME_WRITERS and any(has_expansion(n) for n in names) and (
        key != "set" or any(ARRAY_FLAG.match(a) for a in args))
    return any(TABLE_OPERAND.match(o) for o in operands) or expands


def hash_class(args):
    """"destroy" unless `hash` only lists, clears, or looks up: no arguments, or only -r, -t, -l, -L, -v clusters and
    plain names (no `=`, no expansion or substitution). Rule H: `hash cat=/bin/rm`, `hash -p /bin/rm cat`,
    `hash -d x=y`, `--`, an option holding any other letter, `hash $x`: all rebind or may. O(len(args))."""
    for a in args:
        if has_expansion(a) or not (HASH_READ_OPTION.match(a) or not a.startswith("-") and "=" not in a):
            return "destroy"
    return None


def alias_class(args, depth: int):
    """`alias NAME=VALUE`: the VALUE is classified as a command, never below change. An alias whose name or value is
    not visible (`alias "$x"`) is a destroy. None for a listing (`alias`, `alias cat`). O(len(args) + values)."""
    values = [w.partition("=")[2] for w in args if "=" in w and w != "--"]
    if any("=" not in w and has_expansion(w) for w in args):
        return "destroy"
    if not values:
        return None
    return worst(["change"] + [classify_bash(v.replace(SQ_DOLLAR, "$"), depth + 1) for v in values])


def definition_class(words, depth: int):
    """What a command word runs is being rebound: `alias`, `hash`, or a write to a zsh or bash command table in any
    form (see COMMAND_TABLES). None when `words` rebinds nothing: `alias` alone, `hash`, `hash -r`, `hash -t name`,
    `set -e`. A command that rebinds command names is a destroy unless its target is visible and classifies lower."""
    first, key, args = words[0], os.path.basename(words[0]).lower(), words[1:]
    if TABLE_ASSIGNED.match(first):
        return "destroy"
    if key == "nameref" or (key in ("typeset", "declare", "local") and any(NAMEREF_FLAG.match(a) for a in args)):
        return "destroy"  # a nameref makes any later assignment or expansion indirect
    if key == "hash":
        return hash_class(args)
    if key == "alias":
        return alias_class(args, depth)
    if key in TABLE_WRITERS and writes_table(key, args):
        return "destroy"
    return None


def launcher_command(key: str, args):
    """(the command a launcher runs, a command string it runs) for npx, uv run, aws-vault exec, ..., else None."""
    if key in ("npm", "pnpm", "yarn", "bun"):  # their own options may come before the subcommand
        args = skip_options(args, {"--dir", "-C", "--filter", "-F", "--prefix", "-w", "--workspace", "--cwd"})
    sub_ = args[0].lower() if args else None
    spec = LAUNCHERS.get((key, sub_)) or LAUNCHERS.get((key, None))
    if spec is None:
        return None
    if (key, sub_) in LAUNCHERS:
        args = args[1:]
    value_opts, skip = spec
    strings = option_values(args, ["-c", "--call", "--command"]) if key in ("npx", "pnpx", "doppler") else []
    if "--" in args:
        return args[args.index("--") + 1:], " ".join(strings)
    if (key, sub_) in LAUNCHER_NEEDS_DASHDASH:
        return [], " ".join(strings)
    rest = skip_options(args, value_opts)
    rest = drop_assignments(rest[skip:] if len(rest) >= skip else [])
    return rest, " ".join(strings)


def classify_parallel(args, seg, depth, floor):
    value_opts, _ = WRAPPERS["parallel"]
    rest = skip_options(args, value_opts)
    classes = [floor, "unknown"]
    if rest and rest[0] in (":::", "::::"):
        classes += [classify_bash(cmd, depth + 1) for cmd in rest[1:] if cmd not in (":::", "::::", ":::+")]
        return worst(classes)
    command = rest[:rest.index(":::")] if ":::" in rest else rest
    if command:
        classes.append(classify_words(command, seg, depth + 1, via_xargs=True))
    return worst(classes)


ENV_VALUE_OPTS = {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}


def classify_env(args, seg, depth, floor, via_xargs):
    """env's command, read twice when a short-option cluster ends in a value option (`env -iC / rm -rf home`): once as
    before and once with the cluster taking the next word; the worse class counts, so the second reading only tightens."""
    readings = {env_reading(args, False), env_reading(args, True)}
    return worst(env_command_class(list(words), chdir, seg, depth, floor, via_xargs) for words, chdir in readings)


def env_command_class(assignments, chdir: bool, seg, depth, floor, via_xargs) -> str:
    rest = drop_assignments(assignments)
    if not rest:
        return "secret"  # env with no command prints the environment
    prefix = assignments[:len(assignments) - len(rest)]
    risky = assignment_class(prefix, depth) if prefix else "read"
    return worst([risky, in_folder(chdir, lambda: classify_words(rest, seg, depth, floor, via_xargs))])


def env_reading(args, clusters_take_value: bool):
    """(the words after env's options, with -S split; whether -C/--chdir moves the command). O(len(args))."""
    i, split_words, chdir = 0, [], False
    while i < len(args):
        a = args[i]
        chdir = chdir or a == "--chdir" or a.startswith("--chdir=") or re.match(r"^-[A-Za-z0-9]*C", a) is not None
        if clusters_take_value and clustered_value(a, ENV_VALUE_OPTS) and i + 1 < len(args):
            split_words = shlex.split(args[i + 1]) if a.endswith("S") else split_words
            i += 2
            continue
        if a in ("-S", "--split-string") and i + 1 < len(args):
            split_words = shlex.split(args[i + 1])
            i += 2
            continue
        if a.startswith("--split-string="):
            split_words = shlex.split(a.partition("=")[2])
            i += 1
            continue
        if a in ("-u", "--unset", "-C", "--chdir"):
            i += 2
            continue
        if a.startswith("-") and a != "-":
            i += 1
            continue
        break
    return tuple(split_words + list(args[i:])), chdir


GREPS = {"grep", "egrep", "fgrep", "rg", "ag", "zgrep"}


def reads_secret(key: str, args, seg: Segment) -> bool:
    if key not in READERS:
        return False
    if key == "git":
        _, positional = split_flags(args, {"-C", "-c", "--git-dir", "--work-tree"})
        if not positional or positional[0] not in GIT_READERS:
            return False
    candidates = list(args)
    if key in GREPS and not option_values(args, ["-e", "--regexp", "-f", "--file"]):
        positional = [a for a in args if not a.startswith("-")]
        if positional:
            candidates.remove(positional[0])  # the first word is the pattern, not a file
    for a in candidates:
        if any(is_secret_path(p) for p in path_candidates(a)):
            return True
    return False


def classify_program(key: str, args, seg: Segment, depth: int, direct: bool = False) -> str:
    """`direct` is true only when the program is the program word of its own segment, with nothing before it that passes
    arguments through (xargs, parallel, find -exec, sudo, env, nice, timeout, nohup, stdbuf, command...)."""
    classes = []
    if key in SHELLS:
        return classify_shell(args, seg, depth)
    if key == "eval":
        return classify_bash(" ".join(args), depth + 1)
    if key in ("source", "."):
        return "secret" if any(is_secret_path(a) for a in args) else "unknown"
    if key == "printenv":
        return "secret"
    if key in ENV_DUMPERS and env_dump(key, args):
        return "secret"  # prints every variable, exported or not
    if key == "ps" and args and not args[0].startswith("-") and "e" in args[0]:
        return "secret"  # BSD-style `ps e`/`eww` shows each process's environment
    if key in ECHOS:
        return "secret" if any(SECRET_VAR.search(a) for a in args) else "read"
    if any(is_secret_path(a) for a in args if "/proc/" in a):
        return "secret"
    if reads_secret(key, args, seg):
        return "secret"
    if key in AWKS:
        program = " ".join(a for a in args if not a.startswith("-"))
        if "ENVIRON" in program:
            return "secret"
        if re.search(r"\|\s*&|\|\s*getline", program) or AWK_EXEC.search(AWK_STRING.sub("S", program)):
            return "destroy"  # a command piped into getline (also through a variable), system(), output to a file
        for target in re.findall(r'getline[^<;}]*<\s*"((?:\\.|[^"\\])*)"', program):
            if is_secret_path(target):
                return "secret"
    if key == "jq" and any(re.search(r"(^|[^\w.])\$?ENV\b|(^|[^\w.$])env\b", a) for a in args if not a.startswith("-")):
        return "secret"
    if key == "sed":
        expressions = option_values(args, ["-e", "--expression"])
        scripts = expressions or split_flags(args, {"-e", "-f", "--expression", "--file", "-l", "-s"})[1][:1]
        if option_values(args, ["-f", "--file"]):
            classes.append("unknown")  # a sed script file is not visible
        classes += [sed_script_class(s) for s in scripts]
    if key == "git":
        classes.append(git_exec_class(args, depth))
        if git_writes_output(args):
            classes.append("change")  # --output=PATH writes any text to any path: a guarded one is caught by its name
    if key in ("find", "fd", "fdfind"):
        tails = exec_tails(key, args)
        elsewhere = any(a in ("-execdir", "-okdir", "--base-directory") or a.startswith("--base-directory=") for a in args)
        classes += in_folder(elsewhere, lambda: [classify_words(tail, seg, depth + 1) for tail in tails])
        classes += ["unknown"] if tails else []
        classes.append(find_start_limit(key, args, tails))
    if key == "ssh":
        classes.append(classify_ssh(args, depth))
    if key in ("docker", "podman", "nerdctl", "docker-compose", "podman-compose", "kubectl", "oc", "op") and "--" in args:
        classes.append(classify_words(args[args.index("--") + 1:], seg, depth + 1))
    elif key in ("docker", "podman", "nerdctl", "docker-compose", "podman-compose"):
        inner = container_command(key, args)
        if inner:
            classes.append(classify_words(inner, seg, depth + 1))
    if key == "gcloud":
        classes += [classify_bash(c, depth + 1) for c in option_values(args, ["--command"])]
    if key in ("curl", "wget", "http", "https", "xh", "gh") and any(
            has_expansion(v) for v in option_values(args, ["-X", "--request", "--method"])):
        classes.append("change")  # a method the guard cannot read could be DELETE

    if key == "kill" and direct and kill_is_harmless(args, seg):  # xargs and friends append targets the guard never sees
        return worst(classes + ["read"])

    entry = lookup(key)
    if entry is None:
        classes.append("unknown")
        return worst(classes)
    if entry["sql_options"] is not None:
        return worst(classes + [classify_sql_client(key, args, seg)])
    cls, after = match_rules(entry, args)
    if cls == "sql":
        cls = classify_sql(" ".join(after))
    if cls is None:
        cls = entry["unknown_verb"]
    hidden = verb_hidden_class(key, entry, args)
    if hidden is not None:
        cls = hidden
    cls = downgrade(cls, args)
    if any(has_expansion(a) for a in args):
        # A variable or substitution can hide the verb, a flag, or the target: assume it changes something.
        cls = worst([cls, "change" if entry["resource"] else "unknown"])
    classes.append(cls)
    return worst(classes)


def entry_worst(entry) -> str:
    """The most severe class any rule of a catalog entry (or its unknown_verb) can give. Cached. O(rules) once."""
    if "worst" not in entry:
        entry["worst"] = worst([r.cls for r in entry["rules"] if r.cls in SEVERITY] + [entry["unknown_verb"]])
    return entry["worst"]


def verb_hidden_class(key: str, entry, args):
    """The entry's worst class when something stands where the verb should be, else None: a `--` before the first
    positional word (the rules never see what follows it), or, for claude-crew's own tools, any leading option that
    no verb-less rule (`--help`) accepts (`ccrew --foo mode yolo`). Only entries with subcommand rules. A flag before
    the verb of any other program (`terraform -chdir=x plan`, `kubectl -n prod delete`) is read as before.
    O(len(args))."""
    if not any(r.words for r in entry["rules"]):
        return None
    if "--" in args and not split_flags(args[:args.index("--")], entry["value_flags"])[1]:
        return entry_worst(entry)
    if key in RUNTIME_TOOLS and entry["verb_at_start"] and args and args[0].startswith("-"):
        if any(not r.words and rule_holds(r, [], args) for r in entry["rules"]):
            return None
        return entry_worst(entry)
    return None


def env_dump(key: str, args) -> bool:
    if key == "set":
        return not args
    if key in ("export", "readonly", "local"):
        return not args or args == ["-p"]
    names = [a for a in args if not a.startswith(("-", "+"))]
    return not names and (not args or any(re.match(r"^[-+][a-zA-Z]*[px]", a) for a in args))  # declare -p, -x, -px


def container_command(key: str, args):
    """The command a container runs: docker [compose|container] exec|run [opts] <target> CMD..."""
    rest = args
    if key in ("docker", "podman", "nerdctl"):
        rest = skip_options(rest, {"-H", "--host", "--context", "-c", "--config", "-l", "--log-level"})
        if rest[:1] in (["compose"], ["container"]):
            rest = skip_options(rest[1:], {"-f", "--file", "-p", "--project-name", "--env-file", "--profile",
                                           "--project-directory"})
    if not rest or rest[0] not in ("exec", "run"):
        return []
    rest = skip_options(rest[1:], DOCKER_VALUE_OPTS | {"--index"})
    return rest[1:] if len(rest) > 1 else []


def git_writes_output(args) -> bool:
    """True for a git log, show, diff, whatchanged, range-diff, ... that is told to write a file: `--output[=]PATH`
    (or any `--out...` spelling except --output-indicator-*), or for format-patch also `-o DIR` and `--output-directory`.
    Such a command is a write, not a read, whatever the path."""
    sub = (split_flags(args, {"-C", "-c"})[1] or [""])[0]
    if sub not in GIT_OUTPUT_COMMANDS:
        return False
    for a in args:
        if a == "--":
            break
        if a.startswith("--out") and not a.startswith("--output-indicator"):
            return True
        if sub == "format-patch" and a.startswith("-o") and not a.startswith("--"):
            return True
    return False


def git_exec_class(args, depth: int) -> str:
    """git options and -c settings that name a program to run: unknown at least, or what that program does."""
    classes = []
    for value in option_values(args, ["-c"]):
        if EXEC_CONFIG_KEY.match(value):
            classes += ["unknown", classify_bash(value.partition("=")[2], depth + 1)]
    if any(a == "--config-env" or a.startswith("--config-env=") for a in args):
        classes.append("unknown")
    for value in option_values(args, ["--upload-pack", "--receive-pack", "--exec", "-O", "--open-files-in-pager"]):
        classes += ["unknown", classify_bash(value, depth + 1)]
    if any(flag_matches(o, a) for a in args for o in ("--ext-diff", "--textconv", "-O", "--open-files-in-pager")):
        classes.append("unknown")
    return worst(classes)


def sed_script_class(script: str) -> str:
    """A linear scan of a sed script: the e command or s///e runs a shell command; w writes a file."""
    if len(script) > MAX_SED_SCRIPT:
        return "destroy"
    i, n, at_command, result = 0, len(script), True, "read"
    while i < n:
        ch = script[i]
        if ch in " \t":
            i += 1
            continue
        if ch in ";\n{}!":
            at_command = True
            i += 1
            continue
        if at_command and (ch.isdigit() or ch in "$,~+"):
            i += 1
            continue
        if at_command and ch == "/":  # an address /regex/
            i = skip_delimited(script, i + 1, "/")
            continue
        if at_command and ch == "\\" and i + 1 < n:  # an address \cREGEXc
            i = skip_delimited(script, i + 2, script[i + 1])
            continue
        if at_command and ch in "sy" and i + 1 < n:
            delim = script[i + 1]
            j = skip_delimited(script, i + 2, delim)
            j = skip_delimited(script, j, delim)
            flags = re.match(r"[a-zA-Z0-9]*", script[j:]).group(0)
            if ch == "s" and "e" in flags:
                return "destroy"
            if ch == "s" and "w" in flags:
                result = "unknown"
            i, at_command = j + len(flags), False
            continue
        if at_command and ch == "e":
            return "destroy"
        if at_command and ch in "wW":
            result = "unknown"
        if at_command and ch in "aic":  # text commands: the rest of the line is text
            end = script.find("\n", i)
            i = n if end < 0 else end
            continue
        at_command = False
        i += 1
    return result


def skip_delimited(text: str, i: int, delim: str) -> int:
    """Index after the unescaped delimiter that ends a part starting at i."""
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == delim:
            return i + 1
        i += 1
    return i


def classify_sql_client(key: str, args, seg: Segment) -> str:
    """SQL from options, heredocs, and here-strings is read; SQL from a file, a pipe, or a prompt is not visible."""
    texts = option_values(args, catalog()[0][key]["sql_options"]) + seg.heredocs + seg.herestrings
    if key in ("sqlite3", "duckdb"):
        texts += split_flags(args)[1][1:]
    if any(a in ("-l", "--list", "--version", "-V", "--help") for a in args) and not texts:
        return "read"
    if not texts or seg.inputs or option_values(args, ["-f", "--file"]):
        return "destroy"  # statements the guard cannot see
    return worst(classify_sql(t) for t in texts)


def exec_tails(key, args):
    tails, i = [], 0
    while i < len(args):
        a = args[i]
        if key == "find" and a in ("-exec", "-execdir", "-ok", "-okdir"):
            j = i + 1
            while j < len(args) and args[j] not in (";", "+"):
                j += 1
            tails.append(args[i + 1:j])
            i = j + 1
            continue
        if key != "find" and a in ("-x", "--exec", "-X", "--exec-batch"):
            tails.append(args[i + 1:])
            break
        i += 1
    return [t for t in tails if t]


def shell_payload(args):
    """The command string a shell runs for -c (also grouped flags like -lc): "" when it is missing, None without -c."""
    for i, a in enumerate(args):
        if a == "-c" or (a.startswith("-") and not a.startswith("--") and a[1:].isalpha() and "c" in a[1:]):
            rest = [x for x in args[i + 1:] if x != "--"]
            return rest[0] if rest else ""
    return None


def classify_shell(args, seg, depth):
    payload = shell_payload(args)
    if payload is not None:
        return classify_bash(payload, depth + 1)
    if seg.heredocs or seg.herestrings:
        return worst(classify_bash(body, depth + 1) for body in seg.heredocs + seg.herestrings)
    positional = [a for a in args if not a.startswith("-")]
    if seg.piped or seg.inputs or (positional and PSUBST in positional[0]):
        return "destroy"  # commands from a pipe, a redirect, or a process substitution: not visible
    return "unknown"  # an interactive shell or a script file: its content is not visible


def classify_ssh(args, depth):
    i = 0
    while i < len(args):
        a = args[i]
        if a in SSH_VALUE_OPTS:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        break
    remote = args[i + 1:]
    inner = classify_bash(" ".join(remote), depth + 1) if remote else "change"
    return worst(["change", inner])


# ---------------------------------------------------------------- runaway shells

# A shell that never ends must never start. Three shapes are denied, in every mode (it prevents a stuck process, it
# grants nothing): a pgrep/pkill -f whose pattern matches the command's own shell, a while/until loop that sleeps
# with no bound, and a few commands that never end by themselves. A script file is not inspected. Only a positive
# match denies; anything the check cannot read falls through to the normal classification.
RUNAWAY_MAX_DEPTH = 8  # nested payloads (sh -c, eval, $(...)) scanned; each level re-lexes its text, so the cost is O(8 * n)
PLAIN_KEYWORDS = KEYWORDS - {"while", "until", "do", "done"}
POLL_LOOPS = ("while", "until")
LOOP_STARTS = POLL_LOOPS + ("for", "select")
COUNTER_OPS = {"-lt", "-le", "-gt", "-ge"}  # a numeric comparison in the loop condition: an attempt or time limit
ARITHMETIC_LOOP = re.compile(r"\b(while|until)\s*\(\(")  # while (( i < 60 )): the lexer cannot see inside (( ))
UNWRAP = {name: WRAPPERS[name] for name in ("sudo", "doas", "nice", "ionice", "timeout", "time", "nohup", "setsid",
                                           "unbuffer", "stdbuf", "exec", "builtin")}
UNWRAP.update({"gtimeout": WRAPPERS["timeout"], "env": ({"-u", "-C", "-S", "--unset", "--chdir"}, 0), "command": (set(), 0)})
TIMEOUTS = {"timeout", "gtimeout"}
NO_LIMIT = re.compile(r"^0+(\.0*)?[smhd]?$")  # timeout 0 means no limit
PGREP_VALUE_FLAGS = {"-d", "-F", "-g", "-G", "-P", "-r", "-s", "-t", "-u", "-U", "--delimiter", "--pidfile", "--group",
                     "--pgroup", "--parent", "--runstates", "--session", "--terminal", "--uid", "--euid", "--signal",
                     "--ns", "--nslist", "--env"}
PGREP_VALUE_CLUSTER = re.compile(r"^-[A-Za-z]+[dFgGPrstuU]$")  # -fu root: the value is the next word
EXPANSION = re.compile(r"\$[\w{@*#?!$-]|" + re.escape(SUBST) + "|" + re.escape(PSUBST))  # unknown until the shell runs it
# What Python's re would read differently from ERE, or backtrack on without limit: a backreference, Python-only
# group syntax, a quantified group, POSIX classes, GNU word edges, \d.
ERE_UNSAFE = re.compile(r"\\[0-9]|\(\?|\)[*+?{]|\[:[a-z]+:\]|\[=.=\]|\[\..\.\]|\\[<>dD]")
MAX_PATTERN_CHARS = 128
MAX_OPTIONAL = 4  # `?` doubles the paths a match tries; unbounded repeats multiply them by the text length
MAX_BACKTRACK_TEXT = 4_000
MAX_PGREP_CHECKS = 64  # pgrep/pkill calls in one command: each pattern is matched over the whole command
TOO_COMPLEX = "crew-guard: command too complex for crew-guard to check; split it into smaller commands."
FOLLOW_SHORT = re.compile(r"^-[0-9a-zA-Z]*[fF][0-9a-zA-Z]*$")
WATCH_VALUE_OPTS = {"-n", "--interval", "-q", "--equexit"}
WATCH_EXITS = {"--chgexit", "--errexit", "--equexit"}  # -g and -e are their short forms
EVERY_MODE = " This check applies in every mode, yolo included."


def unwrap_command(words):
    """(the command behind wrappers like sudo, nohup, env, and leading keywords, whether a timeout bounds it).
    O(len(words))."""
    timed = False
    while True:
        words = drop_assignments(words)
        while words and words[0] in KEYWORDS:
            words = drop_assignments(words[1:])
        key = os.path.basename(words[0]).lower() if words else ""
        if key not in UNWRAP:
            return words, timed
        value_opts, skip = UNWRAP[key]
        rest = skip_options(words[1:], value_opts)
        if key in TIMEOUTS:
            timed = timed or bool(rest) and not NO_LIMIT.match(rest[0])
        words = rest[skip:]


def pgrep_request(args):
    """(pattern, option flags) of a pgrep or pkill call, or None without a pattern. O(len(args))."""
    value_flags = PGREP_VALUE_FLAGS | {a for a in args if PGREP_VALUE_CLUSTER.match(a)}
    flags, positional = split_flags(args, value_flags)
    if "--" in args and not positional and args.index("--") + 1 < len(args):
        positional = [args[args.index("--") + 1]]
    if not positional:
        return None
    return positional[0], flags


def regex_affordable(pattern: str, text_len: int) -> bool:
    """True when re.search of this pattern over text_len characters cannot blow up: no alternation, at most one group
    and none with a quantifier in it or after it, few `?`, and at most one unbounded repeat (`.*`) on a short text.
    Then the cost is O(len(pattern) * n), or O(n^2) with one repeat and n <= MAX_BACKTRACK_TEXT. O(len(pattern))."""
    repeats = len(re.findall(r"[*+{]", pattern))
    if len(pattern) > MAX_PATTERN_CHARS or pattern.count("?") > MAX_OPTIONAL or ERE_UNSAFE.search(pattern):
        return False
    if "|" in pattern or pattern.count("(") > 1 or re.search(r"\([^)]*[*+?{]", pattern):
        return False
    return repeats == 0 or (repeats == 1 and text_len <= MAX_BACKTRACK_TEXT)


def pattern_matches(pattern: str, text: str, ignore_case: bool, exact: bool) -> bool:
    """Would pgrep -f's extended regular expression find this text? Python's re approximates ERE; a pattern it
    cannot read faithfully, or cannot afford, is compared as a literal substring instead. Linear in the text
    when the pattern is unaffordable; see regex_affordable otherwise."""
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    if regex_affordable(pattern, len(text)):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error")  # a nested set like [[a]] warns: read it literally instead
                regex = re.compile(pattern, flags)
            return bool(regex.fullmatch(text) if exact else regex.search(text))
        except (re.error, Warning, OverflowError, RecursionError):
            pass
    return (pattern.lower() in text.lower()) if ignore_case else pattern in text


def self_match_reason(key: str, args, command: str, in_loop: bool):
    """Deny text when `pgrep -f` or `pkill -f` has a pattern the calling shell's own command line matches (that
    command line holds the whole command), else None. A one-shot pgrep (not inside a while/until loop) is allowed:
    its match only adds one line of output; a pkill never is, it kills its own shell. -x with -f must match the
    whole line, so it is fullmatched. O(len(args) + cost of pattern_matches)."""
    request = pgrep_request(args)
    if request is None or not (in_loop or key == "pkill"):
        return None
    pattern, flags = request

    def has(letter, long_name):
        return any(flag_matches(f"-{letter}", t) or t == long_name for t in flags)

    if not has("f", "--full") or has("v", "--inverse") or EXPANSION.search(pattern):
        return None
    pattern = pattern.replace(SQ_DOLLAR, "$")
    if not pattern_matches(pattern, command, has("i", "--ignore-case"), has("x", "--exact")):
        return None
    shown = json.dumps(pattern if len(pattern) <= 60 else pattern[:60] + "...", ensure_ascii=False)
    hint = f"[{pattern[0]}]{pattern[1:]}" if pattern[:1].isalnum() else "[v]ite"
    bracket = f"the bracket trick ({hint})"
    if key == "pkill":
        return (f"crew-guard: pkill -f {shown} also matches this command's own shell and would kill it. "
                f"Use {bracket}, or stop it by a numeric pid you printed first (echo $!; kill <pid>).")
    return (f"crew-guard: this wait never ends: pgrep -f {shown} also matches this command's own shell. "
            f"Poll the pid (kill -0 <pid>, a number you printed first), a file the job writes, or use {bracket}; "
            f"and wrap waits in timeout <seconds>.")


class Loop:
    """A shell loop being read: while/until polls, for/select are bounded by their word list."""
    __slots__ = ("kind", "sleeps", "bounded", "header")

    def __init__(self, kind: str):
        self.kind, self.sleeps, self.bounded, self.header = kind, False, False, True


def note_command(loops, command) -> None:
    """Record what one command inside open loops means for them: sleep, break/exit, a limit in the condition.
    O(len(command) + len(loops))."""
    if not command or not loops:
        return
    prog = os.path.basename(command[0]).lower()
    if prog == "sleep":
        for loop in loops:
            loop.sleeps = True
    elif prog == "break":
        loops[-1].bounded = True
    elif prog in ("exit", "return"):
        for loop in loops:
            loop.bounded = True
    if loops[-1].header and (prog == "read" or COUNTER_OPS & set(command) or any("SECONDS" in w for w in command)
                             or (prog == "kill" and "-0" in command[1:])):
        loops[-1].bounded = True  # while read, a counter or deadline test, or polling a pid that will exit


def read_loops(commands):
    """(whether a while/until loop that sleeps has nothing bounding it, per command whether it sits inside a while or
    until loop, condition or body). Bounded means a break or exit, a counter or deadline in the condition, `while
    read`, or polling a pid with kill -0. `commands` are the words of each simple command in order; nesting is
    tracked with a stack. One pass: O(total words) time, O(nesting + commands) space."""
    loops, never_ends, inside = [], False, []
    for words in commands:
        words = drop_assignments(words)
        while words:
            head = words[0]
            if head in PLAIN_KEYWORDS:
                words = words[1:]
            elif head == "do":
                if loops:
                    loops[-1].header = False
                words = words[1:]
            elif head == "done":
                loop = loops.pop() if loops else None
                never_ends = never_ends or bool(loop and loop.kind in POLL_LOOPS and loop.sleeps and not loop.bounded)
                words = words[1:]
            elif head in LOOP_STARTS:
                loops.append(Loop(head))
                words = words[1:] if head in POLL_LOOPS else []  # a for list is not a command
            else:
                break
        inside.append(any(loop.kind in POLL_LOOPS for loop in loops))
        note_command(loops, unwrap_command(words)[0])
    return never_ends, inside


def bounded_consumer(command) -> bool:
    """The reader at the end of a pipe that ends it: head, grep -q or -m."""
    prog = os.path.basename(command[0]).lower() if command else ""
    stops = any(flag_matches("-q", a) or flag_matches("-m", a) or a in ("--quiet", "--silent") or a.startswith("--max-count")
                for a in command[1:])
    return prog == "head" or (prog in GREPS and stops)


def endless_reason(command, successor):
    """Deny text for a command that never ends by itself, else None. `successor` is the command the pipe feeds, if
    any. tail -f needs --pid or a reader that ends; sleep infinity; watch without an exit option; yes with no
    reader. O(len(command))."""
    prog = os.path.basename(command[0]).lower() if command else ""
    args = command[1:]
    if prog == "tail" and any(a == "--follow" or a.startswith("--follow=") or (
            not a.startswith("--") and FOLLOW_SHORT.match(a)) for a in args):
        if any(a == "--pid" or a.startswith("--pid=") for a in args) or (successor and bounded_consumer(successor)):
            return None
        return ("crew-guard: tail -f never ends on its own. Use timeout <seconds> tail -f, tail --pid=<pid> -f, "
                "or tail -n to read once.")
    if prog == "sleep" and any(a.lower() in ("infinity", "inf") for a in args):
        return "crew-guard: sleep infinity never ends. Sleep a bounded time, or wrap the wait in timeout <seconds>."
    watch_options = args[:len(args) - len(skip_options(args, WATCH_VALUE_OPTS))]
    if prog == "watch" and not any(flag_matches("-g", a) or flag_matches("-e", a) or a.split("=")[0] in WATCH_EXITS
                                   for a in watch_options):
        return ("crew-guard: watch never ends on its own. Run the command once, loop with a counter, or add "
                "timeout <seconds>.")
    if prog == "yes" and successor is None:
        return "crew-guard: yes with no reader never ends. Pipe it into the command that stops it, or use timeout <seconds>."
    return None


class RunawayScan:
    """What one tool command shares across its nested texts: the whole command and the pgrep/pkill count."""
    __slots__ = ("full", "pgreps")

    def __init__(self, full: str):
        self.full, self.pgreps = full, 0


def scan_runaway(text: str, scan: RunawayScan, depth: int, timed: bool = False, in_loop: bool = False):
    """The first runaway reason in `text` and the commands it runs (sh -c, eval, $(...)), else None. `scan.full` is
    the whole tool command: a shell's own command line holds all of it, which is what pgrep -f searches. A `timed`
    text runs under timeout: only a self-matching pgrep/pkill is still checked. `in_loop` is true when the text runs
    inside a while/until loop of its parent. More than MAX_PGREP_CHECKS pgrep/pkill calls in one command is denied
    (each pattern is matched over the whole command). Per level one lex and one pass over the segments, O(n);
    RUNAWAY_MAX_DEPTH levels at most."""
    if depth > RUNAWAY_MAX_DEPTH:
        return None
    segments, nested = Lexer(text.replace(SQ_DOLLAR, "$")).run()
    commands = [unwrap_command(seg.words) for seg in segments]
    never_ends, inside = read_loops(seg.words for seg in segments)
    looping = in_loop or any(inside)  # a $(...) belongs to some segment: assume the loop one
    payloads = [(inner, False, looping) for inner in nested]
    for index, (words, wrapped) in enumerate(commands):
        key = os.path.basename(words[0]).lower() if words else ""
        args = words[1:]
        reason = None
        if key in ("pgrep", "pkill"):
            scan.pgreps += 1
            if scan.pgreps > MAX_PGREP_CHECKS:
                return TOO_COMPLEX
            reason = self_match_reason(key, args, scan.full, in_loop or inside[index])
        if not (timed or wrapped or reason):
            follower = commands[index + 1][0] if index + 1 < len(segments) and segments[index + 1].piped else None
            reason = endless_reason(words, follower)
        if reason:
            return reason
        payload = " ".join(args) if key == "eval" else shell_payload(args) if key in SHELLS else None
        if payload:
            payloads.append((payload, timed or wrapped, in_loop or inside[index]))
    if never_ends and not timed and not ARITHMETIC_LOOP.search(text):
        return ("crew-guard: this poll loop has no bound: a while/until loop that sleeps runs forever when its "
                "condition never turns true. Wrap it in timeout <seconds> (timeout 600 bash -c '...'), count the "
                "attempts and break, or poll a pid with kill -0 <pid> (a number you printed first).")
    for inner, inner_timed, inner_loop in payloads:
        reason = scan_runaway(inner, scan, depth + 1, inner_timed, inner_loop)
        if reason:
            return reason
    return None


def runaway_reason(tool_name, tool_input):
    """Deny text for a Bash command that would never end, else None. Never fails open on its own errors: a command
    it cannot read is left to the normal classification, which denies what it cannot parse."""
    command = tool_input.get("command") if tool_name == "Bash" and isinstance(tool_input, dict) else None
    if not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS:
        return None
    try:
        reason = scan_runaway(command, RunawayScan(command), 0)
    except (ParseError, ValueError, RecursionError):
        return None
    return reason + EVERY_MODE if reason else None


# ---------------------------------------------------------------- stopping your own processes

# `kill -0 <pid>` sends no signal, and a plain stop signal sent to processes the session itself started is what an
# agent needs to clean up (and what the runaway check tells it to do). Both are a read, only when every word is a
# literal number or signal name written in the command (see kill_is_harmless). Everything else about kill,
# pkill, and killall stays whatever the catalog says (change). A process counts as the session's own when it is a
# descendant of a Bash-tool shell that is a direct child of the process running this hook (Claude Code): never the
# runner itself, an MCP server, or any other child of it. Anything unreadable or unresolvable is not the session's own.
STOP_SIGNALS = {"TERM", "INT", "HUP", "KILL", "1", "2", "9", "15"}  # plus no signal option at all (TERM)
SIGNAL_SPEC = re.compile(r"^-[0-9A-Za-z+]+$")
NUMBER = re.compile(r"^[0-9]+$")
DIGITS = re.compile(r"^-?[0-9]+$")
PID = re.compile(r"^[1-9][0-9]*$")  # canonical decimal: no sign, no leading zero, no base prefix
GROUP = re.compile(r"^-(?:[2-9]|[1-9][0-9]+)$")  # -1 is every process, not group 1
SNAPSHOT_SHELL = re.compile(r"^\S+((?:\s+-[A-Za-z]+)+)\s+source\s+(\S+)")  # sh -c source <snapshot> ...: a Bash call's shell
MAX_ANCESTORS = 64  # a process tree deeper than this is not walked: not the session's own
MAX_KILL_TARGETS = 256
PROCESS_CACHE_S = 2.0  # the hook is one process per tool call; the cache only keeps one command's kills to one scan
PS_PATH = "/bin/ps"  # not looked up on PATH
PS_COLUMNS = "pid=,ppid=,pgid=,command="
PS_TIMEOUT_S = 5
PROC_COMMAND_BYTES = 4096


class Processes:
    """A snapshot of the process table: pid -> (ppid, pgid, command), and the pids of each process group."""
    __slots__ = ("procs", "groups")

    def __init__(self, procs):
        self.procs = procs
        self.groups = {}
        for pid, (_, pgid, _) in procs.items():
            self.groups.setdefault(pgid, []).append(pid)


_PROCESS_CACHE = {}


def parse_proc_stat(text: str):
    """(ppid, pgid) from /proc/<pid>/stat, whose second field is a command name that may hold spaces and
    parentheses, so the fields are counted from the last ')'. O(len(text))."""
    fields = text[text.rindex(")") + 2:].split()
    return int(fields[1]), int(fields[2])


def read_proc_table() -> dict:
    """{pid: (ppid, pgid, command)} from /proc. One pass over the entries; O(P) for P processes."""
    table = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as stat:
                ppid, pgid = parse_proc_stat(stat.read())
            with open(f"/proc/{name}/cmdline", "rb") as raw:
                command = raw.read(PROC_COMMAND_BYTES).replace(b"\0", b" ").decode("utf-8", "replace").strip()
        except (OSError, ValueError, IndexError):
            continue  # the process ended while it was read
        table[int(name)] = (ppid, pgid, command)
    return table


def parse_ps_table(text: str) -> dict:
    """{pid: (ppid, pgid, command)} from `ps -axo pid=,ppid=,pgid=,command=` (macOS and other systems without
    /proc). Lines that do not parse are skipped. O(len(text))."""
    table = {}
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) >= 3 and all(NUMBER.match(p) for p in parts[:3]):
            table[int(parts[0])] = (int(parts[1]), int(parts[2]), parts[3] if len(parts) == 4 else "")
    return table


def read_process_table() -> dict:
    """The process table, or {} when it cannot be read (then nothing is the session's own)."""
    try:
        if os.path.isdir("/proc/self"):
            return read_proc_table()
        done = subprocess.run([PS_PATH, "-axo", PS_COLUMNS], capture_output=True, text=True, timeout=PS_TIMEOUT_S, check=True)
        return parse_ps_table(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def process_snapshot() -> Processes:
    now = time.monotonic()
    if not _PROCESS_CACHE or now - _PROCESS_CACHE["at"] > PROCESS_CACHE_S:
        _PROCESS_CACHE.update(at=now, snapshot=Processes(read_process_table()))
    return _PROCESS_CACHE["snapshot"]


def hook_pid() -> int:
    return os.getpid()


def is_shell_wrapper(command: str) -> bool:
    """`sh -c ...`: the shell a hook command line runs through. O(len(command))."""
    words = command.split()
    return bool(words) and os.path.basename(words[0]).lower() in SHELLS and shell_payload(words[1:]) is not None


def is_session_shell(command: str) -> bool:
    """The shell Claude Code starts for a Bash call: `<shell> -c source <config dir>/shell-snapshots/snapshot-... `.
    A hook or MCP launcher that merely has `sh -c` and `eval` in its line is not one. O(len(command))."""
    found = SNAPSHOT_SHELL.match(command)
    if not found or "c" not in found.group(1) or not is_shell_wrapper(command):
        return False
    snapshot = os.path.normpath(os.path.expanduser(found.group(2).strip("'\"")))
    return snapshot.startswith(os.path.join(os.path.normpath(str(config_dir(_ENV))), "shell-snapshots", "snapshot-"))


def runner_pid(snapshot: Processes):
    """The process that runs this hook: the nearest ancestor that is not an `sh -c` wrapper. None when the chain
    cannot be read. O(MAX_ANCESTORS)."""
    pid = hook_pid()
    for _ in range(MAX_ANCESTORS):
        entry = snapshot.procs.get(pid)
        parent = snapshot.procs.get(entry[0]) if entry else None
        if parent is None or entry[0] <= 1:
            return None
        pid = entry[0]
        if not is_shell_wrapper(parent[2]):
            return pid
    return None


def is_own_process(pid: int, root: int, snapshot: Processes) -> bool:
    """True when pid is below `root` through a Bash-tool shell that is a direct child of it. O(MAX_ANCESTORS)."""
    if pid <= 1 or pid == root:
        return False
    child = pid
    for _ in range(MAX_ANCESTORS):
        entry = snapshot.procs.get(child)
        if entry is None:
            return False
        if entry[0] == root:
            return is_session_shell(entry[2])
        child = entry[0]
    return False


def kill_request(args):
    """(signal name or number, upper case without SIG, or None for the default; targets), or None when the call is
    not in a plain form: a second option, or a dash word before `--`, could be read as another signal. O(len(args))."""
    signal, rest = None, list(args)
    if rest[:1] in (["-s"], ["-n"], ["--signal"]) and len(rest) > 1:
        signal, rest = rest[1], rest[2:]
    elif rest and rest[0].startswith("--signal="):
        signal, rest = rest[0].split("=", 1)[1], rest[1:]
    elif rest and SIGNAL_SPEC.match(rest[0]):
        signal, rest = rest[0][1:], rest[1:]
    if signal is not None:
        signal = signal.upper()
        signal = signal[3:] if signal.startswith("SIG") else signal
    targets = rest[1:] if rest[:1] == ["--"] else [t for t in rest if not t.startswith("-")]
    if not targets or len(targets) > MAX_KILL_TARGETS or (rest[:1] != ["--"] and len(targets) != len(rest)):
        return None
    return signal, targets


def written_plain(args, seg: Segment) -> bool:
    """True when every word of args was written in the command as bare letters, digits, "+", "=", or "-": no
    quote, escape, `$`, backtick, brace, or glob, so the shell passes exactly the text the guard read. The words
    are the tail of the segment's words; the guard's variable resolution never counts. O(len(args))."""
    n = len(args)
    return 0 < n <= len(seg.words) and seg.words[len(seg.words) - n:] == args and all(seg.plain[len(seg.plain) - n:])


def kill_is_harmless(args, seg: Segment) -> bool:
    """True for `kill -0 <pid>...` (no signal is sent), and for `kill [-TERM|-INT|-HUP|-KILL|-1|-2|-9|-15] <pid>...`
    when every pid, or every member of every process group `-- -<pgid>`, is the session's own process (see above).
    Every word must be a plain literal in the raw command, so `$pid`, `"$pid"`, `${pid:=1}`, `$((300+11))`, a command
    substitution, or a variable set earlier in the same command are never harmless: the shell can pass something
    else, even an option that changes the signal. Print the pid first, then kill it by number. Fails closed.
    O(targets * MAX_ANCESTORS + P) once per command for P processes."""
    request = kill_request(args)
    if request is None or not written_plain(args, seg):
        return False
    signal, targets = request
    if not all(DIGITS.match(t) for t in targets):
        return False
    if signal == "0":
        return True
    if signal is not None and signal not in STOP_SIGNALS:
        return False
    if not all(PID.match(t) or GROUP.match(t) for t in targets):
        return False
    snapshot = process_snapshot()
    root = runner_pid(snapshot)
    if root is None:
        return False
    for target in set(targets):
        pids = snapshot.groups.get(int(target[1:]), []) if target.startswith("-") else [int(target)]
        if not pids or not all(is_own_process(pid, root, snapshot) for pid in pids):
            return False
    return True


# ---------------------------------------------------------------- other tools

def split_words(name: str):
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w for w in re.split(r"[_\-\s]+", spaced) if w]


def string_values(value, depth=0):
    """(key, text) pairs for every string inside an MCP tool input."""
    if depth > 6:
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, str):
                yield str(k).lower(), v
            else:
                yield from string_values(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            yield from string_values(v, depth + 1)


def classify_mcp(tool_name: str, tool_input=None) -> str:
    parts = tool_name.split("__", 2)
    if len(parts) < 3 or not parts[2]:
        return "change"
    server, words = parts[1], split_words(parts[2])
    if len(words) > 1 and words[0].lower() == "browser":
        words = words[1:]
    verb = words[0].lower() if words else ""
    cls = "read" if verb in MCP_READ else "destroy" if verb in MCP_DESTROY else "change"
    if cls == "read" and SECRET_SERVER.search(server):
        cls = "secret"
    if any(w.lower() in MCP_SECRET_WORDS for w in words):
        cls = worst([cls, "secret"])
    for key, text in string_values(tool_input or {}):
        if any(h in key for h in MCP_SQL_HINTS):
            cls = worst([cls, classify_sql(text)])
        elif key in MCP_COMMAND_KEYS:
            cls = worst([cls, classify_bash(text, 1)])
        if (any(h in key for h in MCP_PATH_HINTS) or text.startswith(("/", "~", "./", "../"))) and is_secret_path(text):
            cls = worst([cls, "secret"])
    return cls


def normalized(path) -> str:
    text = str(path or "").replace("\\", "/")
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    return posixpath.normpath(text).casefold()


def edit_class(path) -> str:
    """Edits to the mode, the guard's own folder, or settings files, judged for the path as given and for where it really
    leads (a link into the guard's folder is the same file). The runtime folder, claude-crew.local.json, and decide.json
    are locked, denied in every mode: Claude changes them only through `ccrew` commands."""
    classes = [path_edit_class(path)]
    try:
        real = os.path.realpath(os.path.expanduser(str(path)))
    except (OSError, ValueError):
        real = None
    if real and real != str(path):
        classes.append(path_edit_class(real))
    cls = worst(classes)
    if cls == "locked":
        _LOCKED_FILES.append(str(path))
    return cls


def path_edit_class(path) -> str:
    norm = normalized(path)
    if not norm:
        return "unknown"
    parts = norm.split("/")
    name, parent = parts[-1], parts[-2] if len(parts) > 1 else ""
    grandparent = parts[-3] if len(parts) > 2 else ""
    if name == "claude-crew.local.json" or "/.claude/claude-crew/" in norm + "/":
        return "locked"
    if parent == "claude-crew" and (name in RUNTIME_FILES or fnmatch.fnmatchcase(name, SWITCH_STATE) or grandparent == ".claude"
                                    or os.path.exists(os.path.join(os.path.dirname(str(path)), "crew_guard.py"))):
        return "locked"
    if name == "managed-settings.json":
        return "change"
    if name in ("settings.json", "settings.local.json"):
        config = _ENV.get("CLAUDE_CONFIG_DIR")
        real_parent = os.path.realpath(os.path.dirname(os.path.expanduser(str(path)))).replace("\\", "/").casefold()
        if parent in (".claude", "claude") or real_parent.endswith("/.claude") or (
                config and real_parent == os.path.realpath(os.path.expanduser(config)).casefold()):
            return "change"
    return "unknown"


def classify(tool_name, tool_input) -> str:
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool_name == "Bash":
        return classify_bash(tool_input.get("command", ""))
    if tool_name in ("Read", "NotebookRead"):
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        return "secret" if is_secret_path(path) else "unknown"
    if tool_name == "Grep":
        return "secret" if is_secret_path(tool_input.get("path")) or is_secret_path(tool_input.get("glob")) else "unknown"
    if tool_name in EDIT_TOOLS:
        return edit_class(tool_input.get("file_path") or tool_input.get("notebook_path"))
    if isinstance(tool_name, str) and tool_name.startswith("mcp__"):
        return classify_mcp(tool_name, tool_input)
    return "unknown"


def decide(mode: str, cls: str, permission_mode=None):
    """The decision for a class. In strict and ask, a command the guard cannot classify is asked about when Claude
    Code's own permission mode would run it without a prompt (bypassPermissions, acceptEdits, auto, dontAsk)."""
    table = DECISIONS.get(mode, DECISIONS[DEFAULT_MODE])
    decision = table.get(cls, table["destroy"])
    if decision is None and cls == "unknown" and mode in ("strict", "ask") and permission_mode in NON_PROMPTING_MODES:
        return "ask"
    return decision


# ---------------------------------------------------------------- mode

def read_mode_file(path: Path):
    """(mode, warning). An unreadable or invalid file gives strict and a warning, never a looser mode."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return DEFAULT_MODE, f"crew-guard: {path} is unreadable ({exc.__class__.__name__}); using strict. Fix it with `ccrew mode`."
    mode = data.get("mode") if isinstance(data, dict) else None
    if mode not in MODES:
        return DEFAULT_MODE, f"crew-guard: {path} has no valid mode (strict, ask, or yolo); using strict. Fix it with `ccrew mode`."
    return mode, None


def find_local(env: dict, cwd: str):
    """The nearest .claude/claude-crew.local.json from the project directory (or cwd) upward."""
    start = env.get("CLAUDE_PROJECT_DIR") or cwd
    if not start:
        return None
    here = Path(start)
    for folder in [here] + list(here.parents):
        candidate = folder / LOCAL_MODE_FILE
        if os.path.lexists(candidate):
            return candidate
    return None


def config_dir(env: dict) -> Path:
    if env.get("CLAUDE_CONFIG_DIR"):
        return Path(env["CLAUDE_CONFIG_DIR"])
    home = env.get("HOME") or os.path.expanduser("~")
    return Path(home) / ".claude"


def project_key(env: dict, cwd: str) -> str:
    """The key of this project in the user's own config: the real path of the nearest folder with `.git`, from
    CLAUDE_PROJECT_DIR (else cwd) upward; else of the nearest folder with `.claude` other than the user's config folder;
    else of the starting folder. A link and its target are one project. O(depth) stat calls."""
    start = Path(os.path.realpath(env.get("CLAUDE_PROJECT_DIR") or cwd or "."))
    folders = [start] + list(start.parents)
    for folder in folders:
        if os.path.lexists(folder / ".git"):
            return str(folder)
    config = os.path.realpath(config_dir(env))
    for folder in folders:
        if (folder / ".claude").is_dir() and os.path.realpath(folder / ".claude") != config:
            return str(folder)
    return str(start)


def read_mode_object(path: Path):
    """(the JSON object in a mode file or None, a warning or None). Unreadable or not an object: (None, warning)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return None, f"crew-guard: {path} is unreadable ({exc.__class__.__name__}); using strict. Fix it with `ccrew mode`."
    if not isinstance(data, dict):
        return None, f"crew-guard: {path} has no valid mode (strict, ask, or yolo); using strict. Fix it with `ccrew mode`."
    return data, None


def global_mode(env: dict, cwd: str):
    """(mode, source, warning, file) from the user's config alone: this project's entry in mode.json (`projects`, keyed by
    project root), else mode.json's own mode, else strict. Invalid content gives strict and a warning."""
    path = config_dir(env) / GLOBAL_MODE_FILE
    if not os.path.lexists(path):
        return DEFAULT_MODE, "default", None, None
    data, warning = read_mode_object(path)
    if data is None:
        return DEFAULT_MODE, "global", warning, path
    invalid = f"crew-guard: {path} has no valid mode (strict, ask, or yolo); using strict. Fix it with `ccrew mode`."
    projects = data.get("projects")
    entry = projects.get(project_key(env, cwd)) if isinstance(projects, dict) else None
    if isinstance(entry, dict) and "mode" in entry:
        return (entry["mode"], "local", None, path) if entry["mode"] in MODES else (DEFAULT_MODE, "local", invalid, path)
    if "mode" not in data and "projects" in data:
        return DEFAULT_MODE, "default", None, None  # a file that only holds per-project entries
    return (data["mode"], "global", None, path) if data.get("mode") in MODES else (DEFAULT_MODE, "global", invalid, path)


def has_no_mode(path: Path) -> bool:
    """True for a local file that only holds `ccrew decide` settings (a decide key, no mode key): the permission mode
    then comes from the user's config. Any other file, readable or not, keeps its say."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and "mode" not in data and "decide" in data


def resolve_all(env: dict, cwd: str):
    """(mode, source, warning, note). The user's config sets the mode; the project folder's claude-crew.local.json may
    only tighten it, because a repository or an archive can write that file: a mode stricter than the config's is
    honoured (an unreadable file counts as strict), anything else is ignored and `note` says so."""
    mode, source, warning, file = global_mode(env, cwd)
    local = find_local(env, cwd)
    if local is None or has_no_mode(local):
        return mode, source, warning, None
    local_mode, local_warning = read_mode_file(local)
    if MODE_RANK[local_mode] < MODE_RANK[mode]:
        return local_mode, "local", local_warning or warning, None
    note = None
    if MODE_RANK[local_mode] > MODE_RANK[mode]:
        note = (f"crew-guard: {local} says {local_mode}, which is looser than the {mode} your config sets here, so it is "
                f"ignored (a project folder can be written by a repository). To use {local_mode} here, run "
                f"`ccrew mode {local_mode} --local` yourself.")
    return mode, source, local_warning or warning, note


def resolve_mode(env: dict, cwd: str):
    mode, source, warning, _ = resolve_all(env, cwd)
    return mode, source, warning


# ---------------------------------------------------------------- hook entry point

def reason_for(mode: str, source: str, cls: str, decision: str, note: str = None) -> str:
    """The reason shown with a deny or an ask; `note` (a project file ignored for being looser) is added to it."""
    text = reason_text(mode, source, cls, decision)
    return f"{text} {note}" if note and decision in ("deny", "ask") else text


def reason_text(mode: str, source: str, cls: str, decision: str) -> str:
    where = {"local": "this project", "global": "global", "default": "default"}[source]
    if cls == "locked" and _LOCK_BY_VARIABLE:
        return ("crew-guard: this command names claude-crew's config or runtime through a variable, a glob, or an expansion "
                "the guard cannot resolve, so it is blocked in every mode. Write the value literally (the real path of the "
                "file) and it is judged by what it is.")
    if cls == "locked" and _HARD_LIMIT:
        return (f"crew-guard: deleting {shown_names(_HARD_LIMIT)} is a hard limit, blocked in every mode and whatever "
                "`ccrew delete` says: a .git folder (any spelling or glob), the project root, a folder holding a "
                "repository, the home folder, the config folder, ~/.ssh and other secret folders, /, a folder above "
                "them, and secret files are never deleted by Claude. Do not work around it; if it really must go, the "
                "user does it.")
    if cls == "locked" and _LOCKED_FILES:
        decision_file = any(str(n).rstrip("/").rpartition("/")[2] in DECISION_FILES for n in _LOCKED_FILES)
        return (f"crew-guard: this call may change claude-crew's own files ({shown_names(_LOCKED_FILES)}), which is "
                "blocked in every mode. To read them, use `cat`, `ls`, `grep`, or the Read tool (a program that can also "
                "write, such as `sed`, `find`, or an interpreter, counts as a change); to change them, use the `ccrew` "
                "commands (`ccrew mode`, `ccrew decide`, `ccrew profile`, `ccrew delegate`, `ccrew delete`, "
                "`ccrew update`)" + ("; only the user can add a standing approval, by typing `! ccrew decide approve "
                                     "\"<text>\" --local|--global`." if decision_file else "."))
    if cls == "locked":
        return ("crew-guard: only the user can add a standing approval, in every mode (`! ccrew decide approve \"<text>\" "
                "--local|--global`); the same holds for turning the crew on or off for every project (`! ccrew on|off "
                "--global`) and for deleting credential files from trash/ (`! ccrew cleanup --trash --apply "
                "--include-secrets`). Do not work around it.")
    if decision == "deny" and mode == "yolo" and _UNRESOLVED:
        return (f"crew-guard: yolo mode ({where}) blocks a delete whose target it cannot know before the command runs "
                f"({shown_names(_UNRESOLVED)}): a variable, an unknown cd or launcher, xargs or find feeding rm, or a path "
                "another part of the command may create or relink. Rewrite it with literal paths (absolute, or after a "
                "literal cd), in a separate command; do not work around it.")
    if decision == "ask" and (_ASK_DELETE or _UNRESOLVED):
        return (f"crew-guard: {mode} mode ({where}) asks before deleting outside the project and its additional "
                f"directories, or a path it cannot resolve before the command runs "
                f"({shown_names(_ASK_DELETE + _UNRESOLVED)}); yolo does not ask.")
    if decision == "deny":
        return (f"crew-guard: {mode} mode ({where}) blocks this {cls} operation. Do not work around it; "
                f"only the user can change the mode, with `ccrew mode <strict|ask|yolo> --local|--global`. "
                f"If a variable hides part of the command, write the value literally.")
    if decision == "ask":
        return f"crew-guard: {mode} mode ({where}) asks before this {cls} operation."
    return f"crew-guard: {mode} mode ({where}) allows this {cls} operation."


def shown_names(names, limit: int = 3) -> str:
    """Up to `limit` distinct names, one line each without control characters, and how many more."""
    clean = (re.sub(r"[\x00-\x1f\x7f]+", " ", shown_word(str(n))) for n in names)
    unique = list(dict.fromkeys(n if len(n) <= 120 else "\u2026" + n[-119:] for n in clean))  # a path's end names it
    return ", ".join(unique[:limit]) + (f" and {len(unique) - limit} more" if len(unique) > limit else "")


def shown_word(word: str) -> str:
    """A word as the user typed it: the guard's placeholders back to `${NAME}`, `$(...)`, `<(...)`. O(len(word))."""
    return SAFE_VAR_MARK.sub(lambda m: "${" + m.group(1) + "}", word).replace(SUBST, "$(...)").replace(PSUBST, "<(...)")


def with_delete_floor(decision, mode: str):
    """strict and ask: a delete outside the project, or one whose target cannot be known before it runs, is asked about.
    yolo never asks (the user's rule): a delete outside the project with a known target runs, and one whose target
    cannot be known is denied (fail closed, so indirection cannot reach a hard limit; a deny is not a prompt)."""
    if decision not in (None, "allow"):
        return decision
    if mode == "yolo":
        return "deny" if _UNRESOLVED else decision
    return "ask" if (_ASK_DELETE or _UNRESOLVED) else decision


def output(decision, reason, context=None) -> str:
    body = {"hookEventName": "PreToolUse"}
    if decision:
        body["permissionDecision"] = decision
        body["permissionDecisionReason"] = reason
    if context:
        body["additionalContext"] = context
    return json.dumps({"hookSpecificOutput": body})


def run(stdin_text: str, env: dict):
    try:
        data = json.loads(stdin_text)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError:
        return output("deny", "crew-guard: the hook input is not valid JSON, so the call is blocked."), 0
    global _CURRENT_MODE, _CWD, _LOCK_BY_VARIABLE
    try:
        _LOCK_BY_VARIABLE = False
        for found in (_LOCKED_FILES, _HARD_LIMIT, _ASK_DELETE, _UNRESOLVED):
            found.clear()
        reset_delete_state()
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else env.get("PWD", "")
        mode, source, warning, note = resolve_all(env, cwd)
        _CURRENT_MODE = mode
        _ENV.clear()
        _ENV.update(env)
        _CWD = cwd if isinstance(cwd, str) else ""
        runaway = runaway_reason(data.get("tool_name"), data.get("tool_input"))  # every mode, yolo included
        if runaway:
            return output("deny", runaway, warning), 0
        cls = classify(data.get("tool_name"), data.get("tool_input"))
        decision = with_delete_floor(decide(mode, cls, data.get("permission_mode")), mode)
        if decision is None and not warning:
            return "", 0
        return output(decision, reason_for(mode, source, cls, decision, note) if decision else None, warning), 0
    except Exception as exc:  # fail closed: a guard bug must not let a call through
        return output("deny", f"crew-guard internal error ({exc.__class__.__name__}); the call is blocked. "
                              "Report it, or bypass hooks for one session with "
                              "`claude --settings '{\"disableAllHooks\": true}'`."), 0


def main() -> int:
    text, code = run(sys.stdin.read(), dict(os.environ))
    if text:
        sys.stdout.write(text + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
