"""crew-guard's option reader: what the options of a program make it do, and what an awk or sed program text does.

Pure functions: no guard state, no files, no environment. The specifications are the "options" block of permissions.json:

  programs  the program names, or `git commit` for a subcommand (args then start after the subcommand)
  short     getopt letters, each with how it takes a value:
              a    no value                    a:   the rest of the word, else the next word, whatever it is (also `--`)
              a::  only the rest of the word   a#   a number, else the next word; the letters after it are read too
              a?   variants of the program disagree: the letters after it are read, and the next word may be its value
              a;   its value is a long option (`-W source=...`), of which the program may know less than this list
  long      names, matched by prefix and in any case, with `=`, `=?` (only after `=`), `#` or `?` as above; `!x` is x and no-x
  effects   "o,output": kind. The kinds: write (the value is a path), exec (the value is a command), code (a file or text of
            code that is not judged here), program (awk or sed program text), keys (what is typed into less), words (shell
            words, whose substitutions run), message (prose), or a class of the guard. The reader itself adds name: a
            word that is most likely a file, but the program text when the words before it move (name_effects)
  operands  the kind of the first operand, the second, ...; the last one repeats. script: a program, unless an option gave one.
            posix_program: such an operand before that option; `sed f -e p` runs f as the script on macOS, and in GNU sed
            when POSIXLY_CORRECT is set
  script_by the options that give the script in every variant of the program
  safe      "+" or "operand": a pattern for values without an effect
  stop      options end at the first operand          first_only  some variants read only the first letter of a word
  end       characters that end a value inside a word, after which more letters follow (less)

Standard library only; Python 3.8+. Reading is linear in the length of the arguments, scanning in that of the text.
"""
from __future__ import annotations

import fnmatch
from typing import NamedTuple, Optional

from guard_lazy import re
from guard_lexer import GROUP, SUBST
from guard_paths import SAFE_VAR_VALUE

WILD = frozenset("*?[($`\x00")  # an option word that holds one of these where a letter or name is read can be any option
KIND = re.compile(r"(.)(::|[:#?;]?)", re.S)
NUMBER = re.compile(r"[-+]?[0-9.,]*")
NOWHERE = -1
PIPE_IN = "| getline"  # the option of an awk exec whose partial value is the end of the command, not its start
MAX_JOINED_WORD = 500  # a word of a program with `end` characters can hold many options; a longer one counts as any option
SET_NAME = re.compile(r"\[([:.=])(.{0,16}?)\1\]")  # inside a glob's [...]: [:punct:], [.-.], [=-=]
FIRST_CHARACTER = re.compile(r"\?|\[[!^]?\]?(?:\[[:.=][^\]]{0,16}\]|[^\]])*\]")  # the part of a glob that matches just one
SETS_WITHOUT_SIGNS = frozenset(("alpha", "lower", "upper", "digit", "alnum", "blank", "space", "xdigit", "word", "cntrl"))
EXPANSION = re.compile(rf"[$`]|{GROUP}|{re.escape(SUBST)}|{re.escape(SAFE_VAR_VALUE)}\.")  # inside [...]: any characters
# The start of a word that can become any text, also none: an expansion, `*`, a glob group, and `~` alone (HOME=-e). After a
# `[` that nothing closes, the expansion may
OPEN_START = re.compile(rf"\*|~[^/]*\Z|[@?+!]?(?:{EXPANSION.pattern})|\[[^\]]*?(?:{EXPANSION.pattern})")
# A word that can be none or several words when the program gets it: any glob (nullglob) and expansion, and `~` alone
MOVES = re.compile(rf"[*?\[]|{EXPANSION.pattern}|\A~[^/]*\Z")
# Most words after the program are files. In a word like this nothing ends a sed command, so it holds one at most (name_effects)
FILE_NAME = re.compile(r"(?:[\w./~*?\[\]-]|\$\w|\$\{\w+\})*")
PLAIN_EXPANSION = re.compile(r"\$(?:\{\w+\}|[0-9]|\w+)")
UNSEEN = "\ufffc"  # stands for the text of an expansion: no command, no delimiter, and part of no name
SED_ADDRESS = re.compile(r"(?:[0-9]+(?:~[0-9]*)?|/[^/]*/[IM]*)?")  # with the characters of FILE_NAME; its `$` is an expansion
PATH_START = re.compile(rf"\Z|[/~{UNSEEN}]|\.\.?/")


class Effect(NamedTuple):
    """index: the word that holds the value, or the option when there is none (in awk and sed text: the offset). The value
    is None when it is not visible. partial: only a piece is visible, because awk joins it to something else (`"rm " x`);
    the whole starts with the value, or ends with it when the option is PIPE_IN. Judge it both alone and with an unknown rest.
    A caller must refuse a kind it has no rule for, never skip it."""
    kind: str
    option: str
    value: Optional[str]
    index: int
    partial: bool = False


class Expanded(str):
    """A word with the value of a variable filled in. The shell may make no word of it, or several (`X=; awk $X '...'`)."""


class Reading(NamedTuple):
    effects: list  # an option the specification lacks has the kind "unknown"
    operands: list  # (index, word)
    end: int  # the index of the `--` that ends the options in every variant; the number of words when none does


class Spec(NamedTuple):
    short: dict
    long: dict
    effects: dict
    operands: list
    safe: dict
    stop: bool
    first_only: bool
    end: str
    script_by: frozenset


def compile_specs(block: dict) -> dict:
    """{program: Spec} for every program of the "options" block. Compile once per process."""
    return {program: compile_spec(raw) for raw in block.values() for program in raw["programs"]}


def compile_spec(raw: dict) -> Spec:
    long = {}
    for entry in raw.get("long", "").split():
        name = entry.lstrip("!").rstrip("=?#")
        long[name] = entry.lstrip("!")[len(name):]
        if entry.startswith("!"):
            long["no-" + name] = ""
    effects = {name: kind for names, kind in raw.get("effects", {}).items() for name in names.split(",")}
    safe = {name: re.compile(pattern) for name, pattern in raw.get("safe", {}).items()}
    return Spec(dict(KIND.findall(raw["short"])), long, effects, raw.get("operands", [""]), safe, raw.get("stop", False),
                raw.get("first_only", False), raw.get("end", ""), frozenset(raw.get("script_by", "").split()))


# ---------------------------------------------------------------- options

def can_match(mark: str, sign: str) -> bool:
    """True when `?` or a glob's `[...]` can match the sign. Any negated set can, as far as this looks, and so can one that
    holds an expansion."""
    if mark == "?" or mark[1] in "!^" or EXPANSION.search(mark):
        return True
    if any(kind != ":" or name not in SETS_WITHOUT_SIGNS for kind, name in SET_NAME.findall(mark)):
        return True
    plain = SET_NAME.sub("", mark[1:-1])
    return sign in (plain[:1], plain[-1:]) or fnmatch.fnmatchcase(sign, f"[]{plain}]")


def can_move(word: str) -> bool:
    """True for a word that can be none or several when the program gets it, which moves all words after it."""
    return isinstance(word, Expanded) or MOVES.search(word) is not None


def first_index(words: list, test) -> int:
    """The index of the first word that passes the test; the number of words when none does."""
    return next((i for i, word in enumerate(words) if test(word)), len(words))


class _Reader:
    """One pass over the words. `doubt` counts the words that may be an option's value in one variant and stand on their own
    in another; a word read that way (`sure` is false) decides nothing about the words after it. `either`: from here on a
    word may be an option or an operand, and counts as both. `lost`: the first word that the shell can turn into some other
    option, or an option whose value it can remove; a `--` after it may be a value."""

    def __init__(self, spec: Spec, args):
        self.spec, self.args, self.at = spec, list(args), 0
        self.effects, self.operands = [], []
        self.signs = "-+" if "+" in spec.short else "-"
        self.end = len(self.args)
        self.lost = first_index(self.args, lambda word: self.can_be_option(word) or word[:1] == "-" and EXPANSION.search(word))
        self.doubt, self.maybe_value, self.known = 0, NOWHERE, {}
        self.ended = self.either = self.all_counted = self.has_script = False
        self.sure = True

    def read(self) -> Reading:
        while self.at < len(self.args):
            index, word = self.at, self.args[self.at]
            self.at += 1
            self.sure = index != self.maybe_value
            option = not self.ended and len(word) > 1 and word[0] in self.signs
            if option and word == "--":
                if not self.sure:  # the value of the option before it, or the end of the options
                    self.either, self.doubt = True, len(self.args)
                elif index < self.lost:  # else the lost word may be an option that takes it
                    self.ended, self.end = True, index
                continue
            if not self.ended:
                self.expand(word, index)
            if not option or self.either:
                self.operand(word, index)
                self.doubt += option
            if option:
                self.option(word, index)
        script = "posix_program" if self.has_script and not self.spec.stop else "program"
        effects = [e._replace(kind=script) if e.kind == "script" else e for e in self.effects]
        return Reading(effects + self.hidden_programs(), self.operands, self.end)

    def can_be_option(self, word: str) -> bool:
        return isinstance(word, Expanded) or OPEN_START.match(word) is not None or bool(self.first_signs(word))

    def first_signs(self, word: str) -> list:
        """The option signs that the `?` or `[...]` at the start of the word can match."""
        first = FIRST_CHARACTER.match(word)
        return [sign for sign in self.signs if can_match(first.group(), sign)] if first else []

    def expand(self, word: str, index: int) -> None:
        """The options that a `?` or a `[...]` at the start of a word can spell (`[-]ni` is `-ni` when a file has that name)
        take effect as well, and are unknown at least. `?*` and `[!.]*` match as much as `*` does: ordinary file globs."""
        signs = self.first_signs(word)
        first = FIRST_CHARACTER.match(word).group() if signs else ""
        rest = word[len(first):]
        if not signs or not rest or rest[0] == "*" and (first == "?" or first[1] in "!^"):
            return
        self.effects.append(Effect("unknown", word, None, index))
        self.sure = False
        for sign in signs:
            self.option(sign + rest, index)

    def hidden_programs(self) -> list:
        """Every word from the first one that can move the others on, also a value or after `--`: each can be the program."""
        if "script" not in self.spec.operands:
            return []
        start = first_index(self.args, can_move)
        # awk takes no option after its program, so a file name behind a program that no word can move is only a file name
        first = self.operands[0][0] if self.operands else start
        settled = self.spec.stop and self.ended and (self.has_script or first < start)
        found = [Effect("name" if FILE_NAME.fullmatch(word) else "program", "", word, i) for i, word in enumerate(self.args[start:], start)]
        return [effect for effect in found if effect.kind == "program" or not settled]

    def option(self, word: str, index: int) -> None:
        if self.spec.end and len(word) > MAX_JOINED_WORD:
            self.any_option(index)
        elif word.startswith("--"):
            self.long(word[2:], index)
        elif word[0] == "+":
            self.letters(word, index)
        else:
            self.letters(word[2:] if self.spec.end and word[1] == "+" else word[1:], index)  # less -+N resets N

    def operand(self, word: str, index: int) -> None:
        nth, last = len(self.operands), len(self.spec.operands) - 1
        self.operands.append((index, word))
        if self.spec.stop and not self.ended:
            self.ended, self.either = nth >= self.doubt, nth < self.doubt
        if "operand" in self.spec.safe and self.spec.safe["operand"].fullmatch(word):
            return
        possible = self.spec.operands[max(0, min(nth - self.doubt, last)):min(nth, last) + 1]
        for kind in dict.fromkeys(possible):
            if kind and not (kind == "script" and self.has_script):
                self.effects.append(Effect(kind, "", word, index))

    def letters(self, text: str, index: int) -> None:
        """A cluster of short options. Every branch moves on or returns, so a word is read once."""
        at, end, valued = 0, len(text), False
        while at < end:
            letter, at = text[at], at + 1
            if letter in WILD:
                return self.any_option(index)
            if letter == "-" and "-" in self.spec.short and text.startswith("-", at):  # less -N--log-file=x
                return self.long(text[at + 1:], index)
            kind = self.spec.short.get(letter)
            if kind is None:
                self.effects.append(Effect("unknown", letter, None, index))
            elif kind == ":":
                if at < end:
                    if at == 1 or not self.spec.first_only:
                        self.gives_script([letter])
                    at = self.attached(letter, text, at, index)
                elif self.spec.first_only and at > 1:
                    self.maybe_takes([letter], index)
                else:
                    self.takes_next([letter], index)
                continue
            elif kind == "::":
                return self.add(letter, text[at:] or None, index)
            elif kind == "#":
                number = NUMBER.match(text, at).end()
                if number == at:
                    self.takes_next([letter], index)
                at = number
                continue
            else:
                takes_rest = kind == "?" and not valued  # once per word: only the first such letter can take all the rest
                self.add(letter, text[at:] or None if takes_rest else None, index)
                valued = valued or takes_rest
            if kind == ";":
                return self.long(text[at:], index) if at < end else self.named_by_next(index)
            if at == end and kind in (None, "?"):
                self.maybe_takes([letter] if kind else [], index)

    def attached(self, name: str, text: str, at: int, index: int) -> int:
        """Record the value that starts at text[at]; return where reading goes on."""
        stop = at
        while self.spec.end and stop < len(text) and text[stop] not in self.spec.end:
            stop += 1
        stop = stop if self.spec.end else len(text)
        self.add(name, text[at:stop], index)
        return stop + 1

    def long(self, text: str, index: int) -> None:
        name, equals, value = text.partition("=")
        if not WILD.isdisjoint(name):
            return self.any_option(index)
        names = self.matching(name.lower())
        kinds = {self.spec.long[n] for n in names}
        if not names:
            self.effects.append(Effect("unknown", "--" + name, None, index))
        if equals:
            self.gives_script(names)
            for found in names:
                rest = self.attached(found, value, 0, index)
            if names and self.spec.end:  # less --prompt=x$-ofile, --window=5ofile
                self.letters(value[NUMBER.match(value).end():] if "#" in kinds else value[rest:], index)
        elif kinds and kinds <= {"=", "#"}:
            self.takes_next(names, index)
        elif not names or kinds & {"=", "#", "?"}:
            self.maybe_takes(names, index)
        else:
            for found in names:
                self.add(found, None, index)

    def matching(self, name: str) -> list:
        """The names an abbreviation can stand for: the exact one, else every one it starts."""
        if name not in self.known:
            self.known[name] = [name] if name in self.spec.long else [n for n in self.spec.long if n.startswith(name)]
        return self.known[name]

    def named_by_next(self, index: int) -> None:
        """`-W source TEXT`: gawk reads the next word as a long option, other variants do not."""
        if self.at < len(self.args):
            name, _, value = self.args[self.at].partition("=")
            after = self.args[self.at + 1] if self.at + 1 < len(self.args) else None
            for found in self.matching(name.lower()):
                self.add(found, value or after, self.at if value else self.at + 1)
        self.maybe_takes([], index)

    def record_next(self, names, index: int) -> bool:
        """Record the next word as the value of the named options; False when there is no next word."""
        there = self.at < len(self.args)
        for name in names:
            self.add(name, self.args[self.at] if there else None, self.at if there else index)
        return there

    def takes_next(self, names, index: int) -> None:
        if self.sure:
            if self.record_next(names, index):
                self.gives_script(names)
                self.at += 1
        else:
            self.maybe_takes(names, index)

    def maybe_takes(self, names, index: int) -> None:
        """The next word is this option's value in one variant and stands on its own in another: it counts as both."""
        if self.record_next(names, index):
            self.maybe_value, self.doubt = self.at, self.doubt + 1

    def any_option(self, index: int) -> None:
        """The word can be any option: every effect counts, and the next word may be its value."""
        self.lost = min(self.lost, index)
        if not self.all_counted:
            for name in self.spec.effects:
                self.add(name, None, index)
            self.all_counted = True
        self.maybe_takes([], index)

    def add(self, name: str, value, index: int) -> None:
        kind = self.spec.effects.get(name)
        if kind is None or value is not None and name in self.spec.safe and self.spec.safe[name].fullmatch(value):
            return
        self.effects.append(Effect(kind, name, value, index))

    def gives_script(self, names) -> None:
        """The named options took their value in every variant. If the script comes from one, the first operand is a file."""
        self.has_script = self.has_script or self.sure and len(names) == 1 and names[0] in self.spec.script_by


def read_options(spec: Spec, args) -> Reading:
    """What `args` (the words after the program, or after git's subcommand) make the program do. O(total length)."""
    return _Reader(spec, args).read()


def program_texts(reading: Reading) -> list:
    """The awk or sed texts to scan: those given by options joined by newlines, as the programs join them (`sed -e 'a\\'
    -e 'text'`), and each operand that can be the program. A program with a None value is not visible and not listed."""
    given = [e.value for e in reading.effects if e.kind == "program" and e.option and e.value is not None]
    operands = [e.value for e in reading.effects if e.kind == "program" and not e.option]
    return list(dict.fromkeys(["\n".join(given)] * bool(given) + operands))


# ---------------------------------------------------------------- regular expressions inside awk and sed text

SED_BRACKET = re.compile(r"\[\^?\]?(?:\[([:.=]).{0,40}?\1\]|[^\]\n])*\]")  # bounded: [[:[[:[[:... stays linear
AWK_BRACKET = re.compile(r"\[\^?\]?(?:\[:[a-z]*:\]|\\.|[^\]\\\n])*\]")


class _Text:
    """A program text with the places from which no regular expression or bracket ends before the line does, so that a
    failed search is never repeated. bracket None: a variant for which a delimiter inside [...] ends the expression.
    label: what a sed variant reads as a label. contested: another variant reads this text differently."""

    def __init__(self, text: str, bracket, label=None):
        self.text, self.bracket, self.label = text, bracket, label
        self.no_end = self.no_bracket = 0
        self.contested = False

    def part_end(self, at: int, delimiter: str, bracket=None) -> int:
        """Index of the delimiter that ends the part starting at `at`, or NOWHERE when the line or the text ends first."""
        if at < self.no_end:
            return NOWHERE
        text = self.text
        while at < len(text) and text[at] != "\n":
            if text[at] == delimiter:
                return at
            found = bracket.match(text, at) if bracket and text[at] == "[" and at >= self.no_bracket else None
            if found:
                self.contested = self.contested or delimiter in found.group()
                at = found.end()
                continue
            if bracket and text[at] == "[" and at >= self.no_bracket:
                self.no_bracket = self.line_end(at)
            at += 2 if text[at] == "\\" else 1
        self.no_end = at
        return NOWHERE

    def line_end(self, at: int) -> int:
        end = self.text.find("\n", at)
        return len(self.text) if end < 0 else end


# ---------------------------------------------------------------- sed

SED_GAP = re.compile(r"[\s;{}!,0-9$~+]*")  # between commands, and every address that is not a regular expression
SED_FLAGS = re.compile(r"[ \tgpimIMe0-9]*")
SED_FLAGS_END = re.compile(rf"[\s;}}#w{UNSEEN}]|\Z")
SED_INPUT_LINE = re.compile(r"[ \t]*(?:\\[ \t]*\n)?")  # `a\` newline text, or `a text`
SED_TEXT = re.compile(r"(?:\\[\s\S]|[^\\\n])*")  # a line, and the next one after a backslash
SED_LABEL = re.compile(r"[ \t]*[^\s;}]*")
SED_LABEL_LINE = re.compile(r"[^\n]*")  # BSD sed (macOS): `;` and `}` are part of the label
SED_FILES = {"r": "read", "R": "read", "w": "write", "W": "write"}


def sed_effects(script: str) -> list:
    """The commands a sed script runs (exec: its `e` command, or for s///e, which runs the line, the replacement) and the files
    it reads and writes. Every reading of a delimiter inside [...] and of the end of a label counts; one that no sed accepts
    does not. O(len(script))."""
    source = _Text(script, SED_BRACKET, SED_LABEL)
    found = _sed_scan(source)
    if source.contested:
        for bracket, label in ((None, SED_LABEL), (SED_BRACKET, SED_LABEL_LINE), (None, SED_LABEL_LINE)):
            found += _sed_scan(_Text(script, bracket, label))
    return list(dict.fromkeys(found))


def _sed_scan(source: _Text) -> list:
    text, found, at = source.text, [], 0
    while True:
        at = SED_GAP.match(text, at).end()
        if at >= len(text):
            return found
        command, start, at = text[at], at, at + 1
        if command in "/\\":  # an address: /re/ or \cREc
            delimiter, at = ("/", at) if command == "/" else (text[at:at + 1], at + 1)
            close = source.part_end(at, delimiter, source.bracket)
            at = source.line_end(at) if close < 0 else close + 1  # its flags I and M are read as commands without an effect
        elif command in "sy" and at < len(text):
            at, good = _sed_parts(source, command, start, found)
            if not good and source.bracket is None:
                return []
        elif command in "aice":
            body = SED_INPUT_LINE.match(text, at).end()
            at = SED_TEXT.match(text, body).end()
            if command == "e":
                value = text[body:at]
                found.append(Effect("exec", "e", None if "\\" in value or not value.strip() else value, start))
        elif command in SED_FILES or command == "#":
            end = source.line_end(at)
            if command != "#":
                found.append(Effect(SED_FILES[command], command, text[at:end].strip(), start))
            at = end
        elif command in ":btTv":
            at = source.label.match(text, at).end()
            source.contested = source.contested or at < len(text) and text[at] != "\n"


def _sed_parts(source: _Text, command: str, start: int, found: list) -> tuple:
    """Read s/regex/text/flags or y/abc/xyz/. Returns (where the next command starts, whether a sed would accept it)."""
    text, delimiter = source.text, source.text[start + 1]
    middle = source.part_end(start + 2, delimiter, source.bracket if command == "s" else None)
    close = NOWHERE if middle < 0 else source.part_end(middle + 1, delimiter)
    if close < 0:
        return source.line_end(max(middle, start) + 1), False
    if command == "y":
        return close + 1, True
    flags = SED_FLAGS.match(text, close + 1)
    at = flags.end()
    if "e" in flags.group():
        command = text[middle + 1:close].replace("\\" + delimiter, delimiter)  # the input line around it is not visible
        found.append(Effect("exec", "s///e", None if re.search(r"[\\&]", command) or not command.strip() else command, start, True))
    if text.startswith("w", at):
        end = source.line_end(at)
        found.append(Effect("write", "s///w", text[at + 1:end].strip(), start))
        return end, True
    return at, SED_FLAGS_END.match(text, at) is not None


def name_effects(word: str) -> tuple:
    """(effects, sure) of a word like FILE_NAME that sed may get as its script: those of its first command, if a sed accepts it.
    sure: it does not read as a file name, because the command is an `s`, stands after a line number (`1e`), alone (`e`), or
    before a path or an expansion (`e/tmp/x`). `error.log` is not sure: it would run `rror.log`. O(len(word))."""
    text = PLAIN_EXPANSION.sub(UNSEEN, word)
    start = SED_ADDRESS.match(text).end()
    if text[start:start + 1] != "s":
        sure = text[:1].isdigit() or PATH_START.match(text, start + 1) is not None
        return [effect for effect in sed_effects(text) if effect.index == start], sure
    effects = []
    for bracket in (SED_BRACKET, None):
        found = []
        if len(text) > start + 1 and _sed_parts(_Text(text, bracket), "s", start, found)[1]:
            effects += found
    return list(dict.fromkeys(effects)), True


# ---------------------------------------------------------------- awk

AWK_TOKEN = re.compile(r"""(?P<gap>(?:[ \t\r\f\v]|\\\r?\n|\#[^\n]*)+)
    |(?P<string>"(?:\\[\s\S]|[^"\\\n])*")
    |(?P<number>0[xX][0-9a-fA-F]+|(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?)
    |(?P<name>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<sign>>>|\|\||\|&|&&|[<>=!]=|\+\+|--|[\s\S])""", re.X)
AWK_AFTER_KEYWORD = frozenset("print printf return exit else do in case delete".split())  # what follows starts an expression
AWK_VARIANTS_DISAGREE = frozenset(("length", "++", "--"))  # before a `/`: a regular expression for mawk, a division for others
AWK_CONTINUES = frozenset(", && || ? :".split())  # a newline after one of these does not end the statement
AWK_VALUE_ENDS = frozenset(("", ")", ";", "}", "\n"))  # what follows a value that nothing is joined to
AWK_VALUE_STARTS = AWK_AFTER_KEYWORD | frozenset(("", "(", "{", "}", ";", "\n", ",", "=", "&&", "||", "?", ":"))  # and precedes one
AWK_ENVIRONMENT = frozenset(("ENVIRON", "SYMTAB"))
AWK_ESCAPE = re.compile(r"\\([\s\S])")
AWK_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "n": "\n", "t": "\t", "\n": ""}


class _Token(NamedTuple):
    kind: str  # string, number, name, regex, or sign
    text: str
    at: int


def awk_effects(program: str) -> list:
    """What an awk program does besides printing: exec (system(), a pipe either way, `@name(`), write (print > file), read
    (getline < file), code (@load, @include), secret (ENVIRON). awk variants read a few texts differently; every reading
    counts. O(len(program))."""
    return list(dict.fromkeys(effect for tokens in _awk_readings(program) for effect in _awk_scan(tokens)))


def awk_name_effects(word: str) -> tuple:
    """(effects, sure) of a word like FILE_NAME that awk may get as its program: a bare `system` runs $0 on macOS, also in
    `system-1` and `/var/log/system`. A word with a `.` outside a number and a regular expression (`system.log`) is no awk
    program; the word that moves the others on makes the command unknown already. O(len(word))."""
    readings = [tokens for tokens in _awk_readings(word) if not any(token.text == "." for token in tokens)]
    return [effect for tokens in readings for effect in _awk_scan(tokens)], True


def _awk_readings(program: str) -> list:
    """The tokens of the program, once for each way in which awk variants read it."""
    source = _Text(program, AWK_BRACKET)
    readings = [_awk_tokens(source, False)]
    if source.contested:
        readings += [_awk_tokens(_Text(program, bracket), slash_is_regex)
                     for bracket, slash_is_regex in ((AWK_BRACKET, True), (None, False), (None, True))]
    return readings


def _awk_tokens(source: _Text, slash_is_regex: bool) -> list:
    """The tokens. A `/` divides after an operand, except after the `)` of an `if (...)`, and starts a regular expression
    everywhere else; after AWK_VARIANTS_DISAGREE it is what slash_is_regex says."""
    text, tokens, at = source.text, [], 0
    controls, after_control, last = [], False, None  # per open parenthesis: whether it belongs to if, while or for
    while at < len(text):
        if text[at] == "/" and _starts_regex(source, last, after_control, slash_is_regex):
            close = source.part_end(at + 1, "/", source.bracket)
            if close >= 0:
                last = _Token("regex", text[at:close + 1], at)
                tokens.append(last)
                at, after_control = close + 1, False
                continue
        found = AWK_TOKEN.match(text, at)
        if found.lastgroup != "gap":
            token = _Token(found.lastgroup, found.group(), at)
            if token.text == "(":
                controls.append(last is not None and last.kind == "name" and last.text in ("if", "while", "for"))
            after_control = token.text == ")" and bool(controls) and controls.pop()
            tokens.append(token)
            last = token
        at = found.end()
    return tokens


def _starts_regex(source: _Text, last, after_control: bool, slash_is_regex: bool) -> bool:
    if last is None or after_control:
        return True
    if last.text in AWK_VARIANTS_DISAGREE:
        source.contested = True
        return slash_is_regex
    if last.kind == "name":
        return last.text in AWK_AFTER_KEYWORD
    return last.kind == "sign" and last.text not in ")]"


def _awk_scan(tokens: list) -> list:
    found, depth, printing, reading = [], 0, NOWHERE, NOWHERE  # the depth a print or a getline started at
    before = ""  # the last token that is not a newline: blank lines and comments do not end a statement that goes on

    def add(kind: str, option: str, offset: int, at: int, step: int = 1) -> None:
        value, partial = _literal(tokens, at, step)
        found.append(Effect(kind, option, value, offset, partial))

    for i, token in enumerate(tokens):
        text = token.text if token.kind in ("name", "sign") else ""
        after = _text_at(tokens, i + 1)
        if text in ("(", "["):
            depth += 1
        elif text in (")", "]"):
            depth -= 1
        elif text in ("{", "}"):
            depth, printing, reading = 0, NOWHERE, NOWHERE
        elif text == ";" or text == "\n" and depth <= max(printing, 0) and before not in AWK_CONTINUES:
            printing = reading = NOWHERE
        elif text in ("print", "printf"):
            printing = depth
        elif text == "getline":
            reading = depth
        elif text == "system" and after == "(":
            add("exec", text, token.at, i + 2)
        elif text == "system":
            found.append(Effect("exec", text, None, token.at))  # the awk of macOS runs $0
        elif text in ("|", "|&") and after != "getline":
            add("exec", text, token.at, i + 1)
        elif text in ("|", "|&"):
            add("exec", PIPE_IN, token.at, i - 1, -1)
            if i > 1 and tokens[i - 1].kind == tokens[i - 2].kind == "string":  # `"a" "b" | getline` runs "ab" or "b"
                found.append(Effect("exec", PIPE_IN, _unquote(tokens[i - 1]), token.at))
        elif text in (">", ">>") and printing == depth:
            add("write", text, token.at, i + 1)
        elif text == "<" and reading == depth:
            add("read", text, token.at, i + 1)
        elif text == "@" and after in ("include", "load"):
            add("code", text + after, token.at, i + 2)
        elif text == "@" and after != "namespace" and i + 1 < len(tokens) and tokens[i + 1].kind == "name":
            found.append(Effect("exec", text, None, token.at))
        elif text in AWK_ENVIRONMENT:
            found.append(Effect("secret", text, None, token.at))
        if text != "\n":
            before = token.text
    return found


def _text_at(tokens: list, at: int) -> str:
    return tokens[at].text if 0 <= at < len(tokens) else ""


def _literal(tokens: list, at: int, step: int) -> tuple:
    """(value, partial) of the string literals from tokens[at] on in the direction of step, in parentheses or not. The value
    is None when there is none, or one holds an escape that awk variants decode differently."""
    opening, closing = "()"[::step]
    parts, opened = [], 0
    while _text_at(tokens, at) == opening:
        at, opened = at + step, opened + 1
    while 0 <= at < len(tokens) and tokens[at].kind == "string":
        parts.append(_unquote(tokens[at]))
        at += step
    while opened and _text_at(tokens, at) == closing:
        at, opened = at + step, opened - 1
    if not parts or None in parts:
        return None, False
    ends = AWK_VALUE_ENDS if step > 0 else AWK_VALUE_STARTS
    return "".join(parts[::step]), opened > 0 or _text_at(tokens, at) not in ends


def _unquote(token: _Token):
    body = token.text[1:-1]
    if any(ch not in AWK_ESCAPES for ch in AWK_ESCAPE.findall(body)):
        return None
    return AWK_ESCAPE.sub(lambda found: AWK_ESCAPES[found.group(1)], body)
