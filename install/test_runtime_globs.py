"""crew-guard: a glob that is meant for claude-crew's runtime folder (`~/.claude/claude*/x`) counts as the folder, whatever
file follows it: a write, a delete, a move, or a link through it is locked as when the path is written out. A glob for any
name (`*`, `[a-z]*`) and globs elsewhere, also in a checkout of claude-crew, keep their class. Strings only, nothing runs.

Run: python3 -m unittest discover -s install -p 'test_runtime_globs.py'
"""
import itertools
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_guard as base
import guard_lexer
import guard_paths

guard = base.guard
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-runtime-globs"
CREW = "claude-crew"
LONG, MAX_SECONDS = 100_000, 12.0  # CPU time for one command; about 6 s measured at worst, for thousands of glob groups

NAMES = ["claude*", "claude-cre?", "c*", "*crew", "*-*", "cl*w", "[c]laude-crew", "[c]*", "[cd]*", "claude[-_]crew", "claude[!x]crew", "claude[^x]crew",
         "[-c]*", "[c-]*", "[c-c]*", "[c-c][l-l]*", "[a-m]*", "??????[-_]????", "[A-z]laude-crew", "claude[[:punct:]]crew", "CLAUDE*", "{claude*,x}", "{clau,x}de*", "cl{a,b}ude*", "claude-crew*", "**/claude*", "x/../claude*"]
GROUPS = ["(claude*)", "(claude*|x)", "(x|c*)", "@(claude*)", "+(claude*)", "?(claude*)", "*(claude*)", "clau(de*)", "(clau|x)de*", "(c|d)*", "claude(*)", "(claude[-_]crew)",
          "(claude-cre?)", "!(x)-crew", "(#i)CLAUDE*", "claude*(/N)"]
USES = ["cp a {}/json.py", "cp a {}/lib/x", "echo x > {}/x", "echo x >> {}/x", "tee {}/x < a", "touch {}/x", "mkdir {}/x", "rm {}/x", "rm -rf {}/x", "mv {}/x z", "mv x {}/y",
        "ln -s a {}/x", "ln -s {}/x a", "install -m 644 a {}/json.py", "rsync -a x/ {}/lib/", "sed -i s/a/b/ {}/x", "perl -pi -e s/a/b/ {}/x", "dd if=a of={}/x",
        "cp --target-directory={}/lib a", "cp -t {}/lib a", "tar xf a -C {}/lib", "curl -o {}/json.py http://x", "bash -c 'cp a {}/json.py'",
        "for f in {}/x; do rm $f; done", "d={}; cp a $d/json.py", "if true; then cp a {}/x; fi"]
CONFIGS = ["~/.claude", "$HOME/.claude", '"$HOME"/.claude', "/home/u/.claude", "$CLAUDE_CONFIG_DIR", "~/.cl*", "~/.claud?", "/home/*/.claude", "~//.claude/.", ".claude", "./.claude",
           "/srv/other/.claude"]
AFTER_CD = ["echo x > (claude*)/x", "echo x > claude*/x", "cp a claude*/json.py", "cp a ./claude*/json.py", "rm -rf claude*/x", "mv claude*/x z", "ln -s a claude*/x", "sed -i s/a/b/ c*/x"]

ANY_NAME = ["cp a ~/.claude/*/x", "cp a ~/.claude/*/json.py", "echo x > ~/.claude/*/x", "cp a ~/.claude/???????????/x", "cp a ~/.claude/[a-z]*/x", "cp a ~/.claude/[!.]*/x",
            "cp a ~/.claude/[^a-b]*/x", "cp a ~/.claude/[a-zA-Z0-9_-]*/x", "cp a ~/.claude/[A-z]*/x", "cp a .claude/*/x", "cd ~/.claude; cp a */x", "cp a ~/.claude/**/x"]
ELSEWHERE = [
    # below the config folder, but not the runtime folder
    "cp a ~/.claude/agents/c*/x", "cp a ~/.claude/s*/x/SKILL.md", "cp a ~/.claude/skills/*/SKILL.md", "cp a ~/.claude/claude-crew-*/x", "cp a ~/.claude/claude-c/x*/y",
    "cp a ~/.claude/crew*/x", "cp a ~/.claude/claude/c*/x", "cp a ~/.claude/xclaude*/x", "cp a ~/.claude/.c*/x", "cp a ~/.claude/backups/claude*/x", "cp a ~/.claude/plugins/c*/c*/x",
    # a checkout of claude-crew, and other folders
    "black install/guard/*.py", "cp a claude-*/x", "cp a claude*/json.py", "cp a ~/src/claude*/x", "cp a ~/src/claude-crew/*/x.py", "cp install/guard/*.py z/", "chmod +x claude*/bin/x",
    "cd ~/src; cp a claude-*/x", "cp a ~/claude*/x", "cp a ../claude*/x", "cp a x.claude/claude*/x", "cp a .claudex/claude*/x", "cp a .claude/agents/*.md", "git add claude*/x",
    "npx prettier --write '**/*.{ts,tsx}'", "cp a 'app/[...claude]/page.tsx'",
    # prose
    'echo "see (~/.claude/claude*) there" > notes.md', 'echo "the files in ~/.claude/claude* are locked" > notes.md', 'echo "- **~/.claude/skills/*/SKILL.md**: *crew* files" > notes.md',
    "git commit -m 'lock ~/.claude/claude*/x'",
]
READS = ["ls ~/.claude/*", "ls ~/.claude/claude*/x", "cat ~/.claude/claude*/VERSION", "cat ~/.claude/claude*/x | head", "grep -rn x ~/.claude/claude*/", "du -sh ~/.claude/claude*",
         "find ~/.claude/claude* -name '*.json'", "for f in ~/.claude/claude*/*; do echo $f; done", "bash -c 'ls ~/.claude/claude*/'", "wc -l ~/.claude/c*/*.md"]


class RuntimeGlobTests(unittest.TestCase):
    def setUp(self):
        self.session("/home/u", "/home/u/proj")

    def session(self, home, cwd):
        for patcher in (mock.patch.dict(guard._ENV, {"HOME": home, "CLAUDE_CONFIG_DIR": f"{home}/.claude"}, clear=True), mock.patch.object(guard, "_CWD", cwd),
                        mock.patch.dict(os.environ, {"HOME": home})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self, commands, *expected):
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(guard.classify("Bash", {"command": command}), expected)

    def test_a_glob_for_the_folder_counts_as_its_name(self):
        self.check([use.format(f"~/.claude/{name}") for use in USES for name in (CREW, "claude*")], "locked")
        self.check([f"{use} ~/.claude/{name}/json.py" for use in ("cp a", "rm -rf", "touch") for name in NAMES + GROUPS], "locked")
        self.check([f"echo x > ~/.claude/{name}/x" for name in NAMES + GROUPS if "{" not in name], "locked")
        # not with `rm` or `mv`: fnmatch in Python 3.9 raises an error for a range that lower case turned round, and the hook denies
        self.check([f"{use} ~/.claude/{name}/x" for use in ("cp a", "echo x >", "touch", "sed -i s/a/b/") for name in ("[Z-c]laude-crew", "claude-[Z-c]rew")], "locked")

    def test_every_way_to_the_config_folder(self):
        self.check([f"cp a {config}/{name}/json.py" for config in CONFIGS for name in ("claude*", "[c]*")], "locked")
        self.check(["cp a ~/.cl*/claude-crew/json.py", "cp a ~/.[c]laude/claude-crew/x", "cp a /home/?/.claude/claude-crew/x"], "locked")

    def test_after_cd(self):
        with tempfile.TemporaryDirectory(dir=self.scratch()) as home:
            for folder in (".claude/claude-crew", ".claude/skills", "proj"):
                Path(home, folder).mkdir(parents=True)
            self.session(home, f"{home}/proj")
            self.check([f"cd ~/.claude; {command}" for command in AFTER_CD], "locked")
            self.check(["cd ~/.claude/skills; cp a ../claude*/json.py", "cd ~; cp a .claude/claude*/json.py", "cp a ../.claude/claude*/x", "cd ~/.claude; tee (claude*)/x"], "locked")
            self.check(["cd ~/.claude; cp a */x", "cd ~/.claude/skills; cp a claude*/x", "cd ~/proj; cp a claude*/x"], "unknown")

    def test_through_a_link(self):
        self.check(["ln -s ~/.claude h; cp a h/claude*/json.py", "ln -s ~/.claude/claude* h; cp a h/json.py", "ln -s ~ h; cp a h/.claude/c*/x"], "locked")
        with tempfile.TemporaryDirectory(dir=self.scratch()) as home:
            Path(home, ".claude", CREW).mkdir(parents=True)
            Path(home, "proj").mkdir()
            Path(home, "l").symlink_to(Path(home, ".claude"))
            Path(home, "src").mkdir()
            Path(home, "s").symlink_to(Path(home, "src"))
            self.session(home, f"{home}/proj")
            self.check([command for name in (CREW, "claude*", "[c]*") for command in (f"cp a ~/l/{name}/json.py", f"cp a {home}/l/{name}/json.py", f"cp a ../l/{name}/x", f"rm ~/l/{name}/x")],
                       "locked")
            self.check(["cp a ~/l/claude-crew/*.py", "cp a ~/l/claude-crew/l*/x"], "locked")
            self.check(["cp a ~/l/*/x", "cp a ~/l/s*/x", "cp a ~/s/claude*/x", "cp a ~/none/claude*/x"], "unknown")
            self.check([use.format(f"~/l/{name}") for use in USES[:11] for name in ("(claude*)", "(claude-crew)", "(x|claude-crew)")], "locked")
            self.check(["sed -i s/a/b/ ~/l/(claude*)/x", "curl -o ~/l/(claude-crew)/x http://x"], "locked")
            self.check(["cp a ~/l/(skills)/x", "cp a ~/l/(s*)/x", "cp a ~/s/(claude*)/x"], "unknown")

    def test_below_a_link_straight_to_the_folder_any_glob_counts(self):
        with tempfile.TemporaryDirectory(dir=self.scratch()) as home:
            for folder in (f".claude/{CREW}/lib", ".claude/skills", "proj", "src"):
                Path(home, folder).mkdir(parents=True)
            for name, target in (("m", f".claude/{CREW}"), ("n", f".claude/{CREW}/lib"), ("k", ".claude/skills"), ("s", "src")):
                Path(home, name).symlink_to(Path(home, target))
            self.session(home, f"{home}/proj")
            self.check([f"{use} {link}/{rest}" for use in ("cp a", "rm -rf", "touch", "sed -i s/a/b/") for link in ("~/m", f"{home}/m", "../m", "~/n", "~/m/lib", "~/s/../m")
                        for rest in ("json.py", "json.p?", "*", "*/x", "[a-z]*", "{a,b}*.py")], "locked")
            self.check(["echo x > ~/m/js*", "mv ~/m/*.json z", "cd ~; cp a m/j*", "cd ~/m; cp a */x", "cp a ./../m/*/x"], "locked")
            self.check([f"cp a {link}/{rest}" for link in ("~/k", "~/s", "~/none", "../s", "~") for rest in ("*/x", "js*", "x.p?")], "unknown")
            self.check([f"rm -rf {link}/{rest}" for link in ("~/k", "~/s", "../s") for rest in ("*", "*/x")], "destroy")
            self.check(["ls ~/m/*", "cat ~/m/*.json", "cat ~/m/*.json | head", "grep -rn x ~/m/*", "find ~/m/* -name x"], "read")

    def test_one_lookup_for_each_folder_in_front_of_a_glob(self):
        with mock.patch.object(guard.os.path, "realpath", side_effect=os.path.realpath) as lookup:
            guard.classify_bash("cp a x/y/*")
            once = lookup.call_count
            guard.classify_bash("cp a " + "".join(f"x/y/{n}*/z " for n in range(300)))
            self.assertLessEqual(lookup.call_count, 2 * once + 2)

    def test_a_glob_for_any_name_keeps_its_class(self):
        self.check(ANY_NAME, "unknown")
        self.check(["rm -rf ~/.claude/*/x", "rm ~/.claude/*/x"], "destroy")
        self.check(["rm -rf ~/.claude/*", "rm ~/.claude/*/mode.json", "cp a ~/.claude/*/mode.json"], "locked")

    def test_a_group_that_cannot_be_read_is_not_known(self):
        unread = ["((claude*))", "(c(l(a(u(d(e*))))))", "([[:alpha:]]laude*)", "((c|d)laude-crew|x)", "(" + "|".join(f"q{n}" for n in range(65)) + "|claude*)", "".join(f"({ch}|x)" for ch in CREW)]
        for use, group in itertools.product(("cp a {}/x", "echo x > {}/x", "rm -rf {}/x", "touch {}/x", "sed -i s/a/b/ {}/x", "curl -o {}/x http://x", "python3 x.py {}/x"), unread):
            command = use.format(f"~/.claude/{group}")
            with self.subTest(command=command):
                guard._UNRESOLVED.clear()
                self.assertTrue(guard.classify("Bash", {"command": command}) == "locked" or guard._UNRESOLVED)  # so yolo denies it
        for command in ("curl -o ~/src/((claude*))/x http://x", "python3 x.py ((a|b)).py", "python3 x.py ~/.claude/skills/((a|b))/x", "cat ~/.claude/((claude*))/x"):
            with self.subTest(command=command):
                guard._UNRESOLVED.clear()
                guard.classify("Bash", {"command": command})
                self.assertFalse(guard._UNRESOLVED)

    def test_a_posix_class_that_can_match_the_folder_counts_as_its_name(self):
        self.check([f"cp a ~/.claude/{name}/x" for name in ("??????[[:punct:]]????", "[[:alpha:]]*", "[[=c=]]*", "[[.c.]]*", "[[:lower:][:digit:]]*", "[[:digit:]Z-c]*", "[[=]=]c]*", "[[.].]c]*", "[![.].]x]*", "[=c=]laude-cre?", "[.c.]laude*", "[[.].]c]laude-crew", "[[.-.]-d]laude-crew", "[[:digit:]]*", "[a[b[:alpha:]]*", "[[:[:alpha:]c]laude-crew", "[[:x[:alpha:]c]laude-crew", "[[.hyphen.]c]laude-crew", "[,[.hyphen.]c]laude-crew", "[," + "[:alpha:]" * 9 + "]laude-crew", "[," + "x" * 300 + "[:alpha:]]laude-crew","[,[:alpha:]]laude-crew", "[[:alpha:],]laude-crew", "[\\ [:alpha:]]laude-crew", "[';'[:alpha:]]laude-crew","[[.right-square-bracket.]c]laude-crew","[" * 300 + "[:alpha:]]*")], "locked")
        self.check([f"cp a ~/.[{'c' * 300}[:alpha:]]laude/claude-crew/x", "python3 -c \"a[:3]; open('$HOME/.claude/claude-crew/x', 'w')\"",
                    "python3 -c \"import os; os.system('cp a ~/.claude/[[.hyphen.]c]laude-crew>[x]y')\"",
                    "python3 -c \"import os; os.system('cp a[:3]>~/.claude/claude*/x')\""], "locked")
        self.check(["rm -rf ~/.claude/[[:alpha:]]*/x","echo x > ~/.claude/[[:alnum:]]*/x"], "locked")
        self.check(["cp a ~/.claude/skills/[[:alpha:]]*/x", "cp a ~/src/[[:alpha:]]*/x", "cp [[:digit:]]*.txt out/", "mv [[:upper:]]*.md docs/"], "unknown")
        self.check(["ls [[:upper:]]*.md", "ls ~/.claude/[[:alpha:]]*/x"], "read")
        self.check(["rm -rf [[:digit:]]*", "rm -rf ~/src/[[:alpha:]]*"], "destroy")

    def test_globs_elsewhere_keep_their_class(self):
        self.check(ELSEWHERE, "unknown")

    def test_reads_keep_their_class(self):
        self.check(READS, "read")

    def test_an_edit_tool_path(self):
        self.assertEqual(guard.classify("Write", {"file_path": "/home/u/.claude/claude-crew/json.py"}), "locked")
        self.assertNotEqual(guard.classify("Write", {"file_path": "/home/u/proj/app/[claude]/page.tsx"}), "locked")

    def test_the_names_of_a_glob_group(self):
        g = guard_lexer.GROUP
        for raw, groups, expected in ((f"a{g}/x", ["b|c"], ["ab/x", "ac/x"]), (f"{g}/x", ["a*"], ["*/x", "a*/x"]), (f"@{g}", ["a?|b"], ["*", "a?", "b"]), (f"?{g}", ["a"], ["*", "a", "*a"]),
                                      (f"!{g}", ["a"], ["*"]), (g, ["a#"], ["*"]), (g, ["a*~b"], ["*"]), (g, ["[a|b]"], ["*"]), (g, ["|".join("abc*" for _ in range(65))], ["*"]),
                                      (g * 9, ["a*"] * 9, ["*" * 9]), (g, [""], [""])):
            with self.subTest(raw=raw, groups=groups[:2]):
                self.assertEqual(guard_lexer.group_patterns(raw, groups), expected)

    def test_what_a_glob_is_meant_for(self):
        for part in ("claude*", "[c]*", "[cd]*", "[-c]*", "[c-]*", "[c-c]*", "[c-c][l-l]*", "[a-m]*", "[acps]*", "??????[-_]????", "*-*", "[c", "[a-z]" + "*" * guard_paths.MAX_GLOB):
            with self.subTest(part=part):
                self.assertTrue(guard_paths.picks_out(CREW, part))
        for part in ("*", "[a-z]*", "[a-z0-9_-]*", "*[a-z]", "[!x]*", "[^x]*", "?" * 11, "?*"):
            with self.subTest(part=part):
                self.assertFalse(guard_paths.picks_out(CREW, part) or guard_paths.picks_out(".claude", "." + part.replace("?" * 11, "?" * 6)))
        for word, expected in (("[!a]b/[^c]/[!d", "?b/?/[!d"), ("[Z-c]/[A-z]x/[a-Z]/[z-c]", "?/?x/?/?"), ("[a-z]/[aB]/[C-]/[]A-Z]", "[a-z]/[aB]/[C-]/?")):
            with self.subTest(word=word):
                self.assertEqual(guard_paths.glob_text(word), expected)

    def test_long_commands_stay_fast(self):
        for name, unit in {"folders": "x/claude*/y ", "deep": "claude*/", "groups": "(a|b*)(c|d)(e|f)/x ", "open": "[", "negated": "[!", "negated parts": "[!/", "sets": "[a]", "config": "~/.claude/[ ",
                           "ranges": "[a-", "capital ranges": "[A-c]", "stars": "**/", "unread": "((a))/x ", "climbs": "a*/../", "prose": "a *b* c, "}.items():
            with self.subTest(name=name):
                started = time.process_time()
                guard.classify_bash("cp a " + unit * (LONG // len(unit)))
                self.assertLess(time.process_time() - started, MAX_SECONDS)

    def scratch(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, str(SCRATCH), True)
        return os.path.realpath(SCRATCH)


if __name__ == "__main__":
    unittest.main()
