"""crew-guard: claude-crew's PreToolUse hook. One decision point for the user's permission mode.

The mode (strict, ask, or yolo) comes from the user's config (claude-crew/mode.json: this project's entry, else
the top level), else strict; a project's .claude/claude-crew.local.json counts only when it is stricter. Each tool call is classified as read, unknown, change, destroy, or secret
(permissions.json holds the CLI catalog). strict and ask only ever restrict: they deny or ask, and leave
everything else to Claude Code's own rules, so a classification mistake can never make Claude Code looser than it
is without the guard. Only yolo allows. Anything the guard cannot parse, and anything that hides its target
behind an unresolved variable, is treated as the dangerous case; an internal error denies the call (fail closed).
crew_guard.py runs this file in its own namespace (SIBLINGS and MODULES come from there) and settles it. Standard library
only; Python 3.8+.
"""
from __future__ import annotations

import bisect
import fnmatch
import functools
import itertools
import json
import os
import posixpath
import sys
import time
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
BYPASS_HINT = "bypass hooks for one session with `claude --settings '{\"disableAllHooks\": true}'`."


def output(decision, reason, context=None) -> str:
    body = {"hookEventName": "PreToolUse"}
    if decision:
        body["permissionDecision"] = decision
        body["permissionDecisionReason"] = reason
    if context:
        body["additionalContext"] = context
    return json.dumps({"hookSpecificOutput": body})


from guard_lazy import re, shlex, shutil, subprocess
from guard_repo import agent_decides, safe_to_delete, targets_of
from guard_lexer import (MAX_READING_WORK, PSUBST, SECRET_VAR, SQ_DOLLAR, SUBST, TABLE_ASSIGNED, TABLE_OPERAND, Lexer, Nested, ParseError,
                         Segment, expansions, hazardous_expansion, raw_commands, spellings, subscript_commands)
from guard_vars import (CUT_OFF, DECLARERS, MAX_DECLARED_CHARS, MAX_DECLARED_VALUES, MAX_READINGS, NOT_WORKED_OUT, OPENING_ESCAPE, PLAIN_WORD, SUBSTITUTES, TAKEN, TEXT_RUNNERS,
                        Event, KnownValues, RiskyNames, arithmetic_events, array_events, array_orders, array_parts, array_program, assignments, call_events, descriptors,
                        events, expansion_events, function_names, keyword_arguments, list_items, outermost, own_options, parameters, plain_ssh,
                        setter_events, shell_operands, shown, takes_words, used_names, without_expansions, written_first)
from guard_options import (PIPE_IN, Effect, Expanded, Spec, awk_effects, awk_name_effects, compile_specs,
                           name_effects, program_texts, read_options, sed_effects)
from guard_paths import (ABOVE, CODE, CREW, INSIDE, PATH, SAFE_VAR_VALUE, SED, UNKNOWN, WORD, LinkCommand, Places, absolute, at_worst, fnmatch_pattern,
                         forms, glob_can_name_runtime, glob_text, has_crew, held_ways, is_ordinary, is_unknown_variable, known_places, link_source, linked_names, names_runtime,
                         paths_in, rooted, routes_of, routes_taken, through_link)
from guard_moves import (COPY_OPTIONS, CUTS_NAME, FED_FOLDER, FIND_ENDS, FOLDER_SUBST, HOLE, HOLE_SHAPE, MAX_FILLED_CHARS, PARALLEL_SETTERS, PARALLEL_VARIABLES,
                         PIPED_DIRNAME, PIPED_FOLDER, UNSETTLED, PrintedFolder, carried, find_starts, handed_words, hole_names, listed,
                         may_match, mixes_separators, passes_folder, pieces, program_name, read_moves, split_target, with_parts, without_folder)

CATALOG_PATH = HERE / "permissions.json"
MODES = ("strict", "ask", "yolo")
PLAN_TOOL = "ExitPlanMode"  # a plan waits for the user's own Accept or Reject: the guard answers it in no mode
DEFAULT_MODE = "ask"   # nothing set
SAFE_MODE = "strict"  # an unreadable or invalid value fails closed
# The 0.5.0 spellings of the ccrew verbs: each is judged exactly as the verb it renames.
VERB_ALIASES = {"confirmation": "mode", "agent-decision": "decide", "agent-profile": "profile"}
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
MAX_SPLIT_TEXTS = 8  # texts of one call that are read a second time, see as_written_class
MAX_DEPTH = 128  # nesting deeper than this is treated as destroy; each level costs O(n), so the bound keeps it linear
MAX_COMMAND_CHARS = 200_000
MAX_PATH_CHARS = 4096  # PATH_MAX on Linux; macOS allows 1024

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
SAFE_VAR_MARK = re.compile(re.escape(SAFE_VAR_VALUE) + r"\.([A-Za-z_][A-Za-z0-9_]*)\.")  # what resolve() writes for $HOME, $PWD, ...
SAFE_VARS = {"HOME", "PWD", "OLDPWD", "USER", "LOGNAME", "TMPDIR", "TMP", "TEMP", "SHELL", "CLAUDE_PROJECT_DIR",
             "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "HOSTNAME"}
FOLDER_VARS = tuple(sorted(SAFE_VARS - {"HOME", "PWD", "OLDPWD", "CLAUDE_PROJECT_DIR"}))  # guard_paths knows HOME, PWD, the project
SQL_DESTROY = re.compile(r"\b(drop|truncate|delete|dropdatabase|deleteone|deletemany|findoneanddelete|remove)\b", re.I)
SQL_CHANGE = re.compile(r"\b(insert|insertone|insertmany|update|updateone|updatemany|alter|create|createindex|"
                        r"createcollection|grant|revoke|merge|replace|replaceone|upsert|copy|findoneandupdate|"
                        r"bulkwrite|renamecollection)\b", re.I)
SQL_SHELL_ESCAPE = re.compile(r"\\(!|i\s|ir\s|o\s|copy\b|g\s*\||include)|\bsystem\s*\(|\bsource\s", re.I)
# The least class of each kind of effect in guard_options: from an option or operand, from awk text, and from sed text. What
# the value holds can only raise it (effect_class). A kind that has no floor is destroy.
OPTION_FLOORS = {"write": "unknown", "exec": "unknown", "keys": "unknown", "words": "unknown", "code": "unknown", "unknown": "unknown",
                 "change": "change", "message": "read", "program": "read", "posix_program": "read", "name": "read"}
AWK_FLOORS = {"write": "destroy", "exec": "destroy", "code": "unknown", "read": "read", "secret": "secret"}
SED_FLOORS = {"write": "unknown", "exec": "destroy", "read": "read"}
NAME_FLOORS = {**SED_FLOORS, "exec": "unknown"}  # a file name that is also a sed command: `error.log` runs `rror.log`
IN_PLACE_LIBRARIES = {"inplace", "inplace.awk"}  # part of gawk: with `-i inplace` it edits its files, like `sed -i`
POSIX_SWITCH = "POSIXLY_CORRECT"  # with it set, GNU programs stop reading options at the first operand
LESS_COMMAND = re.compile(r"[!#]|\|.", re.S)  # typed into less: `!command`, `#command`, `|<mark>command`
MCP_READ = {"get", "list", "search", "fetch", "read", "query", "find", "describe", "show", "status", "view", "lookup",
            "count", "snapshot", "take", "navigate", "wait", "hover", "console", "network", "tabs", "resize"}
MCP_DESTROY = {"delete", "remove", "destroy", "purge", "drop", "revoke", "uninstall", "wipe", "truncate", "archive"}
MCP_SECRET_WORDS = {"secret", "secrets", "token", "tokens", "credential", "credentials", "password", "passwords",
                    "passphrase", "apikey", "privatekey"}
MCP_SQL_HINTS = ("sql", "query", "statement")
MCP_COMMAND_KEYS = {"command", "cmd", "script", "cli_command", "shell_command", "commandline", "command_line"}
MCP_PATH_HINTS = ("path", "file", "uri", "dir", "filename")
NON_PROMPTING_MODES = {"bypassPermissions", "acceptEdits", "auto", "dontAsk"}  # Claude Code itself will not ask
REASSIGNS = re.compile(r"\b(for|read|readarray|mapfile|getopts|let|declare|typeset|local|export|readonly|eval|source|unset)\b|"
                       r"printf\s+(-\w+\s+)*-v|\(\(|\]=")
EXEC_CONFIG_KEY = re.compile(r"^(core\.(sshcommand|fsmonitor|pager|editor|askpass|hookspath|gitproxy)|alias\..+|"
                             r"diff\.(.+\.)?(command|textconv|external)|credential\.(.+\.)?helper|sequence\.editor|"
                             r"gpg\.(.+\.)?program|pager\..+|merge\..+\.driver|filter\..+\.(clean|smudge|process)|"
                             r"(uploadpack|receivepack)\..+|remote\..+\.(uploadpack|receivepack|proxy)|"
                             r"protocol\..+|url\..+\.insteadof|http\.proxy|include\.path|includeif\..+)=", re.I)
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
    "noglob": (set(), 0), "nocorrect": (set(), 0), "-": (set(), 0),  # zsh words in front of a command
    "exec": ({"-a"}, 0),
    "stdbuf": ({"-i", "-o", "-e", "--input", "--output", "--error"}, 0),
    "taskset": ({"--cpu-list"}, 1),
    "flock": ({"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"}, 1),
    "xargs": ({"-n", "-I", "-P", "-d", "-E", "-L", "-s", "-a", "--max-args", "--replace", "--max-procs", "--delimiter",
               "--eof", "--max-lines", "--max-chars", "--arg-file", "--process-slot-var"}, 0),
    "parallel": ({"-j", "--jobs", "-S", "--sshlogin", "--joblog", "-a", "--arg-file", "--delay", "--timeout", "-P",
                  "--max-procs", "--procs", "--retries", "--halt", "--halt-on-error", "--results", "--tagstring",
                  "--tmpdir", "--load", "--memfree", "--nice", "--env", "-n", "--max-args", "-N", "--max-replace-args",
                  "-s", "--max-chars", "-L", "-I", "-C", "--colsep", "-d", "--delimiter", "--wd", "--workdir"}, 0),
}
SSH_VALUE_OPTS = {"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R",
                  "-S", "-W", "-w", "-B"}
DOCKER_VALUE_OPTS = {"-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file", "--detach-keys", "-v", "--volume",
                     "-p", "--publish", "--name", "--network", "--net", "--mount", "--entrypoint", "-l", "--label",
                     "--platform", "-h", "--hostname", "--add-host", "--cpus", "-m", "--memory", "--gpus", "--pull",
                     "--restart", "--log-driver", "--log-opt", "--cap-add", "--cap-drop", "--device", "--ulimit",
                     "--shm-size", "--tmpfs", "--dns", "--expose", "--ipc", "--pid", "--security-opt", "--runtime",
                     "--stop-signal", "--stop-timeout", "--health-cmd", "--cidfile", "--group-add", "--link"}
DRY_RUN_VALUES = {"", "client", "server", "true", "all"}
# The mode and the guard itself: the model must not change them (only the user, through ccrew).
RUNTIME_FILES = {"crew_guard.py", "ccrew.py", "permissions.json", "mode.json", "update.py", "sessions.py",
                 "agent_watch.py", "cleanup.py", "progress.py", "decide.py", "gpu.py", "gpu_probe.mjs", "decide.json",
                 "update.json", "update.lock", "update.log", "crewoff.py", "crewoff.json", "prefs.py", "prefs.json",
                 "prefs.log", "guard_cache.py", "todo.py", "todo_core.py", "statusline.json"} | {f"{name}.py" for name in MODULES}
RUNTIME_TOOLS = {"ccrew", "ccrew.py", "update.py", "sessions.py", "agent_watch.py", "cleanup.py", "progress.py",
                 "decide.py", "gpu.py", "crewoff.py", "prefs.py", "todo.py"}
RUNTIME_SCRIPTS = RUNTIME_TOOLS - {"ccrew"}
SCRIPT_NAMES = RUNTIME_SCRIPTS | {"install.py"}
PY_FLAGS = re.compile(r"^-[IuBEsSOqbdvRP]+$")  # interpreter flags without a value, allowed before the script
# `chdir` is zsh's cd, but also a word that people search for: it counts only as a program with an operand
CHANGES_DIR = re.compile(r"(^|[\s;&|(`{])(cd|pushd|popd)(\s|$|[;&|)])|(?:^|[;&|(`{\n])[ \t]*(?:builtin[ \t]+)?chdir[ \t]+\S")
# `ccrew decide <verb>`: the decision mode and the standing approvals. Claude reads them, so only the user writes them.
DECIDE_READ_VERBS = {"status", "hook", "ask-gate", "ask", "manual", "revoke"}  # `approve` adds a standing approval, `auto` loosens
DECIDE_READ_OPTIONS = {"--json", "--help", "-h"}
# Names a write into the guard's folders or to the local file may hit; used for targets with a glob or an expansion.
# The specific ways code or a command names the decide tool. The bare word `decide` never matches: it is ordinary prose.
NAMES_DECIDE = re.compile(
    r"(?<![A-Za-z0-9_])decide\.(?:py|json|main|run_module)(?![A-Za-z0-9_])"             # decide.py, decide.json, decide.main
    r"|(?<![A-Za-z0-9_])(?:import|from|use|require)\s+(?:decide|crewoff)(?![A-Za-z0-9_])"  # import decide, from crewoff import
    r"|[\"'](?:decide|agent-decision)[\"']"                                           # 'decide' inside code: import_module("decide")
    r"|(?<![A-Za-z0-9_])(?:decide|agent-decision)(?![A-Za-z0-9_])\W+approve(?![A-Za-z0-9_])")  # decide approve
# `decide auto` in code, as in `os.system("ccrew decide auto")`: storing auto is the user's, like approve. Programs that
# carry prose (a commit message, an echo) are left out: there the two words are ordinary text.
NAMES_AUTO = re.compile(r"(?<![A-Za-z0-9_])(?:decide|agent-decision)(?![A-Za-z0-9_])\W+auto(?![A-Za-z0-9_-])")
PROSE_PROGRAMS = frozenset({"git", "gh", "echo", "printf"})
UNIQUE_GUARDED = frozenset({"crew_guard.py", "agent_watch.py", "decide.json", "claude-crew.local.json", "crewoff.py"})  # only claude-crew uses these
GENERIC_GUARDED = frozenset(RUNTIME_FILES) - UNIQUE_GUARDED  # update.py, permissions.json, mode.json, ... also names in other projects
GUARDED_NAMES = frozenset(RUNTIME_FILES | {"claude-crew.local.json"})
DECISION_FILES = frozenset({"decide.json", "decide.py", "claude-crew.local.json"})  # where standing approvals live
# The runtime files whose names are made up as they are written, as (start, end); generic names like mode.json:
STATE_FILES = (("crewoff", ".json"),  # the crew switch's state: crewoff.json and one crewoff-<session id>.json per session
               ("guard-", ".cache"))  # the guard's compiled code, which the hook runs, and its temporary file (guard_cache.py)
STATE_STARTS = tuple(start for start, _ in STATE_FILES)


def is_state_name(name: str) -> bool:
    """True when a lower-cased last path part is the name of a STATE_FILES file."""
    return name.startswith(STATE_STARTS) and any(len(name) >= len(start + end) and name.startswith(start) and name.endswith(end) for start, end in STATE_FILES)


def is_guarded_name(name: str) -> bool:
    """True when a lower-cased last path part is a guarded file name: one of GUARDED_NAMES or a STATE_FILES file."""
    return name in GUARDED_NAMES or is_state_name(name)


def glob_may_name_state(last: str) -> bool:
    """True when a glob (the last path part) could match a STATE_FILES file: its literal head, up to the first glob
    character, is a prefix of the start of the name or begins with it, and its literal tail fits the end. Fails closed
    (`cre*.json`, `crewoff-a*`, `*.cache`, `*`); `[s]pike.sh` has another tail."""
    head, tail = re.split(r"[*?\[]", last, maxsplit=1)[0], re.split(r"[*?\]]", last)[-1]
    return any((start.startswith(head) or head.startswith(start)) and (end.endswith(tail) or tail.endswith(end)) for start, end in STATE_FILES)


RUNTIME_NAMES = tuple(sorted(RUNTIME_FILES)) + tuple(f"{start}*{end}" for start, end in STATE_FILES)  # as globs, for guard_paths
SEDS = {"sed", "gsed"}
EDITS_MESSAGE = re.compile(r"-(?!-)\w*e|--ed")  # git commit -e, --edit; also `-mthe text`, which then stays judged
MV = ("mv", "gmv")
LINK_PROGRAMS = {"ln", "gln", *MV}  # they give a folder another name; so does `cp -s` or `cp -l`
COPIERS = {"cp", "gcp"}
COPY_AS_LINK = re.compile(r"-(?!-)\w*[sl]|--(?:sy|l)")
LINK_VALUE_OPTION = re.compile(r"-(?!-)\w*[tS]|--(?:su|t)")  # ln -t DIR, -S SUFFIX: the last word need not be the destination
NOT_ONE_WORD = re.compile(r"[^\w@%+=:,./~-]")  # what a text needs to be a command with words
MAX_POSSIBLE_PAYLOADS = 16  # words of a shell with an unknown option that are judged one by one (possible_payload_class)
MAX_COPIES = 512  # copies of segments with their variables filled in (filled_segments) in one command
RUNTIME = "~/.claude/claude-crew"  # what a word counts as when a limit or an operator hides its value and the value may be this folder
WORD_ENDS = re.compile(r"([\s'\";&|()<>=]+)")
WHOLE_VALUE = re.compile(r"(?:\[(?:[@*]|\$?\w+)\])?\}?")  # after a name: no operator, or one element or all of an array
SETTINGS_MARKS = (".claude/settings", "managed-settings")
READ_ONLY = {"cat", "less", "more", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "ag", "jq", "ls", "stat",
             "file", "diff", "cmp", "md5sum", "sha1sum", "sha256sum", "sha512sum", "b2sum", "bat", "batcat", "view",
             "test", "[", "[[", "readlink", "realpath", "basename", "dirname"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
HARMLESS_OUTPUTS = {"/dev/null", "/dev/stdout", "/dev/stderr", "-"}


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


@functools.lru_cache(maxsize=1)
def catalog_data() -> dict:
    """permissions.json, read once."""
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def risky_names() -> RiskyNames:
    return RiskyNames(catalog_data()["variables"])


@functools.lru_cache(maxsize=1)
def option_specs() -> dict:
    """{program: Spec} for guard_options.read_options, compiled when the first command needs one."""
    return compile_specs(catalog_data()["options"])


def catalog():
    """(exact program -> entry, [(glob, entry)]), loaded once."""
    global _CATALOG
    if _CATALOG is None:
        exact, globs = {}, []
        for name, spec in catalog_data()["clis"].items():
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
    return "*" in text or "?" in text or "[" in text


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


def matches_word(text: str, pattern: str) -> bool:
    """fnmatchcase(), without building a regular expression for the many patterns that hold no glob."""
    return fnmatch.fnmatchcase(text, pattern) if has_glob(pattern) else text == pattern


def phrase_at(words, positional, pos) -> bool:
    if pos + len(words) > len(positional):
        return False
    return all(matches_word(positional[pos + k].lower(), w) for k, w in enumerate(words))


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


def matches_only_longer(pattern: str, limit: int) -> bool:
    """True when every text a glob can match is longer than `limit` characters: `*` matches none, a `[...]` set (read
    as fnmatch reads it) and any other character exactly one. Long text with a `?` in it (a commit message, a URL) or
    `a[a[a[...` is ruled out as a flag here, because fnmatch takes quadratic time on it. O(len(pattern))."""
    least, i, sets = 0, 0, True
    while i < len(pattern) and least <= limit:
        ch = pattern[i]
        i += 1
        if ch == "*":
            continue
        least += 1
        if ch == "[" and sets:
            start = i + pattern.startswith("!", i)
            end = pattern.find("]", start + pattern.startswith("]", start))
            i, sets = (end + 1, True) if end >= 0 else (i, False)  # no `]` ahead: this and every later `[` is literal
    return least > limit


def match_rules(entry, args):
    """The rule class for a catalog program, as match_literal_rules, with globs resolved to the worst case.

    The shell expands an unquoted glob against file names, so `*pply` or `[-]-apply` becomes `--apply` when a
    file of that name exists. Each flag the rules test that a glob token can match is tried in its place, and the
    most severe result wins. O(G * F) extra matches for G glob tokens and F tested flags.
    """
    flags = glob_flags(entry)
    longest = max(map(len, flags), default=0)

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
        patterns = [p for p in (token, name) if not matches_only_longer(p, longest)]
        for flag in flags:
            if not (any(fnmatch.fnmatchcase(flag, p) for p in patterns)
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


# ---------------------------------------------------------------- Bash classification

_CURRENT_MODE = None  # set by run(); without it every request for a mode other than strict counts as loosening
_ENV = {}  # the hook's environment, set by run(): CLAUDE_CONFIG_DIR locates the settings it protects
_CWD = ""  # the tool call's working directory, set by run()
_CMD_REFERS = False  # the whole command being classified refers to the config or runtime (refers_to_guard)
_LOCK_BY_VARIABLE = False  # set while classifying: a write was locked only because a variable or glob may name the guard's files
_CMD_CHANGES_DIR = False  # the command being classified changes directory: relative script paths cannot be trusted
_LOCKED_FILES = []  # set while classifying: claude-crew files a locked write or edit names (for the deny reason)
_SPLIT_TEXTS = 0  # set while classifying: texts read a second time because line continuations split their operators
_USER_REQUESTS = []  # set while classifying: programs of a call that only the user may make, such as `ccrew decide approve`
_HARD_LIMIT = []  # set while classifying: what a delete would remove that no mode or setting allows (.git, home, /, ...)
_UNRESOLVED = []  # set while classifying: deletes whose target cannot be known before the command runs, and UNREAD
UNREAD = "a command crew-guard cannot read"
_ASK_DELETE = []  # set while classifying: deletes outside the project and its additional directories (asked in every mode)
_MKDIRS = []  # set while classifying: folders an earlier literal mkdir in the top-level list creates
_INSIDE_DELETES = []  # set while classifying: delete operands judged inside the project (asked when _MAY_RELINK)
_MAY_RELINK = False  # set while classifying: a segment other than a delete may create, move, or relink paths (H5)
_DELETES_SEEN = 0  # delete programs checked so far in this command: tells a delete segment from any other
_RELINK_BEFORE = False  # H5: a segment earlier in the top-level list may create or relink paths
_CMD_MENTIONS_CDPATH = False  # the command names CDPATH or may set variables out of sight (see classify_bash)
SETS_VARS = re.compile(r"(^|[\s;&|(`{])(readonly|set|\.|alias|enable|builtin)(\s|$)|(?<![A-Za-z_\"'\\])[A-Za-z_]+[\"'\\][A-Za-z_\"'\\]*=")  # O(n)
_DECLARED_SIZES = []  # set while classifying: lengths of the values of risky variables classified so far (declared_text_class)
_VALUE_DEPTH = None  # the nesting depth of the declared value being classified, else None (declared_command_class)
_KNOWN = KnownValues(lambda text: refers_to_guard([text.lower()]), (".claude", "claude-crew", "claude_config_dir", *sorted(UNIQUE_GUARDED)),
                     lambda path: by_folder(takes_runtime, path, current_places()))  # set while classifying: what the variables set anywhere in the command hold (note_variables)
_WRITTEN_ARRAYS = {}  # set while classifying: name -> words, for the arrays of the command whose words are known for sure (written_first)
_UNSURE = False  # set while classifying: some text cannot be read, or not for sure, so the command gets the raw sweep
_SWEEP_CUT = False  # set while classifying: the raw sweep stopped at its limit, so the command is locked unread (reason_text)
_DEFINED = set()  # names of the functions and aliases the command defines: their code may evaluate what they get (later_class)
_NAME = r"[^\s;&|(){}<>$`'\"\\]+"
FUNCTION_NAME = re.compile(rf"(?<![^\s;&|(){{}}])({_NAME})[ \t]*\([ \t]*\)|(?<![^\s;&|(){{}}])function[ \t]+({_NAME})")  # O(n)
# What the raw sweep classifies (sweep_class): about 0.1 ms for a simple command and 0.5 ms for a word of a delete, so at most
# about 2 s. A text of 190,000 characters holds about 2,000 lines of prose or 5,000 of code.
MAX_SWEPT, MAX_SWEPT_DELETE_WORDS = 8192, 4096
# bash and zsh builtins that take words as data or run what they are fed, and loops; not `echo`, which only prints
SHELL_BUILTINS = frozenset(""". [ [[ : alias autoload bg bindkey break caller cd compadd compgen complete compopt continue declare
dirs disown enable eval exit export false fc fg float for foreach functions getopts hash history integer jobs kill let limit local
logout mapfile nameref popd print printf private pushd pwd read readarray readonly repeat return select set setopt shift shopt
source stat strftime sysread test times true type typeset ulimit umask unalias unfunction unset unsetopt vared wait whence where which
zformat zmodload zparseopts zstat zstyle""".split())
# Every builtin and reserved word of bash 5.3 and zsh 5.9 (test_variables.py asks the shells): what is none of them runs outside the shell
SHELL_WORDS = SHELL_BUILTINS | KEYWORDS | HEADERS | frozenset("""- [[ ]] bind builtin bye chdir command comparguments compcall compctl compdescribe
compfiles compgroups compquote compset comptags comptry compvalues disable echo echotc echoti emulate end exec getln help in log nocorrect noglob
pushln r rehash sched suspend time trap ttyctl unhash unlimit zcompile zle zregexparse""".split())
SETS_NOTHING = frozenset({"echo", "test", "[", "cd", "pwd", "true", "false", ":", "exit", "return", "kill"})  # of these: whatever the words hold
PROMPT_OPTION = re.compile(r"-[A-Za-z]*P")  # zsh `print -P`, `print -rP`
_CMD_ENCODES = False  # the command holds an OPENING_ESCAPE, quoted or not (prompt_class)
_TEXT_SHELL = "bash"  # set while classifying: the shell that runs the text; "sh" for any that may not know [[ ]]
_PROMPT_HIDES = False  # set while classifying: a prompt that `print` may expand has or gets an OPENING_ESCAPE
_KEYWORD_ARGUMENTS = False  # the command turns on bash's `set -k`: NAME=value words after a program are assignments too
_READING_WORK = 0  # set while classifying: what the further readings of the segments cost so far (every_reading)
_CMD_SUBSTITUTES = False  # the command holds a $(...), a `...`, or a `$` that can start one, quoted or not (prompt_class)
_CMD_REPEATS = False  # the command has a loop or a function, so list order is not run order
REPEATS = re.compile(r"(^|[\s;&|(`{])(for|while|until|select|function)(\s|$)|\(\)\s*\{")
_SEG_CWD = None  # the folder the current segment runs in, tracked through literal cd/pushd; None when unknown
_SEG_GUARDED = ""  # the folder in or above claude-crew's own that the last cd names in its text, for when _SEG_CWD is None (guarded_folder)
# Programs that make links or move paths over others (H5): a later delete through such a path may land elsewhere.
# Redirects create regular files; interpreters and scripts could delete the target themselves, so they are not counted.
LINKERS = frozenset({"ln", "link", "mv", "cp", "rsync", "install", "rename", "tar", "bsdtar", "unzip", "7z", "7za",
                     "cpio", "pax", "ditto", "busybox", "toybox", "patch", "rclone", "unrar", "ar", "dpkg-deb", "stow", "mount"})
GIT_WRITES_TREE = frozenset({"checkout", "switch", "restore", "reset", "stash", "pull", "merge", "rebase", "clone",
                             "worktree", "apply", "am", "cherry-pick", "revert", "mv", "submodule", "read-tree"})
# The git commands that put no link in the work tree: any other one may, also an alias (may_link)
GIT_KEEPS_TREE = frozenset({"add", "annotate", "archive", "blame", "branch", "bundle", "cat-file", "check-attr", "check-ignore", "check-ref-format",
                            "clean", "commit", "commit-tree", "config", "count-objects", "describe", "diff", "diff-files", "diff-index", "diff-tree",
                            "fetch", "for-each-ref", "format-patch", "fsck", "gc", "grep", "hash-object", "help", "init", "interpret-trailers", "log",
                            "ls-files", "ls-remote", "ls-tree", "maintenance", "merge-base", "merge-tree", "name-rev", "notes", "patch-id", "prune",
                            "push", "range-diff", "reflog", "remote", "repack", "rev-list", "rev-parse", "rm", "shortlog", "show", "show-branch",
                            "show-ref", "status", "stripspace", "symbolic-ref", "tag", "update-index", "update-ref", "var", "verify-commit",
                            "verify-tag", "version", "whatchanged", "write-tree"})
CD_WORDS = frozenset({"cd", "pushd", "popd"})
_BEEN_IN = {}  # set while classifying: the folders that a `cd` of the command leads to, None for one that is not known (names_guarded_here)
MAX_BEEN_IN = 16  # with more folders, a name is not looked up in each of them
MOVES_PROGRAM = re.compile(r"-[CD]|--(?:cd|cwd|chdir|dir|prefix|wd|work)")  # options that run a program in another folder
NO_PATH = re.compile(r"[^\w.@%+/-]")  # what ends a path in the text of a runner: `cp a sub/x.py` in one word
RUNS_BESIDE = re.compile(r"(?<![&<>|])&(?![&>])|(?<!\|)\|(?!\|)|\bcoproc\b")  # a part that runs beside the others
# A program word that names its program: no expansion, glob, brace, or placeholder of xargs, nor anything the lexer left unread
PLAIN_PROGRAM = re.compile(r"\[\[?|!|(?:~/)?[\w./:@+,-]+")
_LINKERS_SEEN = 0  # set while classifying: program words so far, behind wrappers too, that may put a link in the way (may_link)
_RELINKERS = 0  # set while classifying: segments and hidden scripts so far that may do so
_RELINKS_INSIDE = False  # set while classifying: one of them stands in a substitution, so it is not known when it runs
_LINKS_TRUSTED = False  # set while classifying: may_be_relinked() has answered no
# The only programs that may stand beside a launcher or container whose folder is trusted: they put nothing in its place (moves_nothing)
SETTLED = frozenset({":", "[", "cat", "cd", "echo", "head", "ls", "mkdir", "printf", "pwd", "sleep", "tail", "test", "true", "wc"})
NOT_LITERAL = re.compile(r"[*?\[{(<>]")  # what may make a glob, a list, or a process substitution of a word
_UNSETTLED = 0  # set while classifying: other programs, and writes to a file, so far, without what runs in a trusted launcher (in_launcher)
_TRUSTED = 0  # set while classifying: launchers and containers so far whose folder is trusted (noted_trust)
_FOLDERS_UNSURE = False  # another part of the command is not settled, so no folder of a launcher is trusted
_CMD_RELINKS_BESIDE = False  # one of them runs beside other parts, in a substitution, or in a script that is not visible
_WRITES = []  # set while classifying: (Places, [(text, role)]) of every segment that may write (settle_links)
_LINKS = []  # set while classifying: (program, its words, Places) of every segment that links or moves (settle_links)
_MOVES = []  # set while classifying: (Move, Places) of every program that moves or copies something (settle_links)
_FEEDS = []  # set while classifying: (words, heredoc text or None, whether it prints to no file, whether a program may get a folder that it prints, Places) of every segment, whose lists may fill a placeholder
_HOLES = set()  # set while classifying: the replacement strings of xargs -I and parallel -I
_FOLDERS = set()  # set while classifying: the words that hold a substitution with a `dirname` in it, and the variables that get one
_CMD_REASSIGNS = False  # the command can set variables in ways that remember() does not follow (REASSIGNS), so $PWD may be anything (lies_below)
_CMD_ONLY_PWD = False  # every substitution of the command prints the current folder (CURRENT_FOLDER), so one in a word is that (lies_below)
_CMD_PIPES_FOLDER = False  # the command has a `dirname` that is not the program of a substitution, so any word may get what it prints
_GIVEN = {}  # set while classifying: name -> the Events that set it (list_readings)
_DELETES = []  # set while classifying: (operand, Places) for every operand of a delete program (settle_links)
_ONCE = {}  # per command: what once_per_command() functions read from the disk or the environment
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


def once_per_command(answer):
    """Keep the answers of a function until the next command: a long command asks the same for every segment."""
    @functools.wraps(answer)
    def kept(*args):
        key = answer, args, _CWD, _ENV.get("HOME"), _ENV.get("CLAUDE_CONFIG_DIR"), _ENV.get("CLAUDE_PROJECT_DIR")
        if key not in _ONCE:
            _ONCE[key] = answer(*args)
        return _ONCE[key]
    return kept


@once_per_command
def trusted_runtime_dirs() -> set:
    """Where claude-crew's runtime really lives: next to this guard, <config>/claude-crew, <project>/.claude/claude-crew."""
    return installed_runtime_dirs() | {os.path.dirname(os.path.realpath(__file__))}


@once_per_command
def session_places() -> Places:
    """The folders guard_paths needs that are the same for the whole command."""
    return Places(home=_ENV.get("HOME") or os.path.expanduser("~"), config=_ENV.get("CLAUDE_CONFIG_DIR") or "",
                  project=_ENV.get("CLAUDE_PROJECT_DIR") or _CWD, runtime_names=RUNTIME_NAMES,
                  variables=tuple((name, _ENV[name]) for name in FOLDER_VARS if (_ENV.get(name) or "").startswith("/")))


def current_places() -> Places:
    """session_places with the folder of the segment being classified."""
    return session_places()._replace(cwd=_SEG_CWD or "")


def possible_places() -> list:
    """current_places(), and when the folder is not known also the one that the last `cd` names (guarded_folder): what may write
    is judged in both, so the second one can only raise the class."""
    places = current_places()
    return [places] if places.cwd or not _SEG_GUARDED else [places, places._replace(cwd=_SEG_GUARDED)]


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
    """The class of a command, or of one nested in it (`depth`). When some part cannot be read, or the shells may read it
    differently, the whole command also gets the raw sweep, once."""
    if not isinstance(command, str):
        return "destroy"
    if depth:
        return classify_text(command, depth) if isinstance(command, Nested) else classify_script("sh", command, depth)
    global _CMD_RELINKS_BESIDE, _FOLDERS_UNSURE
    _CMD_RELINKS_BESIDE, _FOLDERS_UNSURE = False, False
    cls = classify_whole(command)
    relinks_beside = _LINKS_TRUSTED and (_RELINKS_INSIDE or _RELINKERS and any(map(RUNS_BESIDE.search, spellings(command))))
    folders_unsure = _TRUSTED > 0 and bool(_TRUSTED > 1 or _UNSETTLED or _DEFINED or _KNOWN.repeats or _KNOWN.values)
    if relinks_beside or folders_unsure:  # what was judged before the rest of the command was seen does not hold: judge all again
        _CMD_RELINKS_BESIDE, _FOLDERS_UNSURE = _CMD_RELINKS_BESIDE or bool(relinks_beside), folders_unsure
        cls = worst([cls, classify_whole(command)])
    return cls


def sets_risky_name() -> bool:
    """True when the command sets a variable, such as PATH, that changes what a program runs. O(names the command sets)."""
    return any(risky_names().kind(name) is not None for name in _KNOWN.values)


def classify_whole(command: str) -> str:
    """The class of a whole command, for what is known in _CMD_RELINKS_BESIDE and _FOLDERS_UNSURE."""
    global _SEG_CWD, _SEG_GUARDED, _TEXT_SHELL
    reset_delete_state()
    _TEXT_SHELL = "bash"
    _SEG_CWD, _SEG_GUARDED = first_folder(), ""
    classes = [classify_text(command, 0)]
    if _KNOWN.left_out:
        classes += [unreadable(command), array_literals_class()]
    if _UNSURE:
        classes.append(sweep_class(command))
    if _PROMPT_HIDES:
        classes += [sweep_class(OPENING_ESCAPE.sub(" \n ", text)) for text in spellings(command)]  # an escape may start or end a command
    settle_deletes()
    return worst(classes + [settle_links()])


def classify_script(shell: str, command: str, depth: int) -> str:
    """The class of a text that this shell runs. A `$(...)` in it is a Nested, which the same shell runs."""
    global _TEXT_SHELL
    before, _TEXT_SHELL = _TEXT_SHELL, shell
    try:
        return classify_text(command, depth)
    finally:
        _TEXT_SHELL = before


def classify_text(command: str, depth: int) -> str:
    """The class of what the lexer reads in a command."""
    if depth > MAX_DEPTH or len(command) > MAX_COMMAND_CHARS:
        return unreadable(command)
    if not command.strip():
        return "unknown"
    command = as_shell_text(command)
    texts = spellings(command)
    global _CMD_CHANGES_DIR, _CMD_REFERS, _CMD_REPEATS, _CMD_MENTIONS_CDPATH, _CMD_SUBSTITUTES, _CMD_ENCODES, _KEYWORD_ARGUMENTS
    global _READING_WORK, _SPLIT_TEXTS, _CMD_PIPES_FOLDER, _CMD_ONLY_PWD, _CMD_REASSIGNS, _RELINKS_INSIDE
    if depth == 0:
        _CMD_REASSIGNS = any(map(REASSIGNS.search, texts))
        _CMD_PIPES_FOLDER = any(map(PIPED_DIRNAME.search, texts))
        _CMD_ONLY_PWD = not any(re.search(r"\$\(|`|\bpwd\s*\(|\balias\b|function", CURRENT_FOLDER.sub("", text)) for text in texts)
        _KEYWORD_ARGUMENTS, _READING_WORK, _SPLIT_TEXTS = False, 0, 0
        _CMD_SUBSTITUTES, _CMD_ENCODES = (any(map(pattern.search, texts)) for pattern in (SUBSTITUTES, OPENING_ESCAPE))
        _DECLARED_SIZES.clear()
        _KNOWN.clear(session_places().home, any(map(REPEATS.search, texts)), known_places(session_places()).installed)
        _DEFINED.clear()
        _CMD_REPEATS = _KNOWN.repeats or any(map(delete_runs_concurrently, texts))
        # CDPATH can send `cd name` elsewhere; it may be set out of sight (export CDP""ATH=/, source, set -a, readonly,
        # `.`), so any construct that can set a variable counts, not only the literal name
        _CMD_MENTIONS_CDPATH = any("CDPATH" in t or REASSIGNS.search(t) or SETS_VARS.search(t) for t in texts)
        _CMD_CHANGES_DIR = any(CHANGES_DIR.search(t) for t in texts)
        _CMD_REFERS = refers_to_guard([t.lower() for t in texts])
    global _SEG_CWD
    lexer, start_cwd, deleting, defining = Lexer(command), _SEG_CWD, texts, texts
    try:
        segments, nested = lexer.run()
        deleting, defining = shell_texts(lexer, segments, nested, texts)
    except (ParseError, ValueError, RecursionError):
        segments = None
    if any(map(deletes_a_group, deleting)):
        _UNRESOLVED.append("a glob group crew-guard cannot read")  # `rm -rf @(.git)`, zsh `.gi(t)`: the lexer splits them
    if depth == 0:
        _DEFINED.update(defined_names(defining))
    try:
        if segments is None:
            raise ParseError("the lexer cannot read it")
        if depth == 0 and not _CMD_REPEATS and not any("coproc" in t for t in texts):
            note_unread(segments)
        segments = every_reading(segments)
        variables, raw_values, classes = {}, [], [note_variables(texts, segments, nested, depth)]
        if lexer.unsure():
            classes.append(unsure_class())
        stable = not any(REASSIGNS.search(t) for t in texts)  # for, read, printf -v, export...: a value can change out of sight
        upstream = {}
        for readings in segments:
            seg = readings[0]
            track_cd([reading.words for reading in readings])
            if depth == 0 and not _CMD_REPEATS:
                track_mkdir([reading.words for reading in readings])
            classes += [seg.floor, later_class(seg.array_words + seg.qualifiers, depth)] + [arithmetic_class(text, depth) for text in seg.arithmetic]
            if seg.words and all(ASSIGNMENT.match(w) for w in seg.words):
                words = seg.every_word()
                remember(words, variables, raw_values)
                if not (seg.outputs or seg.inputs):  # `X=1 > file` still writes the file
                    classes += [later_class(words, depth), variable_class(assignments(words), depth)]
                    continue
            for reading in readings:
                forms = written_forms(reading) if depth == 0 else []
                judge = functools.partial(reading_class, reading, variables, stable, depth)
                classes.append(limits_only(judge) if forms else judge())
                classes += [reading_class(form, variables, stable, depth) for form in forms]
            if any(feeds_reader(reading.words) for reading in readings) and SECRETISH.search(" ".join(upstream)):
                classes.append("secret")  # names chosen upstream and read by xargs or while-read: assume a secret
            upstream.update(dict.fromkeys(word for reading in readings for word in reading.words))
        for inner in nested:  # classified after the list, so the folder at their position is not known once it moved
            if _SEG_CWD != start_cwd:
                _SEG_CWD = None
            before, relinkers = _SEG_CWD, _RELINKERS
            classes.append(classify_bash(inner, depth + 1))
            _RELINKS_INSIDE = _RELINKS_INSIDE or _RELINKERS != relinkers
            if _SEG_CWD != before:
                _SEG_CWD = None
        if any("((" in t or "$[" in t for t in texts) and any("$(" in v or "`" in v for v in raw_values):
            classes.append("destroy")  # arithmetic evaluates a stored $(...)
    except (ParseError, ValueError, RecursionError):
        classes = [unreadable(command)]
    if lexer.source.split:
        classes.append(as_written_class(lexer, depth, start_cwd))
    return worst(classes)


def defined_names(texts) -> set:
    """The names of the functions that the texts define. O(their length)."""
    return {name for text in texts for found in FUNCTION_NAME.findall(text) for name in found if name}


RUN_HERE = {".", "source", "eval", "trap"}  # what runs text in this shell, so a function in the text is one of the command
GIT_RECORDS = {"add", "commit", "status", "diff"}
# A file that git or a new shell runs or reads by itself: a hook (`githooks/x`, `lefthook.yml`, not a webhook), `.gitconfig`, `.bashrc`
USED_UNSEEN = re.compile(r"(?:^|/)\.(?:git|[^/]*(?:rc|env|profile|login|logout)$)|(?<!web)hook|husky", re.I)


def shell_texts(lexer: Lexer, segments, nested, texts: tuple) -> tuple:
    """`texts`, the spellings of a command, without the heredoc bodies that are proven to be no shell text: (as the check for
    deletes needs them, as the names of functions are looked for). For the first a body stays unless the whole command only
    writes, reads, and records files; for the second unless nothing in it runs a text in this shell. O(len(command))."""
    if lexer.known or lexer.unsure() or lexer.source.split or not any(seg.bodies for seg in segments):
        return texts, texts  # `known`: the places count in the text around it
    notes = code = ()
    if not nested and all(map(only_records, segments)):
        folders = named_folders(segments)
        notes = [span for seg in segments if folders and is_known_file(folders, seg.outputs) for span in seg.bodies]
    if all(hasattr(inner, "segments") for inner in nested) and not any(map(runs_here, [*segments, *nested_segments(nested)])):
        code = [span for seg in segments if defines_nothing(seg) for span in seg.bodies]
    return without_spans(lexer.text, notes, texts), without_spans(lexer.text, code, texts)


def without_spans(command: str, spans, texts: tuple) -> tuple:
    """The spellings of the command without the (start, end) parts; `texts` when there are none. O(len(command))."""
    if not spans:
        return texts
    cuts = sorted(spans)
    starts, ends = [0] + [end for _, end in cuts], [start for start, _ in cuts] + [len(command)]
    return spellings("".join(command[start:end] for start, end in zip(starts, ends)))


def only_records(seg: Segment) -> bool:
    """True when a segment cannot run a file or change what a program name means: its program only reads, or it is a git command
    that records files, and it sets no variable that a program obeys (PATH, GIT_PAGER). O(length of the words)."""
    command = command_words(seg.words)
    if seg.floor != "read" or seg.alternatives or seg.arithmetic or any(risky_names().kind(e.name) for e in assignments(seg.words)):
        return False
    if command[:1] == ["git"]:
        return "".join(command[3:4] if command[1:2] == ["-C"] else command[1:2]) in GIT_RECORDS
    return not command or command[0] in PURE_READERS | {"cd", "mkdir"}


def named_folders(segments) -> str:
    """The working folder and the target of every `cd`, joined to one text: a file of the command may be in any of them (a
    subshell and `cd ..` go back). "" when the working folder is not known or a `cd` goes back to one. O(their length)."""
    targets = [word for command in (command_words(seg.words) for seg in segments) if command[:1] == ["cd"] for word in command[1:]]
    return "/".join([_SEG_CWD, *targets]) if _SEG_CWD and "-" not in targets else ""


def is_known_file(folders: str, outputs) -> bool:
    """True for the one target of `cat > FILE` when it and the folders it may be in are written out, and neither git nor a
    shell uses the file by itself."""
    path = "/".join([folders, *outputs])
    return (len(outputs) == 1 and not has_expansion(path) and not has_glob(path) and SUBST not in path and PSUBST not in path
            and not USED_UNSEEN.search(path))


def defines_nothing(seg: Segment) -> bool:
    """True when what the segment reads defines no function of a shell: it goes to a file or is the code of an interpreter."""
    command = command_words(seg.words)
    return command == ["cat"] and len(seg.outputs) == 1 or bool(command) and is_interpreter(os.path.basename(command[0]).lower())


def runs_here(seg: Segment) -> bool:
    """True when a segment may run a text in this shell or in one whose text is part of the command. O(length of the words)."""
    command = command_words(seg.words)
    while command[:1] in (["command"], ["builtin"]):
        command = command[1:]
    return bool(command) and (command[0] in RUN_HERE or has_expansion(command[0]) or any(os.path.basename(word).lower() in SHELLS for word in command))


def reading_class(seg: Segment, variables: dict, stable: bool, depth: int) -> str:
    """The class of one reading of a segment, with its variables filled in as far as they are known (fill_in), and of its copies."""
    copies = filled_segments(seg) if _VALUE_DEPTH is None else []  # value_class has read a declared value in every way
    joined = joined_arrays_class(seg, depth) if _VALUE_DEPTH is None else "read"
    fill_in(seg, variables, stable)
    return worst([joined] + [classify_segment(form, depth) for form in [seg, *(filled for filled in copies if not same_words(filled, seg))]])


def joined_arrays_class(seg: Segment, depth: int) -> str:
    """The class, when it is secret or locked, of the words of an array as a command of their own, for an array that is only a part of
    the word that names the program (x"${A[@]}") or of a text that a shell runs (sh -c "x ${A[*]}"). The text of the whole word
    does not settle for a large array. O(length of the lists), which KnownValues limits."""
    command = command_words(seg.words)
    may_run = command if command and os.path.basename(command[0]).lower() in TEXT_RUNNERS else command[:1]
    forms = [seg.with_words(list(words), [True] * len(words)) for words in dict.fromkeys(_KNOWN.joined_lists(may_run)) if words]
    return worst(["read"] + [limits_only(functools.partial(classify_segment, form, depth)) for form in forms])


def as_written_class(lexer: Lexer, depth: int, start_cwd) -> str:
    """The class of a text with operators that line continuations split, for zsh, which does not join them (`<<\\` and `-E` on
    the next line), or with more text right behind an array: `a=(1)rm x` is an assignment and a command there. A payload
    inside another doubles the work each time, so a call with more than MAX_SPLIT_TEXTS such texts counts as unreadable."""
    global _SEG_CWD, _SPLIT_TEXTS
    _SPLIT_TEXTS += 1
    if _SPLIT_TEXTS > MAX_SPLIT_TEXTS:
        return unreadable(lexer.text)
    joined_cwd, _SEG_CWD = _SEG_CWD, start_cwd
    try:
        cls = classify_bash(lexer.as_written(), depth + 1)
    except (ParseError, RecursionError):
        cls = unreadable(lexer.text)
    if lexer.unsure():
        cls = worst([cls, unsure_class()])
    if _SEG_CWD != joined_cwd:
        _SEG_CWD = None
    return cls


def note_unread(segments) -> None:
    """Note the segments of a whole command that print to the terminal only: no segment writes a file, and no pipe comes
    after them. What a nested command prints may be read around it, so this is not for one. O(segments)."""
    if all(HARMLESS_OUTPUTS.issuperset(seg.outputs) for seg in segments):
        last_piped = max((at for at, seg in enumerate(segments) if seg.piped), default=0)
        for seg in segments[last_piped:]:
            seg.is_read = False


def every_reading(segments) -> list:
    """For each segment the list of its readings (Segment.readings), itself first: what every check of a command's words goes
    through. ParseError, so unreadable(), when the readings of one tool command cost more than MAX_READING_WORK."""
    global _READING_WORK
    work = sum(seg.reading_work() for seg in segments)
    _READING_WORK += work
    if work and _READING_WORK > MAX_READING_WORK:
        raise ParseError("too many readings")
    return [seg.readings() for seg in segments]


def fill_in(seg: Segment, variables: dict, stable: bool) -> None:
    """Put the known values of variables in the words and the redirects of a segment. O(their length)."""
    written, seg.written = seg.words, {}
    seg.words = [resolve(w, variables, stable) for w in written]
    for before, after in zip(written, seg.words):
        if before != after:
            seg.written.setdefault(after, []).append(before)
            if before in _FOLDERS:
                _FOLDERS.add(after)
    seg.inputs = [resolve(w, variables, stable) for w in seg.inputs]
    seg.outputs = [resolve(w, variables, stable) for w in seg.outputs]


def as_shell_text(command: str) -> str:
    """A string handed to sh -c, eval, or ssh is expanded there, so a quoted `$` counts again. Text without one is returned
    as it is: a nested command carries what the lexer already found in it."""
    return command.replace(SQ_DOLLAR, "$") if SQ_DOLLAR in command else command


def unsure_class() -> str:
    """Rule U: the shells may read this text differently, so the whole command gets the raw sweep, and it is no read."""
    global _UNSURE
    _UNSURE = True
    return "unknown"


def unreadable(command: str) -> str:
    """A command the guard cannot read is destroy, and locked when it names claude-crew's runtime folder. What it may delete
    cannot be known, so yolo denies it too (fail closed). The raw sweep looks for what else it may do."""
    unsure_class()
    _UNRESOLVED.append(UNREAD)
    if names_runtime(command, CODE, current_places()):
        _LOCKED_FILES.append("in a command crew-guard cannot parse")
        return "locked"
    return "destroy"


def sweep_class(command: str) -> str:
    """The raw sweep: the worst class of every simple command the text may hold when its quotes are ignored, each in the
    folder the ones before it lead to. The first locked one ends it. More than MAX_SWEPT commands, or MAX_SWEPT_DELETE_WORDS
    words in those that name a delete program, are locked: what is not classified may be what no mode allows. The readings get
    a limit of their own (every_reading). O(len(command)) plus the classification of that many commands."""
    global _SEG_CWD, _SWEEP_CUT, _READING_WORK
    seen, delete_words, classes, _READING_WORK = set(), 0, [], 0
    for pieces in raw_commands(command):
        _SEG_CWD = first_folder()
        for piece in pieces:
            if (_SEG_CWD, piece) in seen:
                continue
            seen.add((_SEG_CWD, piece))
            delete_words += len(piece.split()) if DELETE_WORD.search(piece) else 0
            if len(seen) > MAX_SWEPT or delete_words > MAX_SWEPT_DELETE_WORDS:
                _SWEEP_CUT = True
                return "locked"
            classes.append(classify_text(piece, 1))
            if classes[-1] == "locked":
                return "locked"
    return worst(classes)


def first_folder() -> str:
    """The folder a command starts in."""
    return posixpath.normpath(_CWD or os.getcwd())


def later_class(words, depth: int) -> str:
    """Rule L: the class of the commands in a subscript that quotes keep for later, a[$(cmd)], in words that a shell may
    evaluate again (held_commands_class)."""
    return held_commands_class(words, _KNOWN.may_run_subscript, subscript_commands, depth)


PARENTHESES_OUT = str.maketrans("()", "  ")


def arithmetic_class(text: Nested, depth: int) -> str:
    """The class of what dash runs for a ((...)) (Lexer.arithmetic_command), as it is written and with the known variables filled
    in: X='rm -rf d'; (($X)). A value that ends the (( early, or that cannot be read, is unreadable. The folder stays, because
    it is a subshell. O(len(text)) plus the bounded work of the readings."""
    global _SEG_CWD
    readings = _KNOWN.readings(Event("", str(text), False)) if "$" in text else []
    commands, folder, classes = [text], _SEG_CWD, [unreadable(text)] if readings is None else []
    for reading in readings or []:
        found = arithmetic_commands(reading) if reading != text else []
        if found is None:
            classes.append(unreadable(reading))
            found = [reading.translate(PARENTHESES_OUT)]  # to dash they are characters of a word: rm -rf ~ )
        commands += found
    for command in commands:
        classes.append(classify_bash(command, depth + 1))
        _SEG_CWD = folder
    return worst(classes)


def arithmetic_commands(text: str):
    """The commands of a ((...)) with this text, or None when it cannot be read or ends before the text does. O(len(text))."""
    lexer = Lexer(f"(({text}))")
    try:
        segments, nested = lexer.run()
    except ParseError:
        return None
    if lexer.source.closing.get(1) != len(text) + 2:
        return None
    return [command for seg in segments for command in seg.arithmetic] + nested


def prompt_class(args, depth: int) -> str:
    """The class of the commands in the text of zsh's `print -P`: it is expanded as a prompt, where promptsubst runs
    $(...). An expansion may be the -P, and what it holds may stand elsewhere in the command, so any expansion counts as a
    -P, and the command gets the raw sweep when a $(...) or a `$` that can start one is anywhere in it. With an
    OPENING_ESCAPE there or in the text, what runs is hidden: destroy, unresolved, and classify_bash sweeps what stands
    between such escapes. O(length of the words) plus the bounded work of the readings."""
    global _PROMPT_HIDES
    hidden = any(map(has_expansion, args))
    if not hidden and not any(map(PROMPT_OPTION.match, args)):
        return "read"
    if hidden and (_CMD_ENCODES or _KNOWN.hold_opening_escape()) or OPENING_ESCAPE.search(" ".join(args)):
        _PROMPT_HIDES = True
        _UNRESOLVED.append("text that print expands as a prompt")
        return worst([unsure_class(), "destroy"])
    doubt = unsure_class() if hidden and _CMD_SUBSTITUTES else "read"
    return worst([doubt, held_commands_class(args, _KNOWN.may_run_text, expansions, depth)])


def held_commands_class(words, may_run, reader, depth: int) -> str:
    """The class of the commands that `reader` finds in words, as written and with the known variables filled in
    (KnownValues.readings) where `may_run` says that can matter; when these do not settle it is destroy.
    O(length of the words) plus the bounded work of the readings."""
    texts = {}
    for word in map(shown, words):
        texts[word] = None
        event = Event("", word, False)
        if _KNOWN.values and "$" in word and may_run(event):
            filled = _KNOWN.readings(event)
            if filled is None:
                return unreadable(word)
            texts.update(dict.fromkeys(filled))
    commands, doubt = commands_in(texts, reader)
    return worst([doubt] + [classify_bash(inner, depth + 1) for inner in commands])


def commands_in(texts, reader) -> tuple:
    """(the commands that `reader`, `expansions` or `subscript_commands`, finds in the texts, without repeats; the class of
    what it cannot read for sure). A prompt with a lone backtick, PS1='`', is such a text: the shell only complains."""
    commands, doubt = {}, "read"
    for text in texts:
        try:
            found, unsure = reader(text)
        except ParseError:
            found, unsure = [], True
        commands.update(dict.fromkeys(found))
        doubt = unsure_class() if unsure else doubt
    return list(commands), doubt


def evaluated_words(words, command, seg: Segment) -> list:
    """The words whose text a shell may evaluate again, before and after their variables were filled in: the assignments in
    front of `command`, the part of `words` from the program on, and all it gets when evaluates_words says so. Without a
    program, as after `done`, a loop or a group reads what the segment is fed. O(len(words))."""
    later = words[:len(words) - len(command)]
    if not command or evaluates_words(command[0], seg):
        later = [*words, *seg.herestrings, *seg.heredocs]
    return [text for word in dict.fromkeys(later) for text in (word, *seg.written.get(word, ()))]


def evaluates_words(program: str, seg: Segment) -> bool:
    """Whether a program may evaluate what it gets: a builtin, a loop, a shell, a function or an alias of the same command,
    and any program that an expansion gives. `echo` only prints, and another external program only gets text."""
    return (program in SHELL_BUILTINS or program in _DEFINED or os.path.basename(program).lower() in SHELLS
            or has_expansion(program) or program in seg.written)


def remember(words, variables: dict, raw_values: list) -> None:
    for w in words:
        name, _, value = w.partition("=")
        appended = name.endswith("+")
        name = name.rstrip("+")
        raw_values += spellings(value.replace(SQ_DOLLAR, "$"))
        variables[name] = None if appended or has_expansion(value) or name in variables else value


def note_variables(texts, segments, nested, depth: int) -> str:
    """Before the segments (every_reading) are classified: note in _KNOWN what they set, wherever that happens in the command,
    and return the class of the variables that expansions and arithmetic set (`${PAGER:=x}`, `((PATH=1))`), which no word
    shows whole. `texts` are the spellings of the command. O(len(command)) plus the bounded readings."""
    global _KEYWORD_ARGUMENTS
    expanded = [event for text in texts for event in expansion_events(text)]
    all_words = [seg.words for seg in [reading for readings in segments for reading in readings] + nested_segments(nested)]
    command = "\n".join(texts)
    _KNOWN.functions |= function_names(command, all_words)
    found = [Event(TAKEN, "", False)] * takes_words(command) + expanded + (call_events(_KNOWN.functions, all_words) if _KNOWN.functions else [])
    for readings in segments:
        _KEYWORD_ARGUMENTS = _KEYWORD_ARGUMENTS or any(keyword_arguments(reading.words) for reading in readings)
        given = merged_by_place([setter_events(reading.words, fed_text(reading)) for reading in readings])
        given += merged_by_place([array_events(reading.words, reading.array_words) for reading in readings])
        found += given
        folders = {word for reading in readings for word in (*reading.folders, *filter(CUTS_NAME.search, reading.words))}
        if folders:
            _FOLDERS.update(folders, (event.name for event in given if SUBST in (event.value or SUBST) or CUTS_NAME.search(event.value)))
    arrays = array_parts([(readings[0].words, readings[0].array_words) for readings in segments])
    _KNOWN.add_arrays(arrays)
    if depth == 0:
        note_written_arrays(texts, all_words)
    for event in found + array_orders(command, arrays):
        _KNOWN.add(event)
        _GIVEN.setdefault(event.name, []).append(event)
    numbers = [event for text in texts if "((" in text or "[" in text for event in arithmetic_events(text)]
    numbers = [e for e in numbers if risky_names().kind(e.name) != "prompt"]  # a number in a prompt runs nothing
    return variable_class(expanded + numbers, depth)


def note_written_arrays(texts, all_words) -> None:
    """Fill _WRITTEN_ARRAYS, or leave it empty when a segment with an expansion may set an array out of sight (sets_no_array):
    `$d$e "G$n=rm"`, `time $d$e "G$n=rm"`. O(length of the texts and the words)."""
    _WRITTEN_ARRAYS.clear()
    commands = [command_words(words) for words in all_words]
    hiding = [words for words in commands if any(map(has_expansion, words))]
    shown_whole = [word for words in commands if not any(map(has_expansion, words)) for word in words]
    command = "\n".join([texts[0], *shown_whole, ""])  # only the words show the `declare GH=rm` of {decl,x}are G{H,X}=rm
    surely = {name: words for name, words in written_first([command, *texts[1:]]).items() if sets_no_array(words)}
    if all(sets_no_array(surely.get(array_program(words[0]), words)) for words in hiding):
        _WRITTEN_ARRAYS.update(surely)


def sets_no_array(command: list) -> bool:
    """Whether a command, whatever its expansions hold, sets no array: its program is written out and no word of the shells, or
    one of SETS_NOTHING; or it is the whole head of a loop or a case, or a whole `[[ ]]` (zsh runs what follows one: `if [[ x ]] cmd`).
    O(len(command))."""
    program = command[0]
    if program in ("for", "select", "case"):
        return command[2:3] == ["in"]
    if program == "[[":
        return "]]" in command and command.index("]]") == len(command) - 1
    return program in SETS_NOTHING or bool(PLAIN_WORD.fullmatch(program)) and program not in SHELL_WORDS and program not in _DEFINED


def merged_by_place(readings: list) -> list:
    """The events of all readings of a segment as one list. Each reading keeps its order and its repeated appends
    (`x+=a x+=a`), and only what differs is added, because each further append doubles the texts that KnownValues keeps."""
    if len(readings) == 1:
        return readings[0]
    return [event for same_place in itertools.zip_longest(*readings) for event in dict.fromkeys(same_place) if event]


def nested_segments(nested) -> list:
    """The segments of every nested command the lexer has read, at any depth. O(their number)."""
    todo, found = list(nested), []
    while todo:
        inner = todo.pop()
        found += getattr(inner, "segments", ())
        todo += getattr(inner, "nested", ())
    return found


def filled_segments(seg: Segment) -> list:
    """The value_copies and the array_copies of a segment. Of the array_copies the first one, with the array as written out,
    gets its variables filled in too."""
    copies = value_copies(seg)
    arrays = array_copies(seg)
    return copies + arrays + [form for copy in arrays[:1] for form in value_copies(copy)]


def fills_from(words) -> int:
    """The index of the first word that is filled in: variable_class judges assignments, and prompt_class the words of print,
    which may look like an expansion and be text. O(len(words))."""
    command = command_words(words)
    return len(words) - len(command if command[:1] and command[0] not in DECLARERS | {"print"} else [])


def array_copies(seg: Segment) -> list:
    """Copies of a segment with the words of an array in place of the word that names it, each one whole:
    `cmd=(git -c 'core.pager=rm -rf d' log); "${cmd[@]}"`. The first has all words of every array; each other one has one array
    in another of its ways (KnownValues.word_lists). O(copies * length)."""
    start = fills_from(seg.words)
    lists = {at: found for at, word in enumerate(seg.words) if at >= start for found in [_KNOWN.word_lists(word)] if found}
    whole = {at: found[0] for at, found in lists.items()}
    out = []
    for picked in [whole] * bool(lists) + [{**whole, at: words} for at, found in lists.items() for words in found[1:]]:
        given = [(still_named(word), literal or at in picked) for at, (written, literal) in enumerate(zip(seg.words, seg.literal)) for word in picked.get(at, (written,))]
        with_values = seg.filled if out else seg.with_words  # all words of an array in their order are a command as written, no guess
        out.append(with_values([word for word, _ in given], [literal for _, literal in given]))
    return out


def written_forms(seg: Segment) -> list:
    """A segment whose program is one of _WRITTEN_ARRAYS, `G=(git -C d); "${G[@]}" log`, with the words of that array, and for
    `$G` also with the first one, which is what bash takes; nothing for any other segment. O(its length) for each."""
    at = fills_from(seg.words)
    words = _WRITTEN_ARRAYS.get(array_program(seg.words[at])) if at < len(seg.words) else None
    if not words:
        return []
    ways = [words] if "[@]" in seg.words[at] else [words, words[:1]]
    return [seg.with_words([*seg.words[:at], *way, *seg.words[at + 1:]], [*seg.literal[:at], *[True] * len(way), *seg.literal[at + 1:]]) for way in ways]


def array_literals_class() -> str:
    """The class of the words of each array literal as a command of its own, once, for a command with more uses of arrays than
    KnownValues.word_lists() reads. O(length of the arrays) plus the bounded value_copies."""
    classes = []
    for words in dict.fromkeys(tuple(part) for entries in _KNOWN.arrays.values() for _, parts in entries for part in parts):
        seg = Segment()
        seg.words, seg.plain, seg.literal = list(words), [False] * len(words), [False] * len(words)
        classes += [classify_segment(form, 0) for form in [seg, *value_copies(seg)]]
    return worst(classes)


def value_copies(seg: Segment) -> list:
    """Copies of a segment with what the command gives to the variables in its words and redirects, for a path or a program
    that only they name: `f() { mv "$1" z; }; f ~/.claude`. Each way to combine the values is a copy; when that is more than
    MAX_READINGS, each program with each value is one. When copies are left out, one more has RUNTIME for each word that may
    be it. O(copies * length), at most MAX_COPIES copies in one command, and one for each segment after them."""
    start = fills_from(seg.words)
    words = [value_words(word, not (literal or assignments([word]))) if at >= start and "$" in word else [[word]]
             for at, (word, literal) in enumerate(zip(seg.words, seg.literal))]
    choices = words + [value_words(word, False) for word in seg.outputs + seg.inputs]
    written = seg.words + seg.outputs + seg.inputs
    if choices == [[[word]] for word in written]:
        return []
    complete = functools.reduce(lambda count, options: count * len(options), choices, 1) <= MAX_READINGS
    room = max(0, MAX_COPIES - _KNOWN.copies)
    picks = list(itertools.islice(itertools.product(*choices) if complete else paired_choices(choices, start), room + 1))
    if not complete or len(picks) > room:
        picks = picks[:room] + [[options[0] if len(options) == 1 else [RUNTIME if _KNOWN.may_be_runtime(word, map(" ".join, options)) else word]
                                 for word, options in zip(written, choices)]]
    out = []
    for picked in picks:
        copy = seg.filled([still_named(word) for word in itertools.chain(*picked[:len(words)])], [literal for literal, given in zip(seg.literal, picked) for _ in given])
        paths = [still_named(word) for word in itertools.chain(*picked[len(words):])]  # one word for each redirect
        copy.outputs, copy.inputs = paths[:len(seg.outputs)], paths[len(seg.outputs):]
        out.append(copy)
    _KNOWN.copies += len(out)
    return out


def paired_choices(choices: list, program: int):
    """Each option of the program word (the one at the index `program`) with each option of every other word, those taken
    side by side."""
    turns = max(map(len, choices))
    for option in choices[program] if program < len(choices) else [None]:
        for turn in range(turns):
            yield [option if at == program else options[turn % len(options)] for at, options in enumerate(choices)]


def as_runtime(text: str) -> str:
    """A reading with RUNTIME for each word of it that holds a part that is not worked out. O(len(text))."""
    if NOT_WORKED_OUT not in text:
        return text
    return "".join(RUNTIME if NOT_WORKED_OUT in part else part for part in WORD_ENDS.split(text))


def same_words(one: Segment, other: Segment) -> bool:
    return (one.words, one.outputs, one.inputs) == (other.words, other.outputs, other.inputs)


def value_words(word: str, splits: bool) -> list:
    """The words that a word may become with the values in _KNOWN, one list for each reading; the word itself when it has
    none. A value is split at blanks where the shell does it: outside quotes, and in "$@" or "${X[@]}". A word that does not settle, or
    that holds an operator that is not worked out, is RUNTIME when it may be that."""
    if "$" not in word:
        return [[word]]
    if hazardous_expansion(word) or "${(" in word:  # `${!X}` is the variable that X names; zsh's flags, ${(L)X}, change X
        return [[RUNTIME if _KNOWN.runtime.names or _KNOWN.may_be_runtime(word) else word]]
    texts = _KNOWN.readings(Event("", word, False)) if _KNOWN.copies < MAX_COPIES else None
    if texts is None:
        return [[RUNTIME if _KNOWN.may_be_runtime(word) else word]]
    runtime = any(NOT_WORKED_OUT in text for text in texts) and _KNOWN.may_be_runtime(word, texts)
    known = [as_runtime(text) for text in texts[1:] if text != SUBST and (runtime or NOT_WORKED_OUT not in text)]
    splits = splits or any(mark in word for mark in ("$@", "${@", "[@]"))
    return [[still_named(piece) for piece in (text.split() if splits else [text])] for text in known] or [[word]]


def fed_text(seg: Segment):
    """What a here-string or heredoc gives the segment to read, or None."""
    return "\n".join(seg.herestrings + seg.heredocs) or None


def leading_class(seg: Segment, depth: int) -> str:
    """The class of the variables set in front of a segment's program, also after keywords (`then PAGER=x man ls`), by its
    `{NAME}<file` words, and by all its NAME=value words under `set -k`. O(len(seg.words)) plus the values."""
    words = seg.words
    if not _KEYWORD_ARGUMENTS:
        words = words[:len(words) - len(command_words(words))]
    return variable_class(assignments(words) + descriptors(seg.words), depth)


def prefix_class(words, depth: int) -> str:
    """The class of the assignments in front of a command that a wrapper runs (`sudo PAGER=x man ls`)."""
    return variable_class(assignments(words[:len(words) - len(command_words(words))]), depth)


def variable_class(found, depth: int) -> str:
    """The worst class of the variables that events set: a command table is destroy, any other risky name what its value
    can run (value_class), an ordinary name read. O(len(found)) plus the classification of at most MAX_DECLARED_CHARS."""
    classes = []
    for event in found:
        kind = risky_names().kind(event.name)
        if kind == "table":
            classes.append("destroy")
        elif kind is not None:
            classes.append(value_class(kind, event, depth))
    return worst(classes)


def value_class(kind: str, event: Event, depth: int) -> str:
    """The class of one risky variable's value, newlines included. A command is classified whole, for `+=` also together
    with what the variable held; in a file name, a path, or a prompt only the substitutions run. Every reading of
    it with the known variables counts (KnownValues.readings); when they do not settle it is destroy. A value that the words
    do not show is unknown."""
    if event.value is None:
        return "unknown"
    value = shown(SAFE_VAR_MARK.sub(lambda m: "${%s}" % m[1] if m[1] in _KNOWN.values else m[0], event.value))
    event = event._replace(value=value)
    if kind == "options":
        return "read" if risky_names().only_display(event.name, value) else "unknown"
    floor = "read" if kind == "prompt" else "unknown"
    if kind != "command" and not _KNOWN.may_run_text(event):
        return floor
    texts = _KNOWN.readings(event)
    parts = value + (" $" + event.name) * event.appended
    runtime = (texts is None or any(NOT_WORKED_OUT in text for text in texts)) and _KNOWN.may_be_runtime(parts, texts or ())
    if texts is None:
        pieces = _KNOWN.pieces(parts) if kind == "command" and not runtime and len(_DECLARED_SIZES) < MAX_DECLARED_VALUES else []
        return worst(["locked" if runtime else "read", unreadable(value)] + [declared_command_class(t, depth + 1) for t in pieces])
    texts = list(map(as_runtime, texts)) if runtime else texts
    if kind != "command":
        inner, doubt = commands_in(texts, expansions)
        return worst([floor, doubt] + [declared_text_class(t, depth + 1) for t in inner])
    commands = [t for t in texts if not plain_ssh(t)]  # `ssh -i KEY`: git adds the host and the command
    floor = "destroy" if _KNOWN.uses_parts(parts) else floor  # each part may be skipped, and not every way to join them is in `texts`
    return worst([floor] + [declared_command_class(t, depth + 1) for t in commands])


def declared_command_class(text: str, depth: int) -> str:
    """The class of a declared value that later runs as a command. While it is classified, from_declared_expansion
    knows the depth of its own program words."""
    global _VALUE_DEPTH
    outer, _VALUE_DEPTH = _VALUE_DEPTH, depth
    try:
        return declared_text_class(text, depth)
    finally:
        _VALUE_DEPTH = outer


def declared_text_class(text: str, depth: int) -> str:
    """The class of shell text in a risky variable's value. It is not read once the command has declared more than
    MAX_DECLARED_VALUES such texts or MAX_DECLARED_CHARS in total: each one costs a classification of its own."""
    if len(_DECLARED_SIZES) >= MAX_DECLARED_VALUES or sum(_DECLARED_SIZES) + len(text) > MAX_DECLARED_CHARS:
        return unreadable(text)
    _DECLARED_SIZES.append(len(text))
    return classify_bash(text, depth)


def old_verbs(words) -> list:
    """The words with every renamed ccrew verb in its old spelling, which the request classes read. O(len(words))."""
    return [VERB_ALIASES.get(word, word) for word in words]


def is_users_request(args) -> bool:
    """True when the words after an unresolved program may be a decide call that is the user's alone: `approve` or `auto`.
    O(len(args))."""
    verbs = set(old_verbs(args))
    return "decide" in verbs and not verbs.isdisjoint({"approve", "auto"})


def from_declared_expansion(words, depth: int) -> bool:
    """True when `words` start a program that a declared value takes from an expansion: `$PROMPT_COMMAND` in
    `export PROMPT_COMMAND="history -a; $PROMPT_COMMAND"`. A call that may be `ccrew decide approve` is never one."""
    return (depth == _VALUE_DEPTH and bool(words) and has_expansion(words[0])
            and not is_users_request(words[1:]))


def resolve(word: str, variables: dict, stable: bool = True) -> str:
    """Substitute variables set earlier in the same command, and the harmless well-known ones; leave the rest.
    Nothing is resolved when the command can reassign variables in other ways (stable is False)."""
    if not stable:
        return word

    def sub(m):
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name] if variables[name] is not None else unresolved(m, name)
        if name in SAFE_VARS:
            return f"{SAFE_VAR_VALUE}.{name}."  # which variable stays readable: $HOME is resolved for deletes, and shown
        return unresolved(m, name)

    def unresolved(m, name):
        return "${%s}" % name if word[m.end():m.end() + 1] == "$" else m.group(0)  # `$Z$X` with X=rm is `${Z}rm`, not `$Zrm`
    filled = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", sub, word)
    return word if filled == word else Expanded(filled)


def still_named(word: str) -> str:
    """A word whose values are filled in, with the well-known names that are left in it resolved: `$PWD` beside `$X` is still a
    folder. A name that the command itself sets, `TMP=$(cmd)`, stays an expansion. O(len(word))."""
    return resolve(word, {name: None for name in SAFE_VARS if _KNOWN.sets(name)}) if "$" in word else word


def feeds_reader(words) -> bool:
    """xargs <reader> or `while read`: the names come from upstream, out of sight."""
    names = [program_name(w) for w in words[:2]]
    if names[:1] == ["xargs"]:
        return any(program_name(w) in READERS for w in words[1:])
    return names[:2] == ["while", "read"] or names[:1] == ["read"]


# programs that write or move what their operands name: all of them, or only the last one (or the folder given with -t)
WRITES_OPERANDS = frozenset({"tee", "touch", "truncate", "mv", "mkdir", "chmod", "chown", "chgrp", "dd", "patch"})
WRITES_LAST = frozenset({"cp", "install", "ln", "link", "rsync", "scp", "ditto"})


def glob_target_class(seg: Segment, deletes: bool) -> str:
    """A glob group in what a segment deletes or writes, `rm -rf (a|b)/x`: the target cannot be known before the command
    runs (asked in strict and ask, denied in yolo), and it is locked when it is meant for the runtime folder, or a delete can
    match a hard limit. For the runtime folder every program counts that is not known to only read, also behind a wrapper: one
    that writes_glob() does not know may write too. A group that could not be read stands as `*`: when that can match the
    runtime folder, the target counts as not known for those programs as well. O(len(seg.words)) plus the check of each pattern."""
    if not (seg.globs or seg.output_globs):
        return "read"
    program = program_name(next(iter(unwrap_command(seg.words)[0]), ""))
    operands = [] if not deletes and program in GLOB_READERS else list(dict.fromkeys(seg.globs))
    is_written, here = deletes or writes_glob(segment_command_words(seg)), (segment_folder(), current_places())
    _UNRESOLVED.extend(seg.output_globs + (seg.globs if is_written else [target for target in operands if lies_in_runtime(at_worst(target), *here)]))
    runtime = [target for target in seg.output_globs + operands if lies_in_runtime(target, *here)]
    _LOCKED_FILES.extend(runtime)
    limit = delete_limit_class("rm", ["--"] + seg.globs, False, maybe=True, hard_only=True) if deletes else "read"
    return "locked" if runtime else limit


def writes_glob(words) -> bool:
    """Whether a program writes to an operand with a glob group, given that some operand has one. O(len(words))."""
    names = {os.path.basename(w).lower() for w in (words if words[:1] and words[0] in WRAPPERS else words[:1])}
    in_place = bool(names & {"sed", "gsed", "perl", "ruby"}) and any(re.match(r"-[A-Za-z]*i|--in-place", w) for w in words)
    to_folder = any(w.startswith(("-t", "--target-directory")) for w in words)
    return bool(names & WRITES_OPERANDS) or in_place or bool(names & WRITES_LAST) and (to_folder or SUBST in words[-1])


def classify_segment(seg: Segment, depth: int) -> str:
    seg.words = [word[3:] if ZSH_FILES_BUILTIN.match(word) else word for word in seg.words]
    inputs_cls = "secret" if any(is_secret_path(t) or SECRET_VAR.search(t) for t in seg.inputs) else "read"
    heredoc_cls = "secret" if any(SECRET_VAR.search(b) for b in seg.expanded_heredocs) else "read"
    # Writing a file through a redirect is never auto-allowed: Claude Code's own write checks decide it.
    outputs_cls = "unknown" if any(t not in HARMLESS_OUTPUTS for t in seg.outputs) else "read"
    risky = leading_class(seg, depth)
    global _MAY_RELINK, _RELINK_BEFORE, _RELINKERS, _UNSETTLED
    deletes_before, linkers_before, trusted_before = _DELETES_SEEN, _LINKERS_SEEN, _TRUSTED
    cls = worst([inputs_cls, heredoc_cls, outputs_cls, risky, held_tamper_class(seg), classify_words(seg.words, seg, depth)])
    cls = worst([cls, glob_target_class(seg, _DELETES_SEEN != deletes_before)])
    _UNSETTLED += outputs_cls != "read" and _TRUSTED == trusted_before  # `echo script-shell=./x > web/.npmrc`
    only_deletes = program_name(next(iter(unwrap_command(seg.words)[0]), "")) in DELETE_PROGRAMS  # `rm -rf web/install` runs no install
    relinks = ((_LINKERS_SEEN != linkers_before or not only_deletes and not cannot_relink(seg.words))
               and not from_declared_expansion(segment_command_words(seg), depth))
    if cls != "read" and relinks:
        _RELINKERS += 1
        # it may create or relink a path a later delete names (ln -s ~ h && rm -rf h/*). In the top-level list order is
        # known, so only deletes after it are affected; inside $(...) or sh -c the order is not, so all are (settle).
        if depth == 0 and not _CMD_REPEATS:
            _RELINK_BEFORE = True
        else:
            _MAY_RELINK = True
    return cls


def is_linker(name: str) -> bool:
    return name in LINKERS or name[:1] == "g" and name[1:] in LINKERS  # GNU coreutils names on macOS/BSD: gln, gmv, gcp, gtar


def is_plain_program(word: str) -> bool:
    """True for a word that names its program. $PWD alone names none: a command may set it to anything."""
    return PLAIN_PROGRAM.fullmatch(word) is not None and SAFE_VAR_MARK.fullmatch(word) is None


def may_link(program: str, args) -> bool:
    """True unless a program that a segment runs, behind any wrapper, is known by its name to put no link in the way of a path
    (H5): `$X h ~`, `/bin/l? h ~`, and `git $V` may. An interpreter or a script is not counted: it could delete the target
    itself, so H5 adds nothing against it, and counting it made every `node -e ...; rm x` ask. O(len(args))."""
    if not is_plain_program(program):
        return True
    if program_name(program) != "git":
        return is_linker(program_name(program))
    verb = next(iter(split_flags(args, GIT_VALUE_FLAGS)[1]), "")
    return bool(verb) and verb not in GIT_KEEPS_TREE


def moves_nothing(program: str, args) -> bool:
    """True for a program that a launcher's folder is trusted beside (SETTLED), when all its words are literal. O(length of the words)."""
    return program in SETTLED and not any(has_expansion(word) or NOT_LITERAL.search(word) or ASSIGNMENT.match(word) for word in args)


def hidden_program_class(cls: str, is_hidden) -> str:
    """The class of a wrapper without a command: when it may get one that is not visible, that one may link (may_link)."""
    global _LINKERS_SEEN
    _LINKERS_SEEN += bool(is_hidden)
    return worst([cls, "unknown"]) if is_hidden else cls


def cannot_relink(words) -> bool:
    """True unless a word of the segment names a program that makes links or moves paths over others (LINKERS): also for a
    launcher that the guard does not model (`strace ln`), which may_link() does not see through. O(len(words))."""
    rest = drop_assignments(words)
    for i, word in enumerate(rest):
        name = program_name(word)
        if is_linker(name) or name == "git" and next((w for w in rest[i + 1:] if not w.startswith("-")), "") in GIT_WRITES_TREE:
            return False
    return True


@once_per_command
def cwd_reaches_guard() -> bool:
    """True when the call's working folder, as a real path, is a claude-crew runtime folder, inside one, the folder that
    holds one, a folder named `.claude`, or the folder that holds the claude-crew.local.json the mode lookup (find_local)
    would pick. A folder that merely has `claude-crew` in its name, such as a checkout of the repository, is not it.
    O(number of runtime folders + depth)."""
    return folder_reaches_guard(_CWD or os.getcwd())


@once_per_command
def folder_reaches_guard(folder: str) -> bool:
    """cwd_reaches_guard for any folder."""
    here = os.path.realpath(folder)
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
        named = any(fnmatch.fnmatchcase(name, last) for name in GUARDED_NAMES) or glob_may_name_state(last)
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


def segment_folder():
    """The folder of the segment being classified; None when a directory change makes it unknown."""
    return _SEG_CWD if _CMD_CHANGES_DIR else (_CWD or os.getcwd())


@once_per_command
def real_path(word: str, folder) -> str:
    """The file a literal path word names from `folder`, through links; "" for a word with a glob or an expansion, and for
    a relative one when the folder is not known."""
    if has_glob(word) or has_expansion(word):
        return ""
    path = os.path.expanduser(word)
    if not os.path.isabs(path):
        if not folder:
            return ""
        path = os.path.join(folder, path)
    if len(path) > MAX_PATH_CHARS and len(os.path.normpath(path)) > MAX_PATH_CHARS:
        return ""  # no system opens it, and following its links costs a disk read for each of its parts
    return os.path.realpath(path)


def resolves_into_guard(word: str) -> bool:
    """True when a literal path word, resolved against the segment's folder and through links, lies in a trusted runtime
    folder (which holds decide.json) or is a claude-crew.local.json; or when the folder in front of its first glob lies in
    a runtime folder, or leads to the config folder. A word that cannot be resolved is judged by its text."""
    if "/" not in word and not word.startswith((".", "~")):
        return False
    parts = word.split("/")
    at = next((at for at, part in enumerate(parts) if has_glob(part)), len(parts))
    real = real_path("/".join(parts[:at]) or "/", segment_folder()) if at else ""  # one lookup, whatever the glob matches
    if real and any(real == folder or real.startswith(folder + os.sep) for folder in trusted_runtime_dirs()):
        return True
    if at < len(parts):  # `l/claude*/x`, where l is a link to the config folder
        return real != "" and glob_can_name_runtime(word, PATH, session_places()) and names_runtime(
            "/".join([real, *parts[at:]]), PATH, current_places())
    return os.path.basename(real).lower() == "claude-crew.local.json"


@once_per_command
def lies_in_runtime(path: str, folder, places: Places) -> bool:
    """True when a path of a segment, in its segment_folder() and current_places(), names something in the runtime folder: by
    its text, or through links on the disk."""
    return names_runtime(path, PATH, places) or resolves_into_guard(path)


# A unique name counts with anything in front of it: `xfdecide.json` may be option letters with their value. Only a module's
# test file is another file, and only as a whole name: `test_agent_watch.py`, `install/test_agent_watch.py`
TEST_FILE = re.compile(r"(?:^|/)test_(?:" + "|".join(re.escape(name) for name in sorted(UNIQUE_GUARDED) if name.endswith(".py")) + ")$")
UNIQUE_SUFFIX = re.compile("(" + "|".join(re.escape(name) for name in sorted(UNIQUE_GUARDED)) + ")$")
# In front of a generic name stands nothing that belongs to a file name (`x >mode.json`), or option letters (`-tmode.json`):
# `test_update.py` is another file
WHOLE_NAME = r"(?:(?<![\w.@%+-])|^-[a-z]+)"
GENERIC_SUFFIX = re.compile(WHOLE_NAME + "(" + "|".join(re.escape(name) for name in sorted(GENERIC_GUARDED)) + ")$")
STATE_NAMES = tuple((re.compile(WHOLE_NAME + re.escape(start.rstrip("-")) + "-"), end) for start, end in STATE_FILES)


def ends_with_state_name(text: str) -> bool:
    """True when the last path part ends with a name like crewoff-<session id>.json or guard-<hash>.cache. Such a name is generic
    like mode.json: a state file only inside the runtime folders (or after a `cd`). O(len(text))."""
    text = text[:-1] if text.endswith("\n") else text
    return any(text.endswith(end) and begin.search(text, text.rfind("/") + 1, len(text) - len(end)) for begin, end in STATE_NAMES)


def names_guarded_file(text: str, changes_dir: bool = False) -> bool:
    """True when a lower-cased operand ends with the name of a guarded file. A name only claude-crew uses (decide.json,
    claude-crew.local.json, crew_guard.py, agent_watch.py) always counts, whatever comes before it, but for the test file of
    a module outside the runtime folder (TEST_FILE). A generic name (update.py,
    mode.json, permissions.json, ...) counts only as a whole name (GENERIC_SUFFIX) and where it can be claude-crew's: a path
    with a `claude-crew` part or a config-folder reference, or a bare or relative name in a command that changes directory,
    where the folder cannot be known. `black app/update.py` is not it, nor is `cd app; pytest test_update.py`. O(len(text))."""
    if TEST_FILE.search(text):  # in the runtime folder, by its text or where the command is or was, `rename` makes it the real one
        return names_runtime(text, WORD, current_places()) or (not text.startswith(("/", "~")) and (
            cwd_reaches_guard() or any(folder and folder_reaches_guard(folder) for folder in _BEEN_IN)))
    if UNIQUE_SUFFIX.search(text):
        return True
    if GENERIC_SUFFIX.search(text) is None and not ends_with_state_name(text):
        return False
    return names_runtime(text, WORD, current_places()) or (changes_dir and not text.startswith(("/", "~")))


def may_be_relinked() -> bool:
    """True when a part of the command may put a link in the way of a path before a segment uses it: what the disk says now
    may not hold then. In a loop or a function, what is written later may run before. A no holds for the parts seen so far:
    classify_bash() judges the command again when a later one may run before."""
    global _LINKS_TRUSTED
    relinked = _KNOWN.repeats or _RELINK_BEFORE or _MAY_RELINK or _CMD_RELINKS_BESIDE
    _LINKS_TRUSTED = _LINKS_TRUSTED or not relinked
    return relinked


def names_guarded_here(word: str) -> bool:
    """names_guarded_file for a word of the segment. After a `cd`, a generic name counts unless every folder that the command
    was in is known (a failed `cd` stays in the one before), and neither it nor the name in it leads to claude-crew; a loop, or
    a program that may put a link in the way, makes them unknown. O(len(word)) and a few lookups for each of the folders."""
    text = path_text(word)
    if names_guarded_file(text) or not names_guarded_file(text, True):
        return names_guarded_file(text)
    if not _CMD_CHANGES_DIR:
        return cwd_reaches_guard()
    if (_SEG_CWD is None or not 0 < len(_BEEN_IN) <= MAX_BEEN_IN or None in _BEEN_IN or _CMD_REPEATS or _CMD_MENTIONS_CDPATH
            or may_be_relinked() or "~" in word or has_glob(word) or has_expansion(word)):
        return True
    name = NO_PATH.split(word)[-1]
    return any(folder_reaches_guard(folder) or resolves_into_guard(posixpath.join(folder, name)) for folder in (_CWD or os.getcwd(), *_BEEN_IN))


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


def path_text(word: str) -> str:
    """A word as one lower-cased, normalized path, for the checks on its last part and its folder."""
    return posixpath.normpath(word.replace("\\", "/")).lower() if "/" in word else word.lower()


def word_roles(words) -> list:
    """The role of each word for guard_paths: the script of a sed, the program text of an interpreter or awk, or any other
    word. The options and file operands of a program get the role of its script, whose rules find a plain path too. A
    program counts wherever it stands, so wrappers need no reading (`timeout 5 python3 -c ...`). O(len(words))."""
    role, roles, last = WORD, [], len(words) - 1
    # a script makes the words after it plain arguments; from the end, so that each word is looked at once
    runs_code = [False] * len(words)
    for i in range(last, -1, -1):
        runs_code[i] = i < last and (runs_code[i + 1] if PY_FLAGS.match(words[i + 1]) else words[i + 1].startswith("-"))
    for i, word in enumerate(words):
        roles.append(role)
        name = program_name(word)
        if name in SEDS:
            role = SED
        elif name in AWKS:
            role = CODE
        elif is_interpreter(name):
            role = CODE if runs_code[i] else WORD
    return roles


def without_messages(words) -> list:
    """The words without the literal text of `git commit|tag|merge|notes -m`, which git stores and never opens. Everything
    else stays: a message the shell fills in, one that git hands to a program (after `git -c`, or with -e, where the editor
    may be `sh`), and a word that can also be read as a file. O(total length of the words)."""
    # the lexer writes SUBST for `...`, so a backtick in a word is a quoted or escaped one: text
    prose = {index for index, text in git_messages(words) if not any(mark in text for mark in ("$", SUBST, PSUBST))}
    return [word for index, word in enumerate(words) if index not in prose] if prose else words


def git_messages(words) -> list:
    """(index, text) of each message in the words of a `git commit|tag|merge|notes`; none when an editor may open it."""
    at = 3 if words[1:2] == ["-C"] else 1
    spec = option_specs().get(f"git {words[at]}") if words[:1] == ["git"] and len(words) > at else None
    if spec is None or any(EDITS_MESSAGE.match(word) for word in words[at + 1:]):
        return []
    reading = read_options(spec, words[at + 1:])
    operands = {index for index, _ in reading.operands}
    return [(at + 1 + e.index, e.value) for e in reading.effects if e.kind == "message" and e.value and e.index not in operands]


def roled_candidates(assigned, words, outputs) -> list:
    """(text, role) of every word of a segment and of each part an option or assignment can carry, each once."""
    roled = [(w, WORD) for w in assigned] + list(zip(words, word_roles(words))) + [(w, WORD) for w in outputs]
    return list(dict.fromkeys((part, role) for word, role in roled for part in with_option_values([word])))


def note_locked_files(candidates, places: Places) -> None:
    """Keep the texts that name the runtime folder or a guarded file, for the deny reason; a link or a longer name that ends
    in a guarded one (`my-decide.json`) when nothing else does."""
    noted = len(_LOCKED_FILES)
    for word, role in candidates:
        text = path_text(word)  # `..` may take the name out of it
        if is_guarded_name(text.rpartition("/")[2]) or names_runtime(text, role, places) or names_runtime(word, role, places):
            _LOCKED_FILES.append(word)
    if len(_LOCKED_FILES) == noted:
        _LOCKED_FILES.extend(word for word, _ in candidates if names_guarded_file(path_text(word), True) or resolves_into_guard(word))


def note_link(words, places: Places) -> None:
    """Remember the program and the words of a segment that links or moves something, for settle_links. O(len(words))."""
    at = next((i for i, word in enumerate(words) if program_name(word) in LINK_PROGRAMS | COPIERS), None)
    if at is None:
        return
    prog, args = program_name(words[at]), words[at + 1:]
    if prog in LINK_PROGRAMS or any(COPY_AS_LINK.match(w) for w in args):
        _LINKS.append((prog, tuple(args), places))


def link_command(prog: str, args, places: Places) -> LinkCommand:
    """What one link command links, and to which names. O(length of args) and one resolved path per source."""
    no_operand = "\0" if "--" in args else "-"  # after `--`, a word that starts with a dash is a file
    operands = [w for w in dict.fromkeys(with_option_values([glob_text(w) for w in args])) if not w.startswith(no_operand)]
    sources, target = operands, ""
    if sum(not w.startswith("-") for w in args) > 1 and not (has_expansion(args[-1]) or args[-1].startswith("-") or args[-1] in FIND_ENDS
                                                             or any(LINK_VALUE_OPTION.match(w) for w in args)):
        target = glob_text(args[-1])
        sources = [w for w in operands if w != target]  # `mv x ~`: the last word is only where it goes
    # `mv "$f" out` is ordinary; `ln -s "$X" l` may name the config folder
    makes_links = prog in ("ln", "gln")
    ignored = ("",) if makes_links else ("", UNKNOWN)
    kinds = {w: kind for w in sources for kind in [next(filter(None, link_kinds(w, places)), "")] if kind not in ignored}
    relative = [w for w in sources if not w.startswith(("/", "~", "$"))]  # they count from the folder of the link
    below = one_of_each(relative, places) if can_be_folder(target) else ()
    starts = {*sources, *(real_path(w, places.cwd) for w in sources), *(f"{target}{up}/{w}" for w in below for up in ("", "/..") if target)}
    end = next((i for i, w in enumerate(args) if w in FIND_ENDS), len(args))
    folder = target if target and end == len(args) else next(iter(split_target(read_options(COPY_OPTIONS, args[:end]))[1]), ".")
    into = absolute(glob_text(folder), places)  # follow_links() follows no path that is longer than the limit
    made = {into, *(absolute(f"{glob_text(folder)}/{posixpath.basename(w.rstrip('/'))}", places) for w in (sources if can_be_folder(into) else ()))}
    beside = [w[3:] if w.startswith("../") else w for w in relative] + relative if target else []  # from the folder that is the target, or that holds it
    above = absolute(target, places).rpartition("/")[0]
    followed = frozenset(rooted(w, places) for w in (*sources, *(f"{above}/{w}" for w in (beside if can_be_folder(above) else beside[:1]))))
    loose = [w for w in sources if has_glob(w) or has_expansion(w) or PSUBST in w or (w in relative and not (target and places.cwd))] if makes_links else []
    return LinkCommand(
        paths={absolute(w, places) for w in operands}, above={absolute(w, places) for w, kind in kinds.items() if kind == ABOVE}, kinds=set(kinds.values()),
        sources={absolute(w, places) for w in starts if w}, targets=last_names([target] if target else operands, places), own=last_names(sources, places), loose=set(loose),
        made=made - {absolute(".", places)}, followed=followed, renames=followed if prog in MV else set())


def can_be_folder(path: str) -> bool:
    """False when a path is too long for any system, also without its `*` and `?`, which may stand for nothing. A set, a
    group, a variable, or the name that stands for a variable may stand for less than its text. O(len(path))."""
    return (len(path) - path.count("*") - path.count("?") <= MAX_PATH_CHARS or any(sign in path for sign in "[({") or has_expansion(path)
            or SAFE_VAR_VALUE.casefold() in path.casefold())


def one_of_each(paths, places: Places) -> dict:
    """The paths, with one ordinary name for all of those in a folder: in another folder they lead to the same places. O(length
    of the paths)."""
    return dict.fromkeys(f"{folder}{slash}ordinary-name" if is_ordinary(name, places) else f"{folder}{slash}{name}" for path in paths for folder, slash, name in [path.rpartition("/")])


def path_readings(word: str) -> list:
    """What a word may be as a path, see settled_paths(). One without a variable is given back itself, not an equal one that
    is kept: it may be marked (a Separator)."""
    return settled_paths(word) if "$" in word else [word]


@once_per_command
def settled_paths(word: str) -> list:
    """The filled_paths of a word. When these do not settle: the word, as it is, when no value can make it claude-crew's
    folder or one that holds it, else UNSETTLED."""
    texts = filled_paths(word)
    if UNSETTLED in texts and not (_KNOWN.may_be_runtime(word) or _KNOWN.folders.may_be(word, _FOLDERS)):
        return [word]
    return texts


def fed_readings(word: str) -> list:
    """moved_readings(), and for a word that did not settle also a path in the home folder when the command has one: `dirname`
    may print the folder of it."""
    texts = moved_readings(word)
    return texts + ["~/ordinary-name"] * (UNSETTLED not in texts and _KNOWN.folders.has_child and UNSETTLED in filled_paths(word))


@once_per_command
def filled_paths(word: str) -> list:
    """What a word may be once its variables are filled in, each item of a list (`for f in a b`, `D="a b"`) on its own, or
    UNSETTLED when that takes too much. O(len(word)) plus the readings."""
    if "$" not in word or not (_GIVEN or "${" in word):
        return [word]
    texts, found = _KNOWN.readings(Event("", word, False)), outermost(parameters(word))
    if texts is None:
        texts = list_readings(word, found)
    head, tail = (word[:found[0].start], word[found[-1].end:]) if found else ("", "")
    out = {}
    for text in texts:
        items = list_items(text)
        if len(items) * (len(head) + len(tail)) > MAX_FILLED_CHARS:
            return [UNSETTLED]
        out[text] = None
        if len(items) > 1:
            out.update(dict.fromkeys(("" if at == 0 else head) + item + ("" if at == len(items) - 1 else tail) for at, item in enumerate(items)))
    return list(out)


def list_readings(word: str, found) -> list:
    """The one reading of a word whose variables hold more values than KnownValues keeps: all values of each, one per line.
    UNSETTLED for an operator, and for a value that does not settle itself. O(length of the values)."""
    out, at = [], 0
    for parameter in found:
        values = given_values(parameter.name) if WHOLE_VALUE.fullmatch(word, parameter.rest, parameter.end) else None
        if values is None:
            return [UNSETTLED]
        out += [word[at:parameter.start], values or word[parameter.start:parameter.end]]
        at = parameter.end
    return ["".join(out) + word[at:]] if found else [UNSETTLED]


@once_per_command
def given_values(name: str):
    """All that the command gives a variable, one value per line, or None when one of them does not settle. A positional
    parameter may be any word of the call, and CUT_OFF holds what is left of a long list. O(length of the values)."""
    given = _GIVEN.get(name, []) + (_GIVEN.get("@", []) if name.isdigit() else [])
    whole = [event for event in given if event.value != f"${CUT_OFF}"]
    out = []
    for event in whole + (_GIVEN[CUT_OFF] if len(whole) < len(given) else []):
        value = SUBST if event.value is None else shown(event.value)
        readings = _KNOWN.readings(Event("", value, False)) if "$" in value else [value]
        if event.appended or readings is None:
            return None
        out += readings
    return "\n".join(out)


@once_per_command
def folder_names() -> set:
    """The variables that may hold what a `dirname` prints."""
    return _KNOWN.runtime.users(_FOLDERS)


def moved_readings(word: str) -> list:
    """path_readings(), and for a word that a `dirname` prints also with the mark that a PrintedFolder may fill."""
    texts = path_readings(word)
    if word not in _FOLDERS and folder_names().isdisjoint(used_names(word)):
        return texts
    return [form for text in texts for form in dict.fromkeys((text, text.replace(SUBST, FOLDER_SUBST).replace(HOLE, FOLDER_SUBST)))]


def listings() -> list:
    """(value, Places) of all that the command prints or hands on and that a placeholder may stand for."""
    found = []
    for words, fed, is_printed, is_read, places in _FEEDS:
        handed = handed_words(words, fed, is_printed)
        found += [(value, places) for value in listed(words, places, fed_readings)]
        found += [(piece, places) for word in (handed if is_read else without_folder(handed)) for text in fed_readings(word) for piece in pieces(text)]
    marks = [FED_FOLDER] * any(map(CUTS_NAME.search, _FOLDERS))
    if _CMD_PIPES_FOLDER or any(FOLDER_SUBST in value and not isinstance(value, PrintedFolder) for value, _ in found):
        marks.append(PIPED_FOLDER)
    return with_parts([entry for entry in found if FOLDER_SUBST not in entry[0]] + [(mark, current_places()) for mark in marks])


def enter(folder: str, places: Places) -> Places:
    """The Places of a program that a wrapper runs in `folder`; the working folder is not known when `folder` is not."""
    if has_expansion(folder) or HOLE in folder or not (places.cwd or folder.startswith(("/", "~"))):
        return places._replace(cwd="")
    real = "" if SAFE_VAR_VALUE in folder else real_path(folder, places.cwd)
    return places._replace(cwd=real or rooted(folder, places) or "/")


def has_link(folder: str, places: Places) -> bool:
    """True when the folder holds a link to the config folder or to one above or in it, or when another part of the command
    links or moves something, which may give a link any name."""
    return links_beside_placeholders() or holds_link(real_path(folder, places.cwd), places)


@once_per_command
def holds_link(folder: str, places: Places) -> bool:
    """True for the real path of a folder that holds such a link on the disk. O(files in the folder)."""
    try:
        with os.scandir(folder or "\0") as entries:
            return any(linked_kind(entry.path, places) for entry in entries if entry.is_symlink())
    except (OSError, ValueError):  # not a folder, or not known
        return False


@once_per_command
def links_beside_placeholders() -> bool:
    """True for any command that links, for more than one that moves, or for one that moves without a placeholder in its
    words. O(length of the links)."""
    links = dict.fromkeys(_LINKS)
    return len(links) > 1 or any(prog not in MV or not any(map(HOLE_SHAPE.search, args)) for prog, args, _ in links)


def takes_runtime(path: str, places: Places) -> bool:
    """True when what a command takes out of its place is a runtime folder, holds one, or is in one. O(len(path))."""
    return any(held_ways(glob_text(form), places) or names_runtime(form, WORD, places) for form in through_disk_links(path, places))


def holds_runtime(path: str, places: Places) -> bool:
    return any(held_ways(glob_text(form), places) for form in through_disk_links(path, places))


def through_disk_links(path: str, places: Places) -> dict:
    """A path as written and with the links on the disk followed, but not its last part: `mv l z` moves the link l itself,
    `mv l/ z` and `mv l/x z` go through it."""
    folder, _, name = path.rpartition("/")
    real = real_path(folder or "/", places.cwd) if "/" in path else ""
    return dict.fromkeys((path, f"{real}/{name}" if real else path))


def by_folder(judge, path: str, places: Places, special=frozenset()):
    """judge(path, places), once for each path, once for all ordinary names in a folder, and once for all unknown variables: they
    have the same answer. A name in `special` is no ordinary one."""
    folder, slash, name = path.rpartition("/")
    if name.casefold() not in special and is_ordinary(name, places):
        path = f"{folder}{slash}ordinary-name"
    elif name == path and name.casefold() not in special and is_unknown_variable(name, places):
        path = "$unknown"
    return judged(judge, path, places)


@once_per_command
def judged(judge, path: str, places: Places):
    return judge(path, places)


def linked_kind(path: str, places: Places) -> str:
    """What moving `path` gives another name, as link_source() says it, also when it is a link on the disk."""
    kinds = link_kinds(path, places)
    return next((kind for kind in (ABOVE, INSIDE) if kind in kinds), "")


def link_kinds(path: str, places: Places) -> list:
    """link_source() of the file a path names on the disk, and of the path as written when that is another one."""
    return [by_folder(link_source, form, places) for form in dict.fromkeys((real_path(path, places.cwd) or path, path))]


def renaming_links() -> tuple:
    """(commands, ways): the commands of _LINKS that can give a runtime folder, or one that leads to it, another name, and
    those of them that make or rename a link. Every ln and cp -s is both; an mv is when it renames such a link, also one that
    another mv of the command renamed before, or a link on the disk. O(length of the links)."""
    commands = list(dict.fromkeys(_LINKS))
    ways = dict.fromkeys(link for link in commands if link[0] not in MV)
    words = {link: [text for word in with_option_values(link[1]) if not word.startswith("-") for text in path_readings(word)] for link in commands}
    users, leading, unclear = {}, [], []  # users: last name of an operand -> the mv commands that have it
    for link in commands:
        for word in words[link] if link[0] in MV else ():
            users.setdefault(last_name(word), []).append(link)
            if is_link(word, link[2]):
                ways.update({link: None} if linked_kind(word, link[2]) else {})
            elif by_folder(linked_kind, word, link[2]):
                leading.append(link)
            elif has_glob(word) or has_expansion(word) or HOLE in word:
                unclear.append(link)
    todo = [last_name(word) for link in ways for word in words[link]]
    while todo:
        for link in users.pop(todo.pop(), ()):
            if link not in ways:
                ways[link] = None
                todo += map(last_name, words[link])
    return list(dict.fromkeys([*ways, *leading, *(unclear if ways or leading else ())])), list(ways)


def is_link(word: str, places: Places) -> bool:
    path = os.path.expanduser(word).rstrip("/")
    return bool(places.cwd or os.path.isabs(path)) and os.path.islink(os.path.join(places.cwd, path))


def last_name(path: str) -> str:
    return posixpath.basename(posixpath.normpath(path)).casefold()


@functools.lru_cache(maxsize=4096)
def may_be_guarded(name: str) -> bool:
    """True when a lower-cased last path part is, or as a glob may match, claude-crew or a guarded file name."""
    return name == "claude-crew" or is_guarded_name(name) or (has_glob(name) and any(may_match(known, name) for known in ("claude-crew", *RUNTIME_NAMES)))


def last_names(paths, places: Places) -> set:
    """The last part of each path, as written and as absolute() gives it (`.` and `~` have a name only there)."""
    return {name for path in paths for name in (posixpath.basename(posixpath.normpath(path)), absolute(path, places).rpartition("/")[2])} - {"", ".", "..", "~"}


def settle_links() -> str:
    """locked when one part of the command links or moves a folder that holds the runtime folder, or that the guard cannot
    resolve, and any part writes to a path that can lead through that link: `ln -s ~/.claude l && cp x l/claude-crew/y`. Any
    name in any link command counts as the link, so chains, order, and the working folder do not matter. The price: a write
    to `src/claude-crew/x` is locked too when the same command links ~/.claude and something called `src`. The route of a path
    with a glob or a `..` is worked out (`?/.claude/claude-c*/y`, `l/../.claude`), and so is that of a delete, which is locked
    when it takes the runtime folder with it: `ln -s ~ h; rm -rf h/` (not `h/*`, which leaves dot folders alone). Runs once
    per command, and reads the links only when a write has the name or a glob in it, or for a delete. A move is locked like a
    delete, and also without a link: `mv ~/.claude z` takes the guard and its settings away. So is something called
    claude-crew that lands in the config folder. O(length of the links, the writes, the deletes, and the moves)."""
    moves = carried(list(dict.fromkeys(_MOVES)), listings, _HOLES, moved_readings, enter, has_link)
    taken_away = [w for w, places in moves.taken if by_folder(takes_runtime, w, places)]
    taken_away += [UNSETTLED] * mixes_separators({tuple(words) for words, *_ in _FEEDS})
    taken_away += [w for w, places in moves.landed if holds_runtime(w, places)]
    taken_away += [w for w, places in moves.replaced if names_runtime(w, WORD, places)]
    taken_away += [w for w, places in moves.completed if may_be_guarded(last_name(w)) and names_runtime(w, WORD, places)]
    if taken_away:
        _LOCKED_FILES.extend(taken_away)
        return "locked"
    writes = [(w, places) for places, candidates in _WRITES for w, role in candidates if has_crew(w) or (role == WORD and "/" in w and has_glob(w))] if _LINKS else []
    deletes = dict.fromkeys((*_DELETES, *moves.taken)) if _LINKS else {}
    commands, ways = renaming_links() if writes or deletes or moves.landed else ([], [])
    if not commands:
        return "read"
    routes = routes_of([link_command(*link) for link in commands], session_places())
    kinds = routes.links.kinds
    links = linked_names(routes.links.paths, routes.links.above, kinds)

    def taken(path: str, places: Places, routes=routes) -> list:
        return list(routes_taken(fnmatch_pattern(path, fold=False), fnmatch_pattern(path), routes, places))

    through = [w for w, places in writes if (kinds and has_crew(w) and through_link(w, links, places))
               or any(len(rest) >= len(tail) for run in paths_in(w) for rest, tail in taken(run, places))]
    link_names = {name.casefold() for name in routes.links.targets | routes.links.own}
    through += [w for w, places in deletes if by_folder(taken, w, places, link_names)]
    if moves.landed and ways:  # `mv a/claude-crew z` lands in z, not through it
        routes = routes_of([link_command(*link) for link in ways], session_places())
        through += [w for w, places in moves.landed if taken(w, places, routes)]
    _LOCKED_FILES.extend(through)
    return "locked" if through else "read"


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
    git_read = prog == "git" and bool(set(split_flags(words[1:], {"-C", "-c"})[1][:1]) & (GIT_READERS | {"status", "ls-files"})
                                      ) and not git_writes_output(words[1:])
    all_places = possible_places()
    if words:
        _FEEDS.extend((words, fed_text(seg), HARMLESS_OUTPUTS.issuperset(seg.outputs), seg.is_read or passes_folder(words), places) for places in all_places)
        _HOLES.update(hole_names(words))
    writes = bool(seg.outputs) or (prog not in READ_ONLY and not git_read and prog not in ECHOS)
    if not writes or prog in RUNTIME_TOOLS:
        return "read"  # claude-crew's own tools: their subcommands are classified by the catalog
    assigned = seg.words[:len(seg.words) - len(words)]
    words = words if assigned else without_messages(words)  # `GIT_EDITOR=sh git commit`: its message is run
    candidates = roled_candidates(assigned, words, seg.outputs)
    set_before = [setter for name, setter in zip(PARALLEL_VARIABLES, PARALLEL_SETTERS) if name in _GIVEN]
    moves = list(read_moves([*set_before, *words]))
    for places in all_places:
        _WRITES.append((places, candidates))
        note_link(words, places)
        _MOVES.extend((move, places) for move in moves)
    texts = dict.fromkeys(path_text(w) for w, _ in candidates)
    # what a climb hides from the normalized text of a program: `open('.claude/settings.json','w')#/../../..`
    texts.update(dict.fromkeys(form for w, role in candidates if role != WORD and ".." in w for places in all_places for form in forms(w, role, places)))
    operands = words[1:]  # not the program, and not the script an interpreter runs
    if at >= 0:
        operands = operands[:at] + operands[at + 1:]
    named = dict.fromkeys(with_option_values(operands + seg.outputs))
    moved = _CMD_CHANGES_DIR and any(has_expansion(w) or MOVES_PROGRAM.match(w) for w in words)  # `env -C "$X" cp a update.py`
    global _LOCK_BY_VARIABLE
    here = cwd_reaches_guard()
    literal = (any(names_runtime(w, role, places) for places in all_places for w, role in candidates)
               or any(resolves_into_guard(w) for w in dict.fromkeys(w for w, _ in candidates))
               or any(names_guarded_file(path_text(w), moved) or names_guarded_here(w) for w in named))
    # an unresolved target: with a guarded name in plain sight, or bare in the guard's own folder, always; otherwise only
    # when the command also names the config or runtime (`rm $f` and `kill $pid` keep their class, even in yolo)
    opaque = not literal and (
        any(visible_guarded_last(t) and may_reach_guard(t) for t in texts)
        or (here and any(bare_unresolved(t) for t in texts))
        or ((_CMD_REFERS or refers_to_guard(texts)) and any(may_reach_guard(t) for t in texts)))
    if opaque:
        _LOCK_BY_VARIABLE = True
    if literal:
        note_locked_files(candidates, all_places[-1])
    if literal or opaque:
        return "locked"
    if prog in ("ln", "cp", "mv", "rsync") and any(t.rstrip("/").endswith(".claude") for t in texts):
        return "change"  # a link or copy of the whole config folder sidesteps path checks
    together = "\n".join(texts)
    if any(mark in together for mark in ("$claude_config_dir", "${claude_config_dir}", *SETTINGS_MARKS)):
        return "change"
    return "read"


# ---------------------------------------------------------------- commands that only read

# Everyday reads that name a command table (`jq '.functions[0]'`) or the runtime folder (`du -sh`, `find`, `bash -c 'ls ...'`)
# look like writes to the checks above. Two exemptions, for a whole Bash call only. Neither reasons about what a reader or a
# consumer might do: each accepts a short list of forms, and any other part of the command brings the first class back.

# One simple command as it is typed: no expansion, glob, brace, tilde, escape, redirect, or assignment, and no other command
# than one head, tail, or wc behind a pipe. echo and printf are not in it: zsh's `printf %d` evaluates its argument.
_LITERAL_WORD = r"""(?!=)(?:[A-Za-z0-9_./:,@%+=-]|'[^'\x00-\x08\x0b-\x1f\x7f]*'|"[^"$`\\!\x00-\x08\x0b-\x1f\x7f]*")+"""
INERT_COMMAND = re.compile(rf"[ \t]*(?:jq|yq|grep|egrep|fgrep|rg|sed)(?:[ \t]+{_LITERAL_WORD})+"
                           rf"(?:[ \t]*\|[ \t]*(?:head|tail|wc)(?:[ \t]+{_LITERAL_WORD})*)?[ \t\n]*")
PRINTED_LINES = re.compile(r"[0-9]+(?:,[0-9]+)?p")
YQ_PATH = re.compile(r"[\w./\[\]][\w./\[\]-]*")  # no option (-s writes files, -i the input) and no function (load, env)
# Programs that write no file and run no command, whatever their options, operands, and variables are
PURE_READERS = {"cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "jq", "ls", "du", "echo"}
GLOB_READERS = READ_ONLY | PURE_READERS | ECHOS  # their operands with a glob group are only read or printed (glob_target_class)
READ_KEYWORDS = {"if", "then", "else", "elif", "fi", "while", "until", "do", "done", "!"}
FILE_TESTS = {"-d", "-e", "-f", "-r", "-s", "-L", "-h", "-w", "-x"}
FIND_READS = re.compile(r"-(?:i?name|i?path|type|maxdepth|mindepth|size|mtime|mmin|newer|empty|prune|print|not|a|o|[0-9]+[A-Za-z]?)")
SECONDS = re.compile(r"[0-9]+(?:\.[0-9]+)?[smhd]?")
PAYLOAD_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
# What a variable holds is printed or opened by a reader, never evaluated: only `$NAME` and `${NAME}` are that. Arithmetic
# (`$((i))`, `$[i]`), a subscript (`$a[i]`), a modifier (`$i:h`), an operator (`${x:i}`, `${x@P}`, `${!x}`, `${(e)x}`), `$1`,
# `$'...'`, and a substitution are not: each can run what a variable or a quoted word holds
_PLAIN_NAME = r"(?:[A-Za-z_][A-Za-z0-9_]*(?![\w\[\\:])|\{[A-Za-z_][A-Za-z0-9_]*\}(?![\[\\]))"
EVALUATED_LATER = re.compile(rf"`|[<>=]\(|\$(?!{_PLAIN_NAME})")
SIMPLE_WORD = re.compile(rf"(?:[^$`(){{}}~\x00]|~(?!\[)|\${_PLAIN_NAME})*")  # also `*`, `?`, and `[...]`, but no group
# No shell gives these names a meaning; zsh does so with `path` or `status`, its modules with more, and all with SECONDS
LOOP_NAMES = {"f", "i", "j", "d", "p", "x", "n", "file", "dir", "folder", "item", "name", "line"}
HOST = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*")


class Held:
    """What classify_command holds back while a command is classified: the classes that tamper_class gave to segments that
    only read, until it is known that every other segment only reads too. None is when the text can be evaluated twice."""

    def __init__(self, command):
        self.classes, self.only_reads = [], isinstance(command, str) and is_settled(command)


_HELD = None  # the Held of the Bash call being classified; None anywhere else, so that nothing is held back there


def classify_command(command) -> str:
    """The class of a Bash call: classify_bash, with the two exemptions for commands that only read."""
    global _HELD
    held = _HELD = Held(command)
    try:
        inert = inert_reading(command)
        cls = classify_bash(command if inert is None else inert)
        if inert is not None and command_is_unsure():
            cls = classify_bash(command)
    finally:
        _HELD = None
    if held.only_reads and not sets_risky_name() and not command_is_unsure() and SEVERITY[cls] <= SEVERITY["change"]:
        return cls  # no more than `ssh HOST 'ls ...'`, whose own class is change
    return worst([cls, *held.classes])


def command_is_unsure() -> bool:
    """Rule U: True when the shells may read the command that was just classified differently, or cannot read it."""
    return _UNSURE


def inert_reading(command):
    """Rule I: a literal search command, read by the lexer, whose table names (`grep 'aliases=' .`) are data; a literal
    `sed -n 1,80p FILE ...` read as a cat of its files; None for every other command. The pattern and the lexer must agree
    that every word is literal. O(len(command))."""
    if not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS or not INERT_COMMAND.fullmatch(command):
        return None
    segments, nested = Lexer(command).run()
    if nested or len(segments) > 2 or not all(all(seg.literal) for seg in segments):
        return None
    first = segments[0]
    if first.words[0] == "sed":
        script, files = first.words[2:3], first.words[3:]
        if first.words[1] != "-n" or not files or not PRINTED_LINES.fullmatch(script[0]) or any(f.startswith("-") for f in files):
            return None
        first.words, first.plain, first.literal = ["cat", *files], first.plain[2:], first.literal[2:]
    elif first.words[0] == "yq" and not all(map(YQ_PATH.fullmatch, first.words)):
        return None
    else:
        first.floor = "read"
    return Nested(command, segments, nested)


def held_tamper_class(seg: Segment) -> str:
    """tamper_class, held back for a segment that only reads (Held)."""
    cls = tamper_class(seg)
    if _HELD is None:
        return cls
    if not only_reads(seg):
        _HELD.only_reads = False
        return cls
    if cls != "read":
        _HELD.classes.append(cls)
    return "read"


def only_reads(seg: Segment) -> bool:
    """True for a segment in one of the listed forms, after keywords and `timeout N`: a pure reader, a file test, a `find`
    with read-only tests, the header of `for NAME in ...` over plain words and globs, and `bash -c '...'` or `ssh HOST '...'`
    with that text alone, which is classified on its own, its segments judged here too. Nothing in front of it, no output but
    /dev/null, and every word is literal or a SIMPLE_WORD. O(length of the words)."""
    if seg.floor != "read" or seg.arithmetic or any(output != "/dev/null" for output in seg.outputs):
        return False
    shown_words = dict.fromkeys([word for word, plain in zip(seg.words, seg.literal) if not plain] + seg.inputs)
    if not all(map(SIMPLE_WORD.fullmatch, shown_words)):
        return False
    start = next((i for i, word in enumerate(seg.words) if word not in READ_KEYWORDS), len(seg.words))
    if seg.words[start:start + 1] == ["timeout"] and any(map(SECONDS.fullmatch, seg.words[start + 1:start + 2])):
        start += 2
    if start == len(seg.words):
        return True
    prog, args, literal = seg.words[start], seg.words[start + 1:], seg.literal[start + 1:]
    if prog == "for":
        return args[1:2] == ["in"] and args[0] in LOOP_NAMES and "$" not in as_shell_text("".join(args))
    if prog in ("[", "[[", "test"):
        return tests_one_file(prog, args, literal)
    if prog == "find":
        return find_only_reads(args, literal)
    if prog in PAYLOAD_SHELLS:
        return literal == [True, True] and args[0] in ("-c", "-lc") and is_settled(args[1])
    if prog == "ssh":
        return literal == [True, True] and HOST.fullmatch(args[0]) is not None and is_settled(args[1])
    return prog in PURE_READERS


def is_settled(text: str) -> bool:
    """True when a shell that runs the text evaluates nothing that a variable or a quoted word holds. O(len(text))."""
    return not any(EVALUATED_LATER.search(t) for t in spellings(as_shell_text(text)))


# A file name without anything that a shell resolves, but the home folder: zsh reads `~x` as the value of $x
NOTE_PATH = re.compile(r"(?:~/)?[A-Za-z0-9_./@%+=-]+")
# `M=/x/notes.md;` at the start of a command, with a value that is written out
LEADING_VALUE = re.compile(r"\s*([A-Za-z_]\w*)=('[^']*'|\"[^\"$`\\!]*\"|[\w./~@%+:,=-]*)[ \t]*(?:;(?!;)|&&|\n)")
# Names whose value the shell itself changes, so an assignment does not say what they hold: `_` is the last word printed
SHELL_SETS = re.compile(r"_|(?:OLD)?PWD|S?RANDOM|SECONDS|LINENO|EPOCH\w+|BASH\w*|DIRSTACK|dirstack|FUNCNAME|HISTCMD|GROUPS|argv|(?:pipe)?status")
PRINTED_TEXT = re.compile(r"(?!-)(?:[^%]|%[sb%])*")  # a format of printf that only copies text: zsh evaluates what %d gets
GIT_STORES = {"add", "commit", "push", "status"}  # git commands that open no file for writing in the work tree
RUNS_ELSEWHERE = ("--rec", "--ex")  # git push --receive-pack=COMMAND, --exec=COMMAND
DOCUMENTS = (".md", ".txt", ".rst", ".log")  # no name of a git hook


def only_writes_notes(command: str, names) -> bool:
    """For the crew switch gate: True when a command that holds one of the file names (lower case) only has it as text: what
    `cat > FILE <<'EOF'` (with a quoted delimiter), echo, or printf writes, or a git commit message. FILE is written out, or
    a variable that the command sets at its start, and is none of the names. Any other part is a `cd`, a plain reader, or a
    git command that writes no file, so nothing runs the text or passes it on. The lexer says what a heredoc is: a quote that
    spans one hides nothing. O(len(command))."""
    if SEVERITY[classify_command(command)] > SEVERITY["change"] or command_is_unsure():
        return False
    lexer = Lexer(command)
    segments, nested = lexer.run()
    given = leading_values(command)
    if lexer.source.split or not all(map(is_quoted_text, nested)) or any(SHELL_SETS.fullmatch(name) or risky_names().kind(name) for name, _ in given):
        return False  # a split operator: zsh reads other segments
    segments, values = segments[len(given):], dict(given)
    targets = [resolve(target, values).casefold() for seg in segments for target in seg.outputs if target not in HARMLESS_OUTPUTS]
    commits = any(seg.words[:1] == ["git"] for seg in segments)  # git runs its hooks, and a note could be one
    return (all(NOTE_PATH.fullmatch(target) and not any(name in target for name in names) and (not commits or target.endswith(DOCUMENTS))
                for target in targets)
            and all(is_note(seg) or stores_text(seg, names) or (only_reads(seg) and not PURE_READERS.isdisjoint(seg.words[:1])) for seg in segments))


def leading_values(command: str) -> list:
    """(name, value) of the variables that a command sets first, each to a text that is written out. O(len(command))."""
    found, given = LEADING_VALUE.match(command), []
    while found:
        given.append((found.group(1), found.group(2).strip("'\"")))
        found = LEADING_VALUE.match(command, found.end())
    return given


def is_quoted_text(nested) -> bool:
    """True for a substitution that is only `cat <<'EOF'`: it gives the text of the heredoc."""
    segments = getattr(nested, "segments", ())
    return len(segments) == 1 and not nested.nested and is_note(segments[0]) and not segments[0].outputs


def is_note(seg: Segment) -> bool:
    """True for `cat > FILE <<'EOF'` (or `>>`), and for an echo or a printf that only copies its words, see only_writes_notes."""
    if seg.expanded_heredocs or seg.herestrings or seg.inputs or seg.arithmetic or seg.floor != "read":
        return False
    if seg.words == ["cat"]:
        return bool(seg.heredocs)
    if seg.words[:1] not in (["echo"], ["printf"]) or not all(map(is_plain_word, seg.words, seg.literal)):
        return False
    return seg.words[0] == "echo" or len(seg.words) > 1 and seg.literal[1] and PRINTED_TEXT.fullmatch(seg.words[1]) is not None


def is_plain_word(word: str, literal: bool) -> bool:
    return literal or SIMPLE_WORD.fullmatch(word) is not None and SUBST not in word and PSUBST not in word


def stores_text(seg: Segment, names) -> bool:
    """True for a `cd` to a folder that is written out, and for a git command of GIT_STORES with none of the names outside its
    messages, see only_writes_notes. A message may hold variables, and the text of a heredoc (is_quoted_text)."""
    if seg.expanded_heredocs or seg.herestrings or seg.inputs or seg.arithmetic or seg.floor != "read":
        return False
    if seg.words[:1] == ["cd"]:
        return len(seg.words) == 2 and NOTE_PATH.fullmatch(seg.words[1]) is not None and not seg.outputs
    messages = {index for index, _ in git_messages(seg.words)}
    others = [(word, literal) for index, (word, literal) in enumerate(zip(seg.words, seg.literal)) if index not in messages]
    verb = seg.words[3 if seg.words[1:2] == ["-C"] else 1:][:1]
    return (seg.words[:1] == ["git"] and bool(verb) and verb[0] in GIT_STORES and all(is_plain_word(*other) for other in others)
            and not any(word.startswith(RUNS_ELSEWHERE) or any(name in word.casefold() for name in names) for word, _ in others))


def tests_one_file(prog: str, args, literal) -> bool:
    """`[ -d PATH ]`, `[ ! -d PATH ]`, `test -d PATH`: other tests can evaluate text (`-v`, `-eq`)."""
    closing = {"[": ["]"], "[[": ["]]"]}.get(prog, [])
    if closing and args[-1:] != closing:
        return False
    skipped = int(args[:1] == ["!"])
    args, literal = args[skipped:len(args) - len(closing)], literal[skipped:]
    return len(args) == 2 and args[0] in FILE_TESTS and is_path(args[1], literal[1])


def find_only_reads(args, literal) -> bool:
    """True when every word of a find is a path or one of the listed tests."""
    return all(word in ("(", ")", "!") or (FIND_READS.fullmatch(word) if word.startswith("-") else is_path(word, plain))
               for word, plain in zip(args, literal))


def is_path(word: str, literal: bool) -> bool:
    """True when the shell cannot turn a word into an option or an operator: it is literal, or an absolute path (also with
    `~/`) that holds no expansion, in a command that sets no variable."""
    return literal or word.startswith(("/", "~/")) and not has_expansion(word) and PSUBST not in word and not _KNOWN.values


VALUE_SEPARATOR = re.compile(r"[=,:]")


def with_option_values(words) -> list:
    """The words plus every path an option or assignment can carry, with no cap that could drop the real target:
    each part between `=`, `,`, and `:` (`of=X`, `--out=a=X`, `x,X`, `host:X`), and in a short-option cluster the
    text from its first `.`, `/`, or `~` plus the text after the option letter (`-tX`, `-vt.claude/...`). Later path
    parts are still found, because the runtime-folder checks also anchor on `/`. O(L) extra text per word of length L."""
    out = list(words)
    for w in words:
        if not isinstance(w, str):
            continue
        parts = VALUE_SEPARATOR.split(w)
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


ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")


def drop_assignments(words):
    i = 0
    while i < len(words) and ASSIGNMENT.match(words[i]):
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
    current = _CURRENT_MODE if _CURRENT_MODE in MODES else SAFE_MODE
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
        return "locked"  # storing auto loosens: it is the user's in every mode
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


# todo.py (`ccrew todo`), the live progress list, writes only its own state; `every VALUE` alone stores a setting. It takes
# its verb as the first word, and a first word starting with `-` only shows the list.
TODO_READ_VERBS = frozenset({"show", "set", "done", "add", "drop", "eta", "after", "head", "rows", "prompt", "tick",
                             "stop"})
TODO_STORING_VERBS = frozenset({"every", "view"})  # with a value they store a setting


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


def todo_request_class(key: str, args, via_xargs: bool):
    """`ccrew todo ...` and `todo.py ...`: read, except that `every` or `view` with a value is change, as for the other
    settings (prefs_request_class). A first word that is no known verb (a variable, a glob, a brace, or `line`, which runs
    the stored status line command), `every` or `view` anywhere but first, and words fed by xargs may store a setting, so
    they are change. None when the call is not todo. O(len(args))."""
    if key == "todo.py":
        rest = args
    elif key in ("ccrew", "ccrew.py") and args[:1] == ["todo"]:
        rest = args[1:]
    else:
        return None
    if via_xargs:
        return "change"
    if TODO_STORING_VERBS.isdisjoint(rest):
        return "read" if not rest or rest[0].startswith("-") or rest[0] in TODO_READ_VERBS else "change"
    options = rest[1:]
    shows = (rest[0] in TODO_STORING_VERBS and sum(a in PREFS_SCOPES for a in options) <= 1
             and all(a in PREFS_READ_WORDS or a in PREFS_SCOPES for a in options))
    return "read" if shows else "change"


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
    return command_words(seg.words)


def command_words(words) -> list:
    """The words of a simple command from its program on: without the assignments and the keywords in front of it
    (`then X=1 ls`). O(len(words))."""
    at = next((i for i, w in enumerate(words) if w not in KEYWORDS and not assignments([w])), len(words))
    return words[at:]


def assignment_floor(word: str) -> str:
    """What an assignment in front of a program does besides setting its variable: it rebinds a command, aliases[ls]=rm, or
    its subscript, which is arithmetic, sets another variable, x[PAGER=5]=1."""
    if TABLE_ASSIGNED.match(word):
        return "destroy"
    return "unknown" if "[" in word.partition("=")[0] else "read"


def branch_floor(word: str) -> str:
    """The least class of an assignment after a keyword (`then PAGER="$X" man ls`): destroy when an expansion gives the value
    of a risky name, whatever the known variables make of it, and locked when that may add a standing approval. A list of
    folders (`do PATH="$PATH:$d"`) is judged as usual."""
    values = [e.value for e in assignments([word]) if risky_names().kind(e.name) and not e.name.lower().endswith("path")]
    if any(has_expansion(shown(value)) and is_users_request(value.split()) for value in values):
        return "locked"
    return "destroy" if any(map(has_expansion, values)) else "read"


TEST_OPERATOR = re.compile(r"==?|!=|=~|-(?:eq|ne|lt|le|gt|ge|nt|ot|ef)")  # between two operands in [[ ]]


def classify_words(words, seg: Segment, depth: int, floor: str = "read", via_xargs: bool = False) -> str:
    if depth > MAX_DEPTH:
        raise ParseError("too deep")
    command = command_words(words)
    lead = words[:len(words) - len(command)]
    keyword = next((i for i, word in enumerate(lead) if word in KEYWORDS), len(lead))
    floor = worst([floor, *map(assignment_floor, lead), *map(branch_floor, lead[keyword:]), later_class(evaluated_words(words, command, seg), depth)])
    words = command
    if not words:
        return floor
    if words[0] in HEADERS or words[0].endswith("()"):
        return worst([floor, variable_class(events(words), depth)])
    defined = definition_class(words, depth)
    if defined is not None:
        floor = worst([floor, defined])  # a rebinding never hides the program's own class (eval payload, secrets)
    prog_token, args = words[0], words[1:]
    global _LINKERS_SEEN, _UNSETTLED
    given = [*args, SUBST] if via_xargs else args  # `xargs git`: more words come from the input
    _UNSETTLED += not moves_nothing(prog_token, given)
    _LINKERS_SEEN += may_link(prog_token, given) and not from_declared_expansion(words, depth)
    if prog_token == "print":
        floor = worst([floor, prompt_class(args, depth)])
    rest = without_expansions(prog_token)
    if from_declared_expansion(words, depth) and rest != prog_token:  # not `\$(rm -rf d)`: that `$` is no expansion
        written = [rest, *args] if rest else args  # `rm$Z -rf d`, `$Z rm -rf d`: $Z may be empty, so what is written out counts
        return worst([floor, "unknown", delete_limit_class("rm", args, via_xargs, maybe=True, hard_only=True),
                      classify_words(written, seg, depth, via_xargs=via_xargs)])
    if has_expansion(prog_token):
        # `$P decide approve x`: maybe ccrew; `$X -rf ~`, `$(printf rm) -rf ~`: maybe rm (hard limits; outside asks)
        approves = is_users_request(args)
        if approves:
            _USER_REQUESTS.append(prog_token)
        compares = seg.in_test and _TEXT_SHELL in ("bash", "zsh") and TEST_OPERATOR.fullmatch(args[0] if args else "") is not None  # [[ -f a && $x =~ ^(b|c)$ ]]
        return worst([floor, "locked" if approves else "destroy", delete_limit_class("rm", args, via_xargs, maybe=True, hard_only=compares),
                      half_tried_class(prog_token)])
    prog = os.path.basename(prog_token) or prog_token
    key = prog.lower()
    at = script_index(args) if is_interpreter(key) else -1
    if key == "deno" and args[:1] == ["eval"]:
        at = -1  # `deno eval CODE`: the next word is code, not a script
    if at >= 0 and os.path.basename(args[at]).lower() in SCRIPT_NAMES:
        prog_token, key, args = args[at], os.path.basename(args[at]).lower(), args[at + 1:]
    verbs = old_verbs(args)
    requests = [r for r in (mode_request_class(key, verbs, via_xargs), decide_request_class(key, verbs, via_xargs),
                            crewoff_request_class(key, args, via_xargs), prefs_request_class(key, verbs, via_xargs),
                            todo_request_class(key, args, via_xargs))
                if r is not None]
    requested = worst(requests) if requests else None
    if requested is not None and (requested != "read" or own_tool(prog_token)):
        if requested == "locked":
            _USER_REQUESTS.append(key)
        return worst([floor, requested])
    if key in RUNTIME_TOOLS and not own_tool(prog_token):
        return worst([floor, "unknown"])  # a same-named file elsewhere runs arbitrary code (CWE-427)

    # wrappers run the command that follows them
    if key == "env":
        return classify_env(args, seg, depth, floor, via_xargs)
    if key == "command":
        rest = skip_options(args, set())
        if any(map(SHOWS_COMMAND.fullmatch, args[:len(args) - len(rest)])):
            return floor  # `command -v rm` shows what rm is; in `command rm -v x` the option is rm's
        return classify_words(rest, seg, depth, floor, via_xargs)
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
            classes.append(in_launcher(lambda: moves_shell(args, command), lambda: classify_words(command, seg, depth + 1, via_xargs=via_xargs)))
        else:
            classes.append(hidden_program_class(floor, via_xargs))  # `xargs npx`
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
            return hidden_program_class(new_floor, via_xargs or any(map(has_expansion, args)))  # `timeout $X`
        new_floor = worst([new_floor] + [prefix_class(r, depth) for r in readings])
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
    launched = functools.partial(embedded_delete_class, key, args, seg, depth, via_xargs, cls)
    if prog_token not in seg.given and not seg.given.isdisjoint(args):  # `./cli $t`: most likely data; the command as written is judged on its own
        return worst([cls, limits_only(launched)])
    return worst([cls, launched()])


def limits_only(judge) -> str:
    """What judge() gives when that is secret or locked, else read; what the deletes in it noted is forgotten."""
    noted = [(notes, len(notes)) for notes in (_ASK_DELETE, _UNRESOLVED, _INSIDE_DELETES)]
    cls = judge()
    for notes, count in noted:
        del notes[count:]
    return cls if cls in NOT_RUNNING else "read"


SHOWS_COMMAND = re.compile(r"-[pvV]*[vV][pvV]*")  # the options with which `command` only describes a program
MULTI_CALL = {"busybox", "toybox"}  # one binary, many programs: the first word names the program it runs
NOT_RUNNING = {"read", "secret", "locked"}  # classes of programs the guard models as not running their arguments


def embedded_delete_class(key: str, args, seg, depth: int, via_xargs: bool, cls: str) -> str:
    """A program the guard does not model as harmless may run what follows (unshare, strace, chroot, systemd-run,
    nsenter, firejail, bwrap, run0, ...): a delete-program word in its arguments gets the hard-limit check on the words
    after it (protected operands lock, the rest outside the project asks). An unmodelled program's `-c`/`--command`
    string (`sg users -c '...'`) is classified as shell text. Programs in the catalog are modelled (`echo rm -rf ~`,
    `grep rm x`, `man rm` read; `git rm`, `docker rm` subcommands) and are not scanned. O(len(args)) plus the nested
    classification."""
    fed_shell = via_xargs and key in SHELLS and cls != "read"  # `xargs -I% sh -c 'cat .env; rm -rf %'`: a secret hides no delete
    if cls in NOT_RUNNING and not fed_shell or key in DELETE_PROGRAMS or lookup(key) is not None:
        return "read"
    # An unmodelled launcher may run its command in another folder or root (chroot /, systemd-run --working-directory,
    # nsenter --wd, bwrap --chdir): relative operands after it cannot be resolved and are asked; absolute ones keep the
    # hard limits. A shell runs its own -c string in the folder it is started from, as classify_shell judges it; a -c after a
    # script is the script's. But xargs and parallel fill their input into that string (`xargs -I% sh -c 'rm -rf %'`), and
    # parallel --wd moves it, which classify_shell does not know: any relative operand in it may be anything.
    given = option_values(args, ["-c", "--command"])
    if key in SHELLS and shell_operands(own_options(args), "c"):
        payloads = shell_payloads(args)
        given = list(dict.fromkeys(given + payloads)) if via_xargs else [command for command in given if command not in payloads]
    return in_folder(True, lambda: launched_classes(args, given, seg, depth, via_xargs))


def launched_classes(args, commands, seg, depth: int, via_xargs: bool) -> str:
    """The class of the commands and the operands an unmodelled launcher may run (see embedded_delete_class). O(len(args))
    plus nesting."""
    classes = [classify_bash(command, depth + 1) for command in commands]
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
PIPE = re.compile(r"(?<![|>])\|(?![|&])")


def delete_runs_concurrently(command: str) -> bool:
    """True when a delete word sits in a pipeline (`rm x | y`) or a background job (`rm x &`): it then runs alongside
    the other parts, so list order is not run order (H5). Text-level, fail closed. O(len(command))."""
    bounds = list(LIST_SEPARATOR.finditer(command))
    starts, ends = [m.start() for m in bounds] + [len(command)], [0] + [m.end() for m in bounds]
    elements = {(bisect.bisect_right(ends, hit.start()) - 1, bisect.bisect_left(starts, hit.end(), 0, len(bounds)))
                for hit in DELETE_WORD.finditer(command)}  # (its place in `ends`, its place in `starts`) for each element
    return any(command.startswith("&", starts[right]) and not command.startswith("&&", starts[right])
               or PIPE.search(command[ends[left]:starts[right]]) for left, right in elements)


def deletes_a_group(command: str) -> bool:
    """True when a glob group follows a delete word: `rm -rf @(.git)`, `rm -rf .gi(t)`. O(len(command)): the operands of a
    delete word are searched once, also when they hold more delete words."""
    searched = 0
    for hit in DELETE_WORD.finditer(command):
        operands = OPERAND_TEXT.match(command, hit.end()) if hit.end() >= searched else None
        if operands:
            searched = operands.end()
            if GLOB_GROUP.search(command, operands.start() + 1, searched):
                return True
    return False


def made_by_mkdir(target: str) -> bool:
    """True when an earlier `mkdir` in the same top-level list creates the folder the target lies in: it is a real
    folder made by this command, not a link from elsewhere. O(M) for M folders made."""
    folder = posixpath.dirname(target) if not has_glob(target) else target.split("*")[0].rstrip("/")
    return any(folder == made or within(folder, made) for made in _MKDIRS)


def track_mkdir(readings) -> None:
    """Remember the folders a segment creates in every reading of its words. O(the words)."""
    made = [folders_made(words) for words in readings]
    _MKDIRS.extend(folder for folder in made[0] if all(folder in others for others in made[1:]))


def folders_made(words) -> dict:
    """The folders a literal `mkdir` creates (resolved like delete operands). O(len(words))."""
    rest = drop_assignments(words)
    operands = rest[1:] if rest and os.path.basename(rest[0]) == "mkdir" else []
    made = dict.fromkeys(delete_target(word) for word in operands if not word.startswith("-"))
    made.pop(None, None)
    return made


def track_cd(readings) -> None:
    """Follow the folder through a segment (follow_cd); it is unknown when the readings of its words lead to different ones."""
    global _SEG_CWD, _SEG_GUARDED
    before, after, places, targets = _SEG_CWD, set(), possible_places()[-1], []
    for words in readings:
        _SEG_CWD = before
        follow_cd(words)
        after.add(_SEG_CWD)
        targets += cd_targets(words)
    _SEG_CWD = after.pop() if len(after) == 1 else None
    if any(has_expansion(word) for words in readings for word in drop_assignments(words)[:1]):
        _BEEN_IN[None] = None  # `$C /x` may be a cd
    if _SEG_CWD is None or _SEG_CWD != before:
        _BEEN_IN[_SEG_CWD] = None
    if targets:
        _SEG_GUARDED = next(filter(None, (guarded_folder(target, places) for target in targets)), "")


def cd_targets(words) -> list:
    """The folder that a `cd` or `pushd` names, also after a keyword or an assignment (`if cd X`, `CDPATH=~ cd X`), as a list
    with one word; none for another command and for one that goes back (`cd -`, `popd`). O(len(words))."""
    command = command_words(words)
    while command and command[0] in ("builtin", "command"):
        command = command[1:]
    if not command or os.path.basename(command[0]) not in CD_WORDS - {"popd"} | {"chdir"} or "-" in command:
        return []
    return ([word for word in command[1:] if not word.startswith("-")] or ["~"])[:1]


def guarded_folder(target: str, places: Places) -> str:
    """The folder that the target of a `cd` names when it is the config folder, one in it, or one above it, whether it exists
    or not and also through a known variable or a glob: `$HOME/.claude`, `D=~/.claude; cd $D`, `~/.cl*`; else "". It only adds
    what a move or a write there takes: a delete still counts as one in an unknown folder. O(len(target)) for each reading."""
    configs = [posixpath.dirname(runtime) for runtime in known_places(places).runtimes]
    for path in (words[0] for words in value_words(target, False) if words):
        full = absolute(path, places)
        if has_expansion(full) or SUBST in path or PSUBST in path:
            continue
        if any(full == config or within(full, config) or within(config, full) for config in configs):
            return full
        if names_runtime(f"{path}/{CREW}", WORD, places):
            return absolute("~/.claude", places)
    return ""


def follow_cd(words) -> None:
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
        if rest[:1] == ["chdir"] or any(os.path.basename(w) in CD_WORDS or CHANGES_DIR.search(w) for w in words):
            # `eval cd /`, `exec cd`, a cd inside an argument, or a chdir, which bash does not have: not followed
            _CMD_CHANGES_DIR, _SEG_CWD = True, None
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
        note_decide_lock_cause(key, args, seg.heredocs)
        return "locked"
    return cls


DECIDE_FILE = re.compile(r"(?<![A-Za-z0-9_])decide\.(?:py|json)(?![A-Za-z0-9_])")


CODE_BREAKS = re.compile(r"[\s'\"`()\[\];<>|&=,:]+")  # what stands around a path in code, or between an option and its value


def note_decide_lock_cause(key: str, args, heredocs) -> None:
    """Record why decide_named_class locked a call, for the deny reason: what is still named without the decide files
    (`decide approve`, `import decide`, `-m decide`, also next to a file) is the user's to run; a file named through a variable
    or glob (`cat $D/decide.json`) is hidden by it; one written out is a file of claude-crew. Changes no class.
    O(length of args and heredocs)."""
    global _LOCK_BY_VARIABLE
    texts = [DECIDE_FILE.sub("", text) for text in heredocs]
    called = ["decide" if DECIDE_FILE.search(a) else a for a in args]  # `tool $D/decide.py approve` is `decide approve`
    if names_decide(key, [DECIDE_FILE.sub("", a) for a in args], texts) or names_decide(key, called, texts):
        _USER_REQUESTS.append(key)
    files = [part for text in [*args, *heredocs] for part in CODE_BREAKS.split(text) if DECIDE_FILE.search(part)]
    hidden = [part for part in files if has_expansion(part) or has_glob(part)]
    _LOCK_BY_VARIABLE = _LOCK_BY_VARIABLE or bool(hidden)
    _LOCKED_FILES.extend(part for part in files if part not in hidden)


def names_decide(key: str, args, heredocs) -> bool:
    """True when a command or its heredocs name the decide tool in one of the specific forms (NAMES_DECIDE), or have the
    words `decide` and then `approve` in one argv. The bare word `decide` alone, as in a commit message, is not it."""
    words = old_verbs([key, *args])
    if "decide" in words and "approve" in words[words.index("decide") + 1:]:
        return True
    if any(w in ("-mdecide", "-Mdecide", "-mcrewoff", "-Mcrewoff") or (w in ("-m", "-M") and nxt in ("decide", "crewoff"))
           for w, nxt in zip(words, words[1:] + [""])):
        return True  # `python3 -m decide`, `perl -Mdecide`, `python3 -m crewoff prompt`; as whole words, so `git commit -m "decide the plan"` is not it
    text = " ".join(words + list(heredocs))
    if NAMES_DECIDE.search(text):
        return True
    return key not in PROSE_PROGRAMS and NAMES_AUTO.search(text) is not None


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
OPERAND_TEXT = re.compile(r"\s[^;&|\n]*")  # what follows a delete word, up to the end of its command
GLOB_GROUP = re.compile(r"[^\s$<>=;&|()]\((?!\))")
TILDE_WORD = re.compile(r"^~([^/]*)(.*)$", re.S)  # ~, ~/x, ~+, ~-, ~name, ~name/x
FIND_PLACEHOLDER = re.compile(r"\{[/.]*\}")  # find -exec {}, fd's {}, {/}, {//}, {.}, {/.}: the paths come later
HOME_SECRET_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".docker", ".config/gh", ".config/gcloud", ".config/op")
# Managed settings (code.claude.com/docs/en/managed-settings, 2026-12-22): managed-settings.json plus managed-settings.d/
MANAGED_SETTINGS_DIRS = ("/etc/claude-code", "/Library/Application Support/ClaudeCode")
MAX_MANAGED_DROPINS = 64  # managed-settings.d/*.json files read at most
MAX_SETTINGS_BYTES = 1 << 20  # a settings file larger than 1 MiB is not read for additionalDirectories


def reset_delete_state() -> None:
    """Forget what the previous command noted (called at the start of each top-level command)."""
    global _MAY_RELINK, _RELINK_BEFORE, _DELETES_SEEN, _DELETE_PATHS, _UNSURE, _SWEEP_CUT, _PROMPT_HIDES
    global _LINKERS_SEEN, _RELINKERS, _RELINKS_INSIDE, _LINKS_TRUSTED, _UNSETTLED, _TRUSTED
    _UNSURE, _SWEEP_CUT, _PROMPT_HIDES = False, False, False
    _LINKERS_SEEN, _RELINKERS, _RELINKS_INSIDE, _LINKS_TRUSTED, _UNSETTLED, _TRUSTED = 0, 0, False, False, 0, 0
    for noted in (_BEEN_IN, _INSIDE_DELETES, _MKDIRS, _WRITES, _LINKS, _DELETES, _MOVES, _FEEDS, _HOLES, _FOLDERS, _GIVEN, _ONCE):
        noted.clear()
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
    operands = delete_operands(args)
    if not maybe:
        places = current_places()
        _DELETES.extend((word, places) for word in operands)
    for word in operands:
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


MAX_GLOB_MATCHES = 20_000
# What Python's glob cannot match as the shell does. A bracket holding a POSIX class or collating symbol is widened to
# `?`, which matches everything it could; an extglob group has no such stand-in.
POSIX_BRACKET = re.compile(r"\[[!^]?(?:[^][]|\[[:.=][^]]*[:.=]\])*\[[:.=][^]]*[:.=]\](?:[^][]|\[[:.=][^]]*[:.=]\])*\]")
EXTGLOB = re.compile(r"[@+?!*]\(")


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
    if has_glob(word) and glob_holds_repository(word):
        return True
    return glob_reaches_protected(target, extra) if has_glob(target) else protected_path(target, extra)


def glob_holds_repository(word: str) -> bool:
    """A delete glob that now matches a folder holding .git is locked like that folder's literal path. It counts as
    holding one over MAX_GLOB_MATCHES matches, or for an extglob group. O(matches)."""
    if EXTGLOB.search(word):
        return True
    pattern = home_dir() + word[1:] if word.startswith("~/") else word
    pattern = POSIX_BRACKET.sub("?", pattern).replace("[^", "[!")  # `[^x]`: the shell's other spelling of `[!x]`
    if not pattern.startswith("/"):
        base = segment_folder()
        if base is None:
            return False  # an unknown folder: the operand is asked or denied elsewhere
        import glob
        pattern = posixpath.join(glob.escape(base), pattern)
    import glob
    for count, found in enumerate(glob.iglob(pattern)):
        if count >= MAX_GLOB_MATCHES or os.path.lexists(os.path.join(found, ".git")):
            return True
    return False


def delete_operands(args) -> list:
    """The operands of rm-like programs: words that are not options, and every word after `--`."""
    if "--" in args:
        at = args.index("--")
        return [a for a in args[:at] if not a.startswith("-")] + list(args[at + 1:])
    return [a for a in args if not a.startswith("-") or a == "-"]


FD_EXEC_FLAGS = ("-x", "--exec", "-X", "--exec-batch")
FIND_EXEC_FLAGS = ("-exec", "-execdir", "-ok", "-okdir")


def find_start_limit(key: str, args, tails, others) -> str:
    """A find or fd that runs a delete program (tails and others: see exec_tails): its search paths get the hard limits (a .git path, or a folder above a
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
        starts = find_starts(args)
    else:
        starts = [a for a in others if not a.startswith("-")] + ["."]  # fd's pattern counts too (fail closed)
    hits = [a for a in starts if names_git(a) or start_protected(delete_target(a))]
    follows_starts = any(re.match(r"-[HLP]*[HL]|-follow\Z", a) for a in args)
    _DELETES.extend((f"{a}/" if follows_starts else a, current_places()) for a in starts)  # `ln -s ~ h; find h/ -delete`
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
        base = segment_folder()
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


# Builtins that write variables: a command table (COMMAND_TABLES and Rule T in guard_lexer.py) as an operand is a destroy.
TABLE_WRITERS = {"set", "typeset", "declare", "local", "export", "readonly", "integer", "float", "print", "printf",
                 "read", "mapfile", "readarray", "unset", "unhash", "eval", ":", "let", "vared", "zparseopts", "getopts"}
NO_NAME_OPERAND = {":", "eval"}  # their operands are words and shell text, never variable names
NAME_WRITERS = TABLE_WRITERS - NO_NAME_OPERAND  # getopts, zparseopts, vared, let, read, mapfile, printf -v, set -A, declarers
ARRAY_FLAG = re.compile(r"^[-+][A-Za-z]*A[A-Za-z]*$")  # zsh `set -A name ...`
VERBOSE_FLAG = re.compile(r"^-[A-Za-z]*v[A-Za-z]*$")  # printf -v NAME, print -v NAME: the next word is written
HASH_READ_OPTION = re.compile(r"^-[rtlLv]+$")  # hash options that only list, clear, or look up
NAMEREF_FLAG = re.compile(r"^-[A-Za-z]*n[A-Za-z]*$")  # typeset -n, declare -gn, local -nr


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
    _DEFINED.update(w.partition("=")[0] for w in args if "=" in w)
    return worst(["change"] + [classify_bash(v.replace(SQ_DOLLAR, "$"), depth + 1) for v in values])


ZSH_MODIFIERS = {"noglob", "nocorrect", "-"}  # zsh reads the word after them as the command
# Modules that add commands of their own only. zsh/files makes rm, mv, ln, ... and zf_rm builtins, zsh/mapfile makes an
# assignment write a file and `unset` delete one, and any other name can be a file that runs code when it is loaded
ZSH_MODULE = re.compile(r"zsh/(?!(?:files|mapfile)$)[a-z0-9_]+(?:/[a-z0-9_]+)?|[-+]?[bcfp]:[A-Za-z0-9_]+")
ZSH_FILES_BUILTIN = re.compile(r"zf_(?=(?:chgrp|chmod|chown|ln|mkdir|mv|rm|rmdir|sync)$)")


def rebinds_command(key: str, args) -> bool:
    """True when a builtin of bash or zsh makes a later command word mean another program: `enable -n NAME` and `disable NAME`
    uncover what a builtin, an alias, or a reserved word hid; `enable -f FILE` loads a builtin from a file; `functions -c OLD
    NEW` copies a function; `zmodload` see ZSH_MODULE; `autoload` (`typeset -fu`, `functions -u`) reads a function from a file:
    when it names the file, or a program that the guard has rules for. False when it only lists or tests. O(length of args)."""
    if key not in ("enable", "disable", "functions", "zmodload", "autoload", "typeset", "declare"):
        return False
    at = next((i for i, arg in enumerate(args) if arg[:1] not in ("-", "+")), len(args))  # no option after the first name
    options, names = set("".join(args[:at])), args[at:]
    hidden = any(map(has_expansion, args))
    if key == "disable":
        return bool(names) or hidden
    if key == "enable":
        return hidden or bool(names) and not options.isdisjoint("nfd")
    if key == "zmodload":
        return hidden or options.isdisjoint("elu") and not all(map(ZSH_MODULE.fullmatch, names))
    if key == "functions" and ("c" in options or hidden):
        return True
    loads = key == "autoload" or not options.isdisjoint("uU") and (key == "functions" or "f" in options)
    return loads and (hidden or "w" in options or any("/" in name or modelled(name) for name in names))


def definition_class(words, depth: int):
    """What a command word runs is being rebound: `alias`, `hash`, a builtin of rebinds_command, or a write to a zsh or bash
    command table in any form (see COMMAND_TABLES). None when `words` rebinds nothing: `alias` alone, `hash`, `hash -r`,
    `hash -t name`, `set -e`. A command that rebinds command names is a destroy unless its target is visible and classifies
    lower."""
    words = words[next((i for i, word in enumerate(words) if word not in ZSH_MODIFIERS), len(words)):] or words
    first, key, args = words[0], os.path.basename(words[0]).lower(), words[1:]
    if rebinds_command(key, args):
        return "destroy"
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
        moved = bool(option_values(args[:len(args) - len(rest)], ("--wd", "--workdir")))
        commands = [cmd for cmd in rest[1:] if cmd not in (":::", "::::", ":::+")]
        return worst(classes + in_folder(moved, lambda: [classify_bash(cmd, depth + 1) for cmd in commands]))
    command = rest[:rest.index(":::")] if ":::" in rest else rest
    if command:
        classes.append(classify_words(command, seg, depth + 1, via_xargs=True))
    else:
        classes.append(hidden_program_class(floor, True))  # each line that it reads is a command
    return worst(classes)


# Options of launchers (npm -C, uv --directory, yarn --cwd) that put a command in another folder
FOLDER_OPTIONS = ("-C", "--cd", "--cwd", "--dir", "--directory", "--prefix", "-w", "--workspace", "-F", "--filter")
# The options of a launcher or container whose folder is trusted, each with what its value must be: lies_below() and starts_in_mount()
# read the folders. With any other option (`--script-shell`), also one spelled in another way (`--prefi`), the folder is not known
LITERAL_VALUE = r"[\w./:@,+-]+"
LAUNCHER_OPTIONS = dict.fromkeys(FOLDER_OPTIONS, r"(?s:.*)")
CONTAINER_OPTIONS = {**dict.fromkeys(("-v", "--volume", "-w", "--workdir"), r"(?s:.*)"), **dict.fromkeys(("-e", "--env"), rf"\w+=(?:{LITERAL_VALUE})?"),
                     **dict.fromkeys(("--name", "-u", "--user", "--network", "-p"), LITERAL_VALUE)}
LAUNCHER_VERB = "|".join(sorted({verb for _, verb in LAUNCHERS if verb}))
# $(pwd), and the user of a container (`-u $(id -u):$(id -g)`): anywhere else what `id` prints is not the folder
CURRENT_FOLDER = re.compile(r"\$\(\s*pwd\s*\)|`\s*pwd\s*`|(?<=\s)(?:-u|--user)[\s=]*[\"']?\$\(id -u\)(?::\$\(id -g\))?")
VOLUME = re.compile(r"[A-Za-z0-9][\w.-]*")  # the name of a volume of docker: every other source is a path
PLAIN_FOLDER = re.compile(r"(?:[\w@][\w@.+-]*(?:/|$))*")  # no part starts with a dot: `..`, .git, .ssh, .claude


def runs_shell(command) -> bool:
    return any(os.path.basename(word).lower() in SHELLS for word in command)


def moves_shell(args, command) -> bool:
    """True when a launcher's own options start a shell of the command in a folder that is not known to lie below the current
    one: a relative name in the shell's -c string may then be anything. O(length of the words)."""
    options = args[:len(args) - len(command)]
    folders = option_values(options, FOLDER_OPTIONS)
    is_known = knows_options(options, {"--", "--silent"}, LAUNCHER_OPTIONS, LAUNCHER_VERB)
    if not runs_shell(command) or is_known and not folders:
        return False
    return not noted_trust(is_known and all(map(lies_below, folders)) and stays_below(command))


def knows_options(words, flags, values, operand: str) -> bool:
    """True when each word is one of `flags`, one of `values` with a value that its pattern matches, or the one operand (the verb of a
    launcher, the image of a container). O(length of the words)."""
    operands, rest = 0, iter(words)
    for word in rest:
        name, sets, value = word.partition("=")
        if word in values or sets and name.startswith("--") and name in values:
            if not re.fullmatch(values[name], value if sets else next(rest, "")):
                return False
        elif word not in flags:
            operands += 1
            if operands > 1 or word.startswith("-") or not re.fullmatch(operand, word):
                return False
    return True


def in_launcher(is_moved, classify_rest):
    """in_folder() for the command of a launcher or container. When its folder is trusted, neither it nor what it runs counts as
    unsettled: its folder is already open then. A second one that is trusted counts (classify_bash)."""
    global _UNSETTLED
    before, trusted_before = _UNSETTLED - 1, _TRUSTED  # it has counted itself
    moved = is_moved()
    is_trusted = _TRUSTED != trusted_before
    cls = in_folder(moved, classify_rest)
    if is_trusted:
        _UNSETTLED = before
    return cls


def noted_trust(is_trusted: bool) -> bool:
    global _TRUSTED
    _TRUSTED += is_trusted
    return is_trusted


def stays_below(command) -> bool:
    """False when a word of the command goes up (`cd ..; rm -rf app`): what stands above the folder is not what the guard sees."""
    return not any(".." in word for word in command)


def lies_below(word: str) -> bool:
    """True when a word names the current folder or one below it, as `.`, $PWD, or $(pwd), and behind that only plain parts, also
    through the links on the disk, when the command can make no other ones: see moves_nothing(). O(len(word))."""
    if may_be_relinked() or _FOLDERS_UNSURE:
        return False
    base, mark = segment_folder(), SAFE_VAR_MARK.match(word)
    if mark and mark.group(1) == "PWD":
        if _CMD_REASSIGNS or _KNOWN.sets("PWD"):
            return False  # also in a substitution, where it holds what the command around it set
        rest = word[mark.end():]
    elif word.startswith(SUBST) and _CMD_ONLY_PWD:
        rest = word[len(SUBST):]
    else:
        rest = word[1:] if word[:1] == "." else f"/{word}"
    if base is None or rest[:1] not in ("", "/") or not PLAIN_FOLDER.fullmatch(rest[1:]) or is_secret_path(rest[1:]):
        return False
    real = os.path.relpath(os.path.realpath(posixpath.join(base, rest[1:])), os.path.realpath(base))
    return real == "." or PLAIN_FOLDER.fullmatch(real) is not None


def starts_in_mount(options, command) -> bool:
    """True when `docker run` starts the command in the current folder or one below it: -w is exactly where that folder is
    mounted, and all other mounts are named volumes. All else is not known. O(length of the words)."""
    if any(option.startswith(("--mount", "--volumes-from")) for option in options) or not stays_below(command):
        return False
    mounts = [value.split(":") for value in option_values(options, ("-v", "--volume"))]
    folders = [mount for mount in mounts if not VOLUME.fullmatch(mount[0])]
    if len(folders) != 1 or not all(len(mount) in (2, 3) for mount in mounts):
        return False
    source, target = folders[0][:2]
    is_path = source.startswith((".", "/", SUBST)) and target.startswith("/")  # docker refuses `web/x:/app`
    starts_there = not has_expansion(target) and option_values(options, ("-w", "--workdir")) == [target]
    is_known = knows_options(options, {"--rm", "-i", "-t", "-it"}, CONTAINER_OPTIONS, LITERAL_VALUE)
    return noted_trust(is_known and is_path and starts_there and lies_below(source))


ENV_VALUE_OPTS = {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}


def classify_env(args, seg, depth, floor, via_xargs):
    """env's command, read twice when a short-option cluster ends in a value option (`env -iC / rm -rf home`): once as
    before and once with the cluster taking the next word; the worse class counts, so the second reading only tightens."""
    readings = {env_reading(args, False), env_reading(args, True)}
    return worst(env_command_class(list(words), chdir, seg, depth, floor, via_xargs) for words, chdir in readings)


def env_command_class(operands, chdir: bool, seg, depth, floor, via_xargs) -> str:
    """env takes every leading word with a `=` as a variable, whatever its name (`BASH_FUNC_ls%%=() { ...; }`)."""
    at = next((i for i, w in enumerate(operands) if "=" not in w), len(operands))
    rest = operands[at:]
    if not rest:
        return hidden_program_class("secret", via_xargs)  # env with no command prints the environment
    pairs = [w.partition("=") for w in operands[:at]]
    odd = "read" if len(assignments(operands[:at])) == at else "unknown"  # a name no shell can use
    risky = variable_class([Event(name, value, False) for name, _, value in pairs], depth)
    return worst([odd, risky, in_folder(chdir, lambda: classify_words(rest, seg, depth, floor, via_xargs))])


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
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix", "--attr-source"}


def reads_secret(key: str, args, seg: Segment) -> bool:
    if key not in READERS:
        return False
    if key == "git":
        _, positional = split_flags(args, GIT_VALUE_FLAGS)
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
        return classify_shell(key, args, seg, depth)
    if key == "eval":
        return classify_bash(" ".join(args), depth + 1)
    if key in ("source", "."):
        return "secret" if any(is_secret_path(a) for a in args) else "unknown"
    if key == "printenv":
        return "secret"
    if key in ENV_DUMPERS and env_dump(key, args):
        return "secret"  # prints every variable, exported or not
    # `export LD_PRELOAD=x; ls` reaches later commands the way `LD_PRELOAD=x ls` reaches ls; so do printf -v, read, ...
    classes.append(variable_class(events([key, *args], fed_text(seg)), depth))
    if key == "ps" and args and not args[0].startswith("-") and "e" in args[0]:
        return "secret"  # BSD-style `ps e`/`eww` shows each process's environment
    if key in ECHOS:
        return worst(classes + ["secret" if any(SECRET_VAR.search(a) for a in args) else "read"])
    if any(is_secret_path(a) for a in args if "/proc/" in a):
        return "secret"
    if reads_secret(key, args, seg):
        return "secret"
    classes.append(options_class(key, args, depth, stops_at_operand(seg.words)))
    if key == "jq" and any(re.search(r"(^|[^\w.])\$?ENV\b|(^|[^\w.$])env\b", a) for a in args if not a.startswith("-")):
        return "secret"
    if key == "git":
        classes.append(git_exec_class(args, depth))
        if git_writes_output(args):
            classes.append("change")  # --output=PATH writes any text to any path: a guarded one is caught by its name
    if key in ("find", "fd", "fdfind"):
        tails, others = exec_tails(key, args)
        if key == "find":
            elsewhere = any(a in ("-execdir", "-okdir") for a in args)
        else:
            elsewhere = bool(option_values(others, ("-C", "--base-directory")))
        classes += in_folder(elsewhere, lambda: [classify_words(tail, seg, depth + 1) for tail in tails])
        classes += ["unknown"] if tails else []
        classes.append(find_start_limit(key, args, tails, others))
        classes.append(found_file_class([key, *args], tails, others))
    if key == "ssh":
        classes.append(classify_ssh(args, depth))
    if key in ("docker", "podman", "nerdctl", "docker-compose", "podman-compose", "kubectl", "oc", "op") and "--" in args:
        classes.append(classify_words(args[args.index("--") + 1:], seg, depth + 1))
    elif key in ("docker", "podman", "nerdctl", "docker-compose", "podman-compose"):
        inner = container_command(key, args)
        if inner:
            is_run = key in ("docker", "podman") and args[0] == "run"
            classes.append(in_launcher(lambda: runs_shell(inner) and not (is_run and starts_in_mount(args[1:len(args) - len(inner)], inner)),
                                       lambda: classify_words(inner, seg, depth + 1)))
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


NAME_TESTS = frozenset({"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex"})


def found_file_class(words, tails, others) -> str:
    """locked for a find or fd in the config folder that may hand a runtime file to a shell text that does more than read:
    `find ~/.claude -name mode.json -exec sh -c 'echo x > "$1"' _ {} ';'`. The text has the file only as "$1" or "$f", so
    no other check sees it. O(length of the words)."""
    if all(map(shell_tail_reads, tails)):
        return "read"
    places = possible_places()
    if not any(".claude" in place.cwd.casefold() for place in places) and not any(".claude" in text.casefold() for word in others for text in path_readings(word)):
        return "read"
    if words[0] == "find":
        unknown = any(test in NAME_TESTS and has_expansion(name) for test, name in zip(others, others[1:]))
    else:  # fd takes a pattern as any operand
        keeps_home = not (_CMD_REASSIGNS or _KNOWN.sets("HOME"))  # else "$HOME" may be any pattern
        unknown = any(has_expansion(HOME_PREFIX.sub("", word) if keeps_home else word) for word in others)
    if unknown:
        return "locked"  # an unknown name may be that of a runtime file
    found = [value for place in places for value in listed(words, place, fed_readings) if names_runtime(value, WORD, place)]
    _LOCKED_FILES.extend(found)
    return "locked" if found else "read"


def shell_tail_reads(tail) -> bool:
    """True for an -exec command without a shell, or with a shell text whose every program only reads. O(length of the words)."""
    at = next((i for i, word in enumerate(tail) if os.path.basename(word).lower() in SHELLS), None)
    if at is None:
        return True
    texts = shell_payloads(tail[at + 1:])
    if texts is None:
        return True  # a script file, judged as any other program: `find . -name '*.sh' -exec bash -n {} ';'`
    try:
        read =[Lexer(text).run() for text in texts]
    except (ParseError, ValueError, RecursionError):
        return False
    return bool(texts) and all(not nested and all(HARMLESS_OUTPUTS.issuperset(seg.outputs) and program_name(next(iter(seg.words), "")) in READ_ONLY | set(ECHOS)
                                                  for seg in segments) for segments, nested in read)


def stops_at_operand(words, platform: str = sys.platform) -> bool:
    """True when getopt programs stop reading options at the first operand: on macOS, or with POSIXLY_CORRECT set in the
    environment or by this command. O(total length of the words)."""
    return (platform == "darwin" or POSIX_SWITCH in _ENV or POSIX_SWITCH in _KNOWN.values
            or any(POSIX_SWITCH in word for word in words))


def options_class(key: str, args, depth: int, posix: bool) -> str:
    """The class of what the options, the operands, and the awk or sed text of a program do, for the programs in the
    catalog's "options" block; read for any other. `posix`: see stops_at_operand; without it a script such as the f of
    `sed f -e p` is only a file name, so what it would do is no more than unknown. O(total length of the arguments) plus
    the classification of the commands in them."""
    spec = option_specs().get(key)
    if spec is None:
        return "read"
    reading = read_options(spec, args)
    scan, floors = (awk_effects, AWK_FLOORS) if key in AWKS else (sed_effects, SED_FLOORS)
    late = [effect for e in reading.effects if e.kind == "posix_program" for effect in scan(e.value)]
    scanned = [effect for text in program_texts(reading) for effect in scan(text)] + (late if posix else [])
    return worst([effect_class(e, OPTION_FLOORS, depth) for e in reading.effects] + globbed_options(spec, args[:reading.end])
                 + [effect_class(e, floors, depth) for e in scanned] + ["unknown" for e in late if e.kind != "read"]
                 + [name_class(e.value, scan, floors, depth) for e in reading.effects if e.kind == "name"])


def name_class(word: str, scan, floors: dict, depth: int) -> str:
    """The class of a word that is a file name, or the awk or sed program when the words before it move. One that reads as a
    name counts for the very command it would run (`ereboot`, `r.env`), so an unknown one (`error.log`) is unknown, not
    destroy."""
    effects, sure = awk_name_effects(word) if scan is awk_effects else name_effects(word)
    return worst(["read"] + [effect_class(effect, floors if sure else NAME_FLOORS, depth) for effect in effects])


def globbed_options(spec: Spec, words) -> list:
    """The floors of the options that a word starting with a glob can become when a file has that name (`sort *`). `words`:
    those before the end of the options."""
    named = {name if name == "+" else "-" * min(len(name), 2) + name: OPTION_FLOORS.get(kind, "destroy") for name, kind in spec.effects.items()}
    longest, floors = max(map(len, named), default=0), []
    for word in dict.fromkeys(words):
        if not has_glob(word[:1]) or matches_only_longer(word, longest):
            continue
        tail = GLOB_TOKEN.split(word)[-1].rpartition("]")[2]
        floors += [floor for name, floor in named.items() if name.endswith(tail) and fnmatch.fnmatchcase(name, word)]
    return floors


def effect_class(effect: Effect, floors: dict, depth: int) -> str:
    """The class of one effect: its floor, raised by the command it runs, the runtime path it writes, or the secret it
    reads. A value that is not visible is at least unknown."""
    floor = floors.get(effect.kind, "destroy")
    if effect.value is None:
        return worst([floor, "unknown"])
    in_text = floors is not OPTION_FLOORS  # awk and sed do not expand `~`; in an option the shell did
    if effect.kind == "write" and not (in_text and effect.value.startswith("~")) and names_runtime_file(effect.value):
        return "locked"
    if effect.kind == "read" and is_secret_path(effect.value):
        return "secret"
    if effect.kind == "code" and os.path.basename(effect.value) in IN_PLACE_LIBRARIES:
        return "change"
    commands, doubt = effect_commands(effect), "read"
    if effect.kind == "words":
        commands, doubt = commands_in([as_shell_text(effect.value)], expansions)
    return worst([floor, doubt] + [classify_bash(text, depth + 1) for text in commands])


def effect_commands(effect: Effect) -> list:
    """The shell texts an effect runs as they are. A partial one is read alone and joined to a rest that the guard cannot
    see."""
    if effect.kind == "keys":
        typed = LESS_COMMAND.search(effect.value)
        return [effect.value[typed.end():]] if typed else []
    if effect.kind != "exec":
        return []
    unseen = "${unseen}"
    joined = unseen + effect.value if effect.option == PIPE_IN else effect.value + unseen
    return [effect.value, joined] if effect.partial else [effect.value]


def names_runtime_file(path: str) -> bool:
    """True when a path that a program writes lies in the runtime folder, or may after a `cd`; noted for the deny reason.
    tamper_class looks at the words of programs that can write; this also covers a reader with an output option (`less -o`)
    and a file inside a script (`sed 'w mode.json'`)."""
    locked = lies_in_runtime(path, segment_folder(), current_places()) or names_guarded_here(path)
    if locked:
        _LOCKED_FILES.append(path)
    return locked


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
    """(the commands that find or fd runs, the words outside them). fd reads its own options also behind the `;` that ends a
    command. O(len(args))."""
    flags, ends = (FIND_EXEC_FLAGS, (";", "+")) if key == "find" else (FD_EXEC_FLAGS, (";",))
    tails, others, tail = [], [], None
    for word in args:
        if tail is None:
            tail = [] if word in flags else None
            others += [word] if tail is None else []
        elif word in ends:
            tails.append(tail)
            tail = None
        else:
            tail.append(word)
    return [t for t in [*tails, tail] if t], others


def shell_payloads(args):
    """The command strings a shell may run for -c (also in grouped flags like -lc), one for each way to read its options: an
    empty list when the command is missing, or when an option may be -c (`-$X`), None without -c."""
    found, options = [operands[0] for operands in shell_operands(args, "c") if operands], own_options(args)
    if found or shell_operands(options, "c"):
        return found
    return [] if any(has_expansion(a) and re.match(r"[-+](?!-)", a) for a in options) else None


def unsure_option(args):
    """The index of the first word with an expansion that a shell may read as an option (`bash $O -c x`, `bash -c$O x`), or as
    the name of one: any in front of its first certain operand. None without one. O(length of the words)."""
    own = len(own_options(args))
    at = next((i for i, arg in enumerate(args[:own]) if has_expansion(arg)), own)
    return at if at < own or args[own:] and EXPANSION.match(args[own]) else None


def possible_payload_class(words, depth: int) -> str:
    """For words that a shell runs only if an unknown option says so: secret or locked when one of them is that as a command,
    else read. O(length of the words)."""
    texts = [word for word in dict.fromkeys(words) if NOT_ONE_WORD.search(word)]
    found = [classify_bash(text, depth + 1) for text in texts[:MAX_POSSIBLE_PAYLOADS]]
    out = [cls for cls in found if cls in ("secret", "locked")]
    if texts[MAX_POSSIBLE_PAYLOADS:]:
        out.append(classify_bash("\n".join(texts[MAX_POSSIBLE_PAYLOADS:]), depth + 1))
    return worst(["read", *out])


def half_tried_class(prog_token: str) -> str:
    """For a program that a variable gives with more words than guard_vars.py tries in every order: when they may delete
    something, no target of theirs is known, and one that no mode may delete is locked. O(length of the values)."""
    for name in {parameter.name for parameter in parameters(prog_token)}:
        texts = _KNOWN.values.get(name, ())
        if name in _KNOWN.partly_read:
            texts = [*texts, array_text(name, sum(map(len, _KNOWN.arrays.values())))]
        elif not (NOT_WORKED_OUT in texts or name in _KNOWN.unsettled):
            continue
        if any(map(DELETE_WORD.search, texts)):
            _UNRESOLVED.append(prog_token)
            return delete_limit_class("rm", list(dict.fromkeys(" ".join(texts).split())), False, maybe=True, hard_only=True)
    return "read"


@once_per_command
def array_text(name: str, written: int) -> str:
    """All words of an array of the command and of the arrays in it, when so many arrays are `written`: a nested command may
    write more. O(their length)."""
    found, todo = {}, [name]
    while todo:
        name = todo.pop()
        if name not in found:
            found[name] = [word for _, parts in _KNOWN.arrays[name] for part in parts for word in part]
            todo += [used.root for used in map(_KNOWN.array_use, found[name]) if used]
    return " ".join(itertools.chain.from_iterable(found.values()))


def is_likely_script(word: str, seg: Segment) -> bool:
    """True for a word of a shell that is an expansion in quotes, `bash "$script" x`, and no $(...)."""
    return word[:1] not in ("-", "+") and SUBST not in word and seg.splits.isdisjoint((word, *seg.written.get(word, ())))


def behind_unsure_class(words, option: str, seg: Segment, depth: int) -> str:
    """The class of a shell's words behind an option that is not known (unsure_option). A delete among them that asks or that
    cannot be resolved counts, unless the option is most likely a script: then what the delete noted is forgotten."""
    if is_likely_script(option, seg):
        return limits_only(lambda: possible_payload_class(words, depth))
    noted = [(notes, len(notes)) for notes in (_ASK_DELETE, _UNRESOLVED)]
    cls = possible_payload_class(words, depth)
    return worst([cls, "destroy"]) if any(notes[count:] for notes, count in noted) else cls


def classify_shell(key, args, seg, depth):
    payloads, unsure = shell_payloads(args), unsure_option(args)
    out = []
    if unsure is not None:
        others = [word for word in args[unsure + 1:] if word not in (payloads or ())]  # the payloads are judged below
        out.append(behind_unsure_class(others, args[unsure], seg, depth))
    if payloads is not None:
        out += [classify_script(key, payload, depth + 1) for payload in payloads] or ["destroy"]
        if unsure is not None and any(unsure < len(args) - len(operands) for operands in shell_operands(args, "c")):
            out.append("destroy")  # which word is the command depends on an option that is not known
        if shell_operands(own_options(args), "c"):
            return worst(out)
    return worst([*out, script_class(key, args, seg, depth)])  # a -c after the script belongs to the script


def script_class(key, args, seg, depth):
    """The class of a shell that is started without -c."""
    if seg.heredocs or seg.herestrings:
        return worst(classify_script(key, body, depth + 1) for body in seg.heredocs + seg.herestrings)
    positional = [a for a in args if not a.startswith("-")]
    if seg.piped or seg.inputs or (positional and PSUBST in positional[0]):
        global _RELINKERS, _CMD_RELINKS_BESIDE
        _RELINKERS, _CMD_RELINKS_BESIDE = _RELINKERS + 1, True  # it may link, but could as well delete what a delete names (H5)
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
    segments, nested = Lexer(as_shell_text(text)).run()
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
        given = [" ".join(args)] if key == "eval" else shell_payloads(args) if key in SHELLS else None
        payloads += [(payload, timed or wrapped, in_loop or inside[index]) for payload in given or () if payload]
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
    return bool(words) and os.path.basename(words[0]).lower() in SHELLS and shell_payloads(words[1:]) is not None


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
    if names_runtime(norm, PATH, current_places()):  # and all below it: a `decide/` package there would run as `decide`
        return "locked"
    if parent == "claude-crew" and (name in RUNTIME_FILES or is_state_name(name) or grandparent == ".claude"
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
        return classify_command(tool_input.get("command", ""))
    if tool_name in ("Read", "NotebookRead"):
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        return "secret" if is_secret_path(path) else "read"
    if tool_name == "Grep":
        return "secret" if is_secret_path(tool_input.get("path")) or is_secret_path(tool_input.get("glob")) else "read"
    if tool_name in ("Glob", "LS"):
        return "read"
    if tool_name in EDIT_TOOLS:
        return edit_class(tool_input.get("file_path") or tool_input.get("notebook_path"))
    if isinstance(tool_name, str) and tool_name.startswith("mcp__"):
        return classify_mcp(tool_name, tool_input)
    return "unknown"


def decide(mode: str, cls: str, permission_mode=None):
    """The decision for a class. In strict and ask, a command the guard cannot classify is asked about when Claude
    Code's own permission mode would run it without a prompt (bypassPermissions, acceptEdits, auto, dontAsk)."""
    table = DECISIONS.get(mode, DECISIONS[SAFE_MODE])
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
        return SAFE_MODE, f"crew-guard: {path} is unreadable ({exc.__class__.__name__}); using strict. Fix it with `ccrew mode`."
    mode = data.get("mode") if isinstance(data, dict) else None
    if mode not in MODES:
        return SAFE_MODE,f"crew-guard: {path} has no valid mode (strict, ask, or yolo); using strict. Fix it with `ccrew mode`."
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
    project root), else mode.json's own mode, else ask. Invalid content gives strict and a warning."""
    path = config_dir(env) / GLOBAL_MODE_FILE
    if not os.path.lexists(path):
        return DEFAULT_MODE, "default", None, None
    data, warning = read_mode_object(path)
    if data is None:
        return SAFE_MODE, "global", warning, path
    invalid = f"crew-guard: {path} has no valid mode (strict, ask, or yolo); using strict. Fix it with `ccrew mode`."
    projects = data.get("projects")
    entry = projects.get(project_key(env, cwd)) if isinstance(projects, dict) else None
    if isinstance(entry, dict) and "mode" in entry:
        return (entry["mode"], "local", None, path) if entry["mode"] in MODES else (SAFE_MODE, "local", invalid, path)
    if "mode" not in data and isinstance(projects, dict) and entry is None:
        return DEFAULT_MODE, "default", None, None  # a file that only holds per-project entries
    return (data["mode"], "global", None, path) if data.get("mode") in MODES else (SAFE_MODE, "global", invalid, path)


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
    if cls == "locked":
        causes = lock_causes()
        if len(causes) == 1:
            return f"crew-guard: {causes[0]}"
        return f"crew-guard: this call is blocked for {len(causes)} reasons: " + " ".join(f"({n}) {cause}" for n, cause in enumerate(causes, 1))
    if decision in ("deny", "ask") and UNREAD in _UNRESOLVED:
        verb = "blocks" if decision == "deny" else "asks before"
        return (f"crew-guard: confirmation {mode} ({where}) {verb} this command because crew-guard could not read it, so what it does "
                "cannot be known: a quote or a bracket that does not close, text the shells read differently, or more nesting, "
                "variables, or text than crew-guard follows. Split it into shorter commands, or fix the quote; write a long "
                "text to a file with the Write tool. Do not work around it.")
    if decision == "deny" and mode == "yolo" and _UNRESOLVED:
        return (f"crew-guard: confirmation yolo ({where}) blocks a delete or write whose target it cannot know before the command "
                f"runs ({shown_names(_UNRESOLVED)}): a variable, a glob group, an unknown cd or launcher, xargs or find feeding rm, or a path "
                "another part of the command may create or relink. Rewrite it with literal paths (absolute, or after a "
                "literal cd), in a separate command; do not work around it.")
    if decision == "ask" and _UNRESOLVED and not _ASK_DELETE and not _DELETES_SEEN:
        return (f"crew-guard: confirmation {mode} ({where}) asks before this command because crew-guard cannot know before it runs what it "
                f"writes to, deletes, or runs ({shown_names(_UNRESOLVED)}). With the paths written out it is judged by what it does.")
    if decision == "ask" and (_ASK_DELETE or _UNRESOLVED):
        return (f"crew-guard: confirmation {mode} ({where}) asks before deleting outside the project and its additional "
                f"directories, or a path it cannot resolve before the command runs "
                f"({shown_names(_ASK_DELETE + _UNRESOLVED)}); yolo does not ask.")
    if decision == "deny":
        return (f"crew-guard: confirmation {mode} ({where}) blocks this {cls} operation. Do not work around it; "
                f"only the user can change the confirmation level, with `ccrew mode <strict|ask|yolo> --local|--global`. "
                f"If a variable hides part of the command, write the value literally.")
    if decision == "ask":
        return f"crew-guard: confirmation {mode} ({where}) asks before this {cls} operation."
    return f"crew-guard: confirmation {mode} ({where}) allows this {cls} operation."


UNNAMED_LOCK = ("this call may change claude-crew's own files, its settings, or what the guard relies on, so it is blocked in every "
                "mode. Split it into separate commands with the paths written out: each is then judged alone, and the reason "
                "names the part that is blocked. Do not work around it.")


def lock_causes() -> list:
    """Every cause of a locked call, each with what to do instead: with one alone, a call without it is only denied again."""
    causes = []
    if _SWEEP_CUT:
        causes.append("the shells read some quotes in this command differently, and it is too long to check every "
                      "reading of it, so it is blocked in every mode. Write the long text to a file with the Write tool, or split "
                      "the command.")
    if _HARD_LIMIT:
        causes.append(f"deleting {shown_names(_HARD_LIMIT)} is a hard limit, blocked in every mode and whatever "
                      "`ccrew delete` says: a .git folder (any spelling or glob), the project root, a folder holding a "
                      "repository, the home folder, the config folder, ~/.ssh and other secret folders, /, a folder above "
                      "them, and secret files are never deleted by Claude. Do not work around it; if it really must go, the "
                      "user does it.")
    if _LOCKED_FILES:
        files = locked_files()
        decision_file = any(name.rstrip("/").rpartition("/")[2].lower() in DECISION_FILES for name in files)
        causes.append(f"this call may change claude-crew's own files ({shown_names(files)}), which is "
                      "blocked in every mode. To read them, use `cat`, `ls`, `grep`, or the Read tool (a program that can also "
                      "write, such as `sed`, `find`, or an interpreter, counts as a change); to change them, use the `ccrew` "
                      "commands (`ccrew mode`, `ccrew decide`, `ccrew profile`, `ccrew delegate`, `ccrew delete`, "
                      "`ccrew update`)" + ("; only the user can add a standing approval, by typing `! ccrew decide approve "
                                           "\"<text>\" --local|--global`." if decision_file else ".") + clone_advice(files))
    if _LOCK_BY_VARIABLE:
        causes.append("this command names claude-crew's config or runtime through a variable, a glob, or an expansion "
                      "the guard cannot resolve, so it is blocked in every mode. Write the value literally (the real path of the "
                      "file) and it is judged by what it is.")
    if _USER_REQUESTS:
        causes.append("only the user can add a standing approval, in every mode (`! ccrew decide approve \"<text>\" "
                      "--local|--global`); the same holds for switching to auto (`! ccrew agent-decision auto`), turning the crew on (`! ccrew on --local|--global`) or off for "
                      "every project (`! ccrew off --global`), for code that loads the tools that do so, and for deleting "
                      "credential files from trash/ (`! ccrew cleanup --trash --apply --include-secrets`). To see the approvals, "
                      "use `ccrew decide status`. Do not work around it.")
    return causes or [UNNAMED_LOCK]


def clone_advice(files) -> str:
    """What to do when the files only have the names of claude-crew's own and none is seen to lie in the runtime folder: they
    may be a clone's. "" otherwise. O(length of the names)."""
    places = session_places()._replace(cwd=_CWD)
    if any(lies_in_runtime(absolute(name, places), places.cwd, places) for name in files):
        return ""
    return (" The guard goes by the file name here. In a clone of claude-crew, or for another file that only has such a name: read "
            "it with the Read tool, or with `cat` or `grep` as a command of its own; change it with the Edit or Write tool; "
            "stage it with `git add -u`.")


def locked_files() -> list:
    """The files of _LOCKED_FILES, each once and as it was first written, whatever its spellings (`~`, `//`, letter case),
    without the option or the code around it (`of=X`, `open('X')`). O(length of the texts)."""
    places, found = session_places()._replace(cwd=_CWD), {}
    for text in dict.fromkeys(map(str, _LOCKED_FILES)):
        parts = [part for part in CODE_BREAKS.split(text) if has_crew(part) or is_guarded_name(part.rpartition("/")[2].lower())]
        for part in parts or [text]:
            found.setdefault(absolute(part, places), part)
    return list(found.values())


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


def own_config(env) -> bool:
    """True when the config folder in use is the account's own ~/.claude. A repository can point CLAUDE_CONFIG_DIR or HOME
    at a folder it ships, beside or above the project too, so nothing else may switch on what loosens."""
    home, config = os_user_home(), str(config_dir(env))
    return bool(home) and os.path.isabs(config) and os.path.realpath(config) == os.path.realpath(os.path.join(home, ".claude"))


def safe_repo_delete(data: dict, env: dict) -> bool:
    """True when the only reason this call is locked is that it deletes repositories which may go (guard_repo.py): the
    user's own config says yolo (the caller) and auto, and the command is one plain `rm` of them. False on any error."""
    if data.get("tool_name") != "Bash" or _LOCKED_FILES or _USER_REQUESTS or _LOCK_BY_VARIABLE or _SWEEP_CUT or _UNRESOLVED:
        return False
    try:
        targets = targets_of((data.get("tool_input") or {}).get("command"))
        if not targets or not _HARD_LIMIT or not set(_HARD_LIMIT) <= set(targets):
            return False
        if not own_config(env):
            return False
        runtime = os.path.join(os.path.realpath(config_dir(env)), "claude-crew")
        _, folders, secrets = delete_paths()[:3]
        return (agent_decides(runtime, project_key(env, _CWD), find_local(env, _CWD), data.get("session_id"), env)
                and safe_to_delete(targets, folders, secrets, is_secret_path))
    except Exception:  # noqa: BLE001 - any doubt keeps the lock
        return False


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
        for found in (_LOCKED_FILES, _USER_REQUESTS, _HARD_LIMIT, _ASK_DELETE, _UNRESOLVED):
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
        if cls == "locked" and mode == "yolo" and safe_repo_delete(data, env):
            cls = "destroy"
        decision = with_delete_floor(decide(mode, cls, data.get("permission_mode")), mode)
        if data.get("tool_name") == PLAN_TOOL:
            decision = None
        if decision is None and not warning:
            return "", 0
        return output(decision, reason_for(mode, source, cls, decision, note) if decision else None, warning), 0
    except Exception as exc:  # fail closed: a guard bug must not let a call through
        return output("deny", f"crew-guard internal error ({exc.__class__.__name__}); the call is blocked. "
                              f"Report it, or {BYPASS_HINT}"), 0


def main() -> int:
    text, code = run(sys.stdin.read(), dict(os.environ))
    if text:
        sys.stdout.write(text + "\n")
    return code
