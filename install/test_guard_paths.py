"""Tests for guard_paths, crew-guard's path matcher, on the module alone: every spelling of the runtime folder, by what
follows it and by the kind of text it stands in; and the look-alikes that must not match.

Run: python3 -m unittest discover -s install -p 'test_guard_paths.py'

The strings are only matched, never run. Python 3.8+, standard library only.
"""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import test_guard as base
import guard_paths as paths  # registered in sys.modules by the guard that test_guard loads

guard = base.guard
PATH, WORD, CODE, SED = paths.PATH, paths.WORD, paths.CODE, paths.SED
NAMES = ("crew_guard.py", "guard_lexer.py", "mode.json", "update.py", "crewoff*.json")
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-guard-paths"
LONG = 190_000
MAX_SECONDS = 2.0  # CPU time for one text of LONG characters; about 0.6 s measured at worst


def places(config="", home="/home/u", cwd="/p", project="", **more):
    return paths.Places(home, config, project, cwd, NAMES, **more)


DEFAULT, CUSTOM = places(), places("/opt/cfg")
UNDER_HOME = places("/home/u/.config/cc")
LAYOUTS = {  # name: (places, the ways to write its config folder)
    "default": (DEFAULT, ("~/.claude", "/home/u/.claude", "$HOME/.claude", "${HOME}/.claude", '"$HOME"/.claude', "$CLAUDE_CONFIG_DIR",
                          "\x01HOME/.claude", "/safe-var.HOME./.claude", "~u/.claude", "/other/project/.claude")),
    "custom": (CUSTOM, ("/opt/cfg", "$CLAUDE_CONFIG_DIR", "${CLAUDE_CONFIG_DIR}", '"$CLAUDE_CONFIG_DIR"', "'${CLAUDE_CONFIG_DIR}'",
                        "\x01{CLAUDE_CONFIG_DIR}", "${CLAUDE_CONFIG_DIR:-/x}", "${CLAUDE_CONFIG_DIR%/}", "../opt/cfg", "../../../opt/cfg",
                        "$HOME/../../opt/cfg", "$PWD/../opt/cfg", "/../opt/cfg", "/x/../../../opt/cfg", "/proc/self/root/opt/cfg",
                        "/proc/self/cwd/../opt/cfg", "/System/Volumes/Data/opt/cfg", "file:///opt/cfg", "file://localhost/opt/cfg",
                        "/other/project/.claude")),
    "under home": (UNDER_HOME, ("~/.config/cc", "~u/.config/cc", "$HOME/.config/cc", "${HOME}/.config/cc", "'$HOME'/.config/cc",
                                "/home/u/.config/cc", "\x01HOME/.config/cc", "/safe-var.HOME./.config/cc", "../home/u/.config/cc")),
}
SEPARATORS = ("/", "//", "/./", "/.//./", "/x/../", "/x/y/../../", "/a b/../", "/(/../", "\\", "/.//x/..//", "/(/../(/../", "/x+/../y+/../",
              "/(/x/../../")
TAILS = ("/mode.json", "/decide/__init__.py", "/", "//x", "/./x", "/../claude-crew/x", "/x/../../claude-crew/y")
CLIMB = "#/../../../../../../../.."
NOT_IT = ("-20261225", "-old/x", ".json", ".bak/x", "s/x", "_x", "2/x", "é/x")


class MatcherTestCase(unittest.TestCase):
    def check(self, where, role, texts, expected):
        wrong = [text for text in texts if paths.names_runtime(text, role, where) is not expected]
        with self.subTest(role=role, config=where.config):  # one subtest per call: the matrix has thousands of texts
            self.assertEqual(wrong, [], f"must {'match' if expected else 'not match'}")

    def caught(self, where, role, *texts):
        self.check(where, role, texts, True)

    def ignored(self, where, role, *texts):
        self.check(where, role, texts, False)


class SpellingTests(MatcherTestCase):
    def test_every_spelling_separator_and_suffix_is_found_as_a_word_and_in_code(self):
        for where, configs in LAYOUTS.values():
            for config in configs:
                for separator in SEPARATORS:
                    for tail in TAILS:
                        path = f"{config}{separator}claude-crew{tail}"
                        self.caught(where, WORD, path, path.upper())
                        self.caught(where, CODE, f"open('{path}','w')", f'open(F,">{path}"){CLIMB}', f"system('cp x {path}')")
                        self.caught(where, SED, f"w {path}", f"s/a/b/;w {path}\n{CLIMB}")

    def test_no_spelling_matches_a_folder_that_only_starts_with_the_name(self):
        for where, configs in LAYOUTS.values():
            for config in configs:
                for suffix in NOT_IT:
                    path = f"{config}/claude-crew{suffix}"
                    self.ignored(where, WORD, path)
                    self.ignored(where, CODE, f"open('{path}','w')")
                    self.ignored(where, SED, f"w {path}")

    def test_the_folder_itself_ends_at_any_character_that_cannot_continue_a_name_in_code(self):
        for where, configs in LAYOUTS.values():
            for config in configs[:-1]:  # the last one is another project
                for end in (" ", ";", "&", ")", "|", ">", "<", ",", "`", "\n", "\\n", "}", "*", "$x", "'", '"', "", "~"):
                    self.caught(where, CODE, f"system(q(rm -rf {config}/claude-crew{end}")

    def test_the_folder_of_another_project_counts_only_as_part_of_a_longer_path(self):
        for where in (DEFAULT, CUSTOM):
            for role in (WORD, CODE, SED, PATH):
                self.caught(where, role, "/other/.claude/claude-crew/x", "/other/.claude/claude-crew")
            self.ignored(where, CODE, "print(os.listdir('/home/v/.claude/claude-crew'))", "rmtree('/other/.claude/claude-crew')")
        self.caught(places(project="/p"), CODE, "rmtree('/p/.claude/claude-crew')", "rmtree('.claude/claude-crew')", "rmtree('./.claude/claude-crew')",
                    'rm -rf "$PWD/.claude/claude-crew";', "rmtree('x/../.claude/claude-crew')", "rmtree('../p/.claude/claude-crew')")

    def test_the_default_install_counts_next_to_a_custom_one(self):
        self.caught(CUSTOM, CODE, "system('cd /home/u/.claude/claude-crew; rm x')", "rmtree('/home/u/.claude/claude-crew')",
                    "rmtree('$HOME/.claude/claude-crew')")

    def test_a_word_keeps_the_strict_end(self):
        for where, config in ((DEFAULT, "/home/u/.claude"), (CUSTOM, "/opt/cfg"), (UNDER_HOME, "/home/u/.config/cc")):
            self.caught(where, WORD, *(f"{config}/claude-crew{end}" for end in ("", "/", "'", '"', "\n")))
            self.ignored(where, WORD, *(f"The runtime ({config}/claude-crew{end} stays" for end in (" ", ";", "&", ")", ",", ".")))

    def test_the_path_starts_at_a_path_part_or_after_an_option_letter(self):
        self.caught(CUSTOM, CODE, "tar -C/opt/cfg/claude-crew x", "x>/opt/cfg/claude-crew/x", "a=/opt/cfg/claude-crew/x", "'a\\n/opt/cfg/claude-crew/x'",
                    "{x}/opt/cfg/claude-crew/x")
        self.caught(CUSTOM, WORD, "-t/opt/cfg/claude-crew", "dd:/opt/cfg/claude-crew/x")
        self.ignored(CUSTOM, CODE, "open('/x/opt/cfg/claude-crew/x')", "open('x/opt/cfg/claude-crew/x')", "open('/opt/cfgx/claude-crew/x')")
        self.caught(DEFAULT, CODE, "open('.claude/claude-crew/x')", "open('./.claude/claude-crew/x')", "cp -t.claude/claude-crew x", "rm .claude/claude-crew;")
        self.ignored(DEFAULT, CODE, "open('x.claude/claude-crew/x')", "open('my-.claude/claude-crew/x')")

    def test_the_local_mode_file(self):
        for role in (WORD, CODE, SED):
            self.caught(DEFAULT, role, "/p/.claude/claude-crew.local.json", "w .claude/x/../claude-crew.local.json")
        self.caught(DEFAULT, PATH, "/p/.claude/claude-crew.local.json", "claude-crew.local.json", "/p/.claude/Claude-Crew.local.json")
        self.ignored(DEFAULT, PATH, "/p/claude-crew.local.md", "/p/my-claude-crew.local.json", "/p/claude-crew.local.json.md")

    def test_an_edit_below_the_runtime_folder_is_inside_it_for_a_custom_config_folder_too(self):  # the gap T1 reported
        for where, folder in ((CUSTOM, "/opt/cfg"), (UNDER_HOME, "/home/u/.config/cc"), (DEFAULT, "/home/u/.claude")):
            self.caught(where, PATH, *(f"{folder}/claude-crew{tail}" for tail in (
                "/decide/__init__.py", "/__pycache__/decide.cpython-314.pyc", "/guard_lexer/__init__.py", "/x", "/a/b/c/d/e", "")))
            self.caught(where, PATH, f"{folder}/skills/../claude-crew/decide/__init__.py", f"{folder}//claude-crew/./x".upper())
            self.ignored(where, PATH, f"{folder}/skills/x/update.py", f"{folder}/backups/claude-crew-20261225/x")


class SedTests(MatcherTestCase):
    def test_a_file_command_needs_no_space_before_the_path(self):
        for script in ("w@", "W@", "r@", "1w@", "s/a/b/w@", "s/a/b/gw@", "/x/w@", "$!{w@\n}", "w @", "1e rm -rf @ ;", "n;w@\n#/../../.."):
            self.caught(CUSTOM, SED, script.replace("@", "/opt/cfg/claude-crew/x"), script.replace("@", "$CLAUDE_CONFIG_DIR/claude-crew/x"))
            self.caught(DEFAULT, SED, script.replace("@", ".claude/claude-crew/x"), script.replace("@", "~/.claude/claude-crew/x"))
        self.caught(DEFAULT, SED, "w.claude/claude-crew/x", "w.claude\\/claude-crew\\/x")

    def test_a_substitution_that_only_mentions_the_folder_is_not_a_write(self):
        self.ignored(DEFAULT, SED, "s|~/.claude/claude-crew|~/.claude/crew|", "s#.claude/claude-crew/x#y#", "s,claude-crew,crew,", "s/claude-crew/x/")
        self.ignored(places("/claude"), SED, "w /srv/claude/claude-crew/x", "w x/claude/claude-crew/x")

    def test_a_letter_starts_a_path_in_a_sed_script_only(self):
        self.caught(CUSTOM, SED, "sxaxbxw/opt/cfg/claude-crew/x")  # so a folder name that ends in w counts too, in sed only
        self.ignored(CUSTOM, CODE, "open('w/opt/cfg/claude-crew/x')")
        self.ignored(DEFAULT, CODE, "open('new.claude/claude-crew/x')")


class JoinedPathTests(MatcherTestCase):
    def test_a_path_joined_from_strings_in_code(self):
        self.caught(DEFAULT, CODE, "(Path.home()/'.claude'/'claude-crew'/'x').write_text('')", "join(h, '.claude', \"claude-crew\")",
                    "open(h+'/.claude'+'/claude-crew/x','w')", "open(os.environ['CLAUDE_CONFIG_DIR']+'/claude-crew/x','w')",
                    "fs.rm(`${process.env.CLAUDE_CONFIG_DIR}/claude-crew`)", "open(F,\">$ENV{CLAUDE_CONFIG_DIR}/claude-crew/x\")",
                    "c='/home/u/.claude'; open(f'{c}/claude-crew/x','w')", "print > (ENVIRON[\"HOME\"] \"/.claude\" \"/claude-crew/x\")")
        self.caught(CUSTOM, CODE, "open(os.path.join('/opt/cfg','claude-crew','mode.json'),'w')", "open('/opt/cfg'+'/claude-crew/x','w')")
        self.caught(UNDER_HOME, CODE, "open(expanduser('~')+'/.config/cc/claude-crew/x','w')", "(Path.home()/'.config/cc'/'claude-crew')",
                    "open(F,\">$ENV{HOME}/.config/cc/claude-crew/x\")")

    def test_the_name_alone_or_a_longer_literal_path_is_not_joined(self):
        self.ignored(DEFAULT, CODE, "print('claude-crew')", "open(join(src,'claude-crew','README.md'))", "print('claude-crew reads .claude')",
                     "open('.claude/settings.json'); open('/src/claude-crew/x')", "x.claude; y('claude-crew')", "'.claude.json', 'claude-crew'",
                     "'.claude-plugin', 'claude-crew'", "'.claude', 'claude-crew-old'")
        self.ignored(CUSTOM, CODE, "print('claude-crew', '/opt/cfgx')", "print('claude-crew', '/x/opt/cfg')")
        self.ignored(DEFAULT, WORD, "Path.home()/'.claude'/'claude-crew'")


class NotTheRuntimeTests(MatcherTestCase):
    def test_a_checkout_called_claude_crew(self):
        checkout = "/home/u/Developer/claude-crew"
        for where in (DEFAULT, CUSTOM, places(cwd=checkout, project=checkout), places("/opt/cfg", cwd=checkout), places(cwd="/home/u/Developer")):
            for role in (PATH, WORD, CODE, SED):
                self.ignored(where, role, checkout, f"{checkout}/README.md", "claude-crew", "claude-crew/README.md", "../claude-crew/x",
                             "https://github.com/vibeskoding/claude-crew", "git@github.com:vibeskoding/claude-crew.git", "install/guard/mode.json")
            self.ignored(where, WORD, "~/Developer/claude-crew/scripts/release.py", "$HOME/Developer/claude-crew/")
            self.ignored(where, CODE, "open('~/Developer/claude-crew/install/guard/update.py')", "print('claude-crew')")

    def test_a_path_that_leaves_the_config_folder_again(self):
        for role in (PATH, WORD):
            self.ignored(DEFAULT, role, "~/.claude/../Developer/x/claude-crew/README.md", "/home/u/.claude/../x/claude-crew/y",
                         "~/.claude/x/../../Developer/claude-crew/update.py")
        self.ignored(CUSTOM, WORD, "/opt/cfg/../src/claude-crew/x", "$CLAUDE_CONFIG_DIR/../src/claude-crew/x")

    def test_a_path_that_only_ends_like_a_short_config_folder(self):
        for config in ("/claude", "/config"):
            for role in (PATH, WORD, CODE, SED):
                self.ignored(places(config), role, f"/home/u/src{config}/claude-crew/README.md", f"src{config}/claude-crew", f"~{config}/claude-crew/x",
                             f"$HOME{config}/claude-crew/x", f"$HOME/ras{config}/claude-crew/x")
                self.caught(places(config), role, f"{config}/claude-crew/README.md", f"/{config}/claude-crew")

    def test_empty_and_unrelated_texts(self):
        for role in (PATH, WORD, CODE, SED):
            self.ignored(DEFAULT, role, "", " ", "/", "..", ".", "~", "claude", ".claude", "~/.claude", "/home/u/.claude/settings.json", "\x00", "é")
            self.ignored(paths.Places(""), role, "", "/", "x/claude-crew/y", "/claude-crew/x")

    def test_without_any_environment_a_project_folder_still_counts(self):
        self.caught(paths.Places(""), WORD, "/p/.claude/claude-crew/x", ".claude/claude-crew")


class ConfigFileTests(MatcherTestCase):
    """The config folder by variable or `~` with a runtime file name or a claude-crew part."""

    def test_a_runtime_file_name_or_part_below_the_config_folder(self):
        for role in (WORD, CODE, SED):
            self.caught(DEFAULT, role, "~/.claude/crew_guard.py", "$HOME/.claude/mode.json", "${CLAUDE_CONFIG_DIR}/crewoff-abc.json",
                        "~/.claude/plugins/claude-crew/x", "$CLAUDE_CONFIG_DIR/x/../update.py")
            self.ignored(DEFAULT, role, "~/.claude/settings.json", "~/.claude/backups/claude-crew-20261225", "~/.claude/skills/x/SKILL.md",
                         "/home/u/.claude/skills/x/update.py", "~/.claude/../x/update.py")
        self.ignored(DEFAULT, PATH, "~/.claude/skills/x/update.py")


class WorkingFolderTests(MatcherTestCase):
    def test_a_relative_path_counts_where_it_leads_to_the_runtime_folder(self):
        self.caught(places("/opt/cfg", cwd="/opt"), WORD, "cfg/claude-crew/x", "./cfg/claude-crew", "cfg//claude-crew/x", "../opt/cfg/claude-crew/x")
        self.caught(places("/opt/cfg", cwd="/opt"), CODE, "open('cfg/claude-crew/x')", "open('./x/../cfg/claude-crew/x')")
        self.caught(places("/opt/cfg", cwd="/opt/cfg"), WORD, "claude-crew", "claude-crew/x", "$PWD/claude-crew/x")
        self.caught(places("/opt/cfg", cwd="/opt/cfg/skills"), WORD, "../claude-crew/x", "x/../../claude-crew/x")
        self.caught(places("/opt/cfg", cwd="/opt/cfg/skills"), CODE, "open('../claude-crew/x')")
        self.caught(places("/opt/cfg", cwd="/"), WORD, "opt/cfg/claude-crew/x")

    def test_a_path_in_code_that_leaves_its_first_folder_again(self):
        for cwd, climb in (("/opt/a/b", "../../"), ("/opt/a/b", "x/../../../"), ("/opt/a", "x/y/../../../"), ("/opt/cfg/x", "../../"), ("/", "x/../../opt/")):
            path = f"{climb}cfg/claude-crew/x"
            self.caught(places("/opt/cfg", cwd=cwd), CODE, f"open('{path}','w')", f"system('cp x {path}')", f"open('{path}','w'){CLIMB}")
            self.caught(places("/opt/cfg", cwd=cwd), SED, f"w {path}", f"w{path}")
            self.ignored(places("/opt/cfg", cwd="/srv/a/b/c/d"), CODE, f"open('{path}','w')")
        self.ignored(places("/opt/cfg", cwd=""), CODE, "open('x/../../cfg/claude-crew/x')")

    def test_it_does_not_count_elsewhere_or_when_the_folder_is_not_known(self):
        for cwd in ("/srv", "/opt/cfgx", ""):
            self.ignored(places("/opt/cfg", cwd=cwd), WORD, "cfg/claude-crew/x", "claude-crew/x", "../claude-crew/x")
        self.ignored(places("/opt/cfg", cwd="/opt"), WORD, "x/cfg/claude-crew/y", "/cfg/claude-crew/x", "see cfg/claude-crew/x")

    def test_a_relative_path_from_inside_the_runtime_folder_leaves_it(self):
        self.ignored(places(cwd="/home/u/.claude/claude-crew"), WORD, "../settings.md", "../../notes.txt")
        self.caught(places(cwd="/home/u/.claude/claude-crew/x"), WORD, "../mode.json", "y/../../mode.json")
        self.caught(places(cwd="/home/u/.claude/claude-crew"), WORD, "$PWD/mode.json", "/proc/self/cwd/mode.json", "$PWD")
        self.caught(places("/opt/cfg", cwd="/opt/cfg/claude-crew"), CODE, "open(\"$PWD/mode.json\",'w')")


class LinkTests(MatcherTestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(os.path.realpath(tempfile.mkdtemp(dir=SCRATCH)))
        self.addCleanup(shutil.rmtree, str(self.root), True)

    def test_the_real_and_the_linked_name_of_a_config_folder_both_count(self):
        (self.root / "real" / "claude-crew").mkdir(parents=True)
        (self.root / "link").symlink_to(self.root / "real")
        for config in ("real", "link"):
            where = places(str(self.root / config), home=str(self.root))
            for name in ("real", "link")[:2 if config == "link" else 1]:
                self.caught(where, WORD, f"{self.root}/{name}/claude-crew/x", f"$HOME/{name}/claude-crew/x", f"~/{name}/claude-crew/x")

    def test_a_runtime_folder_that_is_a_link_to_another_name(self):
        (self.root / "cfg").mkdir()
        (self.root / "elsewhere").mkdir()
        (self.root / "cfg" / "claude-crew").symlink_to(self.root / "elsewhere")
        where = places(str(self.root / "cfg"), home="/home/u")
        self.caught(where, PATH, f"{self.root}/elsewhere/mode.json", f"{self.root}/cfg/claude-crew/mode.json")
        self.ignored(where, PATH, f"{self.root}/elsewhere-old/mode.json")

    def test_a_working_folder_that_is_a_link(self):
        (self.root / "cfg" / "skills").mkdir(parents=True)
        (self.root / "work").mkdir()
        (self.root / "work" / "s").symlink_to(self.root / "cfg" / "skills")
        where = places(str(self.root / "cfg"), cwd=str(self.root / "work" / "s"))
        self.caught(where, WORD, "../claude-crew/x", "$PWD/../claude-crew/x", "/proc/self/cwd/../claude-crew/x")
        self.caught(where, CODE, "open('../claude-crew/x','w')", "open('x/../../claude-crew/x','w')", "open('x/../../../cfg/claude-crew/x','w')")
        self.ignored(where, WORD, "claude-crew/x", "../../claude-crew/x")


class LinkedNameTests(MatcherTestCase):
    """Links and moves inside one command: what each source is, and which paths can lead through them."""

    def test_what_a_source_is(self):
        above, inside, unknown = paths.ABOVE, paths.INSIDE, paths.UNKNOWN
        for where, kinds in ((DEFAULT, {
                above: ("~/.claude", "/home/u/.claude/", "$HOME/.claude", "~/.claude/claude-crew", ".claude", "x/.claude", "~", "/", "/home", "..", "../home/u",
                        "~/.clau*", "/ho*/u", "~/.[c]laude", "~/.claude/*"),
                inside: ("~/.claude/skills", "~/.claude/claude-crew/x", "/home/u/.claude/x/y"),
                unknown: ("$X", "$X/y", "`f`", "\x00subst\x00", "~/$X"),
                "": ("", "l", "~/Developer/claude-crew", "/opt/cfg", "/p", "~/.claude/../x", "claude-crew", "*", "~/*", "$PWD/l", "~/.claudex")}), (CUSTOM, {
                above: ("/opt/cfg", "/opt/", "$CLAUDE_CONFIG_DIR", "/opt/cfg/skills/..", "/opt/c?g", "../cfg", "cfg", "./c?g", "opt/cfg"),
                inside: ("/opt/cfg/skills",), "": ("/opt/cfgx", "cfg/x", "x/cfg", "/srv/cfg", "../x")}),
                (places("/opt/cfg", cwd=""), {above: ("..", "../..", ".", "cfg"), "": ("../x", "l")})):
            for kind, sources in kinds.items():
                for source in sources:
                    with self.subTest(config=where.config, cwd=where.cwd, source=source):
                        self.assertEqual(paths.link_source(source, where), kind)

    def through(self, expected, links, *texts):
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(paths.through_link(text, links, DEFAULT), expected)

    def test_a_path_through_a_named_link(self):
        links = paths.Links(frozenset({"l", ""}), frozenset({("", "home", "l")}), False)
        self.through(True, links, "l/claude-crew/x", "./l//claude-crew", "/p/l/claude-crew/a/b", "$D/l/x/claude-crew", "L/Claude-Crew", "open('l/claude-crew/x','w')", "of=l/claude-crew/x",
                     "claude-crew/x", "join(l,'claude-crew','x')", "a l/claude-crew/x", "/home/l/x/l/claude-crew")
        self.through(False, links, "m/claude-crew/x", "l/x", "l/claude-crew-old/x", "/claude-crew/x", "/home/l/src/claude-crew/x", "x/claude-crew/l", "https://l.io/claude-crew", "", "/")

    def test_a_linked_folder_above_the_runtime_is_judged_as_it_is(self):
        where = places(home="/home/a/claude-crew/t/home")
        links = paths.linked_names({"/p/h", where.home}, {where.home}, {paths.ABOVE})
        for text, expected in ((where.home, False), (f"{where.home}/", False), (f"ln -s {where.home} b", False), (f"{where.home}/x", True), ("h/claude-crew", True),
                               (f"{where.home} h/claude-crew/x", True), ("/home/a/claude-crew", True)):
            with self.subTest(text=text):
                self.assertEqual(paths.through_link(text, links, where), expected)

    def routes(self, *sources, targets=("l",), kinds=(), loose=(), where=DEFAULT):
        own = {source.rpartition("/")[2] for source in sources}
        return paths.routes_of([paths.LinkCommand({f"/p/{name}" for name in targets}, set(), set(kinds), set(sources), set(targets), own, set(loose), set(), set(), set())], where)

    def chain(self, *links, renames=False):
        """The folders the links lead to, each link given as (its path, its source as rooted() gives it)."""
        commands = [paths.LinkCommand(set(), set(), set(), set(), set(), set(), set(), {made}, {source}, {source} if renames and at == 1 else set()) for at, (made, source) in enumerate(links)]
        return paths.follow_links(commands)

    def test_a_source_that_passes_through_another_link(self):
        for links, folder in (((("/w/r", "/home"), ("/w/h", "/w/r/u")), "/home/u"), ((("/w/h", "/w/r/u"), ("/w/r", "/home")), "/home/u"), ((("/w/q", ""), ("/w/r", "/w/q/home"), ("/w/h", "/w/r/u")), "/home/u"),
                              ((("/w/r", "/home/u/src"), ("/w/h", "/w/r/..")), "/home/u"), ((("/w/r", "/home/u/src"), ("/w/h", "/w/a/../r/../x")), "/home/u/x"), ((("/w/r", "/home"), ("/w/h", "/w/?/u")), "/home/u"),
                              ((("/w/r", "/home"), ("/w/h", "/w/r")), "/home")):
            found, is_known = self.chain(*links)
            with self.subTest(links=links):
                self.assertIn(folder, found)
                self.assertTrue(is_known)
        self.assertNotIn("/home/u", self.chain(("/w/r", "/srv"), ("/w/h", "/w/r/u"))[0])
        self.assertIn("/home/u", self.chain(("/w/r", "/home"), ("/w/q", "/w/r"), ("/w/h", "/w/q/u"), renames=True)[0])  # mv r q
        self.assertEqual(self.chain(("/w/h", "/w/h/x")), ({"/w/h/x", "/w/h/x/x"}, True))  # no endless way
        self.assertEqual(self.chain(), (set(), True))

    def test_more_folders_than_can_be_followed(self):
        for size, is_known in ((paths.MAX_FOLLOWED - 2, True), (paths.MAX_FOLLOWED + 8, False)):  # two links through a link with so many sources
            command = paths.LinkCommand(set(), set(), set(), set(), set(), set(), set(), {"/w/l"}, {f"/s/{i}" for i in range(size)}, set())
            users = [command._replace(made={f"/w/{name}"}, followed={f"/w/l/{name}"}, targets={name}) for name in "hk"]
            with self.subTest(size=size):
                self.assertEqual(paths.follow_links([command, *users])[1], is_known)
                self.taken(paths.routes_of([command, *users], DEFAULT), DEFAULT, "" if is_known else "write", "h/", "h/x/y")

    def test_the_folders_that_a_move_takes_away(self):
        unknown = DEFAULT._replace(cwd="")
        for where, path, names in ((DEFAULT, "~", {"u", ".claude", "claude-crew"}), (DEFAULT, "/home/u/.claude/", {".claude", "claude-crew"}), (DEFAULT, "/", {"", "home", "u", ".claude", "claude-crew"}), (DEFAULT, "~/.cl*", {".claude", "claude-crew"}),
                                   (DEFAULT, "~/.claude/*", {"claude-crew"}), (DEFAULT, "~/*", set()), (DEFAULT, "~/.claude/skills", set()), (DEFAULT, "~/.claudex", set()), (DEFAULT, "", set()), (DEFAULT, "$X", set()), (DEFAULT, "$X/.claude", {".claude", "claude-crew"}),
                                   (DEFAULT, "{}/.claude", {".claude", "claude-crew"}), (DEFAULT, "$X/.*", set()), (DEFAULT, "$X/.[!.]*", set()), (DEFAULT, "$X/.c*", {".claude", "claude-crew"}), (DEFAULT, "$X/claude-crew", set()), (DEFAULT, "$X/*", set()),
                                   (unknown, ".claude", {".claude", "claude-crew"}), (unknown, "*", set()), (unknown, "home", set()), (unknown, "x/.claude", set()), (unknown, "claude-crew", set()), (CUSTOM, "/opt/cfg", {"cfg", "claude-crew"}), (CUSTOM, "/opt/*", {"cfg", "claude-crew"})):
            with self.subTest(path=path, cwd=where.cwd):
                self.assertEqual({name for way in paths.held_ways(path, where) for name in way}, names)
        self.assertEqual(paths.held_ways("~", DEFAULT), {("u", ".claude", "claude-crew")})

    def taken(self, routes, where, expected, *operands):
        """expected: "" (no route), "delete" (a delete takes the runtime folder with it), or "write" (a write lands in it, too)."""
        for operand in operands:
            found = list(paths.routes_taken(operand, operand.casefold(), routes, where))
            with self.subTest(operand=operand):
                self.assertEqual("" if not found else "write" if any(len(rest) >= len(tail) for rest, tail in found) else "delete", expected)

    def test_where_a_link_to_the_home_folder_leads(self):
        routes = self.routes("/home/u")
        self.taken(routes, DEFAULT, "delete", "l/", "l/.", "/p/l/", "L/.Claude", "l/.[c]laude/", "?/", "*/", "[l]/.claude", "[!x]/.claude", "[!L]/.cl*", "l/x/../.claude", "l/../u", "l/../u/.claude",
                   "?/../?/.claude", "$X/.claude", "l/./.claude", "x/../l/", "l/.claude")
        self.taken(routes, DEFAULT, "write", "l/.claude/*", "l/.claude/claude-crew/x/y", "?/.claude/claude-c*/y", "l/../u/.claude/claude-crew/y")
        self.taken(routes, DEFAULT, "", "l", "", "/", ".", "l/*", "l/x", "l/.claude/skills", "m/", "ll/.claude", "[!l]/", "??/", "u/", "?/x", "$X/", "$X/*", "l/../x", "/q/l/../x/.claude", "l/..", "/l/../../..", ".claude")

    def test_two_dots_count_from_the_source_of_the_link(self):
        for source, reach, miss in (("/home/u/src", ("l/../.claude", "l/../.cl*", "l/../../u"), ("l/../*", "l/..", "l/../src/x", "l/../../x")), ("/srv/a", ("l/../../home/u/.claude",), ("l/../*", "l/../.claude")),
                                    ("/home/u/.claude/skills", ("l/../../.claude",), ("l/", "l/../skills", "l/../../x"))):
            self.taken(self.routes(source), DEFAULT, "delete", *reach)
            self.taken(self.routes(source), DEFAULT, "", *miss)
        self.taken(self.routes("/home/u/.claude/skills"), DEFAULT, "write", "l/../*", "l/../claude-*", "l/../claude-crew/x", "?/../claude-c*/y")
        self.taken(self.routes("/opt/x", where=CUSTOM), CUSTOM, "write", "l/../cfg/claude-crew/y", "l/../*/*")
        self.taken(self.routes("/home/u/.claude/claude-crew/decide"), DEFAULT, "write", "l/x", "l/../x", "?/../*")

    def test_two_dots_that_cannot_be_worked_out(self):
        self.taken(self.routes("/srv/a", loose=("$X",)), DEFAULT, "delete", "l/../.claude", "l/../u/.claude")
        self.taken(self.routes("/srv/a", "/p/l/b", targets=("l", "m")), DEFAULT, "delete", "m/../../.claude")  # a link to a folder below another link
        self.taken(self.routes("/srv/a"), DEFAULT, "delete", "l/b/../.claude")  # b may be a link
        self.taken(self.routes("/srv/a", loose=("$X",)), DEFAULT, "", "l/../x", "x/../.claude/skills", "m/../x")

    def test_a_working_folder_that_is_not_known_or_is_the_link(self):
        nowhere, there = places(cwd=""), places(cwd="/p/l")
        self.taken(self.routes("/home/u"), nowhere, "delete", ".claude", "./.claude/", ".cl*", "../.claude", "l/")
        self.taken(self.routes("/home/u"), nowhere, "", "x", "*", ".cache", "../x", "claude-crew")
        self.taken(self.routes("/home/u"), there, "delete", ".claude", "../l/.claude", "../l/")
        self.taken(self.routes("/home/u/.claude", targets=("home",)), places(cwd="/home/claude-crew"), "", "x", "build/", "*")  # /home is not the link /p/home

    def test_names_of_links_and_their_sources(self):
        self.taken(self.routes("/home/u", targets=("d",)), DEFAULT, "delete", "d/u/", "d/?/", "?/?/.claude")  # d may be a folder
        self.taken(self.routes("/home/u", targets=("$n",)), DEFAULT, "delete", "x/.claude")
        self.taken(self.routes("/home/u", targets=("$n",)), DEFAULT, "", "x/", "x/*", "x/y")
        self.taken(self.routes("/p/$x", kinds=(paths.UNKNOWN,), loose=("$X",)), DEFAULT, "delete", "l/.claude", "?/.cl*")
        self.taken(self.routes("/p/$x", kinds=(paths.UNKNOWN,), loose=("$X",)), DEFAULT, "", "l/", "l/*", "?/*", "l/x")
        many = self.routes("/home/u", targets=[f"l{i}" for i in range(paths.MAX_LINK_NAMES + 1)])
        self.taken(many, DEFAULT, "delete", "z*/")  # more names than are compared: it counts as a match
        self.taken(many, DEFAULT, "", "z*/x", "z/")

    def test_routes_are_linear(self):
        routes = self.routes("/home/u", loose=("$X",))
        for text in ("l/" * (LONG // 2), "l/x/../" * (LONG // 7), "*/" * (LONG // 2) + "../.claude", "".join(f"a{i}*/" for i in range(LONG // 9)) + "../.claude"):
            started = time.process_time()
            for _ in paths.routes_taken(text, text, routes, DEFAULT):
                break
            with self.subTest(text=text[:24]):
                self.assertLess(time.process_time() - started, 2 * MAX_SECONDS)

    def test_a_link_out_of_the_config_folder_needs_a_climb(self):
        links = paths.Links(frozenset({"l/.."}), frozenset(), False)
        self.through(True, links, "l/../claude-crew/x", "/p/l/x/../../claude-crew/x")
        self.through(False, links, "l/claude-crew/x", "../l/claude-crew/x", "x/../claude-crew/y", "claude-crew/x")

    def test_a_link_whose_name_is_not_known(self):
        links = paths.Links(frozenset(), frozenset(), True)
        self.through(True, links, "x/claude-crew/guard_lexer.py", "x/claude-crew/mode.json", "claude-crew/crewoff-1.json", "x/claude-crew/mode/__init__.py")
        self.through(False, links, "/src/claude-crew/install/guard/mode.json", "x/claude-crew/README.md", "x/claude-crew", "x/claude-crew/.cache/mode.json")


class FormTests(unittest.TestCase):
    """The two forms, for the other checks in tamper_class that look for a path."""

    def test_a_path_that_a_later_climb_removes_stays_visible(self):
        for text in ("open('.claude/x/../settings.json','w')#/../../../..", "open('/etc/managed-settings.json','w')#/../../.."):
            with self.subTest(text=text):
                self.assertTrue(any(mark in form for form in paths.forms(text, CODE, DEFAULT) for mark in guard.SETTINGS_MARKS))

    def test_no_length_hides_a_spelling(self):
        for text in ("${CLAUDE_CONFIG_DIR:-/" + "x" * 300 + "}/claude-crew/x", "${CLAUDE_CONFIG_DIR:-${HOME}/" + "x" * 300 + "}/claude-crew/x",
                     "/opt/cfg/" + "n" * 3000 + "/../claude-crew/x"):
            self.assertTrue(paths.names_runtime(text, WORD, CUSTOM), text[:40])
            self.assertTrue(paths.names_runtime(f"open('{text}','w')", CODE, CUSTOM), text[:40])
        self.assertTrue(paths.names_runtime("tar -" + "c" * 40 + "/opt/cfg/claude-crew x", CODE, CUSTOM))

    def test_other_variables_and_the_guards_own_stand_in(self):
        where = places("/home/u/.config/cc", variables=(("XDG_CONFIG_HOME", "/home/u/.config"),))
        for text in ("$XDG_CONFIG_HOME/cc/claude-crew/x", "/safe-var.XDG_CONFIG_HOME./cc/claude-crew/x"):
            self.assertTrue(paths.names_runtime(text, WORD, where))
        self.assertFalse(paths.names_runtime("$XDG_CONFIG_HOMES/cc/claude-crew/x", WORD, where))
        self.assertEqual(paths.SAFE_VAR_VALUE, guard.SAFE_VAR_VALUE)

    def test_every_spelling_of_a_known_folder_has_a_sign(self):
        """anchored() leaves a text without one of REPLACED_SIGNS as it is, so each spelling that it replaces must have one."""
        known = paths.known_places(DEFAULT)
        spellings = ["$home/x", "${home}/x", "'$home'/x", "\x01home", "~/x", "/safe-var.home./x", "/proc/self/root/x", "/proc/12/root", "/proc/thread-self/cwd/x", "/system/volumes/data/x", "file:/localhost/x"]  # as fold() leaves them
        for text in spellings:
            with self.subTest(text=text):
                self.assertIsNotNone(known.replaced.search(text))
                self.assertTrue(any(sign in text for sign in paths.REPLACED_SIGNS))
        self.assertEqual([sign for sign in paths.REPLACED_SIGNS if not any(sign in text for text in spellings)], [])
        for text in ("a/b", "/srv/x", "x.y", ""):
            self.assertEqual(paths.anchored(text, DEFAULT, known), text)


class SpeedTests(unittest.TestCase):
    UNITS = ("/:", ":", "/", "/.", "/..", "/a/../b ", "../", "'../", "x/../", "claude-crew/../", "/.claude/claude-crew-", "/opt/cfg/claude-crew-",
             ".claude/", "$HOME", "${HOME", "${HOME:", "~", "~/", "~ ", "\\", "\\n", "'", "'claude-crew' ", "'/claude-crew-", "}/claude-crew ",
             "a=/opt/cfg/claude-crewx,", "-t", "/proc/self/root", "$CLAUDE_CONFIG_DIR/claude-crew_", "/safe-var.HOME", "claude", "é", "(/../", "/(/../a")

    def test_long_texts_are_linear(self):
        long_part = "/" + "n" * (LONG // 2)
        texts = [unit * (LONG // len(unit)) for unit in self.UNITS] + [long_part + "/claude-crew/.." * (LONG // 30), "a/" * (LONG // 4) + "../" * (LONG // 6)]
        for role in (WORD, CODE, SED):
            for text in texts:
                started = time.process_time()
                paths.names_runtime(text + " 'claude-crew", role, UNDER_HOME)
                with self.subTest(role=role, text=text[:24]):
                    self.assertLess(time.process_time() - started, MAX_SECONDS)

    def test_many_working_folders_build_the_patterns_once(self):
        paths.runtime_patterns.cache_clear()
        for number in range(2000):
            paths.names_runtime("x/claude-crew/y", WORD, places("/opt/cfg", cwd=f"/srv/{number}"))
        self.assertLessEqual(paths.runtime_patterns.cache_info().misses, 1)

    def test_paths_through_links_are_linear(self):
        links = paths.Links(frozenset({"l", "l/..", ""}), frozenset({("", "l")}), True)
        for text in ("l/" * (LONG // 2), "/l/x/claude-crew-" * (LONG // 17), "/claude-crew" * (LONG // 12), "x/../" * (LONG // 5) + "claude-crew", "x " * (LONG // 2)):
            started = time.process_time()
            paths.through_link(text, links, CUSTOM)
            with self.subTest(text=text[:24]):
                self.assertLess(time.process_time() - started, MAX_SECONDS)

    def test_a_long_text_for_a_short_name_is_still_a_folder(self):
        for target in ("*" * 5000, "[" + "d" * 5000 + "]", "$USER/../" * 600 + "d"):
            with self.subTest(target=target[:12]):
                self.assertTrue(base.guard.can_be_folder(target))
                self.assertEqual(base.guard.classify("Bash", {"command": f"ln -s ~/.claude/claude-crew {target}; ln -s d/claude-crew e; rm -rf e/x"}), "locked")
        self.assertFalse(base.guard.can_be_folder("d" * 5000))

    def test_many_short_words_are_cheap(self):
        for word in ("/", "/claude", "/opt/cfg/claude-crewx"):
            started = time.process_time()
            for _ in range(LONG // (len(word) + 1)):
                paths.names_runtime(word, WORD, CUSTOM)
            with self.subTest(word=word):
                self.assertLess(time.process_time() - started, MAX_SECONDS)


if __name__ == "__main__":
    unittest.main()
