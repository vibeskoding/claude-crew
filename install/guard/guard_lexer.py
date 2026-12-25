"""crew-guard's shell lexer: splits a command into simple-command segments and the nested commands it runs.

Lexer reads commands and words. Source reads the expansions inside them ($(...), ${...}, $((...)), `...`, <(...)), and finds
the end of a nested command by lexing it, so quotes, `case`, comments, and heredocs follow the same code at every level.
What a nested command holds is kept (Nested), so no text is lexed twice: O(n) for the whole command, however it nests.

Pure functions and classes: no guard state, no files, no environment. crew_guard.py loads this module from its own
folder (load_sibling) and denies every call when it is missing or broken. Standard library only; Python 3.8+.
"""
from __future__ import annotations

import collections
import itertools

from guard_lazy import re

SUBST = "\x00subst\x00"  # stands in for $(...), `...`, or an array's (...) inside a word
SQ_DOLLAR = "\x01"  # a "$" inside single quotes: literal, never an expansion
PSUBST = "\x05psubst\x05"  # <(...), >(...), or =(...): a file path, classified on its own, not a hidden argument
KEPT_ESCAPE = "\x06e\x06"  # the backslash of an escape only bash keeps: $'\d' is \d in bash and d in zsh
GROUP = "\x06g\x06"  # a (...) inside a word: a zsh glob group or a bash extended pattern
QUOTED_BRACE = str.maketrans("{,}", "\x02\x03\x04")  # braces and commas inside quotes are never expanded
RESTORED_BRACE = str.maketrans("\x02\x03\x04", "{,}")
SECRET_VAR = re.compile(r"\$\{?[A-Za-z0-9_]*(TOKEN|SECRET|PASSW|API_?KEY|PRIVATE|CREDENTIAL)[A-Za-z0-9_]*", re.I)
# Constructs inside each other; deeper is refused. One takes 5 to 11 of Python's 1000 stack frames, so a few forms meet the
# RecursionError first; the callers treat it as a ParseError.
MAX_NESTING = 128
MAX_UNCLOSED = 64  # "((" that never close, each a scan to the end of the text


class ParseError(Exception):
    """The command cannot be read reliably; the caller treats it as destroy."""


# ---------------------------------------------------------------- command tables and parameter expansions

# The zsh and bash tables that say what a command word runs. Rule T: a word, or a parameter expansion, that holds a
# table name immediately followed by `[`, `=`, or `+=`, or an expansion with a table as its whole name (`${commands`,
# not `${commands_path`), is a destroy in any program (the segment is flagged by the lexer); a bare table name as an
# operand of a builtin that writes variables is too. The spellings (assignment, name[k]=, ${name[k]:=v}, set -A, typeset, printf -v, read, mapfile, unset, eval, quotes) are too many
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
# `${` needs the whole table name: `${commands_path}` is another parameter
TABLE_REF = re.compile(r"(?:" + _TABLE_NAMES + r")(?:\[|\+?=)|\$\{!?(?:" + _TABLE_NAMES + r")(?![A-Za-z0-9_])", re.S)
TABLE_ASSIGNED = re.compile(r"^(?:" + _TABLE_NAMES + r")(?:\[.*\])?\+?=", re.S)  # aliases=..., aliases[x]=...
TABLE_OPERAND = re.compile(r"^(?:" + _TABLE_NAMES + r")(?:\[|\+?=|$)", re.S)  # aliases, aliases[x], aliases=

EXPANSION_HEAD = re.compile(r"\$\{(?P<pre>[!#^~=+]*)(?P<flags>\([^)]*\))?(?P<name>[A-Za-z_][A-Za-z0-9_]*)?(?P<sub>\[[^\]]*\])?")
MAX_EXPANSION_SCAN = 256  # a `${...}` that does not close within this is refused when its name is not a plain identifier
# zsh ${(P)name}: the value is a parameter name; ${(e)name}: it is expanded as shell text; ${(%%)name}: as a prompt, where
# promptsubst runs $(...), while one % never does (measured, zsh 5.9)
EXPANDING_FLAGS = re.compile(r"[Pe]|%[^%]*%")
# Flags that end at their first `)`: no argument of a flag, such as ${(j:, :)a}, is still open there, as in ${(j.).e)a}
CLOSED_FLAGS = re.compile(r"\((?:[gIjsZ_](?:([^()\[{<])(?:(?!\1)[^)])*\1|\[[^])]*\]|<[^>)]*>|\{[^})]*\})"
                          r"|[lr]([^()\[{<])(?:(?!\2)[^)])*\2(?:\2(?:(?!\2)[^)])*\2){0,2}(?!\2)|[^()gIjlrsZ_])*\)", re.S)
ODD_SUBSCRIPT = re.compile(r"[\[\"'\\]")  # after its first `[`: the subscript may not end at the first `]`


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
    indirection (bash `${!ref}`, zsh `${(P)ref}`), an expanding flag (zsh `(e)` and `(%%)`, bash `@P` on any parameter,
    `${x@P}`, `${1@P}`, `${@@P}`, `${a[b[0]]@P}`), or an assignment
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
        if ("!" in pre and not listing) or flags and not CLOSED_FLAGS.fullmatch(flags) or EXPANDING_FLAGS.search(flags) or rest.startswith("@P"):
            return True
        if name is None or sub and ODD_SUBSCRIPT.search(sub, 1):
            body = expansion_body(text, found.start())
            if body is None or body.endswith("@P") or name is None and "=" in body:
                return True
        if rest.startswith(("=", ":=", "::=")) and (pre or flags or name in COMMAND_TABLES):
            return True
    return False


# ---------------------------------------------------------------- word values

MAX_BRACE_RANGE = 256  # words of one {1..n}; a longer range stands for any text
MAX_BRACE_CHARS = 400_000  # characters that the ranges in one word may give
MAX_RANGE_DIGITS = 18
BRACE_RANGE = re.compile(r"\{(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.(-?\d+))?\}")


def range_items(first: str, last: str, step: str, limit: int):
    """The texts of the brace range {first..last..step}, or None for a mixed one (a..5) and for more than `limit`: the size is
    known before anything is built. O(limit)."""
    if first.isalpha() and last.isalpha():
        return letters(ord(first), ord(last)) if abs(ord(last) - ord(first)) < limit else None
    if first.isalpha() or last.isalpha() or max(map(len, (first, last, step))) > MAX_RANGE_DIGITS:
        return None
    low, high, by = int(first), int(last), abs(int(step)) or 1
    if abs(high - low) // by >= limit:
        return None
    padded = any(len(end) > 1 and end.lstrip("-").startswith("0") for end in (first, last))
    width = max(len(first), len(last)) if padded else 0
    return [str(value).zfill(width) for value in (range(low, high + 1, by) if low <= high else range(low, high - 1, -by))]


def letters(first: int, last: int) -> list:
    """The letters from one code to another. A step is not looked at, because zsh knows none: all of them can only be more."""
    return [chr(code) for code in (range(first, last + 1) if first <= last else range(first, last - 1, -1))]


def expand_braces(word: str, room: int = MAX_BRACE_CHARS) -> list:
    """Unquoted brace expansion: '-{delete,print}' -> ['-delete', '-print'], 'x{1..3}' -> ['x1', 'x2', 'x3']. A range with
    too many words becomes SUBST, any text, and the rest of the word is still expanded. O(room) for the ranges."""
    if "{" not in word:
        return [word]
    rng = BRACE_RANGE.search(word)
    if rng and not re.search(r"\{([^{}]*,[^{}]*)\}", word[:rng.start()]):
        items = range_items(rng.group(1), rng.group(2), rng.group(3) or "1", min(MAX_BRACE_RANGE, room // len(word))) or [SUBST]
        out = []
        for item in items:
            out.extend(expand_braces(word[:rng.start()] + item + word[rng.end():], room // len(items)))
        return out
    if re.search(r"\{[^{}]*\.\.[^{}]*\}", word):
        return [word + SUBST]
    match = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    if not match:
        return [word]
    head, tail = word[:match.start()], word[match.end():]
    out = []
    for option in match.group(1).split(","):
        out.extend(expand_braces(head + option + tail, room))
        if len(out) > 256:
            raise ParseError("brace expansion too large")
    return out


def brace_words(word: str) -> tuple:
    """(the words that brace expansion makes of a word, the ones zsh makes when they differ): $x{m,n} is $xm $xn in bash and
    ${x}m ${x}n in zsh. O(what expand_braces gives)."""
    def expanded(text: str) -> list:
        return [CLOSED_NAME.sub(r"$\1", part) for part in expand_braces(text)]
    words = expanded(word) if "{" in word else [word]
    closed = expanded(closed_names(word)) if "{" in word else words
    return words, closed if closed != words else []


def closed_names(word: str) -> str:
    """The word with every name in front of a brace or a comma ended there: ${x}{m,n}."""
    return NAME_AT_BRACE.sub("$\x02\\1\x04", word)


SIMPLE_ESCAPES = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b"a": b"\a", b"b": b"\b", b"e": b"\x1b", b"E": b"\x1b",
                  b"f": b"\f", b"v": b"\v", b"\\": b"\\", b"'": b"'", b'"': b'"', b"?": b"?"}
ANSI_ESCAPE = re.compile(rb"\\(?:x([0-9a-fA-F]{1,2})|([0-7]{1,3})|(?:u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8}))|(.))", re.S)
ANSI_BODY = re.compile(r"[^\\']*(?:\\.[^\\']*)*'", re.S)


def decode_ansi_c(body: str) -> str:
    """The value of $'...' as bash 5.3 and zsh 5.9 both read it (each escape measured on 2026-12-25). An escape neither
    defines keeps its backslash in bash only and is marked KEPT_ESCAPE, so that both readings are judged. ParseError for
    one they read as different characters: \\cX, \\C-x, \\M-x, and \\x, \\u, or \\U without a digit. O(len(body))."""
    def value(found) -> bytes:
        byte, octal, short, long, other = found.groups()
        if byte or octal:
            return bytes([int(byte, 16) if byte else int(octal, 8) & 0xFF])
        if short or long:
            code = int(short or long, 16)
            if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                raise ParseError("not a character")
            return chr(code).encode("utf-8")
        if other in b"xuUcCM":
            raise ParseError("an escape that bash and zsh read differently")
        return SIMPLE_ESCAPES.get(other) or KEPT_ESCAPE.encode("ascii") + other
    return ANSI_ESCAPE.sub(value, body.encode("utf-8", "surrogatepass")).decode("utf-8", "surrogateescape")


def readings(raw: str, runs: bool) -> list:
    """The words `raw` can be: with and without a backslash only bash keeps, and with a glob group matching nothing or
    anything. A program (`runs`) that a group in a path picks, /bin/r(m), can be any program, so that reading comes
    first; without a "/" it could only be a file of the current folder. O(len(raw))."""
    found = [raw]
    group = (SUBST, "") if runs and "/" in raw else ("", SUBST)
    for mark, options in ((KEPT_ESCAPE, ("", "\\")), (GROUP, group)):
        if mark in raw:
            found = [word.replace(mark, option) for word in found for option in options]
    return found


MAX_ALTERNATIVES, MAX_GROUPS = 64, 8
MAX_GROUP_LEVELS = 4  # glob groups inside each other: the text is read once more for each
PLAIN_ALTERNATIVES = re.compile(r"[\w./:@%+,~|-]*")
GLOB_ALTERNATIVES = re.compile(r"(?:[\w./:@%+,|*?-]|\[[^\[\]|]*\])*")
GROUP_OPERATOR = re.compile(rf"[?*+!@]?{GROUP}")
OPERATOR_BEFORE_GROUP = re.compile(rf"[?*+@](?={GROUP})")
REPEATED_GROUP = re.compile(rf"[?*+!]{GROUP}")  # !(a) and *(a) match more than the text of the group
OPERAND_PIECE = re.compile(r"\(([^()]*)\)|[^\s;&|()<>$`'\"\\]+")  # of a word outside quotes: a glob group, or literal text
OPERAND_END = re.compile(r"[\s;&|)<>]|\Z")


def group_patterns(raw: str, groups: list) -> list:
    """The names a word with these glob groups can match, as globs: `a(b|c)` is ab or ac. When the text of the groups does not
    give all of them (a wildcard in it, `*(a)`, too many), first the word with `*` for each group, and then what can be read
    of them: they tell which protected paths the word can reach. O(MAX_GROUPS * MAX_ALTERNATIVES * len(raw))."""
    anything = [GROUP_OPERATOR.sub("*", raw)]
    is_exact = not REPEATED_GROUP.search(raw) and all(map(PLAIN_ALTERNATIVES.fullmatch, groups))
    if len(groups) > MAX_GROUPS or "!" + GROUP in raw or not (is_exact or all(map(GLOB_ALTERNATIVES.fullmatch, groups))):
        return anything
    # bash's `*(a)` and `?(a)` can be `a` itself, zsh reads them as `*a` and `?a`
    names = list(dict.fromkeys(OPERATOR_BEFORE_GROUP.sub(lambda m: before if m.group() in "*?" else "", raw) for before in ("", "*")))
    for group in groups:
        if len(names) * (group.count("|") + 1) > MAX_ALTERNATIVES:
            return anything
        names = [name.replace(GROUP, choice, 1) for name in names for choice in group.split("|")]
    return names if is_exact else anything + names


GLOB_FUNCTION = re.compile(r"\+([A-Za-z_][A-Za-z0-9_-]*)")
NOT_QUALIFIERS = re.compile(r"[/F.@=p*%rwxARWXIEsSUGtMTND^,-]*[hijkqvyzBCHJKQVZ0-9 \t\r\n]")  # after flags without a value
CLOSING = {"(": ")", "[": "]", "{": "}", "<": ">"}


def glob_code(group: str) -> list:
    """The code zsh could run for the glob group (...) with this text: the qualifiers `+name` and `e` followed by a
    delimited text (any delimiter; the shells were not asked which ones are refused), and what the subscript `[1,$(cmd)]`
    holds. ParseError when an `e` inside one such text could start another that ends elsewhere, or a subscript cannot be
    read. O(len(group))."""
    if "#q" not in group and NOT_QUALIFIERS.match(group):
        return []
    subscripts, unsure = subscript_commands(group)
    if unsure:
        raise ParseError("a glob qualifier that cannot be read")
    found = GLOB_FUNCTION.findall(group) + subscripts
    last = {ch: at for at, ch in enumerate(group)}
    end = -1  # of the code found last
    for at, (ch, delimiter) in enumerate(zip(group, group[1:])):
        closer = CLOSING.get(delimiter, delimiter)
        if ch != "e" or last.get(closer, -1) <= max(at + 1, end):
            continue
        if at < end:
            raise ParseError("glob qualifiers that can be read in two ways")
        end = group.index(closer, at + 2)
        found.append(group[at + 2:end])
    return found


# ---------------------------------------------------------------- expansions

Expansion = collections.namedtuple("Expansion", "end commands shown")  # the index after it, the nested commands, its text in a word

PLAIN_TEXT = re.compile(r"[\\$`]")  # what is special in a heredoc or arithmetic; the others add what ends or nests in them
DOUBLE_QUOTED = re.compile(r'[\\$`"]')
QUOTED_PARAMETER = re.compile(r'[\\$`"}]')
PARAMETER = re.compile(r"""[\\$`"}'<>=]""")
BRACKETS = re.compile(r"""[\\$`"'\[\]]""")
PARENTHESES = re.compile(r"""[\\$`"'()]""")
SUBSCRIPTS = re.compile(r"[\\$`\[\]]")
ENDS_EARLY = re.compile(r"[}`]|\$[({]")  # in a quoted part of ${...}: a shell that does not honour the quotes ends it here
DOLLAR_AT_EDGE = re.compile(r"(?<!\$\{)\$[,}]")  # {$,}{!n}: brace expansion builds ${!n}, or another expansion
NAME_AT_END = re.compile(r"(?<!\$)(?:\$\$)*\$([A-Za-z_][A-Za-z0-9_]*|[0-9])\Z")
NAME_GOES_ON = re.compile(r"[A-Za-z0-9_{,}]")  # also through a brace expansion: "$x"{m,n}, {"$x",y}m
JOINT = "\x07"  # after an unquoted $NAME that a quote follows: $x'm'
NAME_AT_JOINT = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*|[0-9])" + JOINT)
NAME_AT_BRACE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*|[0-9])(?=[{,}])")
CLOSED_NAME = re.compile(r"\$\x02([A-Za-z_][A-Za-z0-9_]*|[0-9])\x04(?![A-Za-z0-9_])")  # the marks are those of QUOTED_BRACE
OPEN_SUBSCRIPT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\[[^\]]*")
BACKTICK = re.compile(r"[\\`]")
QUOTED_ESCAPES = {"$": "$", "`": "`", '"': '"', "\\": "\\", "\n": ""}  # what a backslash can hide in double quotes
# the shells drop a line continuation (backslash, newline) before they read `$(`, `${`, `<(`, and the like
DOLLAR_OPENS = re.compile(r"\$(?:\\\n)*([({\[])")
PROCESS_OPENS = re.compile(r"[<>=](?:\\\n)*\(")
FUNCTION_SUBSTITUTION = re.compile(r"\$(?:\\\n)*\{(?:\\\n)*(?:\||(?=[ \t\n]))")  # bash 5.3: ${ cmd; } and ${|cmd;}
QUOTED_COMMAND = re.compile(r"'[^']*(?:`|\$(?:\\\n)*(?:\(|\{(?:\\\n)*[|\s]))")  # a command substitution between single quotes
DOUBLE_DOLLAR = re.compile(r"\$(?:\\\n)*\$")
CONTINUATION = "\\\n"
REDIRECTS = {"<<<": "herestring", "<<-": "heredoc", "<<": "heredoc", "<&": "dup", "<>": "out", "<": "in",  # what the next word is
             ">>": "out", ">|": "out", ">&": "dup", ">": "out", "&>>": "out", "&>": "out"}
OPERATORS = sorted([*REDIRECTS, "&&", "&", "||", "|&", "|", ";;", ";&", ";|", ";", "((", "))", "$'", '$"'], key=len, reverse=True)
OPERATOR = re.compile("|".join(map(re.escape, OPERATORS)))
JOINED_OPERATOR = re.compile("|".join(r"(?:\\\n)*".join(map(re.escape, op)) for op in OPERATORS))
COMMAND_IN_ARITHMETIC = re.compile(r";|(?:^|\s)#")  # `#`: a comment for a shell that reads the text as a command
DIRNAME = re.compile(r"\bdirname\b")
COMMAND_IN_BRACKETS = re.compile(r"[;|&<>()\n#]")  # dash has no $[...] and reads its text as words
# Plain arithmetic, an allowlist: values with an operator between every two of them, so `rm -rf ~`, `> ~/x`, and `-rf *` are none. A value is
# a number, a name, or an expansion ($x, $#, ${x:-0}, ${x%% *}, $(...)), with an index. No text matches in two ways: O(length).
_VALUE = (r"(?:[\w\"]|(?<=\w)\#|\$[\w?!#@*$-]|\$\{(?:\w+[%#][^{}]*|(?!\w+[%#])(?:[^{}\s]|\$\{[^{}\s]*\})*)\}|" + re.escape(SUBST)
          + r")+(?:\[[\w$+*-]*\])?")
_OPERATOR = r"(?:(?:<<|>>)=?|[*/%&^|<>=!+-]=|\*\*=?|&&|\|\||[*%<>&|^?:,=]|(?<![\sA-Za-z])/|/(?![A-Za-z]))[\s(+!~-]*"  # not the `/` of a path
_STEP = rf"(?:(?:\+\+|--)[\s)]*{_OPERATOR}|[\s)]*(?:[+-][\s()+~-]*|{_OPERATOR}))"
PLAIN_ARITHMETIC = re.compile(rf"[\s(+!~-]*{_VALUE}(?:{_STEP}{_VALUE})*[\s)+-]*")
# A text with an option word is not plain: `$x -y`, `$x * -rf`, `$x -- $y`.
OPTION_WORD = re.compile(r"(?:^|[\s(,])-(?:-\s|-?(?:[A-Za-z_\"'$`]|" + re.escape(SUBST) + "))")


class Nested(str):
    """The text of a nested command, with the segments and nested commands found while its end was looked for."""

    def __new__(cls, text: str, segments, nested):
        self = super().__new__(cls, text)
        self.segments, self.nested = segments, nested
        return self


def spellings(text: str) -> tuple:
    """The text for checks that look at it whole, without the lexer: as written, and also without line continuations when
    it holds any, because a word or an operator can be split by one. O(len(text))."""
    return (text, text.replace(CONTINUATION, "")) if CONTINUATION in text else (text,)


def expansions(text: str) -> tuple:
    """(the commands that the shell runs inside text it expands, whether the shells may read it differently): a heredoc body,
    an assigned value, an arithmetic expression. Quotes are ordinary characters there. When a line continuation splits an
    operator in it, the commands of both readings come as plain text, for the caller to read again both ways."""
    source = Source(text)
    commands, _ = source.between(0, len(text))
    if not source.split:
        return commands, source.unsure
    other = Source(text, joined=False)
    as_written, _ = other.between(0, len(text))
    return list(dict.fromkeys(map(str, commands + as_written))), source.unsure or other.unsure


def subscript_commands(text: str) -> tuple:
    """Rule L: (the commands inside an open `[` of a word's value, whether the text cannot be read for sure). Quotes do not
    protect a[$(cmd)]: `test -v`, `unset`, `[[ -eq ]]`, zsh `shift`, and many more evaluate a subscript when they get the
    word, and arithmetic when it gets the variable that holds it. O(len(text))."""
    if "[" not in text or not ("$" in text or "`" in text):
        return [], False
    source, commands, at, depth = Source(text), [], 0, 0
    try:
        while at < len(text):
            at, more, _ = source.quoted_text(at, SUBSCRIPTS)
            commands += more if depth else []
            depth = depth + 1 if text[at:at + 1] == "[" else max(depth - 1, 0)
            at += 1
    except ParseError:
        return commands, True
    return commands, source.unsure or source.split


ANSI_QUOTED = re.compile(r"\$'((?:[^\\']|\\.)*)'", re.S)
NAMED_PARAMETER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
QUOTE_MARKS = str.maketrans("", "", "'\"\\")
COMMAND_BREAKS = re.compile(r"[;&|\n(){}`]|(?<!\S)#")
LITERAL_DOLLAR = re.compile(r"\$(?![\w@*#?$!\[~^=+:-])")  # a `$` that starts no expansion in bash or zsh: `$]`, or `$` at the end


def raw_commands(text: str) -> list:
    """The raw sweep: every simple command that `text` can hold when no quote, comment, or nesting is believed, as text
    without quotes, in order. It is for text the shells read differently and text that cannot be read at all. One list with
    each `$'...'` decoded and, when that differs, one as it is written; a comma counts also as a blank ({rm,-rf,x}).
    O(len(text))."""
    def decoded(found) -> str:
        try:
            return decode_ansi_c(found.group(1)).replace(KEPT_ESCAPE, "")
        except ParseError:
            return found.group()
    joined = NAMED_PARAMETER.sub(r"$\1", text.replace(SQ_DOLLAR, "$").replace("\\\n", ""))
    readings = []
    for form in dict.fromkeys((ANSI_QUOTED.sub(decoded, joined), joined)):
        pieces = [LITERAL_DOLLAR.sub("", piece) for piece in COMMAND_BREAKS.split(form.translate(QUOTE_MARKS))]
        words = [word for piece in pieces for word in dict.fromkeys((piece.strip(), piece.replace(",", " ").strip()))]
        readings.append([word for word in words if word])
    return readings


class Source:
    """One text and the expansions found at each position in it. A text such as `((` has to be tried as arithmetic before
    it is read as commands, so every result is kept: each construct is read once, and the whole costs O(n).

    A line continuation between the characters of an operator goes in bash and dash (`joined`), but not in zsh, which also
    ends a word at the `)` of an array. `split`: the text holds one of these, so it has to be read again without `joined`."""

    def __init__(self, text: str, joined: bool = True):
        self.text, self.joined, self.split, self.depth, self.unclosed = text, joined, False, 0, 0
        self.unsure = False  # Rule U: the shells may read the text differently, so its class cannot rest on this reading alone
        self.found = {}  # (position, reader name) -> Expansion, None, or the ParseError
        self.closing, self.closing_in_quotes = {}, {}  # "(" -> its ")", with quotes honoured and with quotes as text

    def once(self, i: int, reader):
        """What `reader` finds at i, read the first time only."""
        key = (i, reader.__name__)
        if key not in self.found:
            if self.depth >= MAX_NESTING:
                raise ParseError("nested too deep")
            self.depth += 1
            try:
                self.found[key] = reader(i)
            except ParseError as error:
                self.found[key] = error
            finally:
                self.depth -= 1
        if isinstance(self.found[key], ParseError):
            raise self.found[key]
        return self.found[key]

    def operator(self, i: int, end=None):
        """(the operator at text[i] without line continuations, the index after it), or ("", i). The one place that reads
        operators of several characters."""
        found = (JOINED_OPERATOR if self.joined else OPERATOR).match(self.text, i, len(self.text) if end is None else end)
        if not found:
            return "", i
        self.split = self.split or CONTINUATION in found.group()
        return found.group().replace(CONTINUATION, ""), found.end()

    def doubled(self, i: int):
        """The index of the second parenthesis when the one at text[i] starts `((` or `))`, else None."""
        op, end = self.operator(i)
        return end - 1 if op in ("((", "))") else None

    def inside(self, text: str) -> list:
        """The commands in text that this one gives the shell to expand, such as a heredoc body, for the same shell."""
        inner = Source(text, self.joined)
        commands, _ = inner.between(0, len(text))
        self.split, self.unsure = self.split or inner.split, self.unsure or inner.unsure
        return commands

    def expansion(self, i: int):
        """The expansion that starts at text[i] in quoted text, or None when the character stands for itself."""
        if self.text[i] == "`":
            return self.once(i, self.backticks)
        opens = DOLLAR_OPENS.match(self.text, i)
        if not opens:
            return None
        if opens.group(1) == "(":
            return self.once(i, self.command if self.doubled(opens.end() - 1) is None else self.arithmetic)
        return self.once(i, self.quoted_parameter if opens.group(1) == "{" else self.brackets)

    def word_expansion(self, i: int):
        """The expansion that starts at text[i] outside quotes, where <(...) runs too and `${...}` holds quotes."""
        if self.text[i] in "<>=":
            return self.once(i, self.process) if PROCESS_OPENS.match(self.text, i) else None
        opens = DOLLAR_OPENS.match(self.text, i)
        if opens and opens.group(1) == "{":
            return self.once(i, self.parameter)
        return self.expansion(i)

    def quoted_text(self, i: int, stops, end=None, expand=None):
        """Read quoted text from i to the first character that `stops` lists besides the backslash, `$`, and backtick,
        with `expand` for the expansions (as in double quotes when None). (the index of that character or the end of the
        text, the nested commands, the text with those left out)."""
        text, commands, shown, expand = self.text, [], [], expand or self.expansion
        end = len(text) if end is None else end
        while True:
            found = stops.search(text, i, end)
            at = found.start() if found else end
            shown.append(text[i:at])
            if not found:
                return end, commands, "".join(shown)
            ch = text[at]
            if ch == "\\":
                after = text[at + 1:at + 2]
                shown.append(QUOTED_ESCAPES.get(after, "\\" + after))
                i = at + 2
                continue
            if ch not in "$`":
                return at, commands, "".join(shown)
            expansion = expand(at)
            if expansion:
                commands += expansion.commands
                shown.append(expansion.shown)
                i = expansion.end
            else:
                i = after_dollar(text, at)
                shown.append(text[at:i])

    def between(self, start: int, end: int):
        """(the nested commands, the text without them) of quoted text."""
        _, commands, shown = self.quoted_text(start, PLAIN_TEXT, end)
        return commands, shown

    def backticks(self, i: int) -> Expansion:
        """`...`: up to the next backtick without a backslash, whatever the quotes say. A backslash before $, a backtick, or
        a backslash goes; before a double quote only inside double quotes, so that text is returned both ways."""
        text, at = self.text, i + 1
        while True:
            found = BACKTICK.search(text, at)
            if not found:
                raise ParseError("unterminated backtick")
            if found.group() == "`":
                break
            at = found.start() + 2
        body = text[i + 1:found.start()]
        commands = [re.sub(r"\\([$`\\])", r"\1", body)]
        if '\\"' in body:
            commands.append(re.sub(r'\\([$`\\"])', r"\1", body))
        return Expansion(found.end(), commands, SUBST)

    def command(self, i: int) -> Expansion:
        """$(...), <(...), >(...), or =(...): a command up to the parenthesis that closes it."""
        return self.nested(self.text.index("(", i) + 1, ")")

    def nested(self, start: int, closer: str) -> Expansion:
        inner = Lexer(self.text, self, start, closer=closer)
        segments, nested = inner.run()
        return Expansion(inner.i + 1, [Nested(self.text[start:inner.i], segments, nested)], SUBST)

    def process(self, i: int) -> Expansion:
        return self.command(i)._replace(shown=PSUBST)

    def parameter(self, i: int) -> Expansion:
        """`${...}` outside quotes."""
        return self.parameter_or_function(i, PARAMETER, self.word_expansion)

    def quoted_parameter(self, i: int) -> Expansion:
        """`${...}` inside double quotes, a heredoc, or arithmetic: a single quote is a character."""
        return self.parameter_or_function(i, QUOTED_PARAMETER, self.expansion)

    def parameter_or_function(self, i: int, stops, expand) -> Expansion:
        """`${...}` up to the first `}` that is not quoted or nested. The shells disagree about quotes in it (G-03), so
        this is the one place that decides where it ends."""
        function = FUNCTION_SUBSTITUTION.match(self.text, i)
        if function:
            return self.nested(function.end(), "}")
        start = self.text.index("{", i) + 1
        at, commands, shown, apostrophes = start, [], ["${"], 0
        while True:
            at, more, part = self.quoted_text(at, stops, expand=expand)
            commands += more
            shown.append(part)
            apostrophes += part.count("'")
            if self.text[at:at + 1] in ("", "}"):
                break
            piece = self.parameter_piece(at)
            commands += piece.commands
            shown.append(piece.shown)
            at = piece.end
        if at == len(self.text):
            raise ParseError("unterminated parameter expansion")
        if apostrophes % 2 or self.text.find("\\}", start, at) >= 0:
            self.unsure = True  # "${x:-'}'...}": the `}` is quoted for some shells and ends the expansion for others
        return Expansion(at + 1, commands, "".join(shown) + "}")

    def parameter_piece(self, i: int) -> Expansion:
        """A quoted part of `${...}`, a process substitution in it, or one character."""
        text = self.text
        if text[i] == '"':
            end, commands, shown = self.quoted_text(i + 1, QUOTED_PARAMETER)
            while text[end:end + 1] == "}":
                self.unsure = True
                end, more, part = self.quoted_text(end + 1, QUOTED_PARAMETER)
                commands, shown = commands + more, f"{shown}}}{part}"
            if end == len(text):
                raise ParseError("unterminated quote")
            return Expansion(end + 1, commands, f'"{shown}"')
        if text[i] == "'":
            if text[i - 2:i] in ("$$", "\\$", "\\\n") and quotes_backslash(text, i, len(text)):  # the `$` may be escaped or continued
                raise ParseError("a quote that may or may not be $'...'")
            ansi = text[i - 1] == "$"
            end = ansi_quote_end(text, i, len(text)) if ansi else single_quote_end(text, i, len(text))
            value = text[i + 1:end - 1]  # an offset or a subscript is arithmetic, which expands it: ${x:'$(cmd)'}
            self.unsure |= ansi and "\\'" in value or bool(ENDS_EARLY.search(value))
            return Expansion(end, self.inside(decode_ansi_c(value) if ansi else value), text[i:end])
        process = self.word_expansion(i)
        if process and any(map(QUOTED_COMMAND.search, process.commands)):
            raise ParseError("'$(cmd)' in a <(...) of ${...}: the quotes are text when that is an offset")
        return process or Expansion(i + 1, [], text[i])

    def arithmetic(self, i: int) -> Expansion:
        """$((...)), or a command substitution that starts with a subshell: `$((cmd) )`."""
        inner = self.doubled(self.text.index("(", i))
        end = self.arithmetic_end(inner)
        if end is None:
            return self.command(i)
        commands, shown = self.arithmetic_text(inner + 1, end)
        self.unsure = self.unsure or hazardous_expansion(shown)  # $((${(e)x})) runs the text in x; the word shows only a number
        return Expansion(self.doubled(end) + 1, commands, "0")

    def arithmetic_text(self, start: int, end: int):
        """(the nested commands, the text without them). The text is a command too when it holds what only a command would,
        and when a line continuation splits the `))` at `end`: bash then runs `((cmd)<continuation>)` as subshells."""
        commands, shown = self.between(start, end)
        if "${" in shown and PROCESS_OPENS.search(shown):
            raise ParseError("<(...) in a ${...} of arithmetic, which bash runs in some places")
        if COMMAND_IN_ARITHMETIC.search(shown) or self.doubled(end) != end + 1:
            commands.append(self.as_command(start, end, commands, Lexer))
        return commands, shown

    def as_command(self, start: int, end: int, known, reader) -> Nested:
        """Arithmetic text or a glob group read as commands by a `reader`, for a shell that takes it so. Of its nested commands only
        those that the first reading did not find (`known`) are in it, such as <(cmd): twice at every level would be exponential."""
        segments, nested = reader(self.text, self, start, end).run()
        known = set(known)
        return Nested(self.text[start:end], segments, [command for command in nested if command not in known])

    def arithmetic_end(self, i: int):
        """The index of the ")" that closes the inner "(" at text[i] of `((`, when `))` follows and it is arithmetic; else
        None. ParseError when that depends on whether quotes count."""
        if i not in self.closing or i not in self.closing_in_quotes:
            self.match_parentheses(i)
        ends = [end if end is not None and self.doubled(end) is not None else None
                for end in (self.closing[i], self.closing_in_quotes[i])]
        if ends[0] != ends[1]:
            raise ParseError("arithmetic that quotes make ambiguous")
        return ends[0]

    def match_parentheses(self, start: int) -> None:
        """Pair the parentheses from text[start] on until it is closed, in both readings, for every "(" on the way.
        One pass; a "(" it passes is never scanned from again."""
        text, at, quote, opened, opened_in_quotes = self.text, start, "", [], []
        try:
            while start not in self.closing or start not in self.closing_in_quotes:
                found = PARENTHESES.search(text, at)
                if not found:
                    break
                at, ch = found.end(), found.group()
                if ch == "\\":
                    at += 1
                elif ch in "$`":
                    expansion = self.expansion(at - 1)
                    at = expansion.end if expansion else after_dollar(text, at - 1)
                elif ch in "'\"":
                    quote = "" if quote == ch else quote or ch
                elif ch == "(":
                    opened_in_quotes.append(at - 1)
                    if not quote:
                        opened.append(at - 1)
                else:
                    if opened_in_quotes:
                        self.closing_in_quotes[opened_in_quotes.pop()] = at - 1
                    if opened and not quote:
                        self.closing[opened.pop()] = at - 1
        except ParseError:
            pass  # not arithmetic; the reading as a command reports what is wrong
        for left, closing in ((opened, self.closing), (opened_in_quotes, self.closing_in_quotes)):
            closing.update(dict.fromkeys(left))
            if closing.setdefault(start) is None:
                self.unclosed += 1
        if self.unclosed > MAX_UNCLOSED:
            raise ParseError("too many unclosed parentheses")

    def brackets(self, i: int):
        """$[...], the old arithmetic of bash and zsh; None when it does not close."""
        start = self.text.index("[", i) + 1
        at, depth, commands, shown = start, 1, [], ["$["]
        while depth:
            at, more, part = self.quoted_text(at, BRACKETS)
            commands += more
            ch = self.text[at:at + 1]
            if not ch:
                return None
            if ch in "'\"":
                raise ParseError("a quote in $[...], which not every shell knows")
            shown += [part, ch]
            depth += 1 if ch == "[" else -1
            at += 1
        text = "".join(shown)
        self.unsure = self.unsure or hazardous_expansion(text)  # as in $((...))
        if COMMAND_IN_BRACKETS.search(text):
            commands.append(self.as_command(start, at - 1, commands, Lexer))
        return Expansion(at, commands, text)


def after_dollar(text: str, i: int) -> int:
    """The index after a `$` that starts no expansion the scanner reads. $$ is one parameter: "$$(x)" runs nothing."""
    double = DOUBLE_DOLLAR.match(text, i)
    return double.end() if double else i + 1


def single_quote_end(text: str, i: int, end: int) -> int:
    """The index after the quote that closes the one at text[i]."""
    close = text.find("'", i + 1, end)
    if close < 0:
        raise ParseError("unterminated quote")
    return close + 1


def quotes_backslash(text: str, i: int, end: int) -> bool:
    """True when the quote at text[i] holds a backslash. Only then does it matter for `$$'...'` whether a shell reads `$$` and
    '...' (bash) or `$` and $'...' (zsh). O(length of the quote)."""
    return "\\" in text[i + 1:single_quote_end(text, i, end)]


def ansi_quote_end(text: str, i: int, end: int) -> int:
    """The same for the quote of $'...', where a backslash can hide a quote."""
    found = ANSI_BODY.match(text, i + 1, end)
    if not found:
        raise ParseError("unterminated quote")
    return found.end()


# ---------------------------------------------------------------- segments

FLOORS = ("read", "unknown", "destroy")
READING_COST = 100  # characters: what one more reading of a segment costs, apart from its length
MAX_READING_WORK = 100_000  # characters: what all further readings in one command may cost


class Segment:
    __slots__ = ("words", "plain", "literal", "inputs", "outputs", "heredocs", "expanded_heredocs", "herestrings",
                 "array_words", "arithmetic", "qualifiers", "piped", "floor", "globs", "output_globs", "written", "alternatives", "splits", "folders",
                 "is_read", "in_test", "bodies", "given")

    def __init__(self):
        self.words, self.inputs, self.outputs = [], [], []
        self.plain = []  # per word: written as bare letters, digits, "+", "=", "-" only (no quote, escape, expansion, brace)
        self.literal = []  # per word: the shell takes it as written: outside quotes no expansion, glob, brace, tilde, or escape
        self.heredocs, self.expanded_heredocs, self.herestrings = [], [], []
        self.bodies = []  # (start, end) in the text of each heredoc body in which the shell expands nothing
        self.array_words = []  # the words of name=(...) literals: data, the word itself is `name=` and SUBST
        self.arithmetic = []  # the text of ((...)) commands, each a Nested with the segments that dash runs
        self.qualifiers = []  # the text of glob groups that zsh may read as qualifiers: it evaluates a subscript in it, *([$x])
        self.globs, self.output_globs = [], []  # what the operands and the redirect targets with a glob group can match
        self.written = {}  # a word whose variables the guard filled in -> the words it stands for, as they were written
        self.alternatives = []  # (index, count, lists of words): what the `count` words at `index` can also be
        self.splits = set()  # the words that hold an expansion outside quotes: each may be no word or several
        self.folders = set()  # the words that hold a substitution with a `dirname` in it
        self.given = frozenset()  # in a copy with the values of variables filled in: the words that only these values have
        self.piped = False  # stdin comes from the previous command in a pipeline
        self.is_read = True  # another command may get what it prints; False only when that is surely not so
        self.in_test = False  # stands behind && or || in a [[ ]] that is closed, and holds no substitution
        self.floor = "read"  # the lowest class the spelling allows: destroy when a word or expansion names a command
        #                      table (aliases[x]=, ${commands[x]:=...}) or a glob group runs code; unknown for other groups

    def raise_floor(self, floor: str) -> None:
        self.floor = max(self.floor, floor, key=FLOORS.index)

    def empty(self) -> bool:
        return self.floor == "read" and not (self.words or self.inputs or self.outputs or self.heredocs or self.herestrings)

    def copy(self) -> "Segment":
        new = Segment()
        for name in self.__slots__:
            value = getattr(self, name)
            setattr(new, name, list(value) if isinstance(value, list) else value)
        return new

    def with_words(self, words: list, literal: list) -> "Segment":
        new = self.copy()
        new.words, new.literal, new.plain = words, literal, [False] * len(words)
        return new

    def filled(self, words: list, literal: list) -> "Segment":
        """A copy with these words, which have the values of variables in them."""
        new = self.with_words(words, literal)
        new.given = self.given | frozenset(words).difference(self.words)
        return new

    def redirects(self) -> "Segment":
        """A segment with nothing but the redirects of this one."""
        new = Segment()
        new.inputs, new.outputs = self.inputs, self.outputs
        return new

    def reading_work(self) -> int:
        """What the readings after the first cost, in characters; at least MAX_READING_WORK when there are that many. O(size)."""
        count = 1
        for _, _, options in self.alternatives:
            count = min(count * (len(options) + 1), MAX_READING_WORK)
        texts = self.words + self.inputs + self.outputs + self.heredocs + self.herestrings if count > 1 else []
        return (count - 1) * (READING_COST + sum(map(len, texts)))

    def readings(self) -> list:
        """The segment once for every combination of what its words can be, itself first. Every check of a command's words has to
        see all of them, each as a command of its own: side by side one would take the place of another one's operand. The first
        one stays, so another can only raise a class. The caller bounds the work. O(reading_work())."""
        spans = [(index, count, [self.words[index:index + count], *options]) for index, count, options in self.alternatives]
        found = [self]
        for picked in itertools.islice(itertools.product(*(options for _, _, options in spans)), 1, None):
            other, at = self.copy(), 0
            other.words, other.plain, other.literal, other.alternatives = [], [], [], []
            for (index, count, _), words in zip([*spans, (len(self.words), 0, [])], [*picked, []]):
                other.words += self.words[at:index] + words
                other.plain += self.plain[at:index] + [False] * len(words)
                other.literal += self.literal[at:index] + [False] * len(words)
                at = index + count
            found.append(other)
        return found

    def every_word(self) -> list:
        """The words of all readings, for words that are data, where the place does not count. O(their number)."""
        return self.words + [word for _, _, options in self.alternatives for words in options for word in words]


# ---------------------------------------------------------------- lexer

BLANKS = re.compile(r"[ \t\r]+")
ORDINARY = re.compile(r"[^ \t\r\n\\$'\"`<>|&;()#}]+")
PLAIN_WORD = re.compile(r"[A-Za-z0-9+=-]+")
LITERAL_TEXT = re.compile(r"[A-Za-z0-9+=_./:,@%-]+")
ASSIGNED_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[.*\])?\+?=", re.S)
# zsh reads `=rm` as the path of rm (option EQUALS, on by default): at the start of a word or a value, and of a brace element
BARE_EQUALS = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*(?:\[.*\])?\+?=)?=", re.S)
LISTED_EQUALS = re.compile(r"[{,]=")
EQUALS_NAME = re.compile(r"\A((?:[A-Za-z_][A-Za-z0-9_]*(?:\[.*\])?\+?=)?)=(?=[^=~])", re.S)
ASSIGNED_PROCESS = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*(?:\[.*\])?\+?=)?=", re.S)  # zsh: =(cmd) as a word or a value
DESCRIPTOR = re.compile(r"\s*(?:[0-9]+-?|-)(?=[\s;&|<>()`]|\Z)")  # after `>&` or `<&`: a number to copy or move, or `-` to close
CLOSING_DASH = re.compile(r"(?:[ \t\r]|\\\n)*-")  # also after line continuations; `>&\<newline>2` counts as a write to `2`
WORD_GOES_ON = re.compile(r"(?:\\\n)*(?!\\\n)[^\s;&|<>)]")
EMPTY_PARENS = re.compile(r"\((?:[ \t]|\\\n)*\)")
BRACE_LIST = re.compile(r",|\.\.")
# after these a command follows, so the next word can be reserved again
RESERVED = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "esac", "time", "coproc"}
DECLARERS = {"declare", "typeset", "local", "export", "readonly", "integer", "float"}
# A "(" after these opens no operand, or none that a class depends on: without a word `set` and `declare` print every variable.
NO_OPERANDS = DECLARERS | {"[[", "for", "foreach", "select", "function", "set"}


class Case:
    """An open `case`: before its subject, before `in`, at the start of a pattern, further in one, or in its commands."""
    __slots__ = ("phase", "parenthesis")

    def __init__(self):
        self.phase = "subject"
        self.parenthesis = False  # the pattern opened with "("

    def in_pattern(self) -> bool:
        return self.phase in ("pattern", "rest")


class Lexer:
    """Splits a shell command into simple-command segments and the nested commands it runs. A nested command is read from
    the text around it (source, start), up to stop or to the `closer` that ends it, whose index is then self.i."""

    def __init__(self, text: str, source=None, start: int = 0, stop=None, closer: str = ""):
        self.text, self.i, self.n, self.closer = text, start, len(text) if stop is None else stop, closer
        self.known = isinstance(text, Nested) and source is None  # read before, with the text around it
        self.source = source or Source(text)
        self.segs, self.nested, self.pending = [Segment()], [], []
        self.frames = []  # what is open: "(" , "{" (only where a "}" can close), or a Case
        self.arguments_from = None  # how many frames were open inside the outermost "(" that stands among a command's words
        self.tests = None  # in an open [[ ]]: the segments behind its && and ||
        self.done = False
        self.heredoc_strip = False
        self.target = None  # the redirect the next word belongs to
        self.start_command()
        self.start_word()

    def start_command(self) -> None:
        self.at_command = True  # a reserved word or a program comes next
        self.may_assign = True  # only assignments so far
        self.program = ""  # the first word after them, when it is written without quotes
        self.redirected = False  # a redirect stands in it

    def start_word(self) -> None:
        self.word, self.in_word = [], False
        self.part, self.part_quoted = 0, False  # the first piece with the same quoting as the last one; that is quoted
        self.after_quote = False  # a quote, also an empty one, stands right in front of what comes next
        self.quoted = False  # holds quotes
        self.equals = False  # an unquoted `=` may start a program name (BARE_EQUALS)
        self.bare = True  # no quote, escape, or expansion
        self.literal = True
        self.splits = False  # holds an expansion outside quotes
        self.prints_folder = False  # holds a substitution with a `dirname` in it
        self.nul = self.dollar_quote = False  # holds $'\0'; holds $'...' or $"..."
        self.group, self.group_at, self.alternatives = 0, 0, False  # depth of an open glob group, its first piece, a `|` in it
        self.group_from, self.found_before = 0, 0  # where its text starts, and how many nested commands stand before it
        self.grouped = False  # a "(...)" is part of the word already
        self.group_texts = []  # what its glob groups hold

    def unsure(self) -> bool:
        """After run(): the shells may read the text differently (Rule U), or it holds an indirect expansion."""
        return self.source.unsure

    # ---- segments and words

    def new_segment(self) -> None:
        self.end_word()
        if not self.segs[-1].empty():
            self.segs.append(Segment())
        self.target = None
        self.start_command()

    def separate(self, op: str) -> None:
        """A new segment behind an operator between commands. In [[ ]] a `&&` or `||` stands between two tests."""
        self.new_segment()
        if op not in ("&&", "||"):
            self.tests = None
        elif self.tests is not None:
            self.tests.append(self.segs[-1])

    def end_test(self) -> None:
        for seg in self.tests or []:
            seg.in_test = True
        self.tests = None

    def end_word(self) -> None:
        if not self.in_word:
            return
        if self.group:
            raise ParseError("unterminated glob group")
        raw, target, bare, quoted, literal = "".join(self.word), self.target, self.bare, self.quoted, self.literal
        equals = self.equals and raw.strip("=") != ""
        if self.splits:
            self.segs[-1].splits.add(raw.translate(RESTORED_BRACE).replace(JOINT, ""))
        if self.prints_folder:
            self.segs[-1].folders.add(raw.translate(RESTORED_BRACE).replace(JOINT, ""))
        if self.group_texts and target in (None, "out"):
            globs = self.segs[-1].output_globs if target else self.segs[-1].globs
            globs += group_patterns(raw.translate(RESTORED_BRACE), self.group_texts)
        if self.nul and raw:
            raise ParseError("a word that a NUL cuts short")
        if target == "heredoc":
            self.pending.append((self.segs[-1], self.delimiter(raw), self.heredoc_strip, quoted))
        self.target = None
        self.start_word()
        if target == "heredoc":
            return
        if target is None and not quoted and raw in ("{", "}"):
            self.note_word(raw, bare)
            self.new_segment()
            return
        if target is None and self.at_command and raw[:1] == "{" and raw != "{}" and not BRACE_LIST.search(raw):
            self.new_segment()  # zsh runs `{cmd x}` like `{ cmd x; }`
            raw = raw[1:-1] if raw.endswith("}") else raw[1:]
        self.finish_word(raw, target, bare, quoted, literal and not equals, equals)

    def finish_word(self, raw: str, target, bare: bool, quoted: bool, literal: bool, equals: bool) -> None:
        """Put a word in its segment, in every form it can take; with `equals` also as the program that =name stands for."""
        seg, exact = self.segs[-1], NAME_AT_JOINT.sub("$\x02\\1\x04", raw)
        raw = raw.replace(JOINT, "")
        forms = [brace_words(reading) for reading in readings(raw, self.may_assign)]
        exact_forms = forms if exact == raw else [brace_words(reading) for reading in readings(exact, self.may_assign)]
        assigns = ASSIGNED_NAME.match(raw) and (self.may_assign or self.program in DECLARERS)
        program = target is None and self.may_assign and not assigns and GROUP in raw  # with a glob group
        words = [word for form, _ in (forms[:1] if program and "/" in raw else forms) for word in form]
        step = 2 if program and "/" not in raw else 1  # a group picks another program only in a path (readings)
        others = [form for form, _ in forms[::step]] + [form for pair in exact_forms[::step] for form in (pair[0], pair[1] or pair[0])]
        others += [[EQUALS_NAME.sub(r"\1", word) for word in form] for form in others] if equals else []
        as_written = words == [raw]
        if target is not None or assigns:  # each word stands for itself, so all readings can stand side by side
            unexpanded = [closed_names(raw)] if assigns and any(zsh for _, zsh in exact_forms) else []  # an assignment is not brace-expanded
            words += [word for word in dict.fromkeys([word for form in others for word in form] + unexpanded) if word not in words]
            others = []
        words, *others = ([word.translate(RESTORED_BRACE) for word in form] for form in (words, *others))
        # brace expansion can build `${!n}` out of `{$,}{!n}`, so new words are checked; an unquoted ${...} is where it is read
        check = self.check_expansions if quoted or not as_written else self.check_tables
        for word in dict.fromkeys(word for form in (words, *others) for word in form):
            check(word, seg)
        brace = raw.find("{")
        if brace >= 0 and DOLLAR_AT_EDGE.search(raw, brace) or self.may_assign and OPEN_SUBSCRIPT.fullmatch(raw):
            self.source.unsure = True  # the second: bash reads `x[` up to its `]`, blanks and quotes included
        if target == "in":
            seg.inputs.extend(words)
        elif target == "out":
            seg.outputs.extend(words)
        elif target == "herestring":
            seg.herestrings.extend(words)
            if any(SECRET_VAR.search(w) for w in words):
                seg.inputs.extend(words)  # a here-string of a secret variable reveals it
        elif target is None:
            if not (as_written or quoted):
                words, *others = ([word for word in form if word] for form in (words, *others))  # `{,}` is no word at all
            options = [list(form) for form in dict.fromkeys(map(tuple, others)) if list(form) != words]
            if options:
                seg.alternatives.append((len(seg.words), len(words), options))
            seg.words.extend(words)
            seg.plain.extend([as_written and bare and bool(PLAIN_WORD.fullmatch(raw))] * len(words))
            seg.literal.extend([as_written and literal and raw[:1] != "="] * len(words))
            self.note_word(raw, bare)

    def check_tables(self, text: str, seg: Segment) -> None:
        """A command table can run what the text does not show."""
        if TABLE_REF.search(text):
            seg.raise_floor("destroy")

    def check_expansions(self, text: str, seg: Segment) -> None:
        """The same for a table and for an indirect expansion."""
        self.check_tables(text, seg)
        if hazardous_expansion(text):
            self.source.unsure = True
            seg.raise_floor("destroy")

    def delimiter(self, raw: str) -> str:
        """The line that ends a heredoc: the word after << with its quotes removed and nothing expanded."""
        if self.dollar_quote or any(mark in raw for mark in (SUBST, PSUBST, GROUP)):
            raise ParseError("a heredoc delimiter that the shells read differently")
        return raw.translate(RESTORED_BRACE).replace(SQ_DOLLAR, "$")

    def note_word(self, raw: str, bare: bool) -> None:
        """Follow the grammar as far as `)` and `}` need it: is a reserved word possible next, and which `case` is open."""
        top = self.frames[-1] if self.frames else None
        if raw == "]]" and bare:
            self.end_test()
        if isinstance(top, Case) and top.phase != "commands":
            self.note_case_word(top, raw if bare else "")
        elif not self.may_assign:
            self.at_command = self.program == "[[" and raw == "]]" and bare  # bash and zsh: `[[ x ]] esac`
        elif ASSIGNED_NAME.match(raw):
            self.at_command = False
        elif not (self.at_command and bare and raw in RESERVED | {"case"}):
            self.program = raw if bare else ""
            if self.program == "[[":  # behind an assignment or a redirect it is no test but a program that does not exist
                self.tests = [] if self.at_command and not self.redirected else None
            self.at_command = self.may_assign = False
        elif raw == "case":
            if self.closer and (self.segs[-1].inputs or self.segs[-1].outputs):
                raise ParseError("`case` after a redirect, which only zsh knows")
            self.frames.append(Case())
            self.at_command = self.may_assign = False
        elif raw == "{" and self.closer == "}":
            self.frames.append("{")
        elif raw == "esac" and isinstance(top, Case):
            self.frames.pop()

    def note_case_word(self, case: Case, raw: str) -> None:
        if case.phase == "subject":
            case.phase = "in"
        elif case.phase == "in":
            if raw == "in":
                case.phase = "pattern"
            elif self.closer:
                raise ParseError("a `case` without `in`")
            else:
                self.frames.pop()
        elif case.phase == "pattern" and raw == "esac":
            self.frames.pop()
            self.at_command = self.may_assign = True
        else:
            case.phase = "rest"

    def start_part(self, text: str) -> None:
        """`text` comes next with other quoting. A name ends at a quote: "$x"m is ${x}m, not $xm (but in the delimiter of a
        heredoc nothing is expanded). Behind an unquoted name only a JOINT is noted: its value can be split into words, so
        finish_word also keeps the unknown $xm. O(n) for the whole word."""
        goes_on = self.target != "heredoc" and NAME_GOES_ON.match(text)
        name = NAME_AT_END.search("".join(self.word[self.part:])) if goes_on else None
        if name and not self.part_quoted:
            self.word.append(JOINT)
        elif name:
            self.word[self.part:] = [name.string[:name.start(1)], f"{{{name.group(1)}}}".translate(QUOTED_BRACE)]
        self.part = len(self.word)

    def add(self, text: str) -> None:
        """Quoted or escaped text."""
        if text:
            self.start_part(text)
            self.word.append(text.translate(QUOTED_BRACE))
            self.part_quoted = True
        self.after_quote = True
        self.in_word, self.bare = True, False

    def add_piece(self, text: str) -> None:
        """Text without quotes, or an expansion."""
        if self.after_quote:
            self.start_part(text)
            self.after_quote = self.part_quoted = False
        self.word.append(text)

    def add_bare(self, text: str) -> None:
        if "=" in text:
            self.equals = self.equals or bool(LISTED_EQUALS.search(text) or BARE_EQUALS.match(text) and not any(self.word))
        self.add_piece(text)
        self.in_word = True
        self.literal = self.literal and bool(LITERAL_TEXT.fullmatch(text))

    def add_nested(self, commands) -> None:
        """Note the commands of the substitutions in a word."""
        self.nested.extend(commands)
        if commands and self.tests and self.tests[-1] is self.segs[-1]:
            self.tests.pop()
        self.prints_folder = self.prints_folder or any(map(DIRNAME.search, commands))

    def add_expansion(self, expansion: Expansion) -> None:
        self.add_nested(expansion.commands)
        shown = expansion.shown
        if shown.startswith("${"):
            self.check_expansions(shown, self.segs[-1])
            shown = shown.translate(QUOTED_BRACE)  # the comma of ${x,} makes no brace list
        self.add_piece(shown)
        self.in_word, self.bare, self.literal, self.splits = True, False, False, True

    # ---- one action per special character; each moves self.i on

    def as_written(self):
        """After run(): the same text for a shell that keeps the line continuations inside operators, as a Nested that needs
        no reading; None when it holds none. What that shell may read differently counts in unsure()."""
        if not self.source.split:
            return None
        source = Source(self.text, joined=False)
        try:
            return Nested(self.text, *Lexer(self.text, source).run())
        finally:
            self.source.unsure |= source.unsure

    def run(self):
        """(the segments, the nested commands)."""
        if self.known:
            return [seg.copy() for seg in self.text.segments], list(self.text.nested)
        while self.i < self.n and not self.done:
            ordinary = ORDINARY.match(self.text, self.i, self.n)
            if ordinary:
                self.add_bare(ordinary.group())
                self.i = ordinary.end()
            elif self.group and self.text[self.i] in " \t\r\n|;&#":
                self.alternatives = self.alternatives or self.text[self.i] == "|"
                self.character()
            else:
                self.ACTIONS[self.text[self.i]](self)
        self.end_word()
        if self.closer and (self.pending or not self.done):
            raise ParseError("unterminated nested command")
        return [seg for seg in self.segs if not seg.empty()], list(dict.fromkeys(self.nested))  # each command once

    def character(self) -> None:
        self.add_bare(self.text[self.i])
        self.i += 1

    def blank(self) -> None:
        self.end_word()
        self.i = BLANKS.match(self.text, self.i, self.n).end()

    def newline(self) -> None:
        self.new_segment()
        self.i += 1
        if self.pending:
            self.read_heredocs()

    def comment(self) -> None:
        if self.in_word or self.text[max(self.i - 1, 0)] == "\r":  # a carriage return is part of a word for the shell
            self.character()
        else:
            end = self.text.find("\n", self.i, self.n)
            self.i = self.n if end < 0 else end
            if self.arguments_from is not None:
                self.source.unsure = True  # [[ a =~ (b # $(cmd)) ]]: `#` is part of the regular expression in bash

    def escape(self) -> None:
        after = self.text[self.i + 1:min(self.i + 2, self.n)]
        if after not in ("", "\n"):
            self.add(after)
            self.literal = False
        self.i += 2

    def single_quote(self) -> None:
        end = single_quote_end(self.text, self.i, self.n)
        self.add(self.text[self.i + 1:end - 1].replace("$", SQ_DOLLAR))
        self.quoted = True
        self.i = end

    def ansi_quote(self, quote: int) -> None:
        end = ansi_quote_end(self.text, quote, self.n)
        body = self.text[quote + 1:end - 1]
        value = decode_ansi_c(body)
        self.source.unsure |= "\\'" in body  # dash has no $'...': the text ends at that quote
        if "\0" in value and value != "\0":
            raise ParseError("text that a NUL cuts short")
        self.nul = self.nul or value == "\0"
        self.add(value.replace("\0", "").replace("$", SQ_DOLLAR))
        self.quoted = self.dollar_quote = True
        self.literal = False
        self.i = end

    def double_quote(self) -> None:
        end, commands, shown = self.source.quoted_text(self.i + 1, DOUBLE_QUOTED, self.n)
        if end >= self.n:
            raise ParseError("unterminated quote")
        self.add_nested(commands)
        self.add(shown)
        self.quoted = True
        self.literal = self.literal and not PLAIN_TEXT.search(self.text, self.i + 1, end)
        self.i = end + 1

    def dollar(self) -> None:
        op, end = self.source.operator(self.i, self.n)
        if op == "$'":
            self.ansi_quote(end - 1)
            return
        expansion = self.source.word_expansion(self.i)
        if expansion:
            self.add_expansion(expansion)
            self.i = expansion.end
            return
        end = after_dollar(self.text, self.i)
        if end > self.i + 1 and self.text.startswith("'", end) and quotes_backslash(self.text, end, self.n):
            raise ParseError("$$'...', which bash and zsh read differently")
        self.dollar_quote = self.dollar_quote or op == '$"'
        self.add_piece(self.text[self.i:end].replace("\\\n", ""))
        self.in_word, self.bare, self.literal, self.splits = True, False, False, True
        self.i = end

    def backtick(self) -> None:
        expansion = self.source.expansion(self.i)
        self.add_expansion(expansion)
        self.i = expansion.end

    def angle(self) -> None:
        expansion = self.source.word_expansion(self.i)
        if expansion:
            self.add_expansion(expansion)
            self.i = expansion.end
        elif self.group:
            self.character()
        else:
            self.redirect()

    def redirect(self) -> None:
        if self.in_word and self.bare and "".join(self.word).isdigit():
            self.start_word()  # a file-descriptor number, not an argument
        self.end_word()
        op, self.i = self.source.operator(self.i, self.n)
        self.target, self.heredoc_strip, self.redirected = REDIRECTS[op], op == "<<-", True
        if op == ">>" and self.text.startswith("(", self.i):
            self.i -= 1  # zsh: `>>(cmd)` is `> >(cmd)`
        elif self.target == "dup" and not DESCRIPTOR.match(self.text, self.i, self.n):
            self.text_after_ampersand(op)

    def text_after_ampersand(self, op: str) -> None:
        """`>& file` writes to a file. In `>&-name`, bash closes the descriptor and reads `name` as the next word, also as the
        program; zsh writes to the file `-name`. Both count."""
        dash = CLOSING_DASH.match(self.text, self.i, self.n)
        if dash:
            self.i, self.target = dash.end(), None
        if op == ">&" and dash:
            self.segs[-1].outputs.append("./-")  # a file, unlike `-` alone; the rest of its name does not matter
        elif op == ">&":
            self.target = "out"

    def ampersand(self) -> None:
        op, self.i = self.source.operator(self.i, self.n)
        if op in REDIRECTS:
            self.end_word()
            self.target, self.redirected = REDIRECTS[op], True
        else:
            self.separate(op)

    def pipe(self) -> None:
        op, self.i = self.source.operator(self.i, self.n)
        self.separate(op)
        self.segs[-1].piped = self.segs[-1].piped or op != "||"
        if self.frames and isinstance(self.frames[-1], Case) and self.frames[-1].in_pattern():
            self.frames[-1].phase = "rest"

    def semicolon(self) -> None:
        op, self.i = self.source.operator(self.i, self.n)
        self.separate(op)
        if op != ";" and self.frames and isinstance(self.frames[-1], Case):
            self.frames[-1].phase, self.frames[-1].parenthesis = "pattern", False

    def close_brace(self) -> None:
        """The `}` of `${ cmd; }` ends it wherever a command could start, also when more text is attached to it."""
        if self.closer != "}" or self.in_word or not self.at_command or self.frames[-1:] not in ([], ["{"]):
            self.character()
        elif self.frames:
            self.frames.pop()
            self.new_segment()
            self.i += 1
        else:
            self.done = True

    # ---- parentheses

    def open_paren(self) -> None:
        if self.group:
            self.group += 1
            if self.group > MAX_GROUP_LEVELS and self.group_may_run():
                raise ParseError("too many groups inside each other")
            self.character()
            return
        if (self.in_word or self.target) and self.attached_parenthesis():
            return
        top = self.frames[-1] if self.frames else None
        inner = self.source.doubled(self.i) if self.at_command or self.program == "for" else None
        if inner is not None:
            end = self.source.arithmetic_end(inner)
            if end is not None:
                self.arithmetic_command(inner + 1, end)
                return
        if isinstance(top, Case) and top.phase == "pattern":
            top.phase, top.parenthesis = "rest", True
        else:
            self.frames.append("(")
            if not self.at_command and not self.in_word:
                self.segs[-1].raise_floor("unknown")  # `cmd (a|b)`: zsh reads a glob group, whose names cannot be known
                self.arguments_from = self.arguments_from or len(self.frames)
                self.group_operand()
        self.new_segment()
        self.i += 1

    def attached_parenthesis(self) -> bool:
        """A "(" inside a word: zsh's =(cmd), an array literal, or a glob group. False when it is none of them, because the
        word before it is a reserved word or a function name."""
        raw = "" if self.grouped else "".join(self.word)  # joined once per word: O(n)
        if raw and self.bare:
            if ASSIGNED_PROCESS.fullmatch(raw):
                self.word = [raw[:-1]]
                self.i = self.text.rindex("=", 0, self.i)
                self.angle()
                self.grouped = True
                return True
            if self.at_command and raw in RESERVED | {"for"} or raw == "in" and isinstance((self.frames or [None])[-1], Case):
                return False
        if raw and ASSIGNED_NAME.fullmatch(raw) and (self.may_assign or self.program in DECLARERS):
            self.array()
            return True
        if raw and EMPTY_PARENS.match(self.text, self.i):
            return False
        if raw.endswith("{") and "$" in raw:
            self.segs[-1].raise_floor("destroy")  # {$,}{(P)n}: brace expansion builds ${(P)n}
            self.source.unsure = True
        self.group, self.group_at, self.in_word, self.grouped, self.alternatives = 1, len(self.word), True, True, False
        self.part = self.group_at
        self.i += 1
        self.group_from, self.found_before = self.i, len(self.nested)
        return True

    def group_operand(self) -> None:
        """`rm (a|b)/x`: zsh reads a word that starts with a glob group. What the group holds is also read as a command,
        because bash runs `coproc N (cmd)`; here the word is noted as a name that cannot be known, with what it can match."""
        if self.program in NO_OPERANDS or EMPTY_PARENS.match(self.text, self.i):
            return
        at, groups, shown, seg = self.i, [], [], self.segs[-1]
        piece = OPERAND_PIECE.match(self.text, at, self.n)
        while piece:
            groups += [] if piece.group(1) is None else [piece.group(1)]
            shown.append(piece.group() if piece.group(1) is None else GROUP)
            at = piece.end()
            piece = OPERAND_PIECE.match(self.text, at, self.n)
        raw = "".join(shown)
        whole = groups and OPERAND_END.match(self.text, at)
        seg.globs += group_patterns(raw, groups) if whole else ["*"]
        seg.words.append(raw.replace(GROUP, SUBST) if whole else SUBST)
        seg.plain.append(False)
        seg.literal.append(False)

    def array(self) -> None:
        """name=(...): its words are data, its substitutions run."""
        inner = ArrayLexer(self.text, self.source, self.i + 1, closer=")")
        segments, nested = inner.run()
        for seg in segments:
            self.segs[-1].array_words += seg.every_word() + seg.inputs + seg.outputs + seg.herestrings
            self.segs[-1].raise_floor(seg.floor)
        self.add_expansion(Expansion(inner.i + 1, nested, SUBST if segments or nested else ""))
        self.grouped = True
        self.i = inner.i + 1
        if WORD_GOES_ON.match(self.text, self.i, self.n):  # `a=(1)rm x`, `a=(1)#<<'E'`: in zsh a command or a comment starts
            self.source.unsure = self.source.split = True
            if not self.source.joined:
                self.end_word()

    def arithmetic_command(self, start: int, end: int) -> None:
        """((...)): its text from `start` up to the inner ")" at `end`. dash has no such command and runs the text in subshells,
        so the segment holds that reading too. Only in plain arithmetic, `(( $# < 1 ))`, a program that a variable gives is a
        number, and just its redirects count. What a $(...) prints can be any program."""
        self.new_segment()
        seg = self.segs[-1]
        commands, shown = self.source.arithmetic_text(start, end)
        in_dash = self.source.as_command(start, end, commands, Lexer)
        parts = in_dash.segments
        if PLAIN_ARITHMETIC.fullmatch(shown) and not OPTION_WORD.search(shown):
            programs = [next((word for word in part.words if word != "!"), "") for part in parts]
            parts = [part.redirects() if (not commands if SUBST in program else "$" in program) else part for part, program in zip(parts, programs)]
        seg.arithmetic.append(Nested(shown, parts, in_dash.nested))
        seg.raise_floor("unknown")
        self.check_expansions(shown, seg)
        self.nested.extend(command for command in commands if command != in_dash)
        self.new_segment()
        self.i = self.source.doubled(end) + 1

    def close_paren(self) -> None:
        if self.group:
            self.close_group()
            return
        self.end_word()  # it can be the `esac` that closes a case
        top = self.frames[-1] if self.frames else None
        if top == "(":
            if self.arguments_from == len(self.frames):
                self.arguments_from = None
            self.frames.pop()
        elif isinstance(top, Case) and top.in_pattern():
            if top.parenthesis and self.text[self.i + 1:self.i + 2] not in ("", " ", "\t", "\n", ";"):
                raise ParseError("a pattern that bash ends at its parenthesis and zsh does not")
            top.phase = "commands"
        elif self.closer == ")" and top is None:
            self.done = True
            return
        elif self.closer:
            raise ParseError("unbalanced parenthesis")
        self.new_segment()
        self.i += 1

    def group_may_run(self) -> bool:
        """Whether the "(...)" of the word is also read as a command: always, but for the pattern of a case and `cat < (x)`, which is
        an error in every shell. What an expansion or an alias puts in front of it decides whether it is a subshell:
        `eval "$x(cmd)"`, `eval "$x !(cmd)"`, `eval "$x if(cmd); ..."`."""
        top = self.frames[-1] if self.frames else None
        starts_target = self.target is not None and self.group_at == 0
        return not (starts_target or isinstance(top, Case) and top.in_pattern())

    def close_group(self) -> None:
        self.group -= 1
        if self.group:
            self.character()
            return
        text = "".join(self.word[self.group_at:]).translate(RESTORED_BRACE).replace(SQ_DOLLAR, "$").replace(JOINT, "")
        self.word[self.group_at:] = [GROUP]
        self.part = len(self.word)
        self.group_texts.append(text)
        if not self.alternatives and (self.program != "[[" or "#q" in text):  # with an unquoted `|` it is a pattern, and in [[ ]] without #q
            self.nested.extend(glob_code(text))
            self.segs[-1].qualifiers.append(text)
        if self.group_may_run():
            found = self.nested[self.found_before:]
            self.nested += [self.source.as_command(self.group_from, self.i, found, GroupLexer), *self.without_quotes(text)]
        self.segs[-1].raise_floor("unknown")
        self.bare = self.literal = False
        self.i += 1

    def without_quotes(self, group: str) -> list:
        """The text of a group, whose quotes are gone, when it is read as a command too: bash expands what they hold in
        x[('$(cmd)')]=1 and in a=([('$(cmd)')]=1)."""
        return [group] if self.may_assign or "$" in group or "`" in group else []

    # ---- heredocs

    def read_heredocs(self) -> None:
        pending, self.pending = self.pending, []
        for seg, delimiter, strip, quoted in pending:
            start = self.i
            body = self.heredoc_body(delimiter, strip, quoted)
            seg.heredocs.append(body)
            if quoted or not PLAIN_TEXT.search(body):
                seg.bodies.append((start, self.i))
            if not quoted:
                self.check_expansions(body.replace("\\\n", ""), seg)
                seg.expanded_heredocs.append(body)
                self.nested.extend(self.source.inside(body))

    def heredoc_body(self, delimiter: str, strip: bool, quoted: bool) -> str:
        text, lines, joined = self.text, [], None  # joined: the line so far when a line continuation ended the one before
        while self.i < self.n:
            start, end = self.i, self.text.find("\n", self.i, self.n)
            end = self.n if end < 0 else end
            line = text[start:end]
            tabs = len(line) - len(line.lstrip("\t")) if strip else 0
            line = line[tabs:]
            if joined is not None and delimiter in (line, joined + line):
                raise ParseError("a heredoc line that a line continuation joins to the delimiter")
            if line == delimiter:
                self.i = min(end + 1, self.n)
                break
            if self.closer and line.startswith(delimiter) and self.closer in line[len(delimiter):]:
                self.close_early(start + tabs + len(delimiter), delimiter)
                break
            self.i = min(end + 1, self.n)
            lines.append(line)
            continued = not quoted and (len(line) - len(line.rstrip("\\"))) % 2 == 1
            joined = ((joined or "") + line[:-1])[:len(delimiter) + 1] if continued else None
        return "\n".join(lines)

    def close_early(self, end: int, delimiter: str) -> None:
        """`EOF)`: bash ends a heredoc in $(...) there and reads on after the delimiter; zsh waits for a line of its own."""
        after = self.text[end:end + 80].lstrip(" \t")
        if not after.startswith(self.closer) or self.text.find("\n" + delimiter + "\n", end, self.n) >= 0:
            raise ParseError("a heredoc that the shells end at different lines")
        self.i = end

    ACTIONS = {" ": blank, "\t": blank, "\r": blank, "\n": newline, "#": comment, "\\": escape, "'": single_quote,
               '"': double_quote, "$": dollar, "`": backtick, "<": angle, ">": angle, "&": ampersand, "|": pipe,
               ";": semicolon, "(": open_paren, ")": close_paren, "}": close_brace}


class GroupLexer(Lexer):
    """Reads what a glob group holds as commands. The text without quotes of the outermost group holds those of the groups in
    it, so they add none: a reading more at each level would be exponential."""

    def without_quotes(self, group: str) -> list:
        return []


class ArrayLexer(Lexer):
    """Reads the words of an array literal, where no command starts and no word is reserved."""

    def start_command(self) -> None:
        self.at_command = self.may_assign = False
        self.program = ""
