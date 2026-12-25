"""crew-guard's variable rules: the ways shell words set a variable, the kind of risk a name carries, and what the values
assigned in one command are known to be.

Pure functions and small classes: no guard state, no files, no environment. The names are data (`variables` in
permissions.json); crew_guard.py decides the class of a value. Setters checked against bash 5.3 and zsh 5.9 with a harmless
name (install/test_variables.py repeats it). Standard library only; Python 3.8+.
"""
from __future__ import annotations

import collections
import fnmatch
import functools
import itertools
import math

from guard_lazy import re
from guard_lexer import COMMAND_TABLES, SQ_DOLLAR, SUBST, spellings

NAME = r"[A-Za-z_][A-Za-z0-9_]*"
ASSIGNMENT = re.compile(rf"({NAME})(?:\[.*?\])?(\+?)=(.*)", re.S)  # NAME=v, NAME+=v, NAME[sub]=v
NAME_WORD = re.compile(rf"({NAME})(?:\[.*\]|\?.*)?", re.S)  # NAME, NAME[sub], and zsh read's NAME?prompt
ELEMENT = re.compile(r"\[.*?\]\+?=(.*)", re.S)  # [key]=value in NAME=(...)
ELEMENT_SET = re.compile(rf"{NAME}\[.*?\]\+?=", re.S)
# A use of an array that is not all of it as it is: ${NAME[1]}, ${NAME[@]:1}, ${NAME#x}, $NAME[2,-1]; not ${NAME} or ${NAME[@]}
ARRAY_CHANGED = re.compile(rf"\$\{{[=~^]*({NAME})(?!\w|(?:\[[@*]\])?\}})|\$({NAME})(?=\[)")
MAX_ORDERED = 16  # words of an array that are tried in several orders
MAX_SKIPPED = 6  # parts of an array that may each be skipped: 63 lists of words, together at most 2 * MAX_ORDERED times its length
LIST_COST = 1000  # characters: what one more list of words of an array costs, apart from its length, of the MAX_WORK for all lists
RM_IS_SUBCOMMAND = {"git", "docker", "podman"}
# A name with its place: in `NAME=(`, `NAME+=(`, and `${NAME[@]}` the words of an array keep their order. And what may take words
# out of an array, or put some in, without one of these
ARRAY_PLACE = re.compile(rf"(\$\{{)?\b({NAME})(\[[@*]\]\}}|\+?=\()?")
CHANGES_ARRAYS = re.compile(r"\b(?:unset|shift|eval|source|read\w*|mapfile|printf|print|set|let|typeset|declare|local|export|vared|zparseopts)\b|(?:\A|[\s;&|({])\.\s|\(\(")
ARRAY_PROGRAM = re.compile(rf"\$(?:({NAME})|\{{({NAME})(?:\[@\])?\}})")  # "${NAME[@]}", $NAME, ${NAME}
PLAIN_WORD = re.compile(r"[\w+./:,@%-][\w+./:,@%=-]*", re.A)  # a word that every shell takes as it is written, and no assignment
FIRST_ARRAY = re.compile(rf"\s*({NAME})=\(([\w+./:,@%= \t-]*)\)[ \t]*[;\n]", re.A)  # a command of its own: no `&&`, `|`, or `&` behind it
# The names that bash or zsh set or use themselves, in capitals or not (zsh has PATH and path)
OWN_NAME = re.compile(
    r"_|(?:BASH|COMP|EPOCH|FUNC|HIST|JOB|LC_|MAIL|OPT|PROMPT|READLINE|RPROMPT|RPS|TERM|TIME|TRY_|TTY|WATCH|ZLE|ZSH|_COMP)\w*|PS\w|ARG[CV]0?|BAUD|(?:CD|F|MAN|MODULE_|INFO)?PATH"
    r"|CHILD_MAX|COLUMNS|COMMANDS|COPROC|CORRECT_IGNORE\w*|CPUTYPE|DIRSTACK\w*|E?[GU]ID|EDITOR|EMACS|ENV|ERRNOS?|EXECIGNORE|FCEDIT|F?IGNORE\w*|FPATH|GLOB\w*|GROUPS|HOME|HOST\w*|IFS|INPUTRC"
    r"|INSIDE_EMACS|KEY\w*|KILLRING|LANG\w*|LASTWIDGET|LINENO|LINES|LISTMAX|LOG(?:CHECK|NAME)|MACHTYPE|MAPFILE|MATCH|MBEGIN|MEND|MODULES|NAMEDDIRS|(?:READ)?NULLCMD|OLDPWD|OSTYPE|PAGER"
    r"|PARAMETERS|PATCHARS|PIPESTATUS|POSIXLY_CORRECT|POSTEDIT|PPID|PSVAR|PWD|S?RANDOM|REGION\w*|REPLY|REPORT\w*|RESWORDS|SAVEHIST|SECONDS|SHELL\w*|SHLVL|SIGNALS|SPROMPT|STATUS|STTY|SYSPARAMS"
    r"|TMOUT|TMPDIR|TMPPREFIX|USER\w*|VENDOR|VISUAL|WIDGETS?|WORDCHARS|WORDS|ZBEEP|ZDOTDIR", re.I)
DESCRIPTOR = re.compile(rf"\{{({NAME})\}}")  # `{NAME}<file` stores the descriptor's number in NAME
DECLARERS = {"typeset", "declare", "local", "export", "readonly", "integer", "float", "private"}
LOOPS = {"for", "select", "foreach"}
VALUE_SETTERS = {"printf": "v", "print": "v", "set": "A"}  # the option before the name; the words after it are the value
# Builtins that store something in the names they are given, and the options (any of the letters) that make them do so.
NAME_SETTERS = {"read": "", "mapfile": "", "readarray": "", "getopts": "", "vared": "", "zparseopts": "", "sysread": "",
                "wait": "p", "strftime": "s", "zformat": "fa", "zstyle": "abgs", "zstat": "AH", "stat": "AH"}
SETTERS = DECLARERS | LOOPS | {"let", "shift"} | set(VALUE_SETTERS) | set(NAME_SETTERS)
# With CHANGES_ARRAYS: what may change an array, or how a shell splits or names its words, out of sight. A loop only sets the name
# it shows, and the `stat` of `--stat` is an option
HIDES_CHANGES = re.compile(r"(?<![\w-])(?:IFS|alias|function|trap|setopt|unsetopt|emulate|shopt|enable|builtin|command|coproc|%s)\b" % "|".join(sorted(SETTERS - LOOPS)))
PRINTS_NAMES = re.compile(r"-[A-Za-z]*[pfF]")  # declare -p NAME, -f NAME: shown, not set
MAX_ATTACHED = 5  # `read -raNAME`: a name may start after at most this many characters of an option word
ARITHMETIC = re.compile(rf"(?:\+\+|--)\s*({NAME})|(?<![A-Za-z0-9_$])({NAME})(?=(?:\[[^\]]{{0,64}}\])?\s*"
                        r"(?:\+\+|--|(?:<<|>>|\*\*|[-+*/%&^|])?=(?!=)))")  # looks ahead only: x[y=1]=2 sets y too
ASSIGNING = re.compile(rf"\$\{{({NAME})(?:\[[^\]]{{0,64}}\])?:{{0,2}}=|[{{}}]")  # ${NAME=v}, ${NAME:=v}, zsh ${NAME::=v}
QUOTES = str.maketrans("", "", "'\"\\")
EXPANSION = re.compile(rf"\$(?:{NAME}|[0-9@*#?$!-]|\{{[^}}]*\}})|" + re.escape(SUBST))
# The tokens of parameters(): `\}` (closes nothing), $NAME, `${` and what it expands (zsh's flags = ~ ^, then a name, a number, a
# special name such as @, a substitution, or nothing: zsh ${:-word}, and `${/bin/x ...}` or `${: ;x ...}`, see result_words), and the
# closing brace. zsh's flags, ${(j:,:)x}, and `${ command; }` have no name.
# After $NAME, zsh reads a [subscript] too: `$NAME[1]`, `$NAME[1,-5]`, `$NAME[(w)2]`.
PARAMETER = re.compile(rf"\\\}}|\$({NAME}|[0-9@*])(?:\[[^][]+\])?|\$\{{[=~^]*({NAME}|[0-9]+|[@*?!#-]|\$(?![\w{{(])|{re.escape(SUBST)}|(?=[^\s(|$}}]))?|\}}")
# The word of an operator that can give it as the result: ${NAME:-word}, ${NAME=word}, ${NAME:+word}, zsh ${NAME::=word}, and
# ${NAME/pattern/word}, zsh ${NAME:/pattern/word}. The patterns of # and %, a slice, and the message of ${NAME:?message}
# never are the result.
WORD = re.compile(r"(?::?[-+]|:{0,2}=|:?/[/#%]?(?:\\.|[^/\\])*/)(.*)", re.S)
SUBSCRIPT = re.compile(r"\\.|\"[^\"]*\"|'[^']*'|[][]", re.S)  # quotes that do not close are skipped one character at a time
# What stands between the written parts of a text: a parameter with the start of its operator, quotes, blanks, and signs of the shell
FRAGMENT_ENDS = re.compile(rf"\$(?:{NAME}|[0-9@*#?!-])|\$\{{[=~^]*(?:{NAME}|[0-9]+|[@*])?(?::?[-+=]|[%#:/^,]+)?|[\s'\"\\;|&()<>{{}}\0]+", re.I)
FILLED_IN = re.compile(r"[\s;&|<>]")  # after the name: no operator starts with one of these
USED_NAME = re.compile(rf"\$(?:({NAME}|[0-9@*])|\{{[=~^]*({NAME}|[0-9]+|[@*]))")
# A text without these has no $(...), `...`, <(...), or ${ ...; } in it, whatever its variables hold: `${$X` may be `${ `.
OPENS_CODE = r"\{(?![\w@*#?!(=~^+:-])"  # a `{` that no parameter follows: a blank, |, $, a quote, a mark, or the end
RUNS_TEXT = re.compile(r"[(`]|" + OPENS_CODE)
SUBSTITUTES = re.compile(r"`|\$(?![\w@*#?!{-])|\$" + OPENS_CODE)  # `...`, $(...), ${ ...; }, or a lone `$` that a `(` may follow
BRACKET = re.compile(r"\[")
# The operators that change a value, one group of operands each, see changed(). An option of ${NAME...} such as :-word is none.
TRIM = re.compile(r"(##?|%%?)(.*)", re.S)
REPLACE = re.compile(r"(//|/[#%]?)((?:\\.|[^/\\])*)(?:/(.*))?", re.S)
SLICE = re.compile(r":(\s*\d{1,6}|\s+-\d{1,6})(?::\s*(-?\d{1,6}))?")
RECASE = re.compile(r"\^\^|,,|@[UL]|(?::[htreul])+")  # and zsh's history modifiers: ${NAME:h} is the folder of a path
NOT_WORKED_OUT = "${?}"  # in a reading: what an operator makes of a known value, when changed() cannot tell; some number to a shell
DEFAULTING = re.compile(r":{0,2}[-+=?]")
PLAIN_SUBSCRIPT = re.compile(r"\[[^][]*(?:\]|\Z)")  # with \Z: `$NAME[...]` is read without its last character, as ${NAME...} is
MODIFIERS = re.compile(r"(?::[htreul])+")  # zsh's; in bash these letters are variables with the offset and the length of a slice
GLOB_PART = re.compile(r"\\(.)|'([^']*)'|\"([^\"$`\\]*)\"|([^]\[$`(|\\'\"\x00<*?])|(\*+)|(\?)|(\[[!^]?\]?[^]\[\\$]*\])", re.S)
MAX_STARRED = 300  # characters of a value that a pattern with two stars is tried on; one with more stars is not worked out
HOME_START = re.compile(r"(?<![^#%])~(?=/|\Z)|\$HOME(?![A-Za-z0-9_])|\$\{HOME\}")  # the `~` that starts a value or a pattern of # and %
FUNCTION = re.compile(r"\([ \t]*\)|(?<![A-Za-z0-9_])function[ \t]")  # what a definition holds
WHOLE_CALL = ("@", "*", "argv")  # all positional parameters; argv: zsh
SHIFTED = "?shift"  # no real name: the command has a `shift`
MOVED = "?moved"  # no real name: a word that may be none or several stands before some positional parameter
ENDS = "?ends"  # no real name: the words of a call without its first ones, which WHOLE_CALL holds when a command takes words off
TAKEN = "?taken"  # no real name: the command has something of TAKES_WORDS
# What may leave the first words out of `$@`, or of an array of them, in a text without its quotes: `shift` in any place, a slice or an
# operator on a list, zsh's subscripts, flags, and argv, a loop over the words, `unset a[0]`, zsh's `a[1]=()`; and a `read` of them
TAKES_WORDS = re.compile(r"shift|\$\{[=~^]*(?:[@*]|\w+\[[@*]\])[^}\s]|\$\{\(|\$\{\w+:\s*\d|\$(?:\w+|[@*])\[|\$\{\w+\[[^]\s]{0,64},|(?<![\w.])argv\b"
                         r"|\b(?:for|select|foreach)\s+\w+\s*(?:[;{]|\bdo\b|\bin\s+\$\{?[@*])|\bunset\s+(?:-\w+\s+)?\w+\[|\]=\(\s*\)")
READS_WORDS = re.compile(r"\b(?:read|mapfile|readarray|vared)\b")
FEEDS_WORDS = re.compile(r"\$\{?\*|(?:<<<|\b(?:echo|print[fr]?)\b)\s*(?:[-%]\S{0,20}\s+){0,2}\$\{?@")
CUT_OFF = "_crew_guard_cut_off"  # no name a command uses: what is left of a value or a list that is too long to read
SHELL_NAMES = {"sh", "bash", "zsh", "dash", "ksh"}
TEXT_RUNNERS = SHELL_NAMES | {"eval", "ssh"}  # a word they get may be a whole command
COMMAND_BREAK = re.compile(r"[\s;&|]")
PLAIN_VALUE = re.compile(r"[^'\"`$(){}\\]*")
# An escape of zsh's print that can be a `$`, a backtick, or a parenthesis: \044, \x24, \u0024, also cut off where a variable or
# another word may give its last digits. \n, \e, and \033 cannot. `\0044` is none in zsh 5.9, and counts (it is one in other tools).
_HEX = "(?:2[489]|60)"
_NOT_HEX = "(?![0-9a-fA-F])"
OPENING_ESCAPE = re.compile(rf"\\(?:0{{0,2}}(?:4?(?:44|5[01])|[15]40)|x{_HEX}|u(?:00{_HEX}|0?{_HEX}{_NOT_HEX})|U(?:0{{6}}{_HEX}|0{{0,5}}{_HEX}{_NOT_HEX})"
                            r"|(?:0{1,2}(?:[45]|14?)?|[45]|14?|x[26]?|u0{0,2}[26]?|U0{0,6}[26]?)(?=\Z|[$`\x00]))")
# bash's `declare -n r=NAME` makes r another name for NAME (zsh 5.9 has none); an expansion may hold the -n (`declare $o r=x`).
NAMEREF_DECLARERS = {"typeset", "declare", "local"}
NAMEREF_OPTION = re.compile(rf"-[A-Za-z]*n.*|(?:-[A-Za-z]*)?(?:\$|{re.escape(SUBST)}).*", re.S)
ANY_TARGET = "?PAGER"  # no real name: a nameref's target that may be set later, judged as a variable that runs a command
MAX_DECLARED_VALUES = 128  # values of risky variables classified per command; more, or longer, than these is destroy
MAX_DECLARED_CHARS = 8000
MAX_READINGS = 128  # texts that one value, or one variable, may stand for; six appends that may each be skipped need 127
MAX_PLACES = 9  # $1 to $9: the places a word after an expansion may have among the positional parameters
MAX_ROUNDS = 8 # variables and words inside each other: X=$Y; Y=$Z; ... and ${X:-${Y:-...}}
MAX_WORK = 1_000_000 # characters read and written for the readings of one command; EXPAND_COST covers a short text
EXPAND_COST = 40

# value: the text given to the variable, or None when the words do not show it. appended: NAME+=value. splits: the shell may
# split an expansion in the value, and give the variable one of its words (`for NAME in $LIST`).
Event = collections.namedtuple("Event", "name value appended splits", defaults=(False,))
# Positions of one $NAME or ${NAME...}. rest: after the name. zsh's ${${NAME...}...} and ${:-word} have the name ""; rest is then
# after the inner one, if any, and root is the name inside all of them.
Parameter = collections.namedtuple("Parameter", "start end name rest root")
# The end of a word, see FolderValues: the names whose values may be there; whether it makes the word a folder that is or holds one of
# claude-crew's; whether it may be the last part of the path of one, behind other text; and whether the word starts such a path.
Ending = collections.namedtuple("Ending", "names is_folder is_last_part is_start")
LAST_SLASHES = re.compile(r"(?:\.?/)*")  # of the reversed word: `d/`, `d/.` are the folder d
GLOB_SIGN = re.compile(r"[*?[]")
KEEPS_END = re.compile(r"|##?[^$`]*/|\^\^?|,,?|%/\*")  # an operator after which the end of a value is still that, or is what `dirname` prints
CUTS_TEXT = re.compile(r"[%#]{1,2}[^$`*?\[/~]*")  # one that takes away a text without a slash


def unseen(names) -> list:
    return [Event(name, None, False) for name in names]


def assignments(words) -> list:
    """An event for each word that has the form of an assignment. O(total length)."""
    return [Event(m.group(1), m.group(3), m.group(2) == "+") for m in map(ASSIGNMENT.fullmatch, words) if m]


def descriptors(words) -> list:
    """`{NAME}<file`: a whole word in braces may be a name that gets a number. Command tables cannot hold one."""
    return unseen(m.group(1) for m in map(DESCRIPTOR.fullmatch, words) if m and m.group(1) not in COMMAND_TABLES)


def events(words, fed=None) -> list:
    """An Event for every variable that one simple command sets through its program word: a loop header, a declaring
    builtin (also a bare `export NAME`: the value came from somewhere else), printf -v, read, let, ... `fed` is what a
    here-string or heredoc gives it to read. Fail closed: every operand of read and its like counts as a name, so an
    option's value may be one too. O(total length)."""
    program, args = (words[0], words[1:]) if words else ("", [])
    if program in LOOPS:
        return loop_events(args)
    if program in NAMEREF_DECLARERS and any(map(NAMEREF_OPTION.fullmatch, args)):
        return nameref_events(args)
    if program in DECLARERS:
        shown = any(PRINTS_NAMES.fullmatch(a) for a in args)
        return assignments(args) + ([] if shown else unseen(plain_names(args)))
    if program == "shift":
        return [Event(SHIFTED, "", False)]
    if program in VALUE_SETTERS:
        named = flagged_events(args, VALUE_SETTERS[program])
        return named or (positional_events(set_operands(args)) if program == "set" else [])
    if program in NAME_SETTERS:
        letters = NAME_SETTERS[program]
        if letters and not any(re.match(rf"-[A-Za-z]*[{letters}]", a) for a in args):
            return []
        return [Event(name, fed, False) for name in plain_names(args) + attached_names(args)]
    return arithmetic_events(" ".join(args)) if program == "let" else []


def nameref_events(args) -> list:
    """`declare -n r=NAME`: r holds what NAME holds, and NAME gets what the command gives to r. `r=NAME`, `for r in NAME`, and
    a new `declare -n r` can choose another target, so ANY_TARGET gets it too. O(total length)."""
    out = []
    for event in assignments(args) + unseen(plain_names(args)):
        target = NAME_WORD.fullmatch(event.value or "")
        if target:
            out += [Event(event.name, "$" + target.group(1), False), Event(target.group(1), "$" + event.name, False)]
        else:
            out.append(event)
        out.append(Event(ANY_TARGET, "$" + event.name, False))
    return out


def setter_events(words, fed=None) -> list:
    """Everything a whole segment sets, for KnownValues: its assignment words, then what the first setter among the words
    does, whatever stands before it (`then export X=1`, `builtin printf -v X y`), and what `unset` empties and `bash -c` gives
    to its command. O(total length)."""
    at = next((i for i, w in enumerate(words) if w in SETTERS), len(words))
    emptied = [Event(name, "", False) for name in plain_names(words[1:])] if words[:1] == ["unset"] else []
    runner = next((i for i, w in enumerate(words[:at]) if w.rpartition("/")[2] in TEXT_RUNNERS), at)
    return assignments(words[:runner]) + first_assignments(words[runner:at]) + emptied + shell_events(words) + events(words[at:], fed)


def first_assignments(words) -> list:
    """The assignment words after a program that runs text. `f=a.log; grep "x .*" $f` is a command, not f with all of that as
    its value: f gets what stands before the first blank or operator when it is plain, and the rest is read when the command
    is classified. O(total length)."""
    out = []
    for event in assignments(words):
        end = COMMAND_BREAK.search(event.value)
        head = event.value[:end.start()] if end else event.value
        if not end or PLAIN_VALUE.fullmatch(head):
            out.append(event._replace(value=head))
    return out


def shell_events(words) -> list:
    """`bash -c 'command' NAME words` and `bash -s words`: NAME is $0 there and the words are $1, $2, ... O(total length)."""
    at = next((i for i, w in enumerate(words) if w.rpartition("/")[2] in SHELL_NAMES), len(words))
    given = shell_operands(words[at + 1:], "c")
    out = [event for each in given for event in [Event("0", word, False) for word in each[1:2]] + positional_events(each[2:])]
    return out or [event for each in shell_operands(words[at + 1:], "s") for event in positional_events(each)]


def shell_operands(args, letter: str) -> list:
    """The words after all options of a shell that is started with the option -c or -s: one list for each way to read the
    options, none without the option. Any word of its own options that has the letter counts (-lc, zsh's `-cono_rcs`), and any
    later one that is a plain cluster. More options may follow it (`bash -c -o pipefail 'command' NAME`),
    and the name for an `o` is the next word in bash (`-oc pipefail`), but the rest of the word in zsh (`-opipefail`).
    O(len(args))."""
    if not any(arg.startswith("-") and letter in arg for arg in args):
        return []
    own = len(own_options(args))
    at = next((i for i, a in enumerate(args) if re.match(r"-(?!-)", a) and letter in without_expansions(a) and (i < own or a[1:].isalnum())), None)
    if at is None:
        return []
    return [args[start:] for start in sorted({after_options(args, at, names_after) for names_after in (names_in_zsh, names_in_bash)})]


def own_options(args) -> list:
    """The words in front of the script of a shell, or of its first operand, in the reading that has the most. O(len(args))."""
    return args[:max(after_options(args, 0, names_after) for names_after in (names_in_zsh, names_in_bash))]


def names_in_zsh(word: str) -> int:
    return int(word.lower().find("o") == len(word) - 1)


def names_in_bash(word: str) -> int:
    return word.lower().count("o")


def after_options(args, at: int, names_after) -> int:
    """The index of the first word from `at` on that is no option, and no name of an option: names_after(word) is how many
    of the next words are that. O(len(args))."""
    named = 0
    while at < len(args) and (named or args[at][:1] in ("-", "+")):
        if named:
            named -= 1
        elif args[at] in ("-", "--"):
            return at + 1
        elif not args[at].startswith("--"):
            named = names_after(without_expansions(args[at]))  # not the letters of `-c$O`
        at += 1
    return at


def set_operands(args) -> list:
    """The words after the options of `set`: they become $1, $2, ... O(len(args))."""
    at = 0
    while at < len(args) and args[at][:1] in ("-", "+") and args[at] not in ("-", "--"):
        at += 2 if args[at].endswith("o") else 1
    return args[at + 1:] if args[at:at + 1] in (["-"], ["--"]) else args[at:]


def positional_events(args) -> list:
    """$1, $2, ..., $@, and $* of a call with these words. An expansion may be no word or several, so after the first one a
    word can stand at any later place, and those in front of all other words may leave $* without them. Its other ENDS count
    where something takes words off (takes_words). O(total length), with at most MAX_READINGS + 1 ends."""
    if not args:
        return []
    is_loose = ["$" in arg or SUBST in arg for arg in args]
    loose, first = (next((i for i, arg in enumerate(is_loose) if arg == wanted), len(args)) for wanted in (True, False))
    out = [Event(MOVED, "", False)] * (loose < len(args)) + [Event(str(at + 1), arg, False) for at, arg in enumerate(args)]
    is_long = sum(map(len, args)) > MAX_DECLARED_CHARS  # then KnownValues settles none of the ends, and the first one has all words
    ends = [" ".join(args[at:]) for at in range(1 if is_long else min(len(args), MAX_READINGS + 1))]
    out += [Event(name, end, False) for name in WHOLE_CALL for end in ends[:first + 1]] + [Event(ENDS, end, False) for end in ends[first + 1:]]
    moved = args[loose:loose + MAX_READINGS] + ["$@"] * (len(args) > loose + MAX_READINGS)
    return out + [Event(str(place), arg, False, "$" in arg) for arg in moved for place in range(loose + 1, MAX_PLACES + 1)]


def takes_words(command: str) -> bool:
    """Whether something in a command may use the words of a call without the first ones, wherever that is: where a function
    ends is not known. O(len(command))."""
    text = command.translate(QUOTES)
    return bool(TAKES_WORDS.search(text) or READS_WORDS.search(text) and FEEDS_WORDS.search(text))


def function_names(command: str, segments_words) -> set:
    """What may be a function that the command defines: the lexer gives a definition as a command with one word, `f`, or as
    `function f`. O(len(command))."""
    if not FUNCTION.search(command):
        return set()
    return {words[0] for words in segments_words if len(words) == 1} | {words[1] for words in segments_words if words[:1] == ["function"] and words[1:]}


def call_events(names: set, segments_words) -> list:
    """The positional parameters of every call of the functions `names`. A call may stand behind anything (`if f x`,
    `A=1 f x`, `time f x`), so any word that is a name may start it. The first one counts as it is; when there are several in
    one segment (`f f x`), each word after it may also be any of the parameters. O(total length)."""
    out = []
    for words in segments_words:
        calls = [i for i, w in enumerate(words) if w in names]
        for at in calls[:1]:
            out += positional_events(words[at + 1:]) + (positional_events([SUBST] + words[at + 1:]) if calls[1:] else [])
    return out


def used_names(text: str) -> list:
    """The names in a text. For a positional parameter above MAX_PLACES also `@`, because it may be any word of the call."""
    names = [plain or braced for plain, braced in USED_NAME.findall(text)]
    return names + ["@"] * any(map(is_far_place, names))


def is_far_place(name: str) -> bool:
    return name.isdigit() and len(name) > 1


def plain_names(args) -> list:
    return [m.group(1) for m in map(NAME_WORD.fullmatch, args) if m]


def attached_names(args) -> list:
    """The names an option word can end in: `read -raNAME`, `getopts`-style `-vNAME`. O(len(args))."""
    tails = [a[at:] for a in args if a.startswith("-") for at in range(2, min(len(a), MAX_ATTACHED + 1))]
    return plain_names(tails)


def loop_events(args) -> list:
    """`for NAME in items`, `select`, zsh `for A B in items` and `foreach`: each name gets each item; without `in` it gets the
    positional parameters. A loop over a command table is an error in zsh and sets an ordinary variable in bash.
    O(total length)."""
    at = args.index("in") if "in" in args else len(args)
    names = [name for name in plain_names(args[:at]) if name not in COMMAND_TABLES]
    return item_events(names, args[at + 1:] or [None if "in" in args else "$@"])


def array_events(words, array_words) -> list:
    """`NAME=(words)`: NAME holds each word, and all of them (`"${NAME[@]}"`); of more words than KnownValues keeps, only all of
    them, marked as not worked out. The lexer gives the literal as `NAME=` and SUBST, and the words of all literals of a
    segment as array_words. O(total length)."""
    names = [event.name for event in assignments(words) if event.value == SUBST] if array_words else []
    items = array_items(array_words)
    each = items if len(items) + 2 <= MAX_READINGS else [NOT_WORKED_OUT]  # and all of them, and the SUBST of `NAME=`
    return item_events(names, each + [" ".join(items)]) if names else []


def array_items(array_words) -> list:
    found = [ELEMENT.fullmatch(word) for word in array_words]
    return [m.group(1) if m else word for m, word in zip(found, array_words)]


def array_parts(segments) -> dict:
    """The arrays of a command, each with the lists of words that are written to it (`a=(x y)`, `a+=(z)`, `a[1]=x`), in the order
    of the text. `segments` are its (words, array_words). O(total length)."""
    writes = collections.defaultdict(list)
    for words, array_words in segments:
        items = array_items(array_words)
        for word, event in ((word, event) for word in words if items or "[" in word for event in assignments([word])):
            if event.value == SUBST and items:
                writes[event.name].append(items)
            elif ELEMENT_SET.match(word):
                writes[event.name].append([event.value])
    return dict(writes)


def array_orders(command: str, writes: dict) -> list:
    """For an array of array_parts() that is written in several parts or not used as a whole (`${a[@]:1}`): the texts it may
    hold (see ordered). The parts are not followed any further. O(len(command)), and at most MAX_WORK characters of texts: an
    array past that is only marked as not worked out."""
    if not writes:
        return []
    changed, kept = {braced or plain for braced, plain in ARRAY_CHANGED.findall(command)}, in_order(command)
    out, room = [], MAX_WORK
    for name, parts in writes.items():
        if len(parts) > 1 or name in changed:
            items = list(itertools.islice(itertools.chain.from_iterable(parts), max(0, room) // (2 * MAX_ORDERED) + 1))
            room -= 2 * MAX_ORDERED * (len(items) + sum(map(len, items)))
            texts = [NOT_WORKED_OUT]
            if room >= 0:
                is_kept = name in kept and parts[0][0] in RM_IS_SUBCOMMAND and len(parts) <= MAX_ORDERED
                texts = without_first(parts) if is_kept else ordered(items)
            out += [Event(name, text, False) for text in texts]
    return out


def without_first(parts: list) -> list:
    """The parts of an array as one text, whole and without the first ones, which may be skipped. Three or more that are too
    much for with_skipped are marked as not worked out. O(len(parts) * total length)."""
    texts = [" ".join(itertools.chain.from_iterable(parts[at:])) for at in range(len(parts))]
    is_read = len(parts) < 3 or cost_of_skipping(len(parts), size_of(itertools.chain.from_iterable(parts))) <= MAX_WORK // 2
    return texts + [NOT_WORKED_OUT] * (not is_read)


def size_of(words) -> int:
    """What reading these words costs, in characters. O(total length)."""
    return sum(len(word) + EXPAND_COST for word in words)


def cost_of_skipping(count: int, size: int) -> float:
    """What with_skipped costs, in characters, for so many parts of that size_of() together. O(1)."""
    return LIST_COST * 2 ** count + 2 * MAX_ORDERED * size if count <= MAX_SKIPPED else math.inf


def with_skipped(parts: list) -> list:
    """The words of an array for each choice of its parts, because each may be skipped (`[ -n "$c" ] && cmd+=(x)`): all of them
    first. For at most MAX_SKIPPED parts. O(MAX_ORDERED * total length)."""
    chosen = (some for size in range(len(parts), 0, -1) for some in itertools.combinations(parts, size))
    return [tuple(itertools.chain.from_iterable(some)) for some in chosen]


def in_order(command: str) -> set:
    """The arrays whose words stay as they are written, where `rm` in `cmd=(git rm a); cmd+=(b); "${cmd[@]}"` is never the
    program. O(len(command))."""
    if CHANGES_ARRAYS.search(command):
        return set()
    places = [(m.group(2), (m.group(3) or "").endswith("]}" if m.group(1) else "=(")) for m in ARRAY_PLACE.finditer(command)]
    return {name for name, _ in places} - {name for name, is_plain in places if not is_plain}


def written_first(texts) -> dict:
    """The arrays that surely hold the words they are written with, name -> words: the command starts with them (FIRST_ARRAY),
    the words are plain, no shell uses the name itself, nothing in `texts`, the spellings of the command, may change an array
    or how it is read, and every other place with the name only uses it whole. O(length of the texts)."""
    known, found = {}, FIRST_ARRAY.match(texts[0])
    while found:
        known[found.group(1)] = found.group(2).split()
        found = FIRST_ARRAY.match(texts[0], found.end())
    if not known or any(pattern.search(form) for text in texts for form in (text, text.translate(QUOTES)) for pattern in (CHANGES_ARRAYS, HIDES_CHANGES)):
        return {}
    known = {name: words for name, words in known.items() if words and "=" not in words[0] and all(map(PLAIN_WORD.fullmatch, words)) and not OWN_NAME.fullmatch(name)}
    for text in texts:
        written = collections.Counter()
        for place in ARRAY_PLACE.finditer(text):
            name, is_write = place.group(2), place.group(3) == "=("
            use = ARRAY_PROGRAM.match(text, place.start() if place.group(1) else max(0, place.start() - 1))
            is_whole = use and use.end() >= place.end() and text[use.end():use.end() + 1] not in ("[", ":")  # not zsh's $a[1], $a:h
            written[name] += is_write
            if not (is_write or is_whole):
                known.pop(name, None)
        known = {name: words for name, words in known.items() if written[name] == 1}
    return known


def array_program(word: str):
    """The name of the array, or of the variable, that is all of a word: `"${NAME[@]}"`, `$NAME`, `${NAME}`; else None."""
    found = ARRAY_PROGRAM.fullmatch(word)
    return found and (found.group(1) or found.group(2))


def ordered(items: list) -> list:
    """The words as one text in the orders that put each of them first once, forwards and backwards. More than MAX_ORDERED
    words: as written, and with each of the last ones first, marked as not worked out. O(MAX_ORDERED * total length)."""
    count = len(items)
    if count <= MAX_ORDERED:
        return [" ".join(way[at:] + way[:at]) for way in (items, items[::-1]) for at in range(count)]
    starts = [0, *range(count - MAX_ORDERED, count)][:max(1, MAX_READINGS - 2 * MAX_ORDERED - count)]  # KnownValues keeps MAX_READINGS texts
    return [" ".join(items[at:] + items[:at]) for at in starts] + [NOT_WORKED_OUT]


def item_events(names, items) -> list:
    """Each name gets each item. The items after the first MAX_READINGS are one text, CUT_OFF, which KnownValues does not
    settle; more than MAX_PLACES names get only that text, with all items in it. O(total length)."""
    kept = MAX_READINGS if len(names) <= MAX_PLACES else 0
    rest = " ".join(item or SUBST for item in items[kept:])
    items = items[:kept] + ["$" + CUT_OFF] * bool(rest)
    return [Event(CUT_OFF, rest, False)] * bool(rest) + [Event(name, item, False, "$" in (item or "")) for name in names for item in items]


def flagged_events(args, letter: str) -> list:
    """`printf -v NAME format words`, `print -rvNAME text`, `set -A NAME words`: the value is the words after the first
    name, one per line, because the format decides what they become."""
    option = re.compile(rf"[-+][A-Za-z]*?{letter}(.*)", re.S)
    names, start = [], None
    for at, arg in enumerate(args):
        m = option.fullmatch(arg)
        if m:
            names += plain_names([m.group(1)] if m.group(1) else args[at + 1:at + 2])
            start = start or at + (1 if m.group(1) else 2)
    value = "\n".join(args[start:]) if names else None
    return [Event(name, value, False) for name in names]


def arithmetic_events(text: str) -> list:
    """The names an arithmetic expression assigns (`NAME = 5`, `NAME += 1`, `NAME++`): always a number. The command tables
    are the lexer's (Rule T). O(len(text))."""
    names = (m.group(1) or m.group(2) for m in ARITHMETIC.finditer(text))
    return unseen(name for name in names if name not in COMMAND_TABLES)


def expansion_events(text: str) -> list:
    """Every `${NAME=v}`, `${NAME:=v}`, `${NAME::=v}` in raw command text, the value up to the brace that closes it, once as
    written and once without its quotes. The text is not lexed, so one inside single quotes counts too. The command tables
    are the lexer's (Rule T). O(len(text))."""
    if "=" not in text or "${" not in text:
        return []
    found, still_open = [], []
    for m in ASSIGNING.finditer(text):
        if m.group() != "}":
            still_open.append((m.group(1), m.end()))
        elif still_open:
            found.append(still_open.pop() + (m.start(),))
    found += [entry + (len(text),) for entry in still_open]
    found = [(name, start, end) for name, start, end in found if name and name not in COMMAND_TABLES]
    longest = MAX_DECLARED_CHARS + 1
    out = [Event(CUT_OFF, text[start:].translate(QUOTES), False) for start in sorted(s for _, s, end in found if end - s > longest)[:1]]
    for name, start, end in found:
        value = text[start:min(end, start + longest)]
        out += [Event(name, form, False) for form in dict.fromkeys((value, value.translate(QUOTES)))]
        out += [Event(name, "$" + CUT_OFF, False)] * (end - start > longest)
    return out


def keyword_arguments(words) -> bool:
    """True when the words turn on bash's keyword option (`set -k`, `set -o keyword`, `bash -kc ...`): every NAME=value word of
    a later command, also after its program, then is an assignment. An option that an expansion gives may be it, `set -$x`, and
    so may the first word after `set`. O(len(words))."""
    at = next((i for i, w in enumerate(words) if w.rpartition("/")[2] in ("set", "bash", "sh", "ksh")), len(words))
    given = words[at:at + 1] == ["set"] and any(w.startswith(("$", SUBST)) for w in words[at + 1:at + 2])
    return given or any(w == "keyword" or re.match(rf"-[A-Za-z]*(?:k|\$|{re.escape(SUBST)})", w) for w in words[at + 1:])


class RiskyNames:
    """The kind of risk a variable name carries, from the `variables` table: command, code, prompt, options, or table (a
    command table of guard_lexer). An exact name wins over a pattern, and an earlier kind over a later one."""

    def __init__(self, spec: dict):
        self.display = {name: re.compile(pattern) for name, pattern in spec["options"].items() if pattern}
        self.exact, patterns = {}, []
        for kind in ("command", "code", "prompt", "options"):
            globs = [name for name in spec[kind] if "*" in name]
            self.exact.update({name: kind for name in spec[kind] if "*" not in name})
            if globs:
                patterns.append(f"(?P<{kind}>" + "|".join(re.escape(g).replace(r"\*", ".*") for g in globs) + ")")
        self.exact.update(dict.fromkeys(COMMAND_TABLES, "table"))
        self.patterns = re.compile("|".join(patterns), re.S)

    def kind(self, name: str):
        """The kind, or None for an ordinary name. O(len(name))."""
        found = self.exact.get(name)
        if found is None:
            m = self.patterns.fullmatch(name)
            found = m.lastgroup if m else None
        return found

    def only_display(self, name: str, value: str) -> bool:
        """True when an options variable holds nothing but display options (`LESS=-FRX`)."""
        return name in self.display and self.display[name].fullmatch(value) is not None


def parameters(text: str) -> list:
    """Every Parameter in text, also one inside another; one without its closing brace, or without a name or an inner one to
    start with (`${ command; }`), is left out. O(len(text))."""
    found, still_open = [], []
    for m in PARAMETER.finditer(text):
        if m.group(1):
            found.append(Parameter(m.start(), m.end(), m.group(1), m.end(1), m.group(1)))
        elif m.group().startswith("${"):
            still_open.append(Parameter(m.start(), None, m.group(2), m.end(), m.group(2)))
        elif m.group() == "}" and still_open:
            closed = still_open.pop()._replace(end=m.end())
            if closed.name is not None:
                found.append(closed)
                if still_open and still_open[-1].name is None and still_open[-1].rest == closed.start:
                    still_open[-1] = still_open[-1]._replace(name="", rest=closed.end, root=closed.root)
    return found


def outermost(found: list) -> list:
    """The Parameters that are not inside another one of the list, in text order. O(n log n)."""
    out, end = [], 0
    for p in sorted(found):
        if p.start >= end:
            out.append(p)
            end = p.end
    return out


def operator_word(rest: str):
    """The match of WORD in what follows a name, after the [subscript] if there is one, or None. The subscript ends at the
    first `]` that closes it and has an operator after it: it may hold brackets and quotes. O(len(rest))."""
    if not rest.startswith("["):
        return WORD.fullmatch(rest)
    depth = 0
    for m in SUBSCRIPT.finditer(rest):
        depth += {"[": 1, "]": -1}.get(m.group(), 0)
        if depth <= 0 and WORD.fullmatch(rest, m.end()):
            return WORD.fullmatch(rest, m.end())
    return None


def result_words(text: str, parameter: Parameter) -> list:
    """The word that the operator of a Parameter of `text` can give as the result, with and without its quotes, or nothing.
    Text that no parameter can be, `${rm -rf d}`, is what crew_guard.py makes of zsh's ${${NAME}} when it knows NAME: all of
    it is the result. O(length of the parameter)."""
    rest = text[parameter.rest:parameter.end - 1]  # without the closing brace; empty for a plain $NAME
    m = operator_word(rest)
    names_nothing = not (parameter.name or m or "${" in text[parameter.start + 2:parameter.rest])  # `${: ;rm -rf d}`
    if FILLED_IN.match(rest) or names_nothing:
        return [text[parameter.start + 2:parameter.end - 1]]
    return list(dict.fromkeys((m.group(1), m.group(1).translate(QUOTES)))) if m else []


class Unsettled(Exception):
    """A value that needs more readings, rounds, or work than the limits allow."""


def changed(value: str, operator: str):
    """What the operator of ${NAME...} makes of a value, or None when it cannot be worked out here: a pattern or an offset that
    holds an expansion or a group, or an operator that is not one of these. O(len(value) * len(operator)), at most squared for
    a pattern with stars on a short value."""
    for form, change in ((TRIM, trimmed), (REPLACE, replaced), (SLICE, sliced), (RECASE, recased)):
        m = form.fullmatch(operator)
        if m:
            return change(value, m)
    return None


def glob_parts(pattern: str, value: str, stars: int):
    """The regular expression of each part of a glob, or None when it is not a plain one or has too many stars for `value`."""
    parts, at = [], 0
    while at < len(pattern):
        m = GLOB_PART.match(pattern, at)
        if not m:
            return None
        text, at = m.group(m.lastindex), m.end()
        if m.lastindex <= 4:
            parts += map(re.escape, text)
        elif m.lastindex == 7:
            parts.append("[" + re.sub(r"[&|~]", r"\\\g<0>", text[1:]).replace("!", "^", 1 if text[1] == "!" else 0))
        else:
            parts.append(".*" if text[0] == "*" else ".")
    return parts if parts.count(".*") <= stars - (len(value) > MAX_STARRED) else None


def trimmed(value: str, m):
    """${NAME#pattern}, and with ##, %, and %%: a suffix is a prefix of the reversed text."""
    operator, pattern = m.groups()
    parts = glob_parts(pattern, value, 2)
    if parts is None:
        return None
    way = -1 if operator[0] == "%" else 1
    shortest = "".join(parts[::way]).replace(".*", ".*?") if len(operator) == 1 else "".join(parts[::way])
    found = re.match(shortest, value[::way], re.S)
    return value[::way][found.end():][::way] if found else value


def replaced(value: str, m):
    """${NAME/pattern/word}, also with // for every match, /# at the start, and /% at the end. bash 5.2 reads a `&` in the word."""
    where, pattern, word = m.group(1), m.group(2), (m.group(3) or "").translate(QUOTES)
    parts = glob_parts(pattern, value, 1)
    if parts is None or "&" in word or "$" in word or "`" in word:
        return None
    if not pattern and where in ("/", "//"):
        return value
    anchored = {"/#": r"\A%s", "/%": r"%s\Z"}.get(where, "%s") % "".join(parts)
    return re.sub(anchored, lambda _: word, value, count=where != "//", flags=re.S)


def sliced(value: str, m) -> str:
    """${NAME:start} and ${NAME:start:length}; a negative number counts from the end."""
    start, length = int(m.group(1)), int(m.group(2) or len(value))
    start += len(value) if start < 0 else 0
    return value[start:start + length if length >= 0 else max(start, len(value) + length)] if start >= 0 else ""


def recased(value: str, m) -> str:
    for step in [m.group()] if m.group()[0] != ":" else m.group()[1:].split(":"):
        folder, _, last = value.rstrip("/").rpartition("/")
        stem, dot, ending = last.rpartition(".")
        value = {"h": folder or "/" * value.startswith("/") or ".", "t": last, "r": value[:-len(ending) - 1] if dot else value, "e": ending if dot else "",
                 "u": value.upper(), "^^": value.upper(), "@U": value.upper()}.get(step, value.lower())
    return value


class Fragments:
    """The written parts of texts, between their expansions and blanks, and whether one of `keys` can be made by joining some
    of them in any order. A key at a position is one that is written up to there."""

    def __init__(self, keys):
        self.keys, self.todo, self.seen = keys, [], set()
        self.begun, self.steps, self.ended = set(), set(), set()  # (key, position) after a part, (key, from, to) over one, (key, position) before one

    def add(self, text: str) -> None:
        self.todo.append(text)

    def can_make_key(self) -> bool:
        """O(length of the texts added since the last call), for a fixed set of keys."""
        parts = dict.fromkeys(part for text in self.todo for part in FRAGMENT_ENDS.split(text.lower()) if part)
        self.todo = []
        for part in parts.keys() - self.seen:
            self.seen.add(part)
            for key in self.keys:
                for at in range(1, len(key)):
                    if part.endswith(key[:at]):
                        self.begun.add((key, at))
                    if part.startswith(key[at:]):
                        self.ended.add((key, at))
                    elif key.startswith(part, at):
                        self.steps.add((key, at, at + len(part)))
        grown = True
        while grown:
            more = {(key, to) for key, at, to in self.steps if (key, at) in self.begun} - self.begun
            self.begun |= more
            grown = bool(more)
        return not self.begun.isdisjoint(self.ended)


class Leads:
    """The names that have a value of some kind, and all names whose values lead to one of them."""

    def __init__(self):
        self.names, self.used_by = set(), collections.defaultdict(set)  # used_by: name -> the names whose values use it

    def add(self, name: str, used, is_one: bool) -> None:
        """Note that a value of `name` holds the names `used`, and whether it is of the kind itself. Each name joins once, so all
        calls together are O(all names used)."""
        for other in used:
            self.used_by[other].add(name)
        todo = [name] if is_one or not self.names.isdisjoint(used) else []
        while todo:
            name = todo.pop()
            if name not in self.names:
                self.names.add(name)
                todo += self.used_by[name]

    def users(self, names) -> set:
        """The names, and all whose values lead to one of them. O(all names used)."""
        todo, found = list(names), set()
        while todo:
            name = todo.pop()
            if name not in found:
                found.add(name)
                todo += self.used_by.get(name, ())
        return found


def list_items(text: str) -> list:
    """The paths in a text that may be a list of them. A `/` between other words is a sign: `fail "a name has no / in it"`."""
    items = text.split()
    return [item for item in items if item != "/"] if len(items) > 2 else items


def without_last_slashes(path: str) -> str:
    return path[:len(path) - LAST_SLASHES.match(path[::-1]).end()]


class FolderValues:
    """Which variables may hold a folder that is or holds one of claude-crew's, for values that do not settle. A path can be
    one only when its last part is a name in the path of such a folder, so what counts of a text is the end of each of its
    words: when that is a variable, the ends of its values. holds(path) judges a path that is written out, and `runtimes` are
    the paths of the folders."""

    def __init__(self, holds, runtimes):
        self.holds, self.paths = holds, ["~/.claude/claude-crew", *(path.casefold() for path in runtimes)]
        self.parts = {"", ".", ".."}.union(*(path.split("/") for path in self.paths))
        self.folders, self.last_parts = Leads(), Leads()  # by their values: such a folder; the last part of one, behind other text
        self.has_start, self.has_child = False, False  # whether a value is the start of such a path, or something in such a folder
        self.seen = collections.defaultdict(set)  # name -> the words of its values

    def note(self, name: str, value: str) -> None:
        """O(len(value))."""
        words = set(list_items(value) or [""]) - self.seen[name]
        self.seen[name] |= words
        for word in words:
            end = self.ending(word)
            self.folders.add(name, end.names, end.is_folder)
            self.last_parts.add(name, end.names, end.is_last_part)
            self.has_start, self.has_child = self.has_start or end.is_start, self.has_child or end.is_folder or self.is_child(word)

    def may_be(self, text: str, printed) -> bool:
        """Whether a word of `text` may be such a folder. `printed` are the variables that get what a `dirname` prints.
        O(len(text)) plus the names that lead to `printed`."""
        ends = [self.ending(word) for word in text.split()]
        names = {name for end in ends for name in end.names}
        return (any(end.is_folder for end in ends) or not names.isdisjoint(self.folders.names)
                or (self.has_start or any(end.is_start for end in ends)) and (any(end.is_last_part for end in ends) or not names.isdisjoint(self.last_parts.names))
                or self.has_child and not self.folders.users(printed).isdisjoint([text, *names]))

    def ending(self, word: str) -> Ending:
        """What the end of a word may be. O(len(word))."""
        word = HOME_START.sub("~", word)
        body = without_last_slashes(word)
        found = outermost(parameters(body))
        start = word[:found[0].start if found else len(word)].partition(SUBST)[0].casefold()
        is_start = not word or bool(start) and any(path.startswith(start) for path in self.paths)
        if found and found[-1].end == len(body):
            is_folder, is_last_part = self.changed_end(body, found[-1])
            is_known = found[0].start == 0 and len(found) == 1 and self.holds(body)  # `$PWD`
            return Ending(used_names(body[found[-1].start:]), is_folder or is_known, is_last_part or found[-1].root in ("USER", "LOGNAME"), is_start)
        written = body[found[-1].end if found else 0:]
        name = written.rpartition("/")[2].casefold()
        is_last_part = "/" not in written and any(part.endswith(name) for part in self.parts) or self.matches(name)
        if found or SUBST in body:
            return Ending((), name == ".." and "/" in written, is_last_part, is_start)
        return Ending((), (is_last_part or word[:1] in ("/", "~")) and self.holds(word), is_last_part, is_start)

    def changed_end(self, text: str, last: Parameter) -> tuple:
        """(may be such a folder, may be the last part of one) for what the operator of the last Parameter of `text` makes of any
        value. `${f%/*}` is one of the `printed` ones."""
        operator = text[last.rest:last.end - 1]
        subscript = PLAIN_SUBSCRIPT.match(operator)
        operator = operator[subscript.end():] if subscript else operator
        is_list = last.root in WHOLE_CALL or bool(subscript and subscript.group() in ("[@]", "[*]"))
        if DEFAULTING.match(operator):
            ends = [self.ending(word) for given in result_words(text, last) for word in given.split() if "$" not in word]
            return ".." in operator or any(end.is_folder for end in ends), any(end.is_last_part for end in ends)
        if KEEPS_END.fullmatch(operator) or is_list and SLICE.fullmatch(operator):
            return False, False
        return not CUTS_TEXT.fullmatch(operator), True

    def matches(self, name: str) -> bool:
        """Whether the last part of a path, maybe with a glob, can be that of such a folder. A `*` or `?` at the start does not
        match a dot. O(len(name))."""
        if name in self.parts or not GLOB_SIGN.search(name):
            return name in self.parts
        if name.count("*") > 2 or len(name) > MAX_STARRED:
            return True
        glob = name.replace("[^", "[!")
        return any(fnmatch.fnmatchcase(part, glob) for part in self.parts if part.strip(".") and part[:1] != "." or name[:1] == ".")

    def is_child(self, word: str) -> bool:
        """Whether a word is a path right in such a folder: its `dirname` is one. O(len(word))."""
        folder, slash, _ = HOME_START.sub("~", without_last_slashes(word)).rpartition("/")
        return bool(slash) and folder[:1] in ("", "/", "~") and "$" not in folder and self.holds(folder or "/")


class KnownValues:
    """What the variables set in one command hold, so that `X=rm; PAGER="$X -rf d"` is judged by its text. The order and the
    branches are not followed, because an assignment may be skipped, fail (readonly), come late, or run again: a name keeps
    every text it was given, and a text with its own earlier value in it is made from each earlier one and from nothing.
    Other names in a text are read when the value is used (readings). A quoted line continuation stays in the value and goes
    when a shell reads the value as a command, so a value that holds one counts in both spellings. refers(text) tells whether
    a text names claude-crew's config or runtime: past a limit, or where an operator is not worked out, only that still
    counts (may_be_runtime)."""

    def __init__(self, refers=lambda text: False, keys=(), holds=lambda path: False):
        self.refers, self.keys, self.holds = refers, keys, holds
        self.clear()

    def clear(self, home: str = "~", repeats: bool = False, runtimes=()) -> None:
        """Forget the last command. `repeats`: the next one has a loop or a function. `runtimes`: claude-crew's folders."""
        self.values, self.unsettled, self.functions, self.home, self.repeats = {}, set(), set(), home, repeats
        self.work, self.copies = 0, 0  # characters read and written; segments that crew_guard.py has classified with values filled in
        self.uses = collections.defaultdict(set)  # name -> the names in its values
        self.holding = {pattern: set() for pattern in (RUNS_TEXT, BRACKET, SUBSTITUTES, OPENING_ESCAPE)}  # -> the names with a match in a value
        self.runtime = Leads()  # by the texts that refers()
        self.folders = FolderValues(self.holds, runtimes)
        self.fragments = Fragments(self.keys)  # of all values
        self.noted = set()  # each (name, value) that note() has seen
        self.arrays, self.list_room = {}, MAX_WORK  # name -> (size, parts) of each time it was written; what word_lists() may still cost
        self.left_out = False  # whether word_lists() has left out a list because the lists before it had used up that room
        self.in_parts = set()  # the arrays that are written in several parts
        self.partly_read = set()  # the arrays with too many parts, or too large ones, for with_skipped

    def add_arrays(self, writes: dict) -> None:
        """Keep the arrays of array_parts() for word_lists(), with their size_of(). The names of a segment share its list of
        words, which counts once. O(total length)."""
        shared = {id(part): part for parts in writes.values() for part in parts}
        sizes = {key: size_of(part) for key, part in shared.items()}
        self.in_parts.update(name for name, parts in writes.items() if len(parts) > 1)
        for name, parts in writes.items():
            entry = (sum(sizes[id(part)] for part in parts), parts)
            known = self.arrays.setdefault(name, [])
            if entry not in known:  # a nested command is read again
                known.append(entry)

    def word_lists(self, word: str) -> list:
        """The lists of words that a word which is one array (`"${NAME[@]}"`, `$NAME`) may stand for, all its words first. Unlike
        in a text, a word with blanks in it stays one word, and no limit of the texts counts. Nothing for any other word. The
        lists of one command cost at most MAX_WORK; the ones past that are `left_out`. O(length of the array) for each list."""
        used = self.array_use(word)
        if used is None:
            return []
        is_whole = word[used.rest:].strip("}") in ("", "[@]", "[*]")
        paid, inner = [parts for size, parts in self.arrays[used.root] if self.takes(LIST_COST + size)], {}
        spread = [[self.spread(part, frozenset(), inner) for part in parts] for parts in paid]
        found = dict.fromkeys(words for parts in spread for words in self.ways(used.root, parts, is_whole))
        split = [parts for name in inner for _, parts in self.arrays[name] if len(parts) > 1]  # the ones inside: each part alone
        self.partly_read.update([used.root] * any(len(parts) > 2 for parts in split))
        found.update(dict.fromkeys(tuple(part) for parts in split if self.takes(LIST_COST * len(parts)) for part in parts))
        return list(found)

    def array_use(self, word: str):
        """The Parameter that a word consists of, when that is an array of the command, or None. O(len(word))."""
        found = outermost(parameters(word)) if self.arrays and "$" in word else []
        is_one = len(found) == 1 and (found[0].start, found[0].end) == (0, len(word))
        return found[0] if is_one and found[0].root in self.arrays else None

    def joined_lists(self, words) -> list:
        """The word_lists() of every array that is only a part of one of the words: x"${NAME[@]}". O(length of the words and lists)."""
        names = dict.fromkeys(name for word in words if self.arrays and "$" in word and self.array_use(word) is None for name in used_names(word))
        return [found for name in names if name in self.arrays for found in self.word_lists("${%s[@]}" % name)]

    def uses_parts(self, text: str) -> bool:
        """Whether a text uses, also through other names, an array that is written in several parts. O(names reached), counted as work."""
        todo, seen = used_names(text) if self.in_parts else [], set()
        while todo:
            name = todo.pop()
            if name in self.in_parts or self.work > MAX_WORK:
                return True
            if name not in seen:
                seen.add(name)
                self.work += EXPAND_COST
                todo += self.uses.get(name, ())
        return False

    def spread(self, words: list, inside: frozenset, found: dict) -> list:
        """The words with those of another array in place of its name, `d=(sudo "${c[@]}")`: each array once on a way down, at most
        MAX_ROUNDS deep, and only while word_lists() may still cost that. `found` gets these names. O(length of the result)."""
        out = []
        for word in words:
            used = self.array_use(word)
            cost = sum(size for size, _ in self.arrays[used.root]) if used and len(inside) < MAX_ROUNDS else math.inf
            if used and used.root not in inside and self.takes(cost):
                found[used.root] = None
                inner = [w for _, parts in self.arrays[used.root] for part in parts for w in part]
                out += self.spread(inner, inside | {used.root}, found)
            else:
                out.append(word)
        return out

    def ways(self, name: str, parts: list, is_whole: bool) -> list:
        """The lists of words of one array: with_skipped, when the array is small enough for it; else all words and each part
        alone, and the array is `partly_read`. One that is not used as a whole (`${a[@]:1}`) may also lack its first words."""
        words = tuple(itertools.chain.from_iterable(parts))
        size, cost, out = size_of(words), cost_of_skipping(len(parts), size_of(words)), [words]
        if len(parts) > 2 and cost > MAX_WORK // 2:
            self.partly_read.add(name)
        elif len(parts) > 2 and self.takes(cost):
            out = with_skipped(parts)
        alone = dict.fromkeys(map(tuple, parts)) if len(out) < len(parts) else {}  # else each part is in `out`
        if alone and self.takes(LIST_COST * len(alone) + size):
            out += alone
        cut = range(1, 1 if is_whole else min(len(words), MAX_ORDERED))
        return out + [words[at:] for at in cut if self.takes(LIST_COST + size)]

    def takes(self, cost: float) -> bool:
        """Whether the lists of the command may still cost that much; then it is taken from what they may."""
        if cost > self.list_room:
            self.left_out = True
            return False
        self.list_room -= cost
        return True

    def add(self, event: Event) -> None:
        """O(len(value)) and the readings of the value; at most MAX_READINGS texts and MAX_DECLARED_CHARS characters are kept
        for a name."""
        for value in spellings(SUBST if event.value is None else shown(event.value)):
            self.keep(event, value)

    def keep(self, event: Event, value: str) -> None:
        name = event.name
        if event.appended:
            value = "${%s}%s" % (name, value)
        elif "$" not in value and value in self.values.get(name, ()):
            return  # a plain text that is known already changes nothing
        if (name, value) not in self.noted:
            self.noted.add((name, value))
            self.note(name, value)
        if name in self.unsettled:
            return
        before = self.values.get(name, [])
        try:
            if len(value) > MAX_DECLARED_CHARS:
                raise Unsettled
            new = self.expanded(value, lambda used, depth: before + [""], only={name})
            if event.splits:
                new += [word for text in self.expanded(value, functools.partial(self.held_ever, frozenset())) for word in text.split()]
            texts = list(dict.fromkeys(before + new + self.accumulated(name, value, before)))
            if len(texts) > MAX_READINGS or sum(map(len, texts)) > MAX_DECLARED_CHARS:
                raise Unsettled
            self.values[name] = texts
        except Unsettled:
            self.unsettled.add(name)

    def note(self, name: str, value: str) -> None:
        """What a value uses and holds, whatever its readings are. A second time changes nothing. O(len(value))."""
        if name not in WHOLE_CALL and name != ENDS:  # their words are added as $1, $2, ... too
            self.fragments.add(value)
        used = used_names(value)
        self.uses[name].update(used)
        self.runtime.add(name, used, name not in self.runtime.names and self.refers(value))
        if name not in (SHIFTED, MOVED):
            self.folders.note(name, value)
        else:  # any of $1, $2, ... may be any word of the call
            for place, leads in itertools.product(range(1, MAX_PLACES + 1), (self.runtime, self.folders.folders, self.folders.last_parts)):
                leads.add(str(place), "@", False)
        for pattern, names in self.holding.items():
            if pattern.search(value):
                names.add(name)

    def may_be_runtime(self, text: str, readings=()) -> bool:
        """True when `text`, a value that its names lead to, or one of its readings refers to claude-crew's config or runtime,
        or when values of the command that are joined could (`~/.cla` and `ude`). For a text that is cut off, skipped, or not
        worked out. O(length of the texts), and once the length of all values."""
        if not self.runtime.names.isdisjoint(used_names(text)) or self.refers(text) or any(map(self.refers, readings)):
            return True
        self.fragments.add(text)
        return self.fragments.can_make_key()

    def pieces(self, text: str) -> list:
        """At most MAX_DECLARED_VALUES of the texts that the names in `text` lead to, for a text that does not settle: a
        command in one of them still counts. O(the names and texts reached)."""
        todo, seen, out = used_names(text), set(), []
        while todo and len(out) < MAX_DECLARED_VALUES:
            name = todo.pop()
            if name not in seen:
                seen.add(name)
                out += self.values.get(name, ())
                todo += self.uses.get(name, ())
        return out[:MAX_DECLARED_VALUES]

    def accumulated(self, name: str, value: str, before: list) -> list:
        """What a loop or a function that is called again builds with `X="$X$c"`: the text after one turn for each value of the
        other names in it. O(turns * length of the result)."""
        used = set(used_names(value))
        others = {other: self.values[other] for other in used - {name} if len(self.values.get(other, ())) > 1}
        if name not in used or not others:
            return []
        text = before[-1] if before else ""
        for turn in range(max(map(len, others.values()))):
            now = {other: texts[turn:turn + 1] for other, texts in others.items()}
            now[name] = [text]
            text = self.expanded(value, lambda other, depth: now[other], only=set(now))[0]
            if len(text) > MAX_DECLARED_CHARS:
                raise Unsettled
        return [text]

    def sets(self, name: str) -> bool:
        """Whether the command gives a variable something, also when it is not known what."""
        return name in self.values or name in self.unsettled

    def held(self, name: str) -> list:
        """The texts of a name. After a `shift`, $1 may be any later positional parameter, and one above MAX_PLACES any word of
        the call, also when an expansion moves the words. $@ may be its ENDS when the command takes words off."""
        ends = [ENDS] * (name in WHOLE_CALL and (SHIFTED in self.values or TAKEN in self.values))
        if not self.unsettled.isdisjoint([name, *ends]):
            raise Unsettled
        texts = [text for each in [name, *ends] for text in self.values.get(each, ())]
        if is_far_place(name) and (SHIFTED in self.values or MOVED in self.values):
            self.spend(EXPAND_COST * len(self.values))
            for place, held in self.values.items():
                texts += held if place.isdigit() else ()
        elif SHIFTED in self.values and name.isdigit():
            self.spend(EXPAND_COST)
            for later in range(int(name) + 1, int(name) + MAX_READINGS):
                texts += self.values.get(str(later), ())
        return texts

    def held_ever(self, inside: frozenset, name: str, depth: int) -> list:
        """The texts of a name wherever the value is used, each read again. `inside` are the (name, text) that are being read:
        each assignment counts once, so that X=$Y; Y=$X ends and X=rm; Y=$X; X="$Y -rf d" is seen. When the command repeats a
        part, a text that grows on its way around (`Y=$X; X="$Y$c"`) has no end."""
        out = []
        for text in self.held(name):
            if (name, text) not in inside:
                out += self.expanded(text, functools.partial(self.held_ever, inside | {(name, text)}), depth + 1)
            elif self.repeats and any(outermost(parameters(t))[0][:2] != (0, len(t)) for _, t in inside):
                raise Unsettled
        return out

    def may_run_text(self, event: Event) -> bool:
        """False when no reading of the value can hold a command substitution, whatever its variables hold."""
        return self.may_hold(event, RUNS_TEXT)

    def may_run_subscript(self, event: Event) -> bool:
        """False when no reading of the value can hold a command substitution in a subscript, a[$(cmd)]."""
        return self.may_hold(event, BRACKET, SUBSTITUTES)

    def hold_opening_escape(self) -> bool:
        """Whether a value has an escape that `print` can turn into the start of a command substitution."""
        return bool(self.holding[OPENING_ESCAPE])

    def may_hold(self, event: Event, *patterns) -> bool:
        """False when, for one of the patterns, neither the value nor any variable it uses has a match. O(what the values use),
        counted as work; O(len(value)) when no variable has a match at all."""
        texts = spellings(event.value)
        missing = [pattern for pattern in patterns if not any(map(pattern.search, texts))]
        if not all(self.holding[pattern] for pattern in missing):
            return False
        todo, seen = used_names(texts[-1]) + [event.name] * event.appended, set()
        while missing and todo:
            name = todo.pop()
            if name not in seen:
                seen.add(name)
                missing = [pattern for pattern in missing if name not in self.holding[pattern]]
                if self.work > MAX_WORK:
                    return True
                self.work += EXPAND_COST
                todo += self.uses.get(name, ())
        return not missing

    def readings(self, event: Event):
        """The texts that the variable of `event` may hold after it, or None when they do not settle. The one rule: a
        ${NAME...} is what is written, a known value of NAME, also as its operator changes it, or the word of the operator, and
        each of those is read again. At most MAX_READINGS texts and MAX_WORK characters."""
        written = [*spellings(event.value)] + (self.values.get(event.name, []) if event.appended else [])
        try:
            if event.appended and event.name in self.unsettled:
                raise Unsettled
            texts = dict.fromkeys(written)
            for text in written:
                texts.update(dict.fromkeys(self.expanded(text, functools.partial(self.held_ever, frozenset()))))
        except Unsettled:
            return None
        return list(texts) if len(texts) <= MAX_READINGS else None

    def expanded(self, text: str, held, depth: int = 0, only=None) -> list:
        """The texts that `text` may be once every parameter in it, or those of the names in `only`, are replaced by what
        held(name, depth) gives and by the words of their operators."""
        self.spend(len(text) + EXPAND_COST)
        if depth > MAX_ROUNDS:
            raise Unsettled
        found = [p for p in parameters(text) if only is None or p.root in only]
        return self.combined(text, {p: self.choices(text, p, held, depth, only) for p in outermost(found)})

    def choices(self, text: str, parameter: Parameter, held, depth: int, only) -> list:
        """What one parameter of `text` may be: what its name holds (or what the inner one of ${${NAME}...} may be), the word,
        and itself when there is none of these or when its operator holds text that a prompt or a path runs."""
        written = text[parameter.start:parameter.end]
        if parameter.name:
            out = list(held(parameter.name, depth))
            if written[1] != "{" and parameter.end > parameter.rest:  # the [subscript] of `$NAME[1]` is text in bash
                subscripts = self.expanded(text[parameter.rest:parameter.end], held, depth + 1, only)
                if len(out) * len(subscripts) > MAX_READINGS:
                    raise Unsettled
                out += [value + subscript for value in out or [text[parameter.start:parameter.rest]] for subscript in subscripts]
        else:
            out = self.expanded(text[parameter.start + 2:parameter.rest].lstrip("=~^"), held, depth + 1, only)
            out += ["${" + inner + text[parameter.rest:parameter.end] for inner in out if inner[:1] in (" ", "\t", "\n", "|")]  # `${$x rm d; }`
        operator = text[parameter.rest:parameter.end - 1]
        subscript = PLAIN_SUBSCRIPT.match(operator)
        operator = operator[subscript.end():] if subscript else operator
        unsure = bool(subscript and re.search("[,(]", subscript.group())  # zsh cuts characters or words out of the value
                      or MODIFIERS.fullmatch(operator) and any(letter in self.values for letter in operator[1::2]))
        is_list = parameter.root in WHOLE_CALL or bool(subscript and subscript.group() in ("[@]", "[*]"))
        if operator and out and not DEFAULTING.match(operator) and not (is_list and SLICE.fullmatch(operator)):  # of a list: some of its words
            changed_values = self.changes(is_list, out, self.expanded(operator, held, depth + 1, only))
            unsure = unsure or not changed_values
            out += changed_values
        if unsure and out:
            out.append(NOT_WORKED_OUT)
        for word in result_words(text, parameter):
            out += self.expanded(word, held, depth + 1, only)
        if not out or RUNS_TEXT.search(written):
            out.append(written)
        return list(dict.fromkeys(out))

    def changes(self, is_list: bool, values: list, operators: list) -> list:
        """What the operators make of the values, or nothing when one of them cannot be worked out. `~` and $HOME count as the
        folder they are, because a pattern or an offset sees that. An operator on a list ($@, ${NAME[@]}) changes each word."""
        out = []
        for value, operator in itertools.product(values, operators):
            self.spend(10 * len(value) + len(operator))
            real, operator = (HOME_START.sub(lambda _: self.home, text) for text in (value, operator))
            words = [changed(word, operator) for word in (real.split(" ") if is_list else [real])]
            if None in words:
                return []
            result = " ".join(words)
            out.append(value if result == real else result)
        return out

    def combined(self, text: str, choices: dict) -> list:
        """`text` with each Parameter in `choices` replaced, in every combination. The same parameter, written the same way,
        has the same value everywhere in a text."""
        if not choices:
            return [text]
        by_text, count = {}, 1
        for p, options in choices.items():
            key = text[p.start:p.end]
            if key not in by_text:
                by_text[key] = options
                count *= len(options)
                if count > MAX_READINGS:
                    raise Unsettled
        out = {}
        for picked in itertools.product(*by_text.values()):
            values, parts, at = dict(zip(by_text, picked)), [], 0
            for p in choices:
                value = values[text[p.start:p.end]]
                self.spend(len(value))
                parts += [text[at:p.start], value]
                at = p.end
            out["".join(parts + [text[at:]])] = None
            self.spend(len(text))
        return list(out)

    def spend(self, characters: int) -> None:
        self.work += characters
        if self.work > MAX_WORK:
            raise Unsettled


# ssh with nothing but identity, port, config, and display options: what a git or rsync ssh command usually is. No
# destination, no command, and no option that starts a program (ProxyCommand, LocalCommand, KnownHostsCommand,
# PKCS11Provider, -I, -J), forwards, or writes a file (-E). A `$NAME` may hold more: every reading of a value is checked.
_SSH_FILE = r"(?:\$NAME(?!\w)|\$\{NAME(?::?-(?:\$NAME(?!\w)|[\w./~@%+:-])*)?\}|[\w./~@%+:-])+".replace("NAME", NAME)
_SSH_OPTION = (r"-[46aCkKqTvx]+|-p[ \t]*[0-9]+|-[iF][ \t]*(?!-)(?:FILE|'FILE'|\"FILE\")"
               r"|-o[ \t]*(?i:(?:IdentitiesOnly|StrictHostKeyChecking|BatchMode|Port|ConnectTimeout|ConnectionAttempts|LogLevel|"
               r"ServerAliveInterval|ServerAliveCountMax|AddressFamily|Compression|AddKeysToAgent|PasswordAuthentication|"
               r"PubkeyAuthentication|PreferredAuthentications|HostKeyAlgorithms|PubkeyAcceptedKeyTypes|"
               r"PubkeyAcceptedAlgorithms)=[\w,.+@-]+|IdentityFile=FILE|(?:User|Global)KnownHostsFile=/dev/null)").replace("FILE", _SSH_FILE)
PLAIN_SSH = re.compile(rf"[ \t]*(?:/usr/bin/)?ssh(?:[ \t]+(?:{_SSH_OPTION}))*[ \t]*", re.A)


def plain_ssh(value: str) -> bool:
    """True for `ssh`, `ssh -i KEY`, `ssh -i ~/.ssh/k -o IdentitiesOnly=yes -p 22`, one per line. O(len(value))."""
    return all(PLAIN_SSH.fullmatch(line) for line in value.split("\n"))


def shown(value: str) -> str:
    """A word's value as the program that gets it reads it: the lexer's mark for a single-quoted `$` is a `$` again."""
    return value.replace(SQ_DOLLAR, "$")


def without_expansions(word: str) -> str:
    """What a word is when every expansion in it is empty: `rm$Z` is `rm`, `$HOME/bin/edit` is `/bin/edit`. O(len(word))."""
    return EXPANSION.sub("", word)
