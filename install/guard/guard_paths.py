"""crew-guard's path matcher: does a text name claude-crew's runtime folder, where the guard, the mode, and the decision
files live? names_runtime(text, role, places) folds the text once and looks at it with `..` as written and with `..`
resolved.

What matches is the exact folder: `.claude/claude-crew` of any project, or `<config>/claude-crew` of this install in any
spelling. A checkout called claude-crew, `claude-crew-<stamp>`, or `/src/claude/claude-crew` when the config folder is
`/claude`, is not it. A glob that is meant for the folder (`~/.claude/claude*/x`) counts as its name; one for any
name (`~/.claude/*/x`) does not. Two things are not seen: a name built from pieces or decoded in code (`'claude-' + 'crew'`,
`\\x2d`), and a config folder that stands in another word than the code that joins it (`python3 -c '...argv[1]...' <config>`).

Pure functions; the environment comes in as a Places. Only `spellings` and `working_folders` look at the disk, to follow
links in the folders of a Places, and both are cached. The patterns do not depend on the working folder, so a command with
many `cd`s builds them once. All matching is linear in the text. Standard library only; Python 3.8+.
"""
from __future__ import annotations

import fnmatch
import functools
import os
import posixpath
from typing import NamedTuple

from guard_lazy import re, string

# What a text is, which decides where a path may start and end in it:
PATH = "path"    # a whole file path, as an edit tool gets it
WORD = "word"    # a word of a command that is none of the others
CODE = "code"    # a program: python -c, perl -e, node -e, an awk program
SED = "sed"      # a sed script: `w<file>` needs no space

CREW = "claude-crew"
ABOVE, INSIDE, UNKNOWN = "above", "inside", "unknown"  # link_source()
SAFE_VAR_VALUE = "/safe-var"  # crew_guard's resolve() writes a well-known variable ($HOME, $PWD, ...) as /safe-var.NAME.
ANCHOR = "\x06"  # put before each folder that replaces a variable, `~`, or a leading `..`: an absolute path starts here
ROOT = "\x07"    # left where `..` climbed over text that may be the start of a path: `open('/../opt/x'`
NAME = r"\w.~\-"  # what can stand in a path part; any other character may come right before or after a path in code
MAX_NAME = 256   # file systems allow 255 characters: a longer path part is never one of the folders looked for
MAX_GLOB = 1024  # a longer glob with a `[` counts as a match: fnmatch looks for the `]` of each one up to the end
MAX_LINK_NAMES = 32  # a glob is compared with so many link names; with more of them it counts as a match
MAX_FOLLOWED = 256   # so many folders are worked out for links that lead through other links; with more, a link leads anywhere
MAX_LINKED = 4096    # PATH_MAX on Linux: a longer source of a link is not followed, and the link leads anywhere
UNKNOWN_FOLDER = "\x00"  # the first part of a relative path when the working folder is not known
SLASHES = re.compile(r"/(?:\.?/)+")            # `//`, `/./`
ESCAPED_SPACE = re.compile(r"\\[abfnrtv0]")    # `\n` in a string of a program: no part of a path
ENDS_A_NAME = re.compile(f"[{NAME}]$")
GLOB = re.compile(r"[*?\[]")
ORDINARY = re.compile(r"(?!\.{1,2}\Z)[\w.+,@=-]+")
VARIABLE = re.compile(r"\$([A-Za-z_]\w*)")
SET = re.compile(r"\[!?\]?[^\]/]*\]")
RANGE = re.compile(r"(.)-(.)")
POSIX_CLASS = re.compile(r"\[:([a-z]+):\]|\[=(.)=\]|\[\.(.)\.\]")
POSIX_CLASS_CHARS = {"alpha": "a-zA-Z", "lower": "a-z", "upper": "A-Z", "digit": "0-9", "alnum": "a-zA-Z0-9",
                     "xdigit": "0-9A-Fa-f", "word": "a-zA-Z0-9_", "blank": " \t", "space": " \t\n\r\f\v"}
IN_A_SET = r"(?:[^\]/\[]|\[(?![:=.])){0,256}"  # both limits keep the time linear; a longer set is not read for certain
CLASS_SET = re.compile(rf"\[[!^]?\]?{IN_A_SET}(?:(?:\[:[a-z]+:\]|\[=.=\]|\[\..\.\]){IN_A_SET}){{1,8}}\]")  # a whole set that holds a class
CLASS_OPENER = re.compile(r"\[[:=]|\[\.(?:[^\]]|\]\.\])")  # what may start a class; `[.]` is a plain set
PATH_PART = re.compile(r"[^/]+")
NAME_RUN = re.compile(rf"(?:{CLASS_SET.pattern}|[^\s/'\"();,])+")  # one part of a path, also in the text of a program (`a[:3]` there is no class)
MAX_CLASS_PART = 256  # a longer part with a class counts as a glob for any name
CLASS_MARK = "\x0e"  # glob_text() leaves it in a set that had a POSIX class, for picks_out()
ANY_PRINTABLE = " -~"  # punct, graph, print, cntrl, and unknown classes: every printable ASCII character (fail closed)
WILDCARD = re.compile(r"[*?]")
LEADING_DOTS = re.compile(r"(?:\.{1,2}(?:/|\Z))+")
PATH_RUN = re.compile(r"[^\s'\"`;&|<>(),:=]+")  # a path in any text; a space or a sign inside one only makes it shorter
REPLACED_SIGNS = ("$", "\x01", "~", SAFE_VAR_VALUE, "/proc/", "/system/volumes/data", "/localhost")  # each match of replaced_pattern() has one
UNRESOLVED = re.compile(r"[$`\x00\x05]")  # a variable, or a substitution as the lexer marks it
# A relative path up to its last `../`: `../`, `x/../../`. What climbs leads somewhere only with the working folder.
RELATIVE = rf"(?<![{NAME}/$}}{ANCHOR}])"
CLIMB = re.compile(rf"{RELATIVE}(?:[{NAME}]+/)*\.\./")
LEADING_CLIMB = dict.fromkeys((PATH, WORD, CODE), re.compile(rf"{RELATIVE}(?:\.\./)+"))
LEADING_CLIMB[SED] = re.compile(rf"(?:{RELATIVE}|(?<=[rw]))(?:\.\./)+")
# The config folder by variable or `~`; with a claude-crew part or a runtime file name in the same text it is a match.
CONFIG_SPELLINGS = ("$claude_config_dir", "${claude_config_dir", "$home/.claude", "${home}/.claude", "~/.claude")
CREW_PART = re.compile(r"(?:^|/)claude-crew(?:/|$)")
PIECE = r"(?<=['\"`})\]])/?"  # code: the start of a string, or of the text after an inserted value
OPTION = r"(?:-\w*)?"    # an option letter and its value in one word: `-t/opt/x`

START = {WORD: rf"(?<![{NAME}/]){OPTION}", SED: rf"(?:(?<![{NAME}/]){OPTION}|(?<=[rw]))"}
START.update({PATH: START[WORD], CODE: START[WORD]})
# A relative path. Prose may hold one after a space, and `s|.claude/claude-crew|x|` as a pattern
START_RELATIVE = {WORD: rf"(?:^|(?<={ANCHOR}))(?:\./)?", CODE: rf"{START[WORD]}(?:\./)?", SED: rf"(?:^|(?<=[{ANCHOR}\s'\"`>;&(rw]))(?:\./)?"}
START_RELATIVE[PATH] = START_RELATIVE[WORD]
END = {WORD: rf"(?=[/'\"{ANCHOR}]|\n?\Z)", CODE: r"(?![\w.-])", SED: rf"(?=[/'\"`\s;&()<>{ANCHOR}]|\Z)"}
END[PATH] = END[WORD]
END_ELSEWHERE = rf"(?=[/{ANCHOR}]|\n?\Z)"  # `/other/.claude/claude-crew` is not this install: only a path into it counts
LOCAL_FILE = {WORD: r"claude-crew\.local", PATH: rf"(?:^|/)claude-crew\.local\.json(?=\Z|{ANCHOR})"}
LOCAL_FILE.update({CODE: LOCAL_FILE[WORD], SED: LOCAL_FILE[WORD]})


class Places(NamedTuple):
    """The environment a command runs in; "" or None for what is not known."""
    home: str
    config: str = ""     # CLAUDE_CONFIG_DIR; "" is <home>/.claude
    project: str = ""    # CLAUDE_PROJECT_DIR, or the working folder when that is not set
    cwd: str = ""        # leave it out when an earlier `cd` makes it unknown
    runtime_names: tuple = ()  # the names of the runtime files, lower case, as globs: "mode.json", "crewoff*.json"
    variables: tuple = ()      # (name, folder) of other variables that may lead there: ("XDG_CONFIG_HOME", "/home/u/.config")


class Links(NamedTuple):
    """What the links and moves in one command may make another name of a runtime folder, for through_link()."""
    names: frozenset    # last parts of the paths they name; "l/..": only with a `..` after it; "", "/": a path that starts
                        # with claude-crew, or with /claude-crew
    folders: frozenset  # the real folders, as tuples of parts: a path through one of them is judged as it is
    any_name: bool      # there is a link whose name or source is not known


class Spellings(NamedTuple):
    """What to look for. Folders are absolute, lower case, without a `/` at the end; "" is /."""
    runtimes: frozenset   # the runtime folders: of this install, of the project, and <home>/.claude/claude-crew
    configs: tuple        # its config folder
    installed: frozenset  # the runtime folders without that of the project when the project has none: what a delete can take
    from_home: tuple      # the runtime folders relative to the home folder
    hints: tuple          # a text without any of these names no runtime folder: the last part of each, and what leads into one
    depth: int            # path parts to keep of a path that `..` leaves again
    values: dict          # variable name -> folder
    home: str
    replaced: object      # the pattern of everything `anchored` replaces
    is_runtime_name: object
    modules: frozenset    # the names of the runtime files without a suffix: a folder called so runs in place of the module
    parts: frozenset      # every name on the way to a runtime or config folder, and `.claude`


def names_runtime(text: str, role: str, places: Places) -> bool:
    """True when `text`, read as `role`, names a runtime folder, something in one, or claude-crew.local.json.
    O(len(text)), and one substring search when the text has no glob and the name is not in it at all."""
    lowered, known = text.casefold(), known_places(places)
    if any(hint in lowered for hint in hints(places)):
        if holds_runtime(forms(text, role, places), role, places) or (role == CODE and joins_runtime(fold(text, role), places)):
            return True
    if glob_can_name_runtime(text, role, places) and holds_runtime(written_out(text, role, places), role, places):
        return True
    return names_config_file(text, role, known)


def holds_runtime(texts, role: str, places: Places) -> bool:
    """True when one of the forms() of a text has the path of a runtime folder in it. O(total length)."""
    pattern, relative = runtime_patterns(role, places._replace(cwd=""))
    return any(pattern.search(form) or any(leads_to_runtime(found.group("path"), places, known_places(places)) for found in relative.finditer(form))
               for form in texts)


def glob_can_name_runtime(text: str, role: str, places: Places) -> bool:
    """A cheap test for a text with globs: the last name of a runtime folder is in it, or a glob that is meant for that name.
    O(len(text))."""
    if not GLOB.search(text):
        return False
    folded = fold(glob_text(text, role), role)
    names ={CREW} | {runtime.rpartition("/")[2] for runtime in known_places(places).runtimes}
    return any(name in folded for name in names) or any(
        matches_part(name, glob) and picks_out(name, glob) for part in folded.split("/") if GLOB.search(part)
        for glob in paths_in(part) for name in names)


def written_out(text: str, role: str, places: Places) -> tuple:
    """The forms() of a text with globs, with each glob that is meant for a runtime folder replaced by the name it can match:
    what is locked is the same as when the path is written without globs. O(len(text))."""
    runtimes = [tuple(runtime.split("/")) for runtime in known_places(places).runtimes]
    below_here = [runtime[folder.count("/") + 1:] for folder in working_folders(places.cwd) for runtime in runtimes
                  if "/".join(runtime).startswith(f"{folder}/")]

    def named(path: str) -> str:
        return ANCHOR.join(name_folders(part, runtimes if part.startswith("/") else below_here) if GLOB.search(part) else part
                           for part in path.split(ANCHOR))
    found = forms(glob_text(text, role), role, places)
    return tuple(dict.fromkeys(way for form in found for way in (named(form), PATH_RUN.sub(lambda run: named(run.group()), form)) if way != form))


def name_folders(path: str, folders) -> str:
    """A path with globs, with the names of the first of `folders` (tuples of parts) that its start can match, or else of a
    `.claude/claude-crew` anywhere in it; a `**` also stands for no folder at all. The glob for the last name must be meant
    for it (picks_out): `*` and `[a-z]*` are for any folder. O(len(path)) for a fixed set of folders."""
    start = "./" if path.startswith("./") else ""
    parts = path[len(start):].split("/")
    for way in (parts, [part for part in parts if part != "**"]):
        spots = [(0, names) for names in folders]
        spots += [(at - 1, (".claude", CREW)) for at, part in enumerate(way) if at and matches_part(CREW, part) and picks_out(".claude", way[at - 1])]
        for at, names in spots:
            end = at + len(names)
            if names and len(way) >= end and all(map(matches_part, names, way[at:end])) and picks_out(names[-1], way[end - 1]):
                return start + "/".join([*way[:at], *names, *way[end:]])
    return path


def forms(text: str, role: str, places: Places) -> tuple:
    """The folded text with `..` as written, and with `..` resolved: the strings for any check that looks for a path. Each
    known variable and `~`, and what a relative path climbs to, is an absolute path with ANCHOR in front. A climb after a
    name has two readings, each a form of its own: in `/opt/x/a b/../../y` the `b/../../` is in the middle of a path, in
    `cp a b/../../y` it starts one. A working folder that is a link gives the forms from the folder it names, too: `..`
    leads out of that one."""
    known, folded, found = known_places(places), fold(text, role), {}
    for cwd in working_folders(places.cwd) or ("",):
        written = anchored(folded, places._replace(cwd=cwd or places.cwd), known)
        readings = (climbed(written, LEADING_CLIMB[role], cwd), climbed(written, CLIMB, cwd)) if places.cwd and ".." in written else (written,)
        found.update(dict.fromkeys((written, *(resolved(reading, known.depth) for reading in dict.fromkeys(readings)))))
    return tuple(found)


def leads_to_runtime(relative: str, places: Places, known: Spellings) -> bool:
    return any(f"{folder}/{relative.replace(ROOT + '/', '')}" in known.runtimes for folder in working_folders(places.cwd))


@functools.lru_cache(maxsize=4096)
def absolute(path: str, places: Places) -> str:
    """One plain path, folded, absolute, and normalized; "" is /. A relative one counts from / when the working folder is
    not known. O(len(path))."""
    return clean(rooted(path, places))


@functools.lru_cache(maxsize=4096)
def rooted(path: str, places: Places) -> str:
    """absolute() with each `..` left in: the shell takes it from where the folder before it really is."""
    full = anchored(fold(path, PATH), places, known_places(places)).lstrip(ANCHOR)
    return (full if full.startswith("/") else f"{clean(places.cwd or '/')}/{full}").rstrip("/")


def link_source(path: str, places: Places) -> str:
    """What a link to `path`, or the folder moved, gives another name: ABOVE (a runtime folder or a folder above one; also
    `.claude` of any project, and a glob that can match one), INSIDE (a folder in the config folder: `..` leads out of it to
    the runtime folder), UNKNOWN (a variable or a substitution), or "". O(len(path)) for a fixed set of runtime folders."""
    full, known = absolute(path, places), known_places(places)
    parts = full.split("/")
    if matches_part(".claude", parts[-1]) or any(starts_with(runtime.split("/"), parts) for runtime in known.runtimes):
        return ABOVE
    if not path.startswith(("/", "~", "$")):  # it counts from the folder of the link, or from one that is not known
        below = clean(LEADING_DOTS.sub("", path)).split("/")[1:]
        if (not below and not places.cwd) or (below and any(starts_with(config.split("/")[-len(below):], below) for config in known.configs)):
            return ABOVE
    if UNRESOLVED.search(full):
        return UNKNOWN
    return INSIDE if any(full.startswith(runtime.rpartition("/")[0] + "/") for runtime in known.runtimes) else ""


def starts_with(folder: list, parts: list) -> bool:
    return len(folder) >= len(parts) and all(map(matches_part, folder, parts))


def linked_names(operands, above, kinds) -> Links:
    """The Links of a command, from the absolute() form of every operand of its link commands, of the sources that are ABOVE,
    and the kinds of all sources. O(total length)."""
    names = {operand.rpartition("/")[2] for operand in operands} - {""}
    for name in list(names):
        runs = PATH_RUN.findall(name)
        if runs != [name]:  # `my l`, `l(`: in a longer text only what follows its last sign is seen as a path
            names |= {*runs[-1:], "/"}
    if kinds == {INSIDE}:
        names = {f"{name}/.." for name in names}  # `ln -s ~/.claude/skills l`: only `l/../claude-crew` leads out of it
    if ABOVE in kinds:
        names.add("")
    return Links(frozenset(names), frozenset(tuple(path.split("/")) for path in above), kinds != {INSIDE})


def has_crew(text: str) -> bool:
    """True when through_link() can be true for `text`: a cheap test before the links are read. O(len(text))."""
    return CREW in text.casefold().replace("\\-", "-")


def through_link(text: str, links: Links, places: Places) -> bool:
    """True when a path in `text` can lead to a runtime folder through one of the links: it passes a name of `links` and
    then a claude-crew part, or it is `claude-crew/<runtime file or module>` below anything, for a link whose name is not
    known. The order of the commands, chains of links, and the working folder do not matter. O(len(text))."""
    known = known_places(places)

    def without_source(found) -> str:
        """`ln -s /src/claude-crew/tmp/home h`: a linked folder above the runtime, written as it is, is no path through a link."""
        run = found.group().rstrip("/")
        is_source = CREW in run and not run.endswith(f"/{CREW}") and tuple(run.split("/")) in links.folders
        return "" if is_source and any(runtime.startswith(f"{run}/") for runtime in known.runtimes) else found.group()

    for run in (PATH_RUN.sub(without_source, fold(text, WORD)), *PATH_RUN.findall(PATH_RUN.sub(without_source, fold(text, CODE)))):
        parts = run.split("/")
        if CREW not in parts:
            continue
        if links.any_name and any(part == CREW and known.is_runtime_name(child) or part == CREW and child.partition(".")[0] in known.modules
                                  for part, child in zip(parts, parts[1:])):
            return True
        last = len(parts) - 1 - parts[::-1].index(CREW)
        last_up = max((at for at, part in enumerate(parts[:last]) if part == ".."), default=-1)
        if parts[:last] == [] and "" in links.names or parts[:last] == [""] and "/" in links.names:
            return True
        for at, part in enumerate(parts[:last]):
            if part and (part in links.names or at < last_up and f"{part}/.." in links.names) and tuple(parts[:at + 1]) not in links.folders:
                return True
    return False


class LinkCommand(NamedTuple):
    """One ln, mv, or cp -s as crew_guard reads it. Paths are absolute(); names are the last parts of paths, as written."""
    paths: frozenset    # every operand
    above: frozenset    # the sources that are ABOVE
    kinds: frozenset    # the kinds of all sources
    sources: frozenset  # every source, also with its links followed and from the folder of the link
    targets: frozenset  # names a link can have
    own: frozenset      # names of the sources: the link has that name when the target is a folder
    loose: frozenset    # the sources that are not known: a variable, a glob, or a relative one without a known folder
    made: frozenset     # the paths the links can have, absolute()
    followed: frozenset  # the sources that can pass through another link, rooted()
    renames: frozenset  # the sources of an mv, which gives a link another name but makes none


class Routes(NamedTuple):
    """Where the links of one command lead, for routes_taken(). A tail is the way from a folder down to a runtime folder, as
    parts: (".claude", "claude-crew") for the home folder, () for a runtime folder and all below it."""
    links: LinkCommand     # of all link commands together
    tails: dict            # climbs -> tails from that many folders above a linked folder; 0 is the linked folder
    to_root: int           # with so many climbs or more a path counts from /
    inside: int            # up to so many climbs a path stays in a runtime folder; -1 when it never is in one
    ends: frozenset        # every end of the path of a runtime folder: for `..` where the folder is not known
    config_ends: frozenset  # those from the config folder on: for a link to a variable
    is_loose: bool         # a linked folder is not known, or it is reached through another link
    has_open_name: bool    # the name of a link is a variable, a glob, or find's {}

    def after(self, climbs: int) -> set:
        """The tails from `climbs` folders above a linked folder."""
        found = self.tails.get(climbs, set()) | (self.tails.get(self.to_root, set()) if climbs >= self.to_root else set())
        return found | ({()} if climbs <= self.inside else set())


class PathParts(NamedTuple):
    """A path as parts from / on; a relative one counts from the working folder, or from UNKNOWN_FOLDER."""
    written: list  # as written
    parts: list    # folded
    given: int     # so many of them are the working folder
    is_open: bool  # the path ends in a slash


def routes_of(commands, places: Places) -> Routes:
    """The Routes of all link commands of a command. O(sources * depth) for a fixed set of runtime folders."""
    links = LinkCommand(*(frozenset().union(*found) for found in zip(*commands)))
    linked, is_known = follow_links(commands)
    runtimes = [tuple(runtime.split("/")) for runtime in known_places(places).installed]
    folders, tails, inside_climbs = {tuple(source.split("/")) for source in linked}, {}, -1
    for folder in folders:
        for runtime in runtimes:
            shared = next((at for at, (name, part) in enumerate(zip(runtime, folder)) if not matches_part(name, part)), min(len(runtime), len(folder)))
            for kept in range(1, shared + 1):
                tails.setdefault(len(folder) - kept, set()).add(runtime[kept:])
            if shared == len(runtime):
                inside_climbs = max(inside_climbs, len(folder) - len(runtime))
        if matches_part(".claude", folder[-1]):
            tails.setdefault(0, set()).add((CREW,))
    is_chain = any(part in links.targets for folder in folders for part in folder[1:-1])
    ends = frozenset(runtime[at:] for runtime in runtimes for at in range(1, len(runtime)))
    if not is_known:
        tails.setdefault(0, set()).update(ends, {()})
    return Routes(links, tails, min((len(folder) - 1 for folder in folders), default=0), inside_climbs, ends,
                  frozenset(runtime[at:] for runtime in runtimes for at in (-2, -1)), is_chain or bool(links.loose),
                  any(UNRESOLVED.search(name) or GLOB.search(name) or "{}" in name for name in links.targets))


def follow_links(commands) -> tuple:
    """(every folder a link can lead to, whether that is all of them). A source that passes through a link of the command
    (`ln -s /home r; ln -s r/u h`) counts with that link followed as well, each command once on a way, and a `..` is taken
    from where the folder before it leads. O(total length of the sources), and at most MAX_FOLLOWED more steps."""
    made = {}
    for number, command in enumerate(commands):
        if not command.renames or not command.renames.isdisjoint(made):  # `mv a b` matters when `a` is a link
            for path in command.made:
                made.setdefault(path, []).append((number, command.followed))
    found, seen = set().union(*(command.sources for command in commands)), set()
    sources = set().union(*(command.followed for command in commands)) if made else set()
    if any(len(source) > MAX_LINKED for source in sources):
        return found, False
    queue = [(source, frozenset()) for source in sources]
    left = len(queue) + MAX_FOLLOWED
    while queue:
        path, used = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        climb = f"{path}/".find("/../")
        head = path if climb < 0 else path[:climb]
        ways = [(f"{folder}{path[at:]}", used | {number}) for at, number, folders in links_on(head, made) if number not in used for folder in folders]
        if climb < 0:
            found.add(path)
        else:
            ways.append((head.rpartition("/")[0] + path[climb + 3:], used))
        left -= len(ways) + (len(made) // MAX_LINK_NAMES if GLOB.search(path) else 0)
        if left < 0:
            return found, False
        queue += ways
    return found, True


def links_on(path: str, made: dict):
    """Yield (end, number of the command, its sources) for each link that is `path` or a folder above it, or that a glob in
    the path can match."""
    parts, ends = path.split("/"), [found.start() for found in re.finditer("/", path)][1:] + [len(path)]
    if GLOB.search(path):
        names = [link for link in made if starts_with(link.split("/"), parts[:link.count("/") + 1]) and link.count("/") < len(parts)]
        hits = [(ends[link.count("/") - 1], link) for link in names]
    else:
        hits = [(at, path[:at]) for at in ends if path[:at] in made]
    for at, link in hits:
        for number, folders in made[link]:
            yield at, number, folders


def routes_taken(kept: str, folded: str, routes: Routes, places: Places):
    """Yield (rest, tail) for each way a path can lead through a link to a runtime folder: `rest` is what follows the link,
    and it agrees with `tail` as far as both go. A delete takes the runtime folder with it then; a write lands in it when
    `rest` is not the shorter one. The path comes as written and folded, both with the brackets of its globs as fnmatch reads
    them. The shell takes `..` from the real parent of a linked folder. When that is not known, because a folder below the
    link may be a link too or the source is loose, each end of a runtime path counts. O(length of the path) for a fixed set
    of runtime folders."""
    path = path_parts(kept, folded, places)
    if ".." in path.parts:
        last = first = len(path.parts) - 1 - path.parts[::-1].index("..")
        while first > 1 and path.parts[first - 1] == "..":
            first -= 1
        climbs, link = last - first + 1, first - 1
        if last + 1 < len(path.parts):  # rm refuses a path that ends in `..`
            yield from agreeing(path, last + 1, range(max(link, 0), first), routes.after(climbs), routes)
            yield from agreeing(path, last + 1, range(first if routes.is_loose or path.parts[link] == UNKNOWN_FOLDER else link), routes.ends, routes)
        path = path_parts(posixpath.normpath(kept), posixpath.normpath(folded), places)._replace(is_open=path.is_open)
    direct = routes.after(0)
    for at in range(len(path.parts) if path.is_open else len(path.parts) - 1):
        # after `cd h/x` a relative path can start anywhere on the way down
        tails = {tail[skip:] for tail in direct for skip in range(len(tail))} if path.parts[at] == UNKNOWN_FOLDER else direct
        yield from agreeing(path, at + 1, (at,), tails, routes)
        if UNKNOWN in routes.links.kinds:
            yield from (found for found in agreeing(path, at + 1, (at,), routes.config_ends, routes) if spells_out(*found))


def agreeing(path: PathParts, start: int, positions, tails, routes: Routes):
    """(rest, tail) for each of `tails` that agrees with the path from `start` on, when a part at one of `positions` can be a
    link. The names are looked at last, so a glob is compared with them only when the rest agrees. When only a variable or an
    unknown working folder can be the link, the rest must spell out the config folder, or claude-crew for a link into it."""
    deepest = max(map(len, routes.ends), default=0)
    rest, as_written = path.parts[start:start + deepest], path.written[start:start + deepest]
    found = [tail for tail in tails if all(map(matches_part, tail, rest)) or all(map(matches_part, tail, as_written))]
    kinds = {link_kind(path, at, routes) for at in positions} if found else set()
    is_after_cd = not routes.links.kinds <= {UNKNOWN} and any(path.parts[at] == UNKNOWN_FOLDER for at in positions)
    for tail in found:
        if "link" in kinds or ("maybe" in kinds and (len(tail) > 1 or is_after_cd) and spells_out(rest, tail)):
            yield rest, tail


def spells_out(rest, tail) -> bool:
    """True when `rest` names a part of `tail`: as it is, as a glob that is meant for it (`claude-cre?`), or as a glob for a
    dot folder, which must start with the dot."""
    return any(name.startswith(".") or picks_out(name, part) for name, part in zip(tail, rest))


@functools.lru_cache(maxsize=4096)
def picks_out(name: str, part: str) -> bool:
    """True when `part`, which matches `name`, is meant for it: the name itself, or a glob that does not match any name. A
    glob for any name (`*`, `[a-z]*`, eleven `?`) also matches `aaa...`, `bbb...`, and so on to `zzz...` of the same length;
    `[c]*`, `[c-c]*`, and `[a-m]*` do not. One with a POSIX class (`[[:alpha:]]*`) always counts as meant for the name: it is
    rare, and v0.4.7 locked it. 26 matches at most, for each glob once."""
    if name == part or len(part) > MAX_GLOB:
        return True
    dot, glob = "." if name.startswith(".") else "", glob_text(part)
    return CLASS_MARK in glob or not all(fnmatch.fnmatchcase(dot + letter * (len(name) - len(dot)), glob) for letter in string.ascii_lowercase)


def at_worst(path: str) -> str:
    """The path with claude-crew for each part that is a glob for any name. O(len(path))."""
    return "/".join(CREW if GLOB.search(part) and not picks_out(CREW, part) else part for part in path.split("/"))


def held_ways(path: str, places: Places) -> set:
    """What goes away with the folder at `path` when it is a runtime folder or holds one: for each runtime folder in it, the
    names from its own down to that one, as a tuple; empty when it holds none. When only the end of the path is known (after
    a variable, find's {}, or an unknown working folder), it must name the config folder. O(len(path)) for a fixed set of
    runtime folders."""
    parts, installed = absolute(path, places).split("/"), [runtime.split("/") for runtime in known_places(places).installed]
    is_loose = not places.cwd and not path.startswith(("/", "~", "$"))
    found = set() if is_loose else {tuple(runtime[len(parts) - 1:]) for runtime in installed if starts_with(runtime, parts)}
    known_from = max((at + 1 for at, part in enumerate(parts) if UNRESOLVED.search(part) or "{}" in part or part.startswith(SAFE_VAR_VALUE[1:])),
                     default=1 if is_loose else 0)
    rest = parts[known_from:] if known_from else []
    if rest:
        found.update(tuple(runtime[-2:][len(rest) - 1:]) for runtime in installed if starts_with(runtime[-2:], rest) and picks_out(runtime[-2], rest[0]))
    return found


def is_ordinary(name: str, places: Places) -> bool:
    """True when a name written out in full is no part of the path of a runtime folder, no runtime file, no glob, and no
    variable, so that every such name in a folder is judged like any other. O(len(name))."""
    folded, known = name.casefold(), known_places(places)
    return (ORDINARY.fullmatch(name) is not None and folded not in known.parts and "claude" not in folded
            and not folded.startswith(SAFE_VAR_VALUE[1:]) and not known.is_runtime_name(folded))


def is_unknown_variable(text: str, places: Places) -> bool:
    """True for a text that is one variable, and none that may lead to a known folder: all of these are judged alike."""
    variable = VARIABLE.fullmatch(text)
    name = variable.group(1).casefold() if variable else "pwd"
    return name not in ("pwd", "home") and "claude" not in name and name not in known_places(places).values


def paths_in(text: str) -> dict:
    """The whole text and each path run in it, each once: the texts of a word or a program that routes_taken() can read."""
    return dict.fromkeys((text, *PATH_RUN.findall(text)))


def path_parts(kept: str, folded: str, places: Places) -> PathParts:
    is_open = folded.replace("\\", "/").endswith(("/", "/."))
    kept, folded = (SLASHES.sub("/", path.replace("\\", "/") + "/") for path in (kept, folded))
    if folded.startswith(("/", "~", "$")):
        return PathParts(kept.strip("/").split("/"), folded.strip("/").split("/"), 0, is_open)
    start = clean(places.cwd).split("/")[1:] if places.cwd else [UNKNOWN_FOLDER]
    kept, folded = ([*start, *path[2 if path.startswith("./") else 0:].strip("/").split("/")] for path in (kept, folded))
    return PathParts(kept, folded, len(start) if places.cwd else 0, is_open)


def link_kind(path: PathParts, at: int, routes: Routes) -> str:
    """Whether part `at` of a path can be a link of the command: "link", "maybe" (a variable, or a link whose name is not
    known), or "". A part of the working folder is one only when it is the path of the link itself."""
    folder, links = ("", *path.parts[:at + 1]) if at < max(MAX_LINK_NAMES, path.given) else (), routes.links
    if at < path.given:
        return "link" if "/".join(folder) in links.paths else ""
    # `ln -s ~ d` makes d/<user> when d is a folder: the source's own name counts below a target
    is_below_target = "/".join(folder[:-1]) in links.paths if at == path.given and at else at and can_have_name(path, at - 1, links.targets)
    return (can_have_name(path, at, links.targets) or (is_below_target and can_have_name(path, at, links.own))
            or ("maybe" if routes.has_open_name else ""))


def can_have_name(path: PathParts, at: int, names) -> str:
    """"link" when part `at` is one of the names or a glob that matches one, "maybe" when it is a variable, else ""."""
    part = path.parts[at]
    if part in names or (GLOB.search(part) and (len(names) > MAX_LINK_NAMES or any(
            matches_part(name, part) or matches_part(name, path.written[at]) for name in names))):
        return "link"
    return "maybe" if UNRESOLVED.search(part) else ""


def class_chars(found) -> str:
    """What a match of POSIX_CLASS stands for inside a set that fnmatch reads."""
    return POSIX_CLASS_CHARS.get(found.group(1), ANY_PRINTABLE) if found.group(1) else found.group(2) or found.group(3)


def fnmatch_pattern(part: str, fold: bool = True) -> str:
    """A shell glob part as fnmatch reads it: POSIX classes inside brackets (`[[:alpha:]]`, `[[:lower:]]`) become
    character ranges, `[=c=]` and `[.c.]` become c, and `[^` becomes `[!` (fnmatch knows neither). With `fold`, the
    result is casefolded, so `[[:upper:]]` also matches lower case (case-insensitive file systems); a negated set
    (`[!G]`) then inverts for lower case, so callers also match the case-kept form (D2-R). O(len(part))."""
    text = POSIX_CLASS.sub(class_chars, part).replace("[^", "[!")
    return text.casefold() if fold else text


def glob_text(word: str, role: str = WORD) -> str:
    """A path with each set of a glob that lower case would change as `?`: a negated one (`.[!x]laude` may be `.claude` in any
    case), and one with a capital in a range, or a range that lower case has already turned round (`[Z-c]`, `[z-c]`; Python
    3.9 refuses that one). A set with a POSIX class (`[[:alpha:]x]`, `[[=c=]]`) counts as any character, with CLASS_MARK, and a
    part with a class that is not read for certain (`[=c=]x`, `[[.hyphen.]]`) as any name. O(len(word))."""
    if "]" not in word:
        return word
    is_program = role in (CODE, SED)

    def without_classes(found) -> str:
        part = found.group()
        if not CLASS_OPENER.search(part):
            return part
        if len(part) > MAX_CLASS_PART or "[" in CLASS_SET.sub("", part):  # a bracket that is not read for certain
            tail = part[part.rfind("]") + 1:] if "]" in part else ""
            return f"{part[:part.index('[')]}[!{CLASS_MARK}]*{' ' * is_program}{tail}"  # in a program the tail may be another name
        return CLASS_SET.sub(f"[!{CLASS_MARK}]", part)

    parts = NAME_RUN if is_program else PATH_PART  # a comma, a quote, or a blank in a word is part of the name
    text = parts.sub(without_classes, word).replace("[^", "[!")
    ends = [part.rfind("]") + 1 for part in text.split("/")]  # after the last `]` of a part each `[` would be read up to the end

    def folded_set(found) -> str:
        chars = found.group()[1:-1]
        is_kept = chars[:1] != "!" and all(first <= last and (first + last).lower() == first + last for first, last in RANGE.findall(chars))
        return found.group() if is_kept else f"[!{CLASS_MARK}]" if CLASS_MARK in chars else "?"
    return "/".join(SET.sub(folded_set, part[:end]) + part[end:] for part, end in zip(text.split("/"), ends))


def matches_part(name: str, written: str) -> bool:
    """True when `written`, one part of a path and perhaps a glob, can be the folder called `name`."""
    if name == written:
        return True
    return GLOB.search(written) is not None and name.startswith(".") == written.startswith(".") and glob_matches(name, written)


def glob_matches(name: str, glob: str) -> bool:
    """fnmatch.fnmatchcase, which compiles each new glob, after cheap tests that rule most of them out: the name must start
    with what is written in front of the first wildcard, and hold what is written between them. O(len(glob)) for a fixed set
    of names."""
    if "[" in glob and len(glob) > MAX_GLOB:
        return True
    if not name.startswith(GLOB.split(glob, maxsplit=1)[0]) or "[" not in glob and not all(piece in name for piece in WILDCARD.split(glob)):
        return False
    return fnmatch.fnmatchcase(name, glob)


# ---------------------------------------------------------------- the text

def fold(text: str, role: str) -> str:
    """Lower case, `\\` as `/`, and no `//` or `/./`. In code an escaped space is a space and `\\-` is `-`. O(n)."""
    folded = text.casefold()
    if role in (CODE, SED):
        folded = ESCAPED_SPACE.sub(" ", folded).replace("\\-", "-")
    return SLASHES.sub("/", folded.replace("\\", "/"))


def anchored(folded: str, places: Places, known: Spellings) -> str:
    """The folded text with each way to write a known folder replaced by ANCHOR and the folder. O(n)."""
    if not any(sign in folded for sign in REPLACED_SIGNS):
        return folded
    def folder(found) -> str:
        name = found.group("bare") or found.group("braced") or found.group("safe")
        if name and name != "pwd":
            return ANCHOR + known.values[name]
        if found.lastgroup == "cwd" or name:
            return ANCHOR + clean(places.cwd) if places.cwd else found.group()
        return ANCHOR + (known.home if found.lastgroup == "tilde" else "")
    return known.replaced.sub(folder, folded)


def climbed(text: str, climb, cwd: str) -> str:
    """The text with each match of `climb` that leaves the working folder made absolute (`x/../` does not leave it). A match
    starts at the start of a run of name characters, so each run is read once: O(n) plus one len(cwd) per climb."""
    def folder(found) -> str:
        level = lowest = 0
        for part in found.group().split("/")[:-1]:
            level += {"..": -1, ".": 0}.get(part, 1)
            lowest = min(lowest, level)
        return f"{ANCHOR}{clean(f'{cwd}/{found.group()}')}/" if lowest < 0 else found.group()
    return climb.sub(folder, text)


def resolved(text: str, depth: int) -> str:
    """The text with each `x/..` taken out. A path may end anywhere in code, so what a later `..` takes out again still
    counts: each claude-crew or settings part that is removed is kept, with the `depth` parts before it, in front of the
    result. `open('.claude/x/../claude-crew/y')#/../../..` still shows `.claude/claude-crew`. O(n)."""
    if ".." not in text:
        return text
    stack, passed = [], []
    for part in text.split("/"):
        if part != "..":
            stack.append(part)
            continue
        at_root = bool(stack) and stack[-1] == ROOT
        if at_root:
            stack.pop()
        if stack:
            if stack[-1].startswith((CREW, "settings", "managed-settings")):
                passed.append("/".join(kept[-MAX_NAME:] for kept in stack[-depth:]))
            at_root = ENDS_A_NAME.search(stack.pop()) is None or at_root
        if at_root and stack[-1:] != [ROOT]:  # one marker stands for any number of climbs in a row
            stack.append(ROOT)
    return ANCHOR.join(passed + ["/".join(stack)])


def names_config_file(text: str, role: str, known: Spellings) -> bool:
    """True when a text names the config folder by variable or `~`, and also a claude-crew part or, as its last part, a
    runtime file: `$CLAUDE_CONFIG_DIR/x/claude-crew/y`, `~/.claude/crew_guard.py`. A path that leaves the config folder
    again (`~/.claude/../src/claude-crew/x`) does not. O(len(text))."""
    if role == PATH or "claude" not in text.casefold():
        return False
    path = posixpath.normpath(fold(text, role))
    return any(spelling in path for spelling in CONFIG_SPELLINGS) and (
        CREW_PART.search(path) is not None or known.is_runtime_name(path.rpartition("/")[2]) is not None)


def joins_runtime(folded: str, places: Places) -> bool:
    """True when code joins the path from strings: a string that starts with `claude-crew` (`join(cfg, 'claude-crew')`,
    f'{cfg}/claude-crew/x'), and the config folder in the same code; or a string with the path below the home folder
    (`expanduser('~') + '/cfg/claude-crew'`). O(len(folded))."""
    piece, config, below_home = join_patterns(places.home, places.config, places.project, places.runtime_names, places.variables)
    return (piece.search(folded) is not None and config.search(folded) is not None) or below_home.search(folded) is not None


# ---------------------------------------------------------------- the folders to look for

def clean(path: str) -> str:
    """An absolute folder in the form every comparison here uses: lower case, normalized, "" for /."""
    parts = posixpath.normpath(path.replace("\\", "/")).strip("/")
    return f"/{parts}".casefold() if parts not in ("", ".") else ""


def both(path: str) -> set:
    """A folder as given and with its links followed."""
    return {clean(path), clean(os.path.realpath(path))}


def inside(folder: str, runtimes) -> bool:
    return f"/.claude/{CREW}/" in f"{folder}/" or any(f"{folder}/".startswith(f"{runtime}/") for runtime in runtimes)


def below(folders, bases) -> tuple:
    """The part of each folder below each base that holds it."""
    return tuple(sorted({folder[len(base) + 1:] for folder in folders for base in bases if folder.startswith(f"{base}/")}))


@functools.lru_cache(maxsize=64)
def hints(places: Places) -> tuple:
    known = known_places(places)
    is_inside = any(inside(folder, known.runtimes) for folder in working_folders(places.cwd))
    return known.hints + ("..", "/cwd", "pwd") if is_inside else known.hints


@functools.lru_cache(maxsize=64)
def working_folders(cwd: str) -> frozenset:
    return frozenset(both(cwd)) if cwd else frozenset()


def known_places(places: Places) -> Spellings:
    return spellings(places.home, places.config, places.project, places.runtime_names, places.variables)


@functools.lru_cache(maxsize=16)
def spellings(home, config, project, runtime_names, variables) -> Spellings:
    home, config = home or "", config or ""
    if config == "~" or config.startswith("~/"):
        config = home + config[1:]
    config = os.path.abspath(config) if config else os.path.join(home, ".claude") if home else ""
    homes, configs = both(home) if home else set(), both(config) if config else set()
    configs |= {other + folder[len(base):] for folder in configs for base in homes if folder.startswith(f"{base}/") for other in homes}
    runtimes = {f"{folder}/{CREW}" for folder in configs}
    if config:
        runtimes |= both(os.path.join(config, CREW))
    if home:  # the default install counts next to a custom one
        runtimes |= both(os.path.join(home, ".claude", CREW))
    of_project = os.path.join(project, ".claude", CREW) if project else ""
    installed = runtimes | (both(of_project) if os.path.isdir(of_project) else set())
    runtimes = runtimes | (both(of_project) if project else set())
    values = {name.casefold(): clean(folder) for name, folder in (
        *variables, ("HOME", home), ("CLAUDE_CONFIG_DIR", config), ("CLAUDE_PROJECT_DIR", project)) if folder}
    return Spellings(
        runtimes=frozenset(runtimes), configs=tuple(sorted(configs)), installed=frozenset(installed),
        from_home=tuple(path for path in below(runtimes, homes) if "/" in path),
        hints=tuple({CREW} | {folder.rpartition("/")[2] for folder in runtimes}
                    | {name for name, folder in values.items() if inside(folder, runtimes)}),
        depth=2 * max([2] + [folder.count("/") + 1 for folder in runtimes]), values=values, home=clean(home),
        replaced=replaced_pattern([*values, "pwd"], clean(home)),
        is_runtime_name=re.compile("|".join(map(fnmatch.translate, runtime_names)) or r"(?!)").match,
        modules=frozenset(name.partition(".")[0] for name in runtime_names),
        parts=frozenset({".claude"}.union(*(folder.split("/") for folder in (*runtimes, *configs)))))


def replaced_pattern(variables, home: str):
    """Every way to write a known folder in a folded text: `$NAME`, `${NAME}`, `${NAME%/}`, also in quotes or with the
    lexer's stand-ins for a quoted `$` and a resolved variable; `~` and `~user`; and the other names of / and of the
    working folder: /proc/self/root, macOS /System/Volumes/Data, file://localhost, /proc/self/cwd."""
    names = "|".join(sorted(map(re.escape, set(variables)), key=len, reverse=True))
    user = re.escape(home.rpartition("/")[2])
    parts = [rf"['\"]?[$\x01](?:(?P<bare>{names})(?![a-z0-9_])|\{{(?P<braced>{names})(?:[^a-z0-9_}}][^${{}}]*)?\}})['\"]?",
             rf"{re.escape(SAFE_VAR_VALUE)}\.(?P<safe>{names})\.",
             r"(?P<root>/proc/(?:self|thread-self|[0-9]{1,10})/root(?![^/])|/system/volumes/data(?![^/])|(?<=:)/localhost(?=/))",
             r"(?P<cwd>/proc/(?:self|thread-self)/cwd(?![^/]))"]
    if home:
        parts.append(rf"(?P<tilde>(?<![a-z0-9_.-])~(?:{user})?(?=[/'\"\s;&)]|\Z))")
    return re.compile("|".join(parts))


def alternatives(folders) -> str:
    """A pattern for any of the folders, the longest first; between two parts resolved() may have left a ROOT."""
    return "|".join(f"/(?:{ROOT}/)?".join(map(re.escape, folder.split("/"))) for folder in sorted(folders, key=len, reverse=True)) or r"(?!)"


@functools.lru_cache(maxsize=32)
def runtime_patterns(role: str, places: Places) -> tuple:
    """The pattern of the folders that count everywhere, and one of the relative paths that may lead to a runtime folder,
    which leads_to_runtime compares with the working folder."""
    known, project = known_places(places), f".claude/{CREW}"
    tails = {"/".join(parts[at:]) for parts in (folder.split("/") for folder in known.runtimes) for at in range(1, len(parts))}
    return (re.compile(f"(?:{START[role]}(?:{alternatives(known.runtimes)})|{START_RELATIVE[role]}{alternatives([project])}){END[role]}"
                       f"|(?<=/){alternatives([project])}{END_ELSEWHERE}|{LOCAL_FILE[role]}"),
            re.compile(f"{START_RELATIVE[role]}(?P<path>{alternatives(tails)}){END[role]}"))


@functools.lru_cache(maxsize=16)
def join_patterns(home, config, project, runtime_names, variables) -> tuple:
    known = spellings(home, config, project, runtime_names, variables)
    literal = alternatives(below(known.configs, {known.home} - {""}))
    config_name = re.compile(rf"(?<![{NAME}])\.claude(?![\w.-])|claude_config_dir"
                             rf"|(?<![{NAME}/])(?:{alternatives(known.configs)})(?![\w.-])|(?<=['\"`])/?(?:{literal})/?(?=['\"`])")
    below_home = re.compile(rf"{PIECE}(?:{alternatives(known.from_home)}){END[CODE]}")
    return re.compile(rf"{PIECE}{CREW}(?=[/'\"`])"), config_name, below_home
