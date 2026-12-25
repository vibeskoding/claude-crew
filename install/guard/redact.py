#!/usr/bin/env python3
"""Keeps credentials out of what reaches the model. Nothing local is changed: commands run with the real values; only
the model sees placeholders such as SECRET_OVSX_PAT_7f3a9c1e.

Hooks (`redact.py <verb>`): `pre` puts real values back into local tool inputs; `post` replaces secrets in a tool's
result; `prompt` stops a typed secret and hands back the redacted text; `end` removes stale tables.
`shell` is CLAUDE_CODE_SHELL_PREFIX: it filters a Bash call's output, success or failure, before Claude Code reads it,
without changing the command that the permission rules and the guard see.

Detection is values from the user's secret files (any shape) plus patterns. It does not catch an unknown-format value
that is in no secret file it reads, or one that is encoded, split, or inside an image. Every step fails closed: over a
size, count, or time limit the output is withheld."""
import contextlib
import glob
import itertools
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover (Windows: parallel hooks may race; a lost entry only loses rehydration)
    fcntl = None

RUNTIME = Path(os.path.dirname(os.path.abspath(__file__)))
TABLES = RUNTIME / "secrets"
PREFIX_ENV = "CLAUDE_CODE_SHELL_PREFIX"
STALE_S = 7 * 24 * 3600   # a table outlives its session this long, so a resumed session can use it
DEADLINE_S = 6            # well inside the hook timeout (10 s), which fails open
MAX_TEXT = 8 * 1024 * 1024     # larger text is withheld, not scanned
MAX_SECRET_FILE = 512 * 1024
MAX_SECRET_FILES = 32
MAX_FOLDERS = 64
MAX_KNOWN = 4000
MAX_TABLE_BYTES = 4 * 1024 * 1024  # all sessions' tables together
MAX_KEY_HOLD = 16 * 1024  # output held for an unfinished private key
MIN_KNOWN = 8             # a shorter value is masked only as a whole word; in a secret file only under a secret name
WITHHELD = "[claude-crew: output withheld because secret redaction failed]"
TOO_LARGE = "[claude-crew: output withheld because it is too large to redact]"
LOCAL_TOOLS = {"Bash", "PowerShell", "Monitor", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Grep", "Glob"}

PLACEHOLDER = re.compile(r"SECRET_[A-Z0-9_]{1,40}_[0-9a-f]{8}")

# Token shapes that are secrets wherever they appear.
TOKENS = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"sk-ant-[A-Za-z0-9_-]{20,}|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{40,}|glpat-[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}|npm_[A-Za-z0-9]{36}"
    r"|pypi-[A-Za-z0-9_-]{50,}|hf_[A-Za-z0-9]{30,}|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"
    r"|ovsx[a-z]{0,3}_[A-Za-z0-9-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|AGE-SECRET-KEY-1[0-9A-Z]{58}|\d{8,10}:AA[A-Za-z0-9_-]{33})(?![A-Za-z0-9_-])")
URL_PASSWORD = re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s/:@'\"]{0,100}:(?P<value>[^\s/@'\"]{3,200})@")
BEARER = re.compile(r"(?i:authorization[\"']?\s*[:=]\s*[\"']?(?:bearer|basic|token))\s+(?P<value>[A-Za-z0-9._~+/=-]{12,})")
# NAME = value, NAME: value, "name": "value", --name=value
ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9_])(?P<name>[A-Za-z0-9_.-]{0,60}?(?i:password|passwd|passphrase|secret|token|api[_-]?key"
    r"|private[_-]?key|access[_-]?key|client[_-]?secret|credential|(?<![A-Za-z])pass(?![A-Za-z])|pwd(?![A-Za-z])"
    r"|(?<![A-Za-z])auth(?![A-Za-z])|_pat(?![A-Za-z])|_key)[A-Za-z0-9_.-]{0,40}|PAT)"
    r"[\"']?[ \t]{0,4}(?P<sep>[:=])[ \t]{0,4}(?:\"(?P<dq>[^\"\n]{4,500})\"|'(?P<sq>[^'\n]{4,500})'"
    r"|(?P<bare>[^\s\"'`,;|&<>(){}\[\]]{4,500})(?![(\[{]))")
PEM = re.compile(r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----(?P<body>.{0,20000}?)(?:-----END [A-Z ]{0,30}PRIVATE KEY-----|\Z)",
                 re.S)
PEM_LINE = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}|[A-Za-z0-9+/]{4,}={1,2}")
KEY_BEGIN = re.compile(rb"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----")
KEY_END = re.compile(rb"-----END [A-Z ]{0,30}PRIVATE KEY-----")

NOT_SECRET_NAME = re.compile(r"(?i)(?:tokens|tokeni[sz]er|[_-](?:url|uri|file|path|dir|name|id|type|expiry|ttl|len|length"
                             r"|count|limit|header|prefix|field|enabled|method|mode)$|(?:public|primary|foreign|sort"
                             r"|partition|cache|idempotency)[_-]?key)")
WEAK_WORDS = (r"true|false|none|null|nil|undefined|string|str|int|bool|bytes|required|optional|changeme|redacted|example"
              r"|placeholder|password|secret|token|test|testing|demo|dummy|sample|yes|no|on|off|enabled|disabled|dev|prod"
              r"|development|production|staging|localhost|main|default|auto")
# In code and text, anything that reads as a reference or a template is not a value.
NOT_SECRET_VALUE = re.compile(rf"(?i)^(?:{WEAK_WORDS}|\d+(?:\.\d+)?|[*x.]+|<.*|\$.*|%.*|\{{.*|.*\$\{{.*|.*\{{\{{.*)$")
# In a secret file only a whole stand-in is not a value: a real password may hold `$`, `{`, or `%`.
WEAK_VALUE = re.compile(rf"(?i)^(?:{WEAK_WORDS}|\d+(?:\.\d+)?|[*x.]+|<[^<>]*>|\$\{{?\w+\}}?|\{{\{{[^{{}}]*\}}\}})$")
SECRET_KEY_NAME = re.compile(r"(?i)pass|pwd|secret|token|key|(?:^|_)pat(?:_|$)|credential|auth")


class Overflow(Exception):
    """More to read than the limits allow: the output is withheld."""


class Deadline(Exception):
    """Redaction did not finish in time."""


@contextlib.contextmanager
def deadline():
    if not hasattr(signal, "SIGALRM"):  # pragma: no cover
        yield
        return

    def late(*_):
        raise Deadline()

    before = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, DEADLINE_S)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def read_regular(path, limit: int):
    """The bytes of a regular file, or None for anything else; never blocks on a FIFO or reads past `limit`."""
    try:
        handle = os.open(str(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    with os.fdopen(handle, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            return None
        data = file.read(limit + 1)
    if len(data) > limit:
        raise Overflow()
    return data


def looks_secret(name: str, value: str, quoted: bool) -> bool:
    """A pattern hit on NAME=value that is worth masking rather than ordinary code."""
    if NOT_SECRET_NAME.search(name) or PLACEHOLDER.search(value):
        return False
    if NOT_SECRET_VALUE.match(value):
        return value.isdigit() and re.search(r"(?i)passw|passphrase", name) is not None
    if quoted:
        return " " not in value or name.isupper()
    if name.isupper():  # env style: any literal value
        return not value.startswith(("/", "./", "~/"))
    # lower-case names are usually code: only a random-looking literal counts
    return (len(value) >= 8 and "." not in value and re.search(r"\d", value) is not None
            and re.search(r"[A-Za-z]", value) is not None)


def label(name: str) -> str:
    return (re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "VALUE")[-32:].strip("_")


def pattern_hits(text: str):
    """(value, name) pairs the patterns find. O(n) for n characters: every repeat is bounded."""
    for match in PEM.finditer(text):
        for line in PEM_LINE.findall(match.group("body")):
            yield line, "PRIVATE_KEY"
    for match in TOKENS.finditer(text):
        yield match.group(0), "TOKEN"
    for match in URL_PASSWORD.finditer(text):
        if not NOT_SECRET_VALUE.match(match.group("value")):
            yield match.group("value"), "URL_PASSWORD"
    for match in BEARER.finditer(text):
        yield match.group("value"), "AUTH_TOKEN"
    for match in ASSIGNMENT.finditer(text):
        quoted = match.group("dq") or match.group("sq")
        value = quoted or match.group("bare")
        if looks_secret(match.group("name"), value, bool(quoted)):
            yield value, match.group("name")


def is_secret_file(name: str) -> bool:
    return name in ("CREDS.md", ".env") or (name.startswith(".env.")
                                            and not name.endswith(("example", "sample", "template", "dist")))


def resolve(word: str, base: str) -> str:
    return os.path.join(base or ".", os.path.expanduser(os.path.expandvars(word)))


def working_folders(words: list, cwd: str) -> list:
    """`cwd` and every folder a `cd` in the words moves to (at most the last 8)."""
    bases = [cwd or "."]
    for word, following in zip(words, words[1:]):
        if word in ("cd", "pushd"):
            bases.append(resolve(following, bases[-1]))
    return bases[-8:]


def named_folders(words: list, cwd: str) -> list:
    """Folders a call names: each named folder, and the folder of each named path."""
    found = []
    bases = working_folders(words, cwd)
    for word in words[:MAX_WORDS]:
        if len(word) > 1024 or "\0" in word or word.startswith("-"):
            continue
        for base in bases:
            path = resolve(word, base)
            if os.path.isdir(path):
                found.append(path)
            elif "/" in word or is_secret_file(os.path.basename(word).rstrip("*")):
                found.append(os.path.dirname(path))
    return list(dict.fromkeys(os.path.realpath(folder) for folder in found))[:MAX_FOLDERS]


def secret_files(cwd: str, words: list):
    """.env files and CREDS.md from `cwd` up to the home folder, then in the folders the call names."""
    home = Path.home()
    folder = Path(cwd or ".").absolute()
    places = []
    for place in (folder, *folder.parents):
        places.append(str(place))
        if place == home:
            break
    for place in dict.fromkeys([*places, *named_folders(words, cwd)]):
        try:
            names = sorted(e.name for e in os.scandir(place) if is_secret_file(e.name))
        except OSError:
            continue
        for name in names:
            yield os.path.join(place, name)


def dotenv_values(raw: str) -> list:
    """What a dotenv reader could take `KEY=raw` to mean: a quoted value up to its closing quote, else up to a ` #`."""
    raw = raw.strip()
    if raw[:1] == "'":
        return [raw[1:].split("'", 1)[0]]
    if raw[:1] == '"':
        match = re.match(r'"((?:\\.|[^"\\])*)', raw)
        value = match.group(1) if match else raw[1:]
        return [value, re.sub(r"\\(.)", r"\1", value)]
    return [re.split(r"\s#", raw, maxsplit=1)[0].rstrip()]


def worth_masking(key: str, value: str) -> bool:
    """A value from a secret file: under a secret name from 4 characters, else long and not a plain setting."""
    named = SECRET_KEY_NAME.search(key) and not NOT_SECRET_NAME.search(key)
    if WEAK_VALUE.match(value):
        return bool(named) and len(value) >= 4 and value.isdigit() and re.search(r"(?i)pass|pin", key) is not None
    if named:
        return len(value) >= 4
    return len(value) >= MIN_KNOWN and not re.match(r"(?i)^(?:/|\./|~/|[a-z+]+://[^@]*$)", value)


def file_values(cwd: str, words: list):
    """(value, key) pairs from the secret files: every value that could be a secret, whatever its shape."""
    for count, path in enumerate(secret_files(cwd, words)):
        if count >= MAX_SECRET_FILES:
            raise Overflow()
        data = read_regular(path, MAX_SECRET_FILE)
        for line in (data or b"").decode("utf-8", "replace").splitlines():
            match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]{0,80})\s*=(.*)$", line)
            if not match:
                continue
            for value in dotenv_values(match.group(2)):
                if worth_masking(match.group(1), value):
                    yield value, match.group(1)


def table_values(skip: Path):
    """(value, name) pairs the other sessions' tables hold, so one session's secret is masked in another."""
    total = 0
    for path in TABLES.glob("*.json"):
        if path == skip:
            continue
        data = read_regular(path, MAX_TABLE_BYTES) or b""
        total += len(data)
        if total > MAX_TABLE_BYTES:
            raise Overflow()
        try:
            values = json.loads(data or b"{}").get("values", {})
        except ValueError:  # being written by its session
            continue
        for placeholder, value in values.items():
            yield value, placeholder[len("SECRET_"):-9]


def replace_value(text: str, value: str, placeholder) -> str:
    """`value` replaced; a short value only where it is a whole word. `placeholder` is asked only on a hit."""
    if value not in text:
        return text
    if len(value) >= MIN_KNOWN:
        return text.replace(value, placeholder())
    word = re.compile(rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])")
    if not word.search(text):
        return text
    name = placeholder()
    return word.sub(lambda _: name, text)


class Table:
    """The session's placeholder table: a mode 600 file, changed under a lock."""

    def __init__(self, session: str) -> None:
        safe = re.sub(r"[^A-Za-z0-9-]", "", session or "") or "none"
        self.path = TABLES / f"{safe}.json"
        self.values = {}  # placeholder -> value
        self.literals = set()  # placeholder-shaped text that tool output really holds
        self.names = {}   # value -> placeholder
        self.added = False

    def __enter__(self):
        TABLES.mkdir(mode=0o700, exist_ok=True)
        self.handle = os.fdopen(os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600), "r+", encoding="utf-8")
        if fcntl:
            fcntl.flock(self.handle, fcntl.LOCK_EX)
        text = self.handle.read()
        os.utime(self.path)  # a session in use is never swept as stale
        stored = json.loads(text) if text else {}
        self.values, self.literals = stored.get("values", {}), set(stored.get("literals", []))
        self.names = {value: name for name, value in self.values.items()}
        return self

    def __exit__(self, kind, value, trace) -> None:
        if self.added:
            self.handle.seek(0)
            self.handle.truncate()
            json.dump({"values": self.values, "literals": sorted(self.literals)}, self.handle)
        self.handle.close()

    def placeholder(self, value: str, name: str) -> str:
        found = self.names.get(value)
        if found is None:
            found = f"SECRET_{label(name)}_{secrets.token_hex(4)}"
            self.values[found], self.names[value] = value, found
            self.added = True
        return found

    def note_literals(self, texts: list) -> None:
        """Remember placeholder-shaped text that is really there (docs, a file written by hand), so a later edit of it
        is not refused as an unknown placeholder. O(n) for n characters."""
        found = {word for text in texts for word in PLACEHOLDER.findall(text) if word not in self.values}
        if not found <= self.literals:
            self.literals |= found
            self.added = True

    def known(self, texts: list, cwd: str, words: list) -> dict:
        """value -> name for everything to mask: secret files, pattern hits, and other sessions' tables, each also as
        it appears inside a JSON string. Raises Overflow past MAX_KNOWN."""
        found = dict(file_values(cwd, words))
        for value, name in itertools.chain(table_values(self.path), (hit for text in texts for hit in pattern_hits(text))):
            found.setdefault(value, name)
        for value, name in list(found.items()):
            found.setdefault(json.dumps(value)[1:-1], name)
        if len(found) > MAX_KNOWN:
            raise Overflow()
        return found

    # Complexity: O(n·v) time for n characters and v known values (v at most MAX_KNOWN), O(n) space.
    def redact(self, texts: list, cwd: str, words=()) -> list:
        """The texts with every secret replaced: detect over all of them first, then replace everywhere."""
        known = self.known(texts, cwd, list(words))
        ordered = sorted({*known, *self.names}, key=len, reverse=True)
        out = []
        for text in texts:
            for value in ordered:
                text = replace_value(text, value, lambda: self.placeholder(value, known.get(value, "VALUE")))
            out.append(text)
        return out


def walk(node, change):
    """`node` with `change` applied to every string; keys and binary data stay."""
    if isinstance(node, str):
        return change(node)
    if isinstance(node, list):
        return [walk(item, change) for item in node]
    if isinstance(node, dict):
        return {key: item if key == "base64" else walk(item, change) for key, item in node.items()}
    return node


def redact_tree(table: Table, node, cwd: str, words: list):
    found = []
    walk(node, lambda text: found.append(text) or text)
    if sum(map(len, found)) > MAX_TEXT:
        return walk(node, lambda text: TOO_LARGE)
    table.note_literals(found)
    cleaned = iter(table.redact(found, cwd, words))
    return walk(node, lambda text: next(cleaned))


# A value goes back into a command only when no shell can read it as anything but one plain word, wherever it lands:
# no blank, quote, `$`, backtick, redirection, separator, glob, or newline, and no leading `-`, `~`, or `=`.
SAFE_VALUE = re.compile(r"[A-Za-z0-9_+/][A-Za-z0-9._~+/=:@%,-]*")
# Commands that read their arguments as code a second time: nothing is put back into them.
REREADS = re.compile(r"(?<![\w.-])(?:eval|xargs|ssh|source|su)(?![\w-])"
                     r"|(?<![\w.-])(?:(?:ba|z|da|k)?sh|python[0-9.]*|perl|ruby|node)(?![\w-])[^\n;&|]*?\s-[A-Za-z]*[ce](?![\w-])"
                     r"|\|\s*(?:ba|z|da|k)?sh(?![\w-])")
# Command-line clients of a model: an argument to one is sent to a model. Other network commands are left alone: moving
# a secret is allowed as long as no model receives it.
MODEL_CLI = re.compile(r"(?<![\w.-])(?:claude(?:-code)?|codex|gemini(?:-cli)?|llm|ollama|aider|opencode|goose|sgpt|mods"
                       r"|fabric|cursor-agent|copilot|chatgpt|openai|anthropic|llama(?:-cli)?)(?![\w.-])")
# A placeholder where the name of the command goes (after any assignments).
COMMAND_WORD = re.compile(r"(?:^|[;&|(){}\n`]|(?<![\w-])(?:then|do|else|elif|if|while|until|time|exec|sudo|env|nohup|command"
                          r"|builtin)(?=\s))[ \t]*(?:[A-Za-z_]\w*=[^\s;&|]*[ \t]+)*[\"'\\]*SECRET_[A-Z0-9_]{1,40}_[0-9a-f]{8}")
# Programs that read a whole folder tree.
RECURSIVE = re.compile(r"(?<![\w.-])(?:(?:e|f)?grep(?![\w-])[^\n;&|]*?\s(?:-[A-Za-z]*[rR][A-Za-z]*|--(?:dereference-)?recursive)"
                       r"(?![\w-])|(?:rg|ag|ack|tar|zip|rsync)(?![\w-])|(?:cp|diff)(?![\w-])[^\n;&|]*?\s-[A-Za-z]*[rRa]"
                       r"|find(?![\w-])[^\n;&|]*?\s-exec)")
# The only fields a value is put back into: text that is written or matched, and commands. Never a path or a pattern.
RESTORED_FIELDS = {"Bash": ("command",), "PowerShell": ("command",), "Monitor": ("command",), "Write": ("content",),
                   "Edit": ("old_string", "new_string"), "MultiEdit": ("edits",), "NotebookEdit": ("new_source",)}
SHELL_TOOLS = ("Bash", "PowerShell", "Monitor")
MAX_WORDS = 2000


def command_refusal(command: str, values: dict):
    """Why the placeholders in `command` cannot be replaced by their values, or None. O(n) for n characters."""
    names = [name for name in PLACEHOLDER.findall(command) if name in values]
    if not names:
        return None
    if not all(SAFE_VALUE.fullmatch(values[name]) for name in names):
        return "a value holds characters a shell could read as syntax"
    if MODEL_CLI.search(command):
        return "the command runs a model client, which would send the value to a model"
    if REREADS.search(command):
        return "the command reads its text as code again (eval, sh -c, python -c, ssh, xargs, source, a pipe into a shell)"
    if COMMAND_WORD.search(command):
        return "a placeholder stands where the command name goes"
    return None


def inside_tables(path: str, base: str) -> bool:
    top = os.path.realpath(str(TABLES))
    real = os.path.realpath(resolve(path, base))
    return real == top or real.startswith(top + os.sep)


def above_tables(path: str, base: str) -> bool:
    """`path` is the table folder or a folder above it."""
    real = os.path.realpath(resolve(path, base))
    return (os.path.realpath(str(TABLES)) + os.sep).startswith(real.rstrip(os.sep) + os.sep)


def shell_words(command: str) -> list:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)[:MAX_WORDS]
    except ValueError:
        return command.split()[:MAX_WORDS]


# What the shell expands and Python cannot: substitutions, unset variables, brace ranges, POSIX classes, extglob.
UNRESOLVED = re.compile(r"[$`]|\{[^{}]*\.\.[^{}]*\}|\[\[[:.=]|[@+?!*]\(")
BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}")
MAX_BRACE_WORDS = 64


def brace_words(word: str):
    """The words a brace list expands to, or None past MAX_BRACE_WORDS."""
    words = [word]
    while any(BRACES.search(each) for each in words):
        grown = []
        for each in words:
            found = BRACES.search(each)
            grown += ([each] if not found else
                      [each[:found.start()] + item + each[found.end():] for item in found.group(1).split(",")])
            if len(grown) > MAX_BRACE_WORDS:
                return None
        words = grown
    return words


def static_folder(word: str) -> str:
    """The folder written out before the first part of `word` the shell would expand, or "" when none is."""
    cut = min((found.start() for found in (UNRESOLVED.search(word), re.search(r"[*?\[{]", word)) if found),
              default=len(word))
    head = word[:cut]
    return head[:head.rfind("/") + 1]


def path_forms(word: str) -> list:
    """The word and what follows each of its first `=` signs, each also without a leading `@` or `<`: the ways an option
    carries a path (`if=F`, `-d @F`, `f=<F`)."""
    tails = [word] + [word[found.end():] for found in itertools.islice(re.finditer("=", word), 16)]
    return [form for form in dict.fromkeys(part for tail in tails for part in (tail, tail.lstrip("@<"))) if form]


def reaches_tables(word: str, base: str) -> bool:
    """`word`, or a path it carries, is inside the table folder as seen from `base`."""
    return any(path_reaches(form, base) for form in path_forms(word))


def path_reaches(word: str, base: str) -> bool:
    """`word`, as a path or a glob seen from `base`, is inside the table folder. What cannot be expanded here counts as
    reaching it when the folder written before it is the table folder or above it."""
    if "\0" in word or len(word) > 4096:
        return False
    words = brace_words(word)
    for each in words if words is not None else [word]:
        each = os.path.expanduser(os.path.expandvars(each.replace("[^", "[!")))
        if UNRESOLVED.search(each) or words is None:
            folder = static_folder(each)
            if folder and (inside_tables(folder, base) or above_tables(folder, base)):
                return True
        elif not any(mark in each for mark in "*?["):
            if inside_tables(each, base):
                return True
        else:
            pattern = os.path.join(glob.escape(base or "."), each)
            if any(inside_tables(found, base) for found in itertools.islice(glob.iglob(pattern), MAX_WORDS)):
                return True
    return False


def simple_commands(words: list) -> list:
    """The words of each simple command: split at `;`, `&`, `|`, and parentheses."""
    groups = itertools.groupby(words, lambda word: bool(word) and not word.strip(";&|()"))
    return [list(group) for separator, group in groups if not separator]


def reads_tree_above(words: list, bases: list) -> bool:
    """A recursive reader is pointed at a folder above the table folder, or at nothing while standing in one."""
    for command in simple_commands(words):
        if not RECURSIVE.search(" ".join(command)):
            continue
        paths = [(word, base) for base in bases for word in command if not word.startswith("-") and len(word) <= 4096
                 and "\0" not in word and os.path.exists(resolve(word, base))]
        if any(above_tables(word, base) for word, base in paths) or (not paths and above_tables(".", bases[-1])):
            return True
    return False


def names_tables(tool: str, tool_input: dict, cwd: str) -> bool:
    """The call reads or writes the table folder: paths are resolved (home, variables, links, `..`, globs, `cd`)."""
    if tool in SHELL_TOOLS:
        command = str(tool_input.get("command", ""))
        words = shell_words(command)
        bases = working_folders(words, cwd)
        # The lexer splits at parentheses; `@(...)` and `$(...)` are also checked as they are written.
        written = [re.sub(r"[\"']", "", word) for word in re.split(r"[\s;&|<>]+", command)[:MAX_WORDS]]
        return ("claude-crew/secrets" in command
                or any(reaches_tables(w, base) for base in bases for w in dict.fromkeys([*words, *written]))
                or reads_tree_above(words, bases))
    base = str(tool_input.get("path") or cwd or ".")
    paths = [str(tool_input[key]) for key in ("file_path", "path", "notebook_path") if tool_input.get(key)]
    if any(inside_tables(path, cwd) for path in paths) or (tool == "Grep" and above_tables(base, cwd)):
        return True
    pattern = tool_input.get("pattern") if tool == "Glob" else tool_input.get("glob")
    return bool(pattern) and reaches_tables(str(pattern), resolve(base, cwd))


def prefix_in_force() -> bool:
    """False when the config installs our shell prefix but this session runs with another (a project setting, say), so
    shell output would reach the model unfiltered."""
    try:
        data = read_regular(RUNTIME.parent / "settings.json", 1 << 20)
        wanted = json.loads(data or b"{}").get("env", {}).get(PREFIX_ENV)
    except (ValueError, AttributeError, Overflow):
        return True  # nothing this script installed can be read from it
    return str(RUNTIME / "redact.py") not in str(wanted) or os.environ.get(PREFIX_ENV) == wanted


def guard_rank(data: dict, tool_input: dict) -> int:
    """crew-guard's own answer for this input: 0 allowed, 1 ask, 2 deny (also when it cannot answer)."""
    done = subprocess.run([sys.executable, "-I", str(RUNTIME / "crew_guard.py")], capture_output=True, text=True,
                          input=json.dumps(dict(data, hook_event_name="PreToolUse", tool_input=tool_input)), timeout=4)
    if done.returncode != 0:
        return 2
    answer = json.loads(done.stdout) if done.stdout.strip() else {}
    return {"deny": 2, "ask": 1}.get(answer.get("hookSpecificOutput", {}).get("permissionDecision"), 0)


def reply(event: str, **fields) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}))


def refuse(reason: str) -> None:
    reply("PreToolUse", permissionDecision="deny", permissionDecisionReason=f"claude-crew: {reason}")


def cmd_pre(data: dict) -> None:
    tool, tool_input, cwd = data.get("tool_name"), data.get("tool_input"), data.get("cwd", "")
    if tool not in LOCAL_TOOLS or not isinstance(tool_input, dict):
        return
    if tool in SHELL_TOOLS and not prefix_in_force():
        return refuse(f"{PREFIX_ENV} is not the value claude-crew installed (a project or local settings file overrides "
                      "it), so secrets in shell output would reach the model. Remove that override.")
    if names_tables(tool, tool_input, cwd):
        return refuse("the call would read or write the secret table (a recursive read of a folder above it counts). "
                      "Name a narrower folder.")
    with Table(data.get("session_id", "")) as table:
        values, literals = table.values, table.literals
    used = []
    walk(tool_input, lambda text: used.extend(PLACEHOLDER.findall(text)) or text)
    unknown = sorted(set(used) - literals - set(values))
    if unknown:
        return refuse(f"{', '.join(unknown[:5])} is not a secret placeholder this session knows (from another session, "
                      "or older than 7 days), so the call was refused rather than use the placeholder as the value. Read "
                      "the file that holds the value again and use the new placeholder.")
    fields = [key for key in RESTORED_FIELDS.get(tool, ()) if key in tool_input]
    if tool in SHELL_TOOLS:
        why = command_refusal(str(tool_input.get("command", "")), values)
        if why:
            return refuse(f"the secret was not put into this command: {why}. Read it from its file inside the command "
                          "instead, for example through an environment variable.")
    restore = lambda text: PLACEHOLDER.sub(lambda m: values.get(m.group(0), m.group(0)), text)
    changed = dict(tool_input, **{key: walk(tool_input[key], restore) for key in fields})
    if changed == tool_input:
        return
    if not (RUNTIME / "crew_guard.py").is_file() or guard_rank(data, changed) > guard_rank(data, tool_input):
        return refuse("crew-guard does not allow this call once the real value is in it")
    reply("PreToolUse", updatedInput=changed)


def named_words(tool_input) -> list:
    """The paths and command words of a tool input, for finding the secret files it touches."""
    if not isinstance(tool_input, dict):
        return []
    words = [str(tool_input[key]) for key in ("file_path", "path", "notebook_path") if tool_input.get(key)]
    return words + shell_words(str(tool_input.get("command", "")))


def cmd_post(data: dict) -> None:
    response = data.get("tool_response")
    try:
        with Table(data.get("session_id", "")) as table:
            cleaned = redact_tree(table, response, data.get("cwd", ""), named_words(data.get("tool_input")))
    except Exception:  # fail closed: never pass the raw output on
        cleaned = walk(response, lambda text: WITHHELD)
    if cleaned != response:
        reply("PostToolUse", updatedToolOutput=cleaned)


def to_clipboard(text: str) -> bool:
    for command in (["wl-copy"], ["pbcopy"]):
        if shutil.which(command[0]):
            try:
                subprocess.run(command, input=text, text=True, timeout=2, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except (OSError, subprocess.SubprocessError):
                pass
    return False


def cmd_prompt(data: dict) -> None:
    prompt = data.get("prompt") or ""
    with Table(data.get("session_id", "")) as table:
        cleaned = table.redact([prompt], data.get("cwd", ""))[0]
    if cleaned == prompt:
        return
    where = "It is on the clipboard; paste and send it." if to_clipboard(cleaned) else "Copy it and send it:"
    print(json.dumps({"decision": "block",
                      "reason": f"claude-crew: your message held a secret, so it was not sent. {where}\n\n{cleaned}",
                      "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "suppressOriginalPrompt": True}}))


def cmd_end(data: dict) -> None:
    """Remove tables no session has used for 7 days."""
    for path in TABLES.glob("*.json"):
        try:
            if time.time() - path.stat().st_mtime > STALE_S:
                path.unlink()
        except OSError:
            pass


def filtered(text: str, session: str, cwd: str, words: list) -> str:
    """`text` redacted; a failure returns the withheld note instead of the raw text."""
    if len(text) > MAX_TEXT:
        return TOO_LARGE + "\n"
    try:
        with deadline(), Table(session) as table:
            table.note_literals([text])
            return table.redact([text], cwd, words)[0]
    except Exception:
        return WITHHELD + "\n"


def unfinished_key(data: bytes) -> int:
    """Where the line starts that begins a private key still without its end, or -1."""
    begin = None
    for begin in KEY_BEGIN.finditer(data):
        pass
    if begin is None or KEY_END.search(data, begin.end()):
        return -1
    return data.rfind(b"\n", 0, begin.start()) + 1


class Stream:
    """Filters output as it arrives: whole lines only, and nothing of a private key until it ends."""

    def __init__(self, session: str, cwd: str, words: list) -> None:
        self.context = (session, cwd, words)
        self.pending = b""
        self.dropping = False  # inside a private key too long to hold

    def emit(self, data: bytes) -> None:
        if data:
            text = filtered(data.decode("utf-8", "surrogateescape"), *self.context)
            os.write(1, text.encode("utf-8", "surrogateescape"))

    def feed(self, data: bytes, done: bool) -> None:
        self.pending += data
        if self.dropping:
            end = KEY_END.search(self.pending)
            if not end:
                self.pending = self.pending[-128:]  # an end marker may be split
                return
            self.pending, self.dropping = self.pending[end.start():], False
        cut = len(self.pending) if done or len(self.pending) > MAX_TEXT else self.pending.rfind(b"\n") + 1
        key = -1 if done else unfinished_key(self.pending[:cut])
        if key >= 0 and len(self.pending) - key > MAX_KEY_HOLD:
            self.emit(self.pending[:key])
            os.write(1, (WITHHELD + "\n").encode())
            self.pending, self.dropping = b"", True
            return
        cut = cut if key < 0 else key
        self.emit(self.pending[:cut])
        self.pending = self.pending[cut:]


def cmd_shell(shell: str, invocation: str) -> int:
    """Run a Bash tool call with stdout and stderr filtered line by line, keeping its exit status and cwd. The command
    writes to a private unlinked file, not a pipe, so a process it leaves running never gets SIGPIPE. Only Bash tool
    calls come here: the prefix the installer writes (install.py) runs hooks and MCP servers without this script."""
    TABLES.mkdir(mode=0o700, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=str(TABLES), suffix=".out")
    with open(name, "rb") as reader:
        os.unlink(name)
        child = subprocess.Popen([shell, "-c", invocation], stdout=handle, stderr=handle)
        os.close(handle)
        words = re.findall(r"[^\s'\"`;|&<>()=]+", invocation)[-MAX_WORDS:]
        stream = Stream(os.environ.get("CLAUDE_CODE_SESSION_ID", ""), os.getcwd(), words)
        while True:
            done = child.poll() is not None
            stream.feed(reader.read(MAX_TEXT + 1), done)
            if done:
                return child.returncode if child.returncode >= 0 else 128 - child.returncode
            time.sleep(0.05)


HOOKS = {"pre": cmd_pre, "post": cmd_post, "prompt": cmd_prompt, "end": cmd_end}


def main(argv: list) -> int:
    if argv[:1] == ["shell"] and len(argv) == 3:
        return cmd_shell(argv[1], argv[2])
    if len(argv) != 1 or argv[0] not in HOOKS:
        print("usage: redact.py pre|post|prompt|end  (hooks, JSON on stdin)", file=sys.stderr)
        return 2
    try:
        data = json.load(sys.stdin)
        with deadline():
            HOOKS[argv[0]](data)
    except Exception as exc:  # exit 2 blocks the call or the prompt: fail closed, without echoing any input
        print(f"claude-crew: secret redaction failed ({type(exc).__name__}); nothing was sent", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
