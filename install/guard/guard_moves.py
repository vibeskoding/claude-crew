"""What the commands that move, copy, or list files do with their words, for crew-guard: read_moves() says which words leave
their place (mv, rename, trash, rsync --delete, ...) and which land in a folder, listed() what `find`, `fd`, `ls`, or
`echo` prints for xargs, `while read`, or `$(...)`, and carried() turns both into paths.

One model for every path, whether it is taken, lands somewhere, or is the start of a search: a word is what is written, with
what its variables hold, and with each value that the command lists in the place of a placeholder (`{}`, `{//}`, the string
of xargs -I, or a substitution). Which lister feeds which mover is not followed: every value counts for every placeholder. A
word that stays unknown is left as it is, so `mv "$f" out` keeps its class.

Pure functions; no disk and no environment. Standard library only; Python 3.8+.
"""
from __future__ import annotations

import collections
import itertools
import os
import posixpath
from typing import NamedTuple

from guard_lazy import re
from guard_lexer import SQ_DOLLAR, SUBST, ParseError, expand_braces
from guard_options import WILD, can_move, compile_spec, read_options
from guard_paths import CREW, GLOB, ORDINARY, UNKNOWN, WORD, fnmatch_pattern, glob_matches, glob_text, held_ways, is_unknown_variable, known_places, link_source, matches_part, names_runtime, picks_out

HOLE = "{}"
FOLDER_HOLE = "{//}"
ANY_FOLDER = "{+//}"  # the mark of handed_words() for `xargs dirname`: the folder of every value, also of a PlainFile, fills any word
PIPED_FOLDER = "{|//}"  # the mark for `dirname "$f" | xargs mv`: what a `dirname` prints may fill any word
FED_FOLDER = "{<//}"  # the mark for `xargs -I% sh -c 'mv "$(dirname %)" z'` and `mv "${1%/*}" z`: the folder of every value, for FOLDER_SUBST
FOLDER_SUBST = "\x00folder\x00"  # SUBST for a substitution with a `dirname` in it, or a `${f%/*}`: a PrintedFolder may fill it
PIPED_DIRNAME = re.compile(r"(?<!\$\()(?<!`)\bdirname\b")  # one that is not the program of a substitution
CUTS_NAME = re.compile(r"%/\*\}")  # `${f%/*}` is the folder of $f
HOLE_FORM = r"\{(?P<nth>-?[0-9]+|\+)?(?P<part>//|/\.|[/.])?\}"  # find, xargs, fd, and parallel: {} {/} {//} {.} {/.} {1} {-1}
HOLE_SHAPE = re.compile(HOLE_FORM)
HOLE_PARTS = {None: lambda value: value, "//": lambda value: folder_of(value), "/": lambda value: posixpath.basename(posixpath.normpath(value) if ".." in value else value.rstrip("/")),
              ".": lambda value: posixpath.splitext(value)[0], "/.": lambda value: posixpath.splitext(posixpath.basename(value))[0]}
MAX_HOLE_NAMES = 32          # replacement strings of xargs -I in one command
MAX_FILLED_CHARS = 1 << 20   # of all paths with their variables and placeholders filled in
PATH_COST = 64               # of working out one more folder, or one more path, in characters of MAX_FILLED_CHARS
MAX_FOLDERS = 16             # that one program may run in before each path costs PATH_COST in each of them
MAX_OPTION_WORDS = 10_000    # read once more for a second xargs or parallel in one segment
MAX_PARALLELS = 8            # words `parallel` in one segment whose options are read
MAX_CHOICES = 4096          # of values for the placeholders of one word before names that make no difference count as one
MAX_GLOB_CHARS = 256         # a longer -name or fd pattern counts as one for any name
GLOB_PARTS = re.compile(r"\[!?\]?[^\]]*\]|.", re.S)  # what matches one character, and `*`
MADE_UP = "0123456789abcdef-"  # the characters of a session id and of a hash: what `*` stands for in the name of a runtime file
PLAIN_FILE = "ordinary-name"  # stands for any file or folder whose name is no part of the path of a runtime folder
# Stands for a path that takes too much work to fill in: it counts as the runtime folder, so a limit never lets a move through
UNSETTLED = f"~/.claude/{CREW}"
UNREAD_WORDS = [UNSETTLED, posixpath.dirname(UNSETTLED)]  # for the words of a program that are not read: what goes away, or lands in a folder

FIND_ENDS = (";", "+")  # the end of the command in `find -exec mv x y ';'`
FINDS, FDS = ("find", "gfind"), ("fd", "fdfind")
FD_EXEC = re.compile(r"(-[HIusigFaL0lpq1]*[xX]|--exec(?:-batch)?)(?:=?(.+))?", re.S)  # -x, -Hx, -xmv, --exec=mv
FIND_ACTION = re.compile(r"-(?:exec|ok)(?:dir)?|-f?print(?:0|f)?|-f?ls|-delete|-quit")
FIND_OPERATORS = frozenset({"!", "-not", "-o", "-or", ","})  # with one of these a -name test need not hold for what is moved
OTHER_FOLDER = re.compile(r"(?:-(?!-)\w*?[CD]|--(?:c|ch\w*|working-directory|wd)(?=[=]|\Z))=?(.*)", re.S)  # env -C, sudo -D, git -C
OWN_FORMAT = re.compile(r"-f?printf|--format")  # find and fd print a form of the path that the words choose
PRINTS_FOLDER = re.compile(r"%[-+ #0-9.]*[hH]|\{//\}")  # `-printf '%h\n'`, once every PATH_AGAIN is taken out
POSITIONAL = re.compile(r"\$(?:[0-9@*]|\{[0-9]+\}|\{[@*]\})")
PATH_AGAIN = re.compile(r"(?:%h/%f|%H/%P|\{//\}/\{/\})(?=\s|\\[0abefnrtv]|\Z)")
EXEC_DIR = re.compile(r"-(?:exec|ok)dir")
PIECES = re.compile(r"(?:\s|\\[0abefnrtv])+")  # `printf 'a\nb'`
PRINTERS = frozenset({"echo", "printf", "print", "realpath", "readlink"})
PART_PRINTERS = {"dirname": "//", "basename": "/"}  # as the parts of HOLE_PARTS
LISTERS = PRINTERS | {"ls", "gls", "pwd", *PART_PRINTERS, *FINDS, *FDS}
LAUNCHERS = frozenset({"xargs", "parallel"})
PARALLEL_VARIABLES = ("PARALLEL", "PARALLEL_HOME")  # parallel takes options from the first, and from a file in the second
PARALLEL_SETTERS = tuple(f"{name}=" for name in PARALLEL_VARIABLES)
STARTED_PART = re.compile(r"\b(dirname|basename)\b")
# Where another command may start in the text of a script: also in `$(...)` and `...`, unless that is only the dirname or basename
NEXT_COMMAND = re.compile(r"[;&|<>\n]|\((?!\s*(?:dir|base)name\b)|`(?=\s*[a-z])(?!\s*(?:dir|base)name\b)")
# How a script may give what one of its commands prints, or a text that holds it, to another one: a pipe, a file, a
# substitution of more than the dirname or basename, or a program that runs its words
PASSES_TEXT = re.compile(r"(?<!\|)\|(?!\|)|<|>(?!&|\s*/dev/null\b)|\((?!\s*(?:dir|base)name\b)|`(?=\s*[a-z])(?!\s*(?:dir|base)name\b)|\b(?:eval|trap|coproc|\w*sh|su|env|g?find|fd|fdfind|xargs|parallel|watch)\b")
BEFORE_PROGRAM = re.compile(r"[{!]|then|do|else|elif|if|while|until|time|exec|command|sudo|env|nice|nohup|\w+=[\w./:,@%+-]*")  # and no option: its value may look like the program
SILENT = frozenset({"mv", "gmv", "cp", "gcp", "ln", "gln", "mkdir"})
SILENT_OPTION = re.compile(r"-[abdflnprstuxHLPRTZ]+|--(?:archive|(?:backup|update)(?:=\w+)?|force|link|no-clobber|no-dereference|no-target-directory|parents|recursive|symbolic|target-directory(?:=.*)?)?", re.S)  # not -v or -i
PART_CALL = re.compile(rf"(?:[${SQ_DOLLAR}]\(|`)\s*(dir|base)name\b([^)`]*)[)`]?")
MAY_BE_OPTION = ("$", SQ_DOLLAR, "`", "*", "?", "[", "{")  # how a word starts that the shell, or a second one, may turn into an option
QUOTES = "\"'\\"
# Programs that take what a here-string or heredoc gives them as words (`done` ends a `while read` loop), and with those the
# ones that print it again
TAKES_INPUT = LAUNCHERS | {"while", "until", "read", "done"}
PASSES_INPUT = TAKES_INPUT | {"cat", "sort", "uniq", "grep", "head", "tail", "tr"}
HERE = re.compile(r"(?:[^/@:]*@)?(?:(?:ip6-)?localhost|127(?:\.\d+){1,3}|\[::1\]|%s(?:\.[\w.-]+)?):(?!:)"
                  % re.escape(os.uname().nodename if hasattr(os, "uname") else "localhost"), re.I)  # rsync over ssh to this machine

# Kinds: target (the folder that things go into), swap and backup (what is at the target goes away), whole (the target itself,
# not a place in it), empties and takes (rsync deletes at the target, or at the source), copies (nothing is taken), hole (the
# replacement string), count (how many words to append). Letters and names that are not here have no value, or one that may
# as well be a file.
COPY_OPTIONS = compile_spec({"short": "abdfilnprsuvxDFHLPRTZt:S:", "long": "backup exchange force no-target-directory suffix= strip-trailing-slashes target-directory= update verbose",
                             "effects": {"t,target-directory": "target", "exchange": "swap", "b,backup,S,suffix": "backup", "T,no-target-directory": "whole"}})
RSYNC_OPTIONS = compile_spec({"short": "ahilnprtuvzACDEHLOPRSWXqxe:f:B:T:M:@:", "long": "remove-source-files delete delete-before delete-during delete-delay delete-after "
                              "delete-excluded delete-missing-args del exclude= include= filter= rsh= files-from= exclude-from= include-from=",
                              "effects": {"del,delete,delete-before,delete-during,delete-delay,delete-after,delete-excluded,delete-missing-args": "empties", "remove-source-files": "takes"}})
PLAIN_OPTIONS = compile_spec({"short": "", "effects": {}})
ZMV_OPTIONS = compile_spec({"short": "finqQsvwWMCLo:p:P:", "effects": {"C,L": "copies"}})
MMV_OPTIONS = compile_spec({"short": "mxrcoalshdpgtvn", "effects": {"c,o,a,l,s": "copies"}})
XARGS_OPTIONS = compile_spec({"short": "0oprtxI:J:R:S:n:P:d:E:L:s:a:j:i::l::e::", "long": "replace? arg-file= delimiter= eof? max-args= max-lines? max-chars= max-procs= jobs= "
                              "interactive no-run-if-empty null verbose exit", "effects": {"I,J,i,replace": "hole", "n,L,l,max-args,max-lines": "count"}, "stop": True})
# The options of parallel that leave its placeholders, its splitting of the input, and its folder as they are. `-i` and
# --replace are not among them: the next word may be their value.
PARALLEL_OPTIONS = compile_spec({"short": "0kgqrtuvmXj:P:a:n:N:I:L:s:", "long": "null keep-order group quote no-run-if-empty verbose ungroup jobs= max-procs= procs= arg-file= max-args= max-replace-args= "
                                 "dry-run dryrun bar eta progress halt= halt-on-error= joblog= resume resume-failed results= retries= delay= timeout= nice= load= memfree= noswap shuf silent line-buffer "
                                 "linebuffer lb tag tagstring= tmpdir= compress env= link xapply will-cite no-notice gnu tty max-chars="})
COLSEP = re.compile(r"(?:-(?!-)\w*?C|--colsep(?:=|\Z))(.*)", re.S)  # the option of parallel that cuts a line into {1}, {2}, ...
SEPARATOR = re.compile(r"\\[tn]|[\s,:;=@%&#!<>]", re.A)  # its value is a regular expression: a sign that only stands for itself, and that no `~` hides
SEPARATES = re.compile(r"(?:-[0kgqrtuvmX]*(?:C|(?P<d>d))|--(?:colsep|(?P<delimiter>delimiter))(?:=|\Z))(?P<value>.*)", re.S)  # an option of parallel for a separator
DELIMITER = re.compile(r"\\n|\n")  # the value of -d that is the default
OWN_STRING = re.compile(r"-[0kgqrtuvmX]*I")  # parallel -I
NEGATIVE = re.compile(r"-[0-9.]+%?")  # `parallel -j -1`: one job less than there are cores
MORE_WORDS = re.compile(r"[*?\[]|\$\{?@")  # a glob, `$@`, `${list[@]}`
FD_OPTIONS = compile_spec({"short": "HIusigFaL0lpq1hVd:t:e:E:S:o:c:j:", "long": "hidden no-ignore unrestricted glob regex fixed-strings full-path absolute-path follow case-sensitive ignore-case "
                           "max-depth= exact-depth= min-depth= type= extension= exclude= size= owner= color= threads= search-path= base-directory= path-separator= changed-within= changed-before= "
                           "max-results= batch-size= and= format=",
                           "effects": {"H,u,hidden,unrestricted": "hidden", "g,glob": "glob", "p,full-path": "anywhere", "d,max-depth,exact-depth": "depth", "e,extension": "extension",
                                       "search-path": "start", "base-directory": "folder"}})
RENAME_CODE = re.compile(r"(?:s|y|tr)([^\w\s])")  # how the first word of `rename 's/a/b/' *` starts
FD_PLAIN = re.compile(r"(\^?)((?:[\w-]|\\?\.)*)(\$?)")  # a regular expression that is a plain name
ZSH_ONLY = re.compile(r"[|<>^#;\\]|(?<!^)~")  # a sign that makes a part of a zmv or mmv pattern more than an ordinary glob


class Move(NamedTuple):
    """What one program does with its words."""
    taken: tuple      # what is not in its place afterwards
    landed: tuple     # what turns up under its own name in each of the targets
    targets: tuple    # the folders or names things go to; empty when the words do not show them
    is_swap: bool     # what had the name of a landed word at the target goes away
    folders: tuple    # the folders that programs in front of it may change to


class PlainFile(str):
    """The path of a file that a search may find in a folder, whatever its name. A type, because a user can type any text."""


class PrintedFolder(str):
    """What a `$(dirname ...)` prints. It fills only the words that hold one (FOLDER_SUBST): in
    `mv "$1" "$(dirname "$1")/new"` the folder of `$1` is not what moves, and in `mv "$(dirname "$1")" z` it is."""


def printed_part(part: str, text: str) -> str:
    """What `dirname` or `basename` (`part` of HOLE_PARTS) prints of a path. O(len(text))."""
    return HOLE_PARTS[part](text) if part == "/" else PrintedFolder(folder_of(text))


def folder_of(path: str) -> str:
    """The folder that holds a path. For `a/..`, which stands for the `.` that `dirname a` prints, that is `.` again; the `.`
    of `pwd` is the whole path of the folder. The name stays in the text, because `xargs -I%` may still fill it: `%/..`.
    O(len(path))."""
    is_here = path != "." and path[:1] not in ("~", "$", SUBST[0]) and posixpath.normpath(path) == "."
    return path if is_here else f"{path}/.."


class Separator(str):
    """The mark of handed_words() for a `parallel --colsep`: each value also counts as the parts between this character."""


class Search(NamedTuple):
    """What a find or fd prints: everything from its starts down that passes all the tests."""
    starts: tuple
    tests: tuple        # each a tuple of globs, one of which must match the name
    first: int          # 0: a start itself counts (find), 1: only what is below it (fd)
    depth: float        # so far below a start
    sees_hidden: bool   # also what is in a dot folder


# ---------------------------------------------------------------- what moves

def program_name(word: str) -> str:
    return word.rpartition("/")[2].lower()


def read_moves(words) -> list:
    """The Moves in one segment, also behind wrappers, in each `find -exec` or `fd -x`, and in front of the `:::` of parallel.
    A placeholder is added where xargs, fd, or parallel appends what it reads. What a parallel that is_plain_parallel() does
    not know starts gets UNREAD_WORDS, also through another program: `parallel --plus xargs mv`. What stands in front of a
    find or fd (`env -C DIR`, parallel) counts for each of its commands. O(length of the words)."""
    names = [program_name(word) for word in words]
    has_fd, has_parallel = not set(FDS).isdisjoint(names), "parallel" in names
    plain = without_separator(words) if has_parallel else words
    is_plain = not has_parallel or is_plain_parallel(plain) and is_plain_parallel(split_words(plain))
    if has_fd or has_parallel:  # parallel hands its words to a shell as one text: 'mv {} z' is three words
        parts = split_words(words) if has_parallel else [part for word in words for part in attached_program(word)]
        words, names = parts, names if len(parts) == len(words) else [program_name(word) for word in parts]
    search_at = next((at for at, name in enumerate(names) if name in FINDS or name in FDS), len(names))
    ends = [at for at, word in enumerate(words) if word in FIND_ENDS and at > search_at]  # `env -u ';' find` has one before
    if MOVER_NAMES.isdisjoint(names):
        return []
    parallel_at = names.index("parallel") if has_parallel else len(words)
    unread_from = len(words) if is_plain else parallel_at
    # in front of the last find or fd before the first end: an earlier one may be the value of an option (`env -u find -C DIR find`)
    last_find = max((at for at in range(ends[0]) if names[at] in FINDS or names[at] in FDS), default=0) if ends else 0
    shared = folder_changes(words[:last_find])[:MAX_FOLDERS + 1]
    found = []
    for start, end in zip([0, *(at + 1 for at in ends)], [*ends, len(words)]):
        first = {}
        enclosing, around = ["parallel"] if parallel_at < start else [], shared if start else ()
        for at in range(start, end):
            prog = f"{names[at]} {names[at + 1]}" if names[at] in ("gio", "kioclient") and at + 1 < end else names[at]
            if prog in MOVERS:
                first.setdefault(prog, at)
        for prog, at in first.items():
            (spec, read), folders = MOVERS[prog], tuple(dict.fromkeys(around + folder_changes(words[start:at])))
            is_read = at < unread_from and len(around) <= MAX_FOLDERS  # so that no long list is copied for each command
            before = [*enclosing, *words[start:at]], [*enclosing, *names[start:at]]
            for args in with_fed_words(*before, words[at + 1 + prog.count(" "):end], has_fd) if is_read else [UNREAD_WORDS]:
                taken, landed, targets, is_swap = read(read_options(spec, args))
                found.append(Move(tuple(taken), tuple(landed), tuple(targets), is_swap, folders))
    return found


def without_separator(words):
    """The words of a `parallel` without its option for a plain separator, when nothing in its segment can change what that
    does: no word in front, no other parallel, no -I. Any other such option stays, and is no plain one. O(length of the words)."""
    at = next((i for i, word in enumerate(words) if i and SEPARATES.match(word)), 0)
    if not at or list(map(program_name, split_words(words))).count("parallel") != 1 or program_name(words[0]) != "parallel" or plain_command(words[:at], 1) != at:
        return words
    option = SEPARATES.match(words[at])
    end = at + 1 if option["value"] or "=" in words[at] else at + 2
    value, rest = option["value"] if end == at + 1 else "".join(words[at + 1:end]), words[:at] + words[end:]
    is_plain = (DELIMITER if option["d"] or option["delimiter"] else SEPARATOR).fullmatch(value) and not any(map(can_move, words[at:end]))
    return rest if is_plain and not any(map(OWN_STRING.match, rest[1:plain_command(rest, 1)])) else words


def mixes_separators(segments) -> bool:
    """True when a `parallel --colsep` that moves something is not the only parallel of the command: another one may print
    or cut the values in its own way. O(length of the segments)."""
    names = {words: set(map(program_name, split_words(words))) for words in segments}
    return sum("parallel" in found for found in names.values()) > 1 and any(
        not MOVER_NAMES.isdisjoint(found) and "parallel" in found and without_separator(words) is not words for words, found in names.items())


def split_words(words) -> list:
    """The words that a shell makes of the text that parallel hands to it. Quotes in it are not read. O(length of the words)."""
    return [part for word in words for part in word.split()]


def attached_program(word: str) -> tuple:
    """`-xmv` as `-x mv`: fd reads both alike."""
    option = FD_EXEC.fullmatch(word) if word.startswith("-") else None
    return (option.group(1), option.group(2)) if option and option.group(2) else (word,)


def with_fed_words(before, names, args, has_fd: bool) -> list:
    """The words of a program as its launcher may complete them, one list for each way to read it. xargs and parallel put what
    they read in the place of the replacement string, and append it when the words do not have the string, or when a later
    option makes xargs forget it. They may append more than one word: the first may be what moves, the last where it goes."""
    launcher = max((at for at, name in enumerate(names) if name in LAUNCHERS), default=None)
    if launcher is not None:
        args = args[:next((i for i, word in enumerate(args) if word.startswith(":::")), len(args))]
        effects = read_options(XARGS_OPTIONS, before[launcher + 1:]).effects
        strings = replacement_strings(effects)
        if "parallel" in names:  # it fills in its code also for an xargs or find that it starts
            if any(word.startswith("-") and "{=" in word for word in args):
                return [UNREAD_WORDS]
            args = without_code(args)
        is_placed = len(strings) <= MAX_HOLE_NAMES and any(string in word for string in strings for word in args) and not forgets_string(effects)
        is_placed = is_placed or names[launcher] == "parallel" and any(map(HOLE_SHAPE.search, args))
        return [args] if is_placed else [args, [*args, HOLE, HOLE]]
    if has_fd and any(word.startswith("-") and FD_EXEC.fullmatch(word) for word in before) and not any(map(HOLE_SHAPE.search, args)):
        return [[*args, HOLE]]
    return [args]


def is_plain_parallel(words) -> bool:
    """True when each parallel among the words has options that plain_command() knows, and none from a variable of parallel's
    own. O(length of the words) for at most MAX_PARALLELS."""
    if any(word.startswith(PARALLEL_SETTERS) for word in words):
        return False
    starts = [at for at, word in enumerate(words, 1) if program_name(word) == "parallel"]
    return len(starts) <= MAX_PARALLELS and all(plain_command(words, start) is not None for start in starts)


def plain_command(words, at: int):
    """The index of the command that a parallel runs, whose options start at `at`; None when one of them is not in
    PARALLEL_OPTIONS, letter by letter (`--d` is --delimiter), or can be any (`$O`). Such an option may change what a
    placeholder looks like and stands for. O(length of the options)."""
    while at < len(words) and words[at].startswith("-"):
        word, at = words[at], at + 1
        if word == "--":
            break
        name, equals, value = word[2:].partition("=")
        kind = PARALLEL_OPTIONS.long.get(name) if word.startswith("--") else ""
        if not word.startswith("--"):
            end = next((i for i, letter in enumerate(word) if i and PARALLEL_OPTIONS.short.get(letter) != ""), len(word) - 1)
            name, value = word[end], word[end + 1:]
            kind, equals = PARALLEL_OPTIONS.short.get(name), value
        if kind and not equals:
            value, at = words[at] if at < len(words) else "", at + 1
        if kind is None or kind and not is_plain_value(name, value):
            return None
    return None if at < len(words) and words[at][:1] in WILD else at


def is_plain_value(option: str, value: str) -> bool:
    """True for the value of an option of parallel that is surely one word, and for `$N` and `$(nproc)`: a number of jobs, or
    the name of a file, but no placeholder. That an unquoted one can also bring more options is an accepted limit."""
    if value.startswith("-"):
        return NEGATIVE.fullmatch(value) is not None
    return not can_move(value) or option != "I" and not MORE_WORDS.search(value)


def without_code(args) -> list:
    """The words of parallel with each `{= perl code =}`, which may be several of them, as one that is UNSETTLED. A `{=` that
    another one follows is a word of its own, and `{=}` alone is no code. O(length of args)."""
    found, opened = [], None  # opened: where in `found` the code starts that has no end yet
    for word in args:
        found.append(word)
        rest = word
        if "{=" in word:
            opened, rest = len(found) - 1, word.partition("{=")[2]
        if opened is not None and "=}" in rest:
            found[opened:], opened = [UNSETTLED], None
    return found


def replacement_strings(effects) -> set:
    return {effect.value or HOLE for effect in effects if effect.kind == "hole"}


def forgets_string(effects) -> bool:
    """True when -n or -L comes after -I: xargs then appends. It keeps to -I next to `-n1` (GNU findutils 4.10)."""
    kinds = [effect.kind for effect in effects if effect.kind in ("hole", "count") and not (effect.option in ("n", "max-args") and effect.value == "1")]
    return kinds[-1:] == ["count"]


def folder_changes(before) -> tuple:
    """The folders that the words in front of a program may change to: `env -C DIR`, `sudo --chdir=DIR`, `find -execdir`. What
    only looks like one (`sudo -uDAVE`) is one more folder and takes the place of none."""
    found = []
    for at, word in enumerate(before):
        if not word.startswith("-"):
            continue
        option = OTHER_FOLDER.fullmatch(word)
        if option:
            found += [option.group(1)] if option.group(1) else before[at + 1:at + 2]
        elif EXEC_DIR.fullmatch(word):
            found.append(FOLDER_HOLE)
    return tuple(dict.fromkeys(found))


def split_target(reading) -> tuple:
    """(sources, targets): the last operand is the target when no option names one."""
    targets = [effect.value for effect in reading.effects if effect.kind == "target" and effect.value][-1:]
    sources = [word for _, word in reading.operands if word]
    if not targets and len(sources) > 1:
        targets = [sources.pop()]
    return sources, targets


def kinds_of(reading) -> set:
    return {effect.kind for effect in reading.effects}


def read_mv(reading) -> tuple:
    (sources, targets), kinds = split_target(reading), kinds_of(reading)
    is_swap = bool(kinds & {"swap", "backup"})
    return sources + (targets if is_swap and kinds & {"swap", "whole"} else []), sources, targets, is_swap


def read_cp(reading) -> tuple:
    sources, targets = split_target(reading)
    return [], sources, targets, False


def read_rsync(reading) -> tuple:
    """`x/` is what x holds; a target that is a link is followed. A path on another machine is left out."""
    (sources, targets), kinds = split_target(reading), kinds_of(reading)
    sources, targets = ([path for path in map(path_here, found) if path] for found in (sources, targets))
    return ((sources if "takes" in kinds else []) + [f"{target}/" for target in targets if "empties" in kinds],
            [word for word in sources if not word.endswith("/")], targets, False)


def path_here(word: str) -> str:
    """The path of an rsync operand: `localhost:x` counts from the home folder; "" for a path on another machine."""
    host = HERE.match(word)
    if host:
        path = word[host.end():]
        return path if path.startswith(("/", "~")) else f"~/{path}"
    return "" if ":" in word.partition("/")[0] else word


def read_rename(reading) -> tuple:
    words = [word for _, word in reading.operands if word]
    code = RENAME_CODE.match(words[0]) if words else None
    return words[1:] if code and words[0].count(code.group(1)) > 2 else words, [], [], False  # `s/../x` is a path


def read_trash(reading) -> tuple:
    return [word for _, word in reading.operands if word], [], [], False


def read_pattern(reading) -> tuple:
    """zmv and mmv: the first operand is a pattern of their own for what they move."""
    patterns = [word for _, word in reading.operands if word][:1]
    return [] if "copies" in kinds_of(reading) else [glob for pattern in patterns for glob in plain_globs(pattern)], [], [], False


def plain_globs(pattern: str) -> dict:
    """A zmv or mmv pattern as ordinary globs. A part with an alternative, a range, or a flag can match any name."""
    parts = pattern.replace("(", "").replace(")", "").split("/")
    return dict.fromkeys("/".join(name if ZSH_ONLY.search(part) else part for part in parts) for name in ("*", ".*"))


MOVERS = {**dict.fromkeys(("mv", "gmv", "gio move", "gvfs-move", "kioclient move"), (COPY_OPTIONS, read_mv)), **dict.fromkeys(("cp", "gcp", "ln", "gln"), (COPY_OPTIONS, read_cp)),
          "rsync": (RSYNC_OPTIONS, read_rsync), **dict.fromkeys(("rename", "prename", "perl-rename", "file-rename"), (PLAIN_OPTIONS, read_rename)),
          **dict.fromkeys(("trash", "trash-put", "gio trash", "gio remove", "gvfs-trash", "gvfs-rm"), (PLAIN_OPTIONS, read_trash)),
          "zmv": (ZMV_OPTIONS, read_pattern), "mmv": (MMV_OPTIONS, read_pattern)}
MOVER_NAMES = frozenset(name.partition(" ")[0] for name in MOVERS)


# ---------------------------------------------------------------- what fills a placeholder

def hole_names(words) -> set:
    """The replacement strings that the options of xargs and parallel among the words name, or {UNSETTLED} when there is too
    much to read. O(len(words) + MAX_OPTION_WORDS)."""
    found, left = set(), len(words) + MAX_OPTION_WORDS
    for at, word in enumerate(words):
        if program_name(word) in LAUNCHERS:
            left -= len(words) - at
            if left < 0:
                return {UNSETTLED}
            found |= replacement_strings(read_options(XARGS_OPTIONS, words[at + 1:]).effects)
    return found


def handed_words(words, fed, is_printed: bool) -> list:
    """What a segment hands on as written: the words after the `:::` of parallel, and a here-string or heredoc (`fed`). When
    its output goes to a file, a program that only prints its input again hands nothing on: `cat > notes <<EOF`. Also the
    marks that ask with_parts() for a part of each value, for a `dirname` or `basename` that xargs, parallel, find, or fd
    starts, and for `--colsep`. O(length of the words)."""
    names = {program_name(word) for word in words}
    found = [fed] if fed and not (PASSES_INPUT if is_printed else TAKES_INPUT).isdisjoint(names) else []
    if not names.isdisjoint(LAUNCHERS.union(FINDS, FDS)):
        started = {name for text in script_texts(words) for command in NEXT_COMMAND.split(text) if not keeps_words(command) for name in STARTED_PART.findall(command)}
        found += [f"{{{PART_PRINTERS[name]}}}" for name in started] + [ANY_FOLDER] * ("dirname" in started)
        found += [FED_FOLDER] * any("dirname" in word for word in words)
    if "parallel" in names:
        at = next((i for i, word in enumerate(words) if word.startswith(":::")), len(words))
        found += [word for word in words[at:] if not word.startswith(":::")]
        texts = split_words(words)
        options = [(COLSEP.fullmatch(word), after) for word, after in zip(texts, [*texts[1:], ""])]
        found += [Separator(text) for option, after in options if option for text in [option.group(1) or after] if SEPARATOR.fullmatch(text)]
    return found


def passes_folder(words) -> bool:
    """False when the scripts among the words surely give no program what a `dirname` in them prints, but for a word that holds
    the `dirname` or a variable of it, which FOLDER_SUBST and FED_FOLDER stand for. Those of parallel are cut into words, so
    that is not known of them. O(length of the words)."""
    return any(program_name(word) in ("dirname", "parallel") or "dirname" in word and PASSES_TEXT.search(word) for word in words)


def without_folder(handed: list) -> list:
    """handed_words() of a segment whose output nothing reads: a `dirname` in its scripts gives no other word a folder."""
    return [word for word in handed if word not in (FOLDER_HOLE, ANY_FOLDER)] if ANY_FOLDER in handed else handed


def keeps_words(command: str) -> bool:
    """True for a command in a script that surely prints none of its operands: a program of SILENT with options of SILENT_OPTION
    only. What any other one does with a `$(dirname "$1")` is not known: `ls -d` and `mv -v` print it, and `d=...` keeps it for
    later. A word that may become an option counts as one, but for what the dirname itself is asked about. O(len(command))."""
    asked = {word.strip(QUOTES) for call in PART_CALL.finditer(command) for word in call.group(2).split()}
    words = PART_CALL.sub(lambda call: "/" if call.group(1) == "dir" else "$", command).rstrip("\"' )").split()
    at = next((i for i, word in enumerate(words) if not BEFORE_PROGRAM.fullmatch(word)), len(words))
    if at == len(words) or program_name(words[at].strip(QUOTES)) not in SILENT:
        return False
    operands = [word.strip(QUOTES) for word in words[at + 1:]]
    return not any(word.startswith("-") and not SILENT_OPTION.fullmatch(word) or word.startswith(MAY_BE_OPTION) and word not in asked and not HOLE_SHAPE.match(word)
                   or ")" in word for word in operands)


def script_texts(words) -> list:
    """The words that may be scripts; those of a plain parallel as the text that it hands to a shell. O(length of the words)."""
    at = next((i for i, word in enumerate(words) if program_name(word) == "parallel"), None)
    if at is None:
        return words
    end = next((i for i, word in enumerate(words) if i > at and word.startswith(":::")), len(words))
    start = plain_command(words[:end], at + 1) or at  # one that is not plain begins the text with `parallel`, no program of SILENT
    return [" ".join(part) for part in (words[:start], words[start:end], words[end:])]


def pieces(text: str) -> dict:
    return dict.fromkeys(piece for piece in (text, *PIECES.split(text)) if piece)


def listed(words, places, readings) -> list:
    """The paths that the first program of LISTERS among the words may print, as far as they matter: a runtime folder, what
    holds one, and something called claude-crew. readings(word) gives what a word with variables may be. O(length of words)."""
    at = next((i for i, word in enumerate(words) if program_name(word) in LISTERS), None)
    if at is None:
        return []
    prog, args = program_name(words[at]), words[at + 1:]
    if prog == "pwd":
        return ["."]
    if prog in FINDS or prog in FDS:
        found = searched(read_find(args) if prog in FINDS else read_fd(args), places, readings)
        if not any(map(OWN_FORMAT.match, args)):
            return found
        shows_folder = any(PRINTS_FOLDER.search(PATH_AGAIN.sub("", word)) for word in args)
        return [part for path in found if shows_folder or not isinstance(path, PlainFile) for part in printed_parts(path)]
    if prog in ("ls", "gls"):
        return listed_by_ls(args, places, readings)
    texts = [text for word in args for text in readings(word)]
    if prog in PART_PRINTERS:
        part = PART_PRINTERS[prog]
        is_fed = not texts or any(HOLE in text or SUBST in text for text in texts)
        return [printed_part(part, text) for text in texts] + [f"{{{part}}}"] * is_fed
    return [piece for text in texts for piece in pieces(text)]


def printed_parts(path: str) -> list:
    """What `find -printf` may print of a path: all of it, its end from any folder on (%f, %P), and its folder (%h).
    O(depth * len(path))."""
    return [path[at:] for at in (0, *(slash.end() for slash in re.finditer("/", path)))] + [HOLE_PARTS["//"](path)]


def with_parts(values: list) -> list:
    """The (value, Places) of all listers; when one is `xargs dirname` or `$(dirname "$f")`, also that part of each value, and
    for `$(dirname "$(dirname "$f")")` the folders above it. With a Separator also the parts of each value around it. A
    PrintedFolder comes after an equal value that is none. O(length of the values) for each Separator, and at most
    MAX_FILLED_CHARS / PATH_COST folders above; UNSETTLED stands for more."""
    separators = {value for value, _ in values if isinstance(value, Separator)}
    values = [(value, places) for value, places in values if not isinstance(value, Separator)]
    values += [(part, places) for sign in separators for value, places in values if sign in value for part in value.split(sign)]
    asked = collections.Counter(value for value, _ in values)
    is_any = ANY_FOLDER in asked
    is_piped = is_any or PIPED_FOLDER in asked
    found = [(str(value) if is_piped and isinstance(value, PrintedFolder) else value, places) for value, places in values]
    whole = [(HOLE_SHAPE.sub(SUBST, str(value)), places, isinstance(value, PlainFile)) for value, places in values if value not in (PIPED_FOLDER, FED_FOLDER)]
    if "{/}" in asked:
        names = [(value, HOLE_PARTS["/"](value), places) for value, places, is_file in whole if is_any or not is_file]
        found += [(name, places) for value, name, places in names if is_seen(value, name, places)]
    # listed() gives one FOLDER_HOLE for each `dirname`, and handed_words() one with each ANY_FOLDER
    levels = max(1, asked[FOLDER_HOLE] - asked[ANY_FOLDER]) if asked.keys() & {FOLDER_HOLE, FED_FOLDER} else 0
    for level in range(levels):
        if level and len(whole) * levels > MAX_FILLED_CHARS // PATH_COST:
            found.append((PrintedFolder(UNSETTLED), values[0][1]))
            break
        folders = [(value, folder_of(value), places, is_narrow) for value, places, is_narrow in whole]
        found += [(folder if is_any or is_piped and not is_narrow else PrintedFolder(folder), places)
                  for value, folder, places, is_narrow in folders if is_seen(value, folder, places)]
        whole = [(folder, places, True) for _, folder, places, _ in folders]
    return sorted(found, key=lambda entry: isinstance(entry[0], PrintedFolder))


def is_seen(value: str, part: str, places) -> bool:
    """False for a part of a value of unknown start, when no written name is left in it: `$f/..`."""
    return not is_unseen(value.partition("/")[0], places) or shows_name(part, places)


def is_unseen(name: str, places) -> bool:
    """True for a name that is not written out. What a call gives to `$1` is among the values of the listers on its own."""
    return SUBST in name or POSITIONAL.fullmatch(name) is not None or is_unknown_variable(name, places)


def shows_name(path: str, places) -> bool:
    """True when a written name is left in a path of unknown start: `$X/.claude/x/..`, but not `$f/..`. O(len(path))."""
    return any(name not in ("", ".", "..") and not is_unseen(name, places) for name in posixpath.normpath(path).split("/"))


def listed_by_ls(args, places, readings) -> list:
    """`ls DIR` prints the names in it, without the folder; a file, a glob, or with -d a folder is printed as written."""
    flags = "".join(word[1:] if not word.startswith("--") else {"--a": "a", "--d": "d"}.get(word[:3], "") for word in args if word.startswith("-"))
    operands = [text for word in args if not word.startswith("-") for text in readings(word)] or ["."]
    if "d" in flags:
        return operands
    is_name = known_places(places).is_runtime_name
    found = [path for path in operands if GLOB.search(path) or is_name(posixpath.basename(path).casefold())]
    for way in {way for path in operands for way in held_ways(glob_text(path), places)}:
        name = way[1] if len(way) > 1 else next(iter(places.runtime_names), "")
        found += [name] if not name.startswith(".") or not {"a", "A", "f"}.isdisjoint(flags) else []
    return found


def find_starts(args) -> list:
    """The folders find starts at: the words between its first options (-H, -L, -P, -O3, `-D tree`) and its expression."""
    first = next((i for i, a in enumerate(args) if not re.match(r"-(?:[HLP]+|O\d*|D|-)\Z", a) and args[i - 1:i] != ["-D"]), len(args))
    last = next((i for i in range(first, len(args)) if args[i][:1] in "-(!"), len(args))
    return args[first:last] or ["."]


def read_find(args) -> Search:
    """Only a -name in front of the first action restricts it, and none does next to `!`, `-o`, or `,`. O(len(args))."""
    before = args[:next((i for i, word in enumerate(args) if FIND_ACTION.fullmatch(word)), len(args))]
    pairs = list(zip(before, before[1:]))
    is_sure = FIND_OPERATORS.isdisjoint(args)
    depths = [value for option, value in pairs if option == "-maxdepth"]
    return Search(tuple(find_starts(args)), tuple(name_globs(value) for option, value in pairs if option in ("-name", "-iname")) if is_sure else (),
                  0, deepest(depths), True)


def read_fd(args) -> Search:
    """fd PATTERN [PATH...]. The pattern counts only when it is a plain name or a glob. O(length of args)."""
    reading = read_options(FD_OPTIONS, args[:next((i for i, word in enumerate(args) if word.startswith("-") and FD_EXEC.fullmatch(word)), len(args))])
    values = {kind: [effect.value for effect in reading.effects if effect.kind == kind] for kind in kinds_of(reading)}
    operands = [word for _, word in reading.operands]
    if "unknown" in values:  # an operand may be the value of an option that is not known
        pattern, starts = ".", operands
    else:
        pattern, starts = (operands or ["."])[0], operands[1:]
    starts = starts + [value for value in values.get("start", []) if value] or ["."]
    starts = [start if start.startswith(("/", "~", "$")) else f"{folder}/{start}" for folder in values.get("folder", [])[-1:] or ["."] for start in starts]
    tests = [fd_globs(pattern) if "glob" in values else (fd_name(pattern),)] if "anywhere" not in values else []
    extensions = tuple(f"*.{value.lstrip('.').casefold()}" for value in values.get("extension", []) if value)
    return Search(tuple(starts), tuple(tests + ([extensions] if extensions else [])), 1, deepest(values.get("depth", [])), "hidden" in values)


def name_globs(pattern: str) -> tuple:
    """A glob of find or fd as fnmatch reads it, where `\\x` is x; also with its case kept, which matters for `[!C]`."""
    if len(pattern) > MAX_GLOB_CHARS or "\\" in pattern and "[" in pattern:
        return ("*",)
    pattern = re.sub(r"\\(.)", lambda escaped: f"[{escaped.group(1)}]" if escaped.group(1) in "*?" else escaped.group(1), pattern, flags=re.S)
    return tuple(dict.fromkeys((fnmatch_pattern(pattern), fnmatch_pattern(pattern, fold=False))))


def fd_globs(pattern: str) -> tuple:
    """The globs for a glob of fd, one for each choice of its `{a,b}`; braces that are not read match any name."""
    if len(pattern) > MAX_GLOB_CHARS or "{" in pattern and ("\\" in pattern or ".." in pattern):
        return ("*",)
    try:
        return tuple(dict.fromkeys(glob for choice in expand_braces(pattern) for glob in (("*",) if "{" in choice else name_globs(choice))))
    except ParseError:
        return ("*",)


def fd_name(pattern: str) -> str:
    """What names an expression of fd can match, as a glob: `^a\\.b$` is a.b, and one that is no plain name is any."""
    plain = FD_PLAIN.fullmatch(pattern)
    if not plain:
        return "*"
    name = plain.group(2).replace("\\.", "\0").replace(".", "?").replace("\0", ".").casefold()
    return ("" if plain.group(1) else "*") + name + ("" if plain.group(3) else "*")


def deepest(depths) -> float:
    """The limit on the depth, or infinity when there is none or one that is not a plain number."""
    return max(map(int, depths)) if depths and all(re.fullmatch(r"[0-9]{1,9}", depth or "") for depth in depths) else float("inf")


def may_match(name: str, glob: str) -> bool:
    """True when a glob matches a name, or for a name with a `*` (`guard-*.cache`) one of the names it stands for: some of
    MADE_UP in the place of the `*`, or anything when the glob spells the start of the name. So `guard-cpython-*` and `*-3f*`
    may match, and `*backup*` does not. It follows all places in the glob that each character can lead to.
    O(len(name) * len(glob)), and any glob over MAX_GLOB_CHARS counts as a match."""
    start, star, end = name.partition("*")
    if not star or len(glob) > MAX_GLOB_CHARS:
        return bool(star) or glob_matches(name, glob)
    parts = GLOB_PARTS.findall(re.sub(r"\*+", "*", glob))

    def after(places: set, characters: str) -> set:
        """The places in the glob after one of the characters; "" for any character."""
        found = set()
        for at in places:
            if parts[at:at + 1] == ["*"]:
                found.add(at)
                at += 1
            if at < len(parts) and (not characters or any(glob_matches(character, parts[at]) for character in characters)):
                found.add(at + 1)
        return found

    places = {0}
    for character in start:
        places = after(places, character)
    new = places
    while new:
        new = after(new, "" if start in glob else MADE_UP) - places
        places = places | new
    for character in end:
        places = after(places, character)
    return any(parts[at:] in ([], ["*"]) for at in places)


def searched(search: Search, places, readings) -> list:
    """The paths of a Search that lead to a runtime folder: each folder on the way down that passes the tests, or a runtime
    file; a start that is not known; claude-crew in a start when the tests ask for that name; and for its parent a PlainFile
    in each folder above a runtime folder: `fd x.json ~/.claude -x mv {//} z`. O(starts + tests)."""
    verdicts, found = {}, []

    def passes(name: str) -> bool:
        if name not in verdicts:
            verdicts[name] = all(any(may_match(name, test) for test in tests) for tests in search.tests)
        return verdicts[name]

    asks_for_crew = passes(CREW) and any(picks_out(CREW, test) for tests in search.tests for test in tests if matches_part(CREW, test))
    for start in dict.fromkeys(text for word in dict.fromkeys(search.starts) for text in readings(word)):
        if (not search.tests and not search.first) or names_runtime(start, WORD, places):
            found.append(start)
        if asks_for_crew:
            found.append(f"{start}/{CREW}")
        for way in held_ways(glob_text(start), places):
            seen = next((at for at, name in enumerate(way) if at and name.startswith(".") and not search.sees_hidden), len(way))
            found += ["/".join((start, *way[1:at + 1])) for at in range(search.first, seen) if at <= search.depth and passes(way[at])]
            found += [PlainFile("/".join((start, *way[1:at + 1], PLAIN_FILE))) for at in range(min(seen, len(way) - 1)) if at < search.depth]
            if seen == len(way) <= search.depth:
                found += ["/".join((start, *way[1:], file)) for file in filter(passes, places.runtime_names)]
    return found


# ---------------------------------------------------------------- words into paths

class TooMuch(Exception):
    """The variables, placeholders, and folders of a command cost more than MAX_FILLED_CHARS."""


class Carried(NamedTuple):
    taken: dict    # (path, Places) of what leaves its place
    landed: dict   # (path, Places) of what arrives as, or in place of, a runtime folder or one that holds it
    replaced: dict  # (path, Places) of the targets that a listed file ends: `find ... -exec cp x {} ';'`
    completed: dict  # (path, Places) of those with more text behind it: `{}.bak`, `{//}/mode.json`


def carried(moves, listings, holes, readings, enter, has_link) -> Carried:
    """The paths of all Moves of a command. moves: [(Move, Places)]; listings(): [(value, Places)] of all that the command
    lists; holes: the replacement strings of xargs -I; readings(word): what a word with variables may be, UNSETTLED among
    it when that takes too much; enter(path, places): the Places after a change to the folder; has_link(folder, places):
    whether a link in the folder, or one of the command, may lead to the runtime folder. O(length of the command +
    MAX_FILLED_CHARS), and more than that counts as the runtime folder."""
    if not moves:
        return Carried({}, {}, {}, {})
    if len(holes) > MAX_HOLE_NAMES or UNSETTLED in holes:
        return Carried({(UNSETTLED, moves[0][1]): None}, {}, {}, {})
    strings = sorted(holes - {HOLE}, key=len, reverse=True)
    pattern = re.compile("|".join([HOLE_FORM, *map(re.escape, [SUBST, FOLDER_SUBST, *strings])]))
    # `xargs -I{/}`: a string that is written like another placeholder, or holds one, stands for the whole value as well
    lookalikes = "|".join(re.escape(string) for string in strings if HOLE_SHAPE.search(string))
    known, folders, left = {}, {}, [MAX_FILLED_CHARS]
    values, pieces_of_names = [], []

    def spend(characters: int) -> None:
        left[0] -= characters
        if left[0] < 0:
            raise TooMuch

    def filled(word: str) -> dict:
        """(text, Places or None) of all that a word may be; None: where the program itself runs."""
        if word not in known:
            texts = readings(word)
            spend(sum(map(len, texts)) if len(texts) > 1 else 0)
            known[word] = dict.fromkeys((text, None) for text in texts if FOLDER_SUBST not in text)  # the same text with SUBST is there too
            for text in dict.fromkeys([*texts, *(re.sub(lookalikes, HOLE, text) for text in texts)]) if lookalikes else texts:
                if pattern.search(text):
                    known[word].update(dict.fromkeys(with_values(text)))
                    known[word].update(dict.fromkeys((path, None) for path in with_choices(text)))
        return known[word]

    def with_values(text: str):
        if not values:
            values.append(list(dict.fromkeys(listings())))
        count, size = len(pattern.findall(text)), sum(len(value) for value, _ in values[0])
        spend(size * count + len(text) * len(values[0]))
        yield pattern.sub(HOLE, text), None
        for value, there in values[0]:
            if isinstance(value, PrintedFolder) and FOLDER_SUBST not in text:
                continue
            path = pattern.sub(lambda hole: HOLE_PARTS[hole.group("part")](value), text)
            yield path, None
            if pattern.fullmatch(text):
                yield path, there  # the lister may have run in another folder

    def with_choices(text: str):
        """A text with different placeholders (`~/.{1}{2}`), with every choice of a value for each. A substitution next to them
        gets the value of the first."""
        found = [hole_name(hole) for hole in pattern.finditer(text) if hole.group() not in (SUBST, FOLDER_SUBST)]
        names = list(dict.fromkeys(found))
        choices = list(dict.fromkeys(value for value, _ in values[0] if not isinstance(value, PrintedFolder))) if len(names) > 1 else []
        if not choices:
            return
        is_joined = joins_folder(text, choices)
        if number_of_choices(len(choices), len(names)) > MAX_CHOICES and not is_joined and "[" not in text and not may_meet_link(text, choices):
            if not pieces_of_names:
                parts = "\n".join({f"{CREW}.local.json"}.union(*(known_places(places).parts for places in {places for _, places in moves})))
                pieces_of_names.append(list(dict.fromkeys(as_piece(value, parts) for value in choices)))
            choices = pieces_of_names[0]
        count = 1
        for _ in names:
            count *= len(choices)
            spend(count)
        spend(count * (len(text) + len(found) * max(map(len, choices)) + PATH_COST))
        for chosen in itertools.product(choices, repeat=len(names)):
            value_of = dict(zip(names, chosen))
            yield pattern.sub(lambda hole: HOLE_PARTS[hole.group("part")](value_of.get(hole_name(hole), chosen[0])), text)

    def joins_folder(text: str, choices) -> bool:
        """True when two values may spell the name of a folder: with the `/` in the text (`{1}{2}/x`), or in a value after the
        first (`{1}{2}` with `q/x`). `{/}` and `{/.}` stand for the last part of a value, which has none."""
        if len(pattern.findall(text.rpartition("/")[0])) > 1:
            return True
        later = itertools.islice(pattern.finditer(text), 1, None)
        return any(hole.group("part") not in ("/", "/.") for hole in later) and any("/" in value for value in choices)

    def may_meet_link(text: str, choices) -> bool:
        """True when a link may be in a folder that the text names: in front of its first placeholder, and with a value there
        or any folder of the value."""
        head, slash, _ = text[:pattern.search(text).start()].rpartition("/")
        below = {"": None}
        for path in choices:
            while path not in below:
                below[path] = None
                spend(len(path))
                path = posixpath.dirname(path)
        used = dict.fromkeys([places for _, places in moves] + [place for here in folders.values() for place in here])
        spend((PATH_COST * len(used) + len(head)) * len(below))
        return any(has_link(head + slash + path or ".", places) for places in used for path in below)

    def where(changes: tuple, places) -> list:
        """The folders a program may run in. A change adds to them and takes none away: `-C 5` need not be a folder."""
        if (changes, places) not in folders:
            here = {places: None}
            for change in changes:
                texts = dict.fromkeys(pattern.sub(HOLE, text) for text, _ in filled(change))
                spend_in(len(texts), here)
                here.update(dict.fromkeys([enter(text, place) for place in here for text in texts]))
            folders[(changes, places)] = list(here)
        return folders[(changes, places)]

    def spend_in(paths: int, here) -> None:
        if len(here) > MAX_FOLDERS:
            spend(PATH_COST * paths * len(here))

    def all_filled(words, here) -> list:
        texts = [found for word in words for found in filled(word)]
        spend_in(len(texts), here)
        return texts

    def is_elsewhere(text: str, here) -> bool:
        """True when a target starts with a folder from which no listed value leads to a runtime folder: `~/backup/{}`, or one
        that is not known: `$D/{}`. A value that climbs (`../x`) may lead there, and so may one that ends the name of a folder
        (`~/.cl{}`). O(length of the values)."""
        head = text[:pattern.search(text).start()]
        if not head:
            return text.startswith(SUBST) and text != SUBST and ".." not in text
        tops = {head if value.startswith(("/", "~")) else posixpath.dirname(head) or "." for value, _ in values[0]}
        kinds = {link_source(top, place) for top in tops for place in here}
        climbs = ".." in text or any(posixpath.normpath(f"./{value}").startswith("..") for value, _ in values[0])
        return kinds <= ({UNKNOWN} if climbs else {UNKNOWN, ""})

    taken, landed, replaced, completed, to_fill = {}, {}, {}, {}, {}
    try:
        ran_in = [where(move.folders, places) for move, places in moves]  # first, for may_meet_link()
        for (move, places), here in zip(moves, ran_in):
            taken.update(dict.fromkeys((text, there or place) for text, there in all_filled(move.taken, here) for place in here))
            wanted = known_places(places).parts if move.is_swap else {CREW}
            names = {name for word in move.landed for text, _ in filled(word) for name in names_among(wanted, text)} if move.targets else ()
            targets = all_filled(move.targets, here) if names else ()
            landed.update(dict.fromkeys((f"{text}/{name}", place) for name in names for text, _ in targets for place in here))
            is_fed = any(pattern.search(text) for word in move.landed for text in readings(word))
            to_fill.update(dict.fromkeys((text, is_fed, tuple(here)) for word in move.targets for text in readings(word) if pattern.search(text)))
        for word, is_fed, here in to_fill:  # each once, however many moves have it
            texts = all_filled([word], here)
            # `cp "$f" "$(basename "$f")"`, `cp {} "$D"`: what a substitution holds is not known, and here it is another value
            if (word == SUBST and (is_fed or f"{{{PART_PRINTERS['basename']}}}" in dict(values[0]))) or is_elsewhere(word, here):
                continue
            found = replaced if re.search(rf"(?:{pattern.pattern})\Z", word) else completed
            found.update(dict.fromkeys((text, there or place) for text, there in texts for place in here))
    except TooMuch:
        return Carried({(UNSETTLED, moves[0][1]): None}, {}, {}, {})
    return Carried(taken, landed, replaced, completed)


def hole_name(hole) -> str:
    """What tells the placeholders of a word apart: `{1}` and `{1.}` stand for one value, `{1}` and `{2}` for two."""
    return hole.group("nth") or (HOLE if HOLE_SHAPE.fullmatch(hole.group()) else hole.group())


def number_of_choices(values: int, places: int) -> int:
    """values ** places, or some number over MAX_CHOICES."""
    count = 1
    for _ in range(places if values > 1 else 0):
        count *= values
        if count > MAX_CHOICES:
            break
    return count


def as_piece(value: str, parts: str) -> str:
    """A value that is put next to another one, with each part that is no piece of a name in `parts` as PLAIN_FILE: it cannot
    help to spell such a name, and a long list of them becomes one value. O(len(value)) for a fixed text of names."""
    def is_piece(part: str) -> bool:
        return not ORDINARY.fullmatch(part) or part.casefold() in parts or posixpath.splitext(part)[0].casefold() in parts
    return "/".join(part if is_piece(part) else PLAIN_FILE for part in value.split("/"))


def names_among(wanted, path: str) -> list:
    """The names of `wanted` that the last part of a path is, or is a glob for. O(len(path)) for a fixed set."""
    name = posixpath.basename(path.rstrip("/")).casefold()
    if name in wanted:
        return [name]
    if not GLOB.search(name):
        return []
    name = glob_text(name)
    return [part for part in wanted if matches_part(part, name) and picks_out(part, name)]
