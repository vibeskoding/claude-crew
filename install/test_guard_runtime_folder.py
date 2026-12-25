"""Tests for how crew-guard protects the runtime folder: the roles of the words, a runtime folder reached through a link made
in the same command, edits below the runtime folder, and the look-alikes that must keep their class. The matcher itself is
in test_guard_paths.py.

Run: python3 -m unittest discover -s install -p 'test_guard_runtime_folder.py'

The commands are only classified, never run. Python 3.8+, standard library only.
"""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_guard as base

guard = base.guard
R, U, C, D, L = "read", "unknown", "change", "destroy", "locked"
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-guard-runtime-folder"
MODULES = tuple(f"{name}.py" for name in guard.MODULES)
LONG = 190_000
MAX_SECONDS = 12.0  # CPU time for one command of LONG characters; about 4 s measured at worst


class RuntimeFolderTestCase(base.GuardTestCase):
    def environment(self, config="", cwd="/p", home="/home/u"):
        """Classify as in a session with these folders, until the end of the test."""
        for patcher in (mock.patch.dict(guard._ENV, {"HOME": home, **({"CLAUDE_CONFIG_DIR": config} if config else {})}, clear=True),
                        mock.patch.object(guard, "_CWD", cwd)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def check_all(self, expected, *commands):
        self.check_bash([(command, expected) for command in commands])

    def scratch(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        folder = Path(os.path.realpath(tempfile.mkdtemp(dir=SCRATCH)))
        self.addCleanup(shutil.rmtree, str(folder), True)
        return folder

    def decisions(self, command, home, cwd):
        """What the hook answers in strict, ask, and yolo."""
        found = []
        for mode in ("strict", "ask", "yolo"):
            with mock.patch.object(guard, "resolve_all", lambda env, folder, mode=mode: (mode, "global", None, None)), mock.patch.dict(os.environ, {"HOME": home}):
                text, _ = guard.run(json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}), {"HOME": home, "PATH": "/usr/bin", "CLAUDE_PROJECT_DIR": cwd})
            self.assertNotIn("internal error", text)
            found.append(json.loads(text)["hookSpecificOutput"].get("permissionDecision") if text else None)
        return found


class RoleTests(RuntimeFolderTestCase):
    def test_the_role_of_each_word(self):
        W, S, K = guard.WORD, guard.SED, guard.CODE
        for command, roles in (("python3 -c x", [W, K, K]), ("python3 -I -u -c x", [W, K, K, K, K]), ("python3 a.py x", [W, W, W]), ("python3 -I a.py -c", [W, W, W, W]),
                               ("python3", [W]), ("sed -n x f", [W, S, S, S]), ("timeout 5 gsed x", [W, W, W, S]), ("find . -exec awk x {}", [W, W, W, W, K, K]),
                               ("cp a b", [W, W, W]), ("/usr/bin/perl -e x", [W, K, K]), ("node a.js", [W, W]), ("", [])):
            with self.subTest(command=command):
                self.assertEqual(guard.word_roles(command.split()), roles)

    def test_code_and_scripts_that_reach_the_runtime_folder(self):
        for config in ("", "/opt/cfg", "/home/u/.config/cc"):
            self.environment(config)
            folder = config or "/home/u/.claude"
            self.check_all(
                L, f"perl -e 'system q(cp x {folder}/claude-crew )'", f"python3 -c \"import os; os.system('cd {folder}/claude-crew; cp /tmp/x y')\"",
                f"python3 -c \"import os; os.system('cd {folder}/claude-crew&& cp /tmp/x y')\"", f"perl -e 'system \"(cd {folder}/claude-crew) && x\"'",
                f"python3 -c \"open('{folder}//claude-crew/x','w')\"", f"python3 -c \"open('{folder}/./claude-crew/x','w')\"",
                f"python3 -c \"open('{folder}//claude-crew/x','w')#/../..\"", f"python3 -c \"open('{folder}/(/../(/../claude-crew/x','w')\"",
                f"python3 -c \"import os; open(os.path.join('{folder}','claude-crew','mode.json'),'w')\"", f"sed 'w{folder}/claude-crew/x' f",
                f"env A=1 timeout 5 sed -n '1w{folder}/claude-crew/x' f", f"awk '{{print > \"{folder}//claude-crew/x\"}}' f")
        self.environment()
        self.check_all(L, "sed 'w.claude/claude-crew/x' f", "sed 'w.claude//claude-crew/x' f", "sed -n 'w../.claude/claude-crew/x' f")

    def test_a_path_that_climbs_out_of_the_working_folder(self):
        self.environment("/opt/cfg", cwd="/opt/work/a")
        self.check_all(L, "python3 -c \"open('../../cfg/claude-crew/x','w')\"", "python3 -c \"open('x/../../../cfg/claude-crew/x','w')\"",
                       "cp x ../../cfg/claude-crew/x", "cp x y/../../../cfg/claude-crew/x")
        self.check_all(U, "python3 -c \"open('x/../../cfg/claude-crew/x','w')\"", "cp x ../cfg/claude-crew/x")

    def test_the_runtime_folder_from_inside_the_config_folder(self):
        folder = self.scratch()
        (folder / "claude-crew").mkdir()
        self.environment(str(folder), cwd=str(folder))
        self.check_all(L, "rm -rf claude-crew", "mv claude-crew /tmp/x", "python3 -c \"open('claude-crew/x','w')\"", "cp x claude-crew/x")
        self.environment(str(folder), cwd=str(folder.parent))
        self.check_all(L, f"cd {folder.name} && cp x claude-crew/x", f"cp x {folder.name}/claude-crew/x")
        self.check_all(U, "cp x claude-crew/x", "cp x other/claude-crew/x")

    def test_ordinary_work_on_things_called_claude_crew(self):
        for config in ("", "/opt/cfg", "/claude"):
            self.environment(config, cwd="/home/u/src")
            self.check_all(U, "git clone https://github.com/vibeskoding/claude-crew", "python3 claude-crew/install/install.py",
                           "python3 -c \"print('claude-crew')\"", "cp x /home/u/src/claude/claude-crew/x", "node -e \"open('claude-crew/README.md')\"",
                           "mkdir -p claude-crew/docs", "sed -n 's/claude-crew/x/p' README.md > out", "cp -r ~/.claude/backups/claude-crew-20261225 /tmp/x")
            self.check_all(C, "rsync -a claude-crew/ /tmp/claude-crew/")
            self.check_all(R, "ls claude-crew", "cat ~/.claude/claude-crew/mode.json", "grep -rn x claude-crew/install")

    def test_a_longer_path_that_ends_like_the_runtime_folder(self):
        """0.4.8 locked `w /x/tmp/cc/claude-crew/x` for every config folder that this path ends with. Those are all here: it
        is the runtime folder for one of them, and locked there."""
        path = "/x/tmp/cc/claude-crew"
        for config, expected in (("/x/tmp/cc", L), ("/tmp/cc", U), ("/cc", U)):
            self.environment(config)
            with self.subTest(config=config):
                self.assertEqual(os.path.realpath(path) == os.path.realpath(f"{config}/claude-crew"), expected == L)
                self.check_all(expected, f"sed -n 'w {path}/x' /tmp/x")

    def test_a_glob_that_cannot_name_a_switch_file(self):
        self.environment()
        self.check_all(R, "cd /tmp && pgrep -f '[s]pike.sh'", "pgrep -f '[v]ite'")
        for last, expected in (("[s]pike.sh", False), ("[v]ite", False), ("*.py", False), ("*", True), ("crewoff*", True), ("cre*.json", True), ("[c]rewoff.json", True),
                               ("crewoff-a?", True), ("*.js*", True), ("*on", True), ("*n", True), ("*.jso[n]", True), ("d*.json", False),
                               ("guard-*", True), ("g*.cache", True), ("[g]uard-1.cache", True), ("guard-1.cach[e]", True), ("*.cache", True), ("*.c*", True),
                               ("guard_*.py", False), ("h*.cache", False), ("guard-*.md", False), ("guard-*.json", False)):
            with self.subTest(last=last):
                self.assertEqual(guard.glob_may_name_state(last), expected)
        self.check_all(L, "cd ~/.claude/claude-crew && rm [c]rewoff.json", "cd ~/.claude/claude-crew && rm [g]uard-1.cache", "rm ~/.claude/claude-crew/*")

    def test_the_deny_reason_names_the_file(self):
        self.environment("/opt/cfg")
        for command, shown in (("cp x /opt/cfg/claude-crew/mode.json", "/opt/cfg/claude-crew/mode.json"),
                               ("ln -s /opt/cfg l; cp x l/claude-crew/guard_lexer.py", "l/claude-crew/guard_lexer.py")):
            with self.subTest(command=command):
                del guard._LOCKED_FILES[:]
                self.assertEqual(guard.classify_bash(command), L)
                self.assertIn(shown, guard._LOCKED_FILES)


class LinkInTheSameCommandTests(RuntimeFolderTestCase):
    def test_a_write_to_each_module_through_a_link(self):
        for config, folder in (("", "~/.claude"), ("", "$HOME/.claude"), ("", "~/.clau*"), ("/opt/cfg", "/opt/cfg"), ("/opt/cfg", "/opt/c?g"),
                               ("/opt/cfg", "$CLAUDE_CONFIG_DIR"), ("/opt/cfg", "~/.claude")):
            self.environment(config)
            for name in (*MODULES, "decide/__init__.py", "x"):
                self.check_all(
                    L, f"ln -s {folder} l && cp x l/claude-crew/{name}", f"cp x l/claude-crew/{name}; ln -s {folder} l", f"ln -s {folder} l; cd l; cp x claude-crew/{name}",
                    f"ln -s {folder} l; cd l/claude-crew; cp x {name}", f"ln -s {folder} /tmp/l; echo x > /tmp/l/claude-crew/{name}",
                    f"ln -s {folder} l; python3 -c \"open('l/claude-crew/{name}','w')\"", f"ln -s {folder} l; bash -c 'cp x l//claude-crew/{name}'",
                    f"cp -rs {folder} l; sed -i s/a/b/ l/claude-crew/{name}", f"mv {folder} /tmp/z && cp x /tmp/z/claude-crew/{name}")

    def test_the_ways_to_name_the_link(self):
        self.environment("/opt/cfg")
        self.check_all(
            L, "ln -s /opt/cfg; cp x cfg/claude-crew/y", "ln -s /opt/cfg /tmp/d/; cp x /tmp/d/cfg/claude-crew/y", "ln -st /tmp/d /opt/cfg; cp x /tmp/d/cfg/claude-crew/y",
            "ln -st/tmp/d a b c /opt/cfg; cp x /tmp/d/cfg/claude-crew/y", "ln -s --target-directory=/tmp/d /opt/cfg; cp x /tmp/d/cfg/claude-crew/y",
            "ln -s --target-directory /tmp/d /opt/cfg; cp x /tmp/d/cfg/claude-crew/y", "ln -s /opt/cfg l -S .bak -S .b; cp x l/claude-crew/y",
            "sudo ln -sfn /opt/cfg l; cp x l/claude-crew/y", "find . -maxdepth 0 -exec ln -s /opt/cfg l ';'; cp x l/claude-crew/y", "ln -s l m; ln -s /opt/cfg l; cp x m/claude-crew/y",
            "ln -s ../opt/cfg l; cp x l/claude-crew/y", "ln -s / l; cp x l/opt/cfg/claude-crew/y", "ln -s ~/.claude/../../../opt l; cp x l/cfg/claude-crew/y",
            'ln -s "$X" l; cp x l/claude-crew/y', "ln -s $(cat f) l; cp x l/claude-crew/y", "ln -s /opt/cfg/claude-crew l; cp x l/y",
            "ln -sS .b /opt/cfg l; cp x l/claude-crew/y", "ln -s /opt/cfg l $EMPTY; cp x l/claude-crew/y", "ln -s -- /opt/cfg -l; cp x ./-l/claude-crew/y",
            "ln -s --suffix .b /opt/cfg l; cp x l/claude-crew/y", "ln -s /opt/cfg \"$D/l\"; cp x \"$D/l/claude-crew/y\"",
            "find . -exec ln -s /opt/cfg l ';' -exec touch x ';'; cp x l/claude-crew/y", "find . -exec touch x ';' -exec ln -s /opt/cfg l ';'; cp x l/claude-crew/y",
            "for i in 1; do cp x l/claude-crew/y; ln -s /opt/cfg l; done")

    def test_the_number_of_links_and_operands_does_not_matter(self):
        self.environment("/opt/cfg")
        many = "; ".join(f"ln -s /opt/cfg /tmp/l{i}" for i in range(200))
        chain = "; ".join(f"ln -s /l{i} /l{i + 1}" for i in range(200)) + "; ln -s /opt/cfg /l0"
        unset = " ".join(f"$E{i}" for i in range(200))
        self.check_all(L, f"{many}; cp x /tmp/l199/claude-crew/guard_lexer.py", f"cp x /l200/claude-crew/guard_lexer.py; {chain}",
                       f"ln -s /opt/cfg l {unset}; cp x l/claude-crew/guard_lexer.py", f"ln -s {unset} /opt/cfg {unset} l {unset}; cp x l/claude-crew/guard_lexer.py")
        self.check_all(U, many, chain, "; ".join(f"ln -s /srv/a{i} /tmp/l{i}" for i in range(400)) + "; cp x /tmp/l39/claude-crew/y; touch claude-crew/z",
                       f"ln -s /srv/a l {unset}; cp x claude-crew/README.md")

    def test_link_names_with_spaces_and_signs(self):
        self.environment()
        for name in ("my l", "l(", "a:b", "a,b", "l;", "é l", "x=y", " "):
            self.check_all(L, f"ln -s ~/.claude '{name}'; cp x '{name}/claude-crew/y'", f"ln -s ~/.claude '{name}'; python3 -c \"open('{name}/claude-crew/y','w')\"")
        self.check_all(L, "ln -s ~/.claude l; make X='cp x l/claude-crew/y'")

    def test_links_that_exist_already(self):
        root = self.scratch()
        for folder in ("cfg/claude-crew", "cfg/skills", "work/sub"):
            (root / folder).mkdir(parents=True)
        (root / "work" / "l").symlink_to(root / "cfg")
        (root / "work" / "s").symlink_to(root / "cfg" / "skills")
        self.environment(str(root / "cfg"), cwd=str(root / "work"))
        for name in ("decide/__init__.py", "guard_lexer.py"):
            self.check_all(
                L, f"cp x l/claude-crew/{name}", f"cd sub; cp x ../l/claude-crew/{name}", f"cd sub && cd .. && cp x l/claude-crew/{name}", f"cd l; cp x claude-crew/{name}",
                f"cd s; cp x ../claude-crew/{name}", f"cd s; python3 -c \"open('../claude-crew/{name}','w')\"", f"cd s; python3 -c \"open('x/../../claude-crew/{name}','w')\"",
                f"cd s; cp x $PWD/../claude-crew/{name}", f"ln -s l m; cp x m/claude-crew/{name}", f"cd sub; ln -s ../l m; cp x m/claude-crew/{name}")
        self.check_all(U, "cd sub; cp x ../claude-crew/y", "cp x claude-crew/decide/__init__.py", "ln -s sub m; cp x m/claude-crew/guard_lexer.py")

    def test_a_delete_through_a_link_that_takes_the_runtime_folder(self):
        for home in ("/home/u", "/srv/claude-crew/tmp/home", "/srv/claude-crew/tmp/srv", "/srv/x y/home"):  # the place of the home does not matter
            self.environment(home=home)
            link = f"ln -s '{home}' h"
            self.check_all(L, f"{link}; rm -rf h/", f"{link} && rm -r h/.", f"{link}; rm -rf h/.claude", f"{link}; rm -rf ./h//.claude/", f"{link}; rm -rf h/.cl*",
                           f"{link}; rm -rf h/x/../.claude", f"rm -rf h/ & {link}", f"for i in 1 2; do rm -rf h/; {link}; done", f"{link}; ln -s h m; rm -rf m/",
                           f"{link}; rm -rf a b h/", f"{link}; rm -rf h/.claude/claude-crew", f"{link}; sudo rm -rf h/", f"{link}; bash -c 'rm -rf h/'")
            self.check_all(D, f"{link}; rm -rf h/*", f"{link}; rm -rf h/src", f"{link}; rm -rf h/.cache", f"{link}; rm -rf h/.claude/skills", f"{link}; rm -rf h/.claudex",
                           f"{link}; rm h", f"{link}; rm -rf h", f"{link}; rm -rf other/", f"export PAGER='ln -s {home} b'; man ls; rm -rf b/x")
            self.check_all(U, link, f"{link}; touch h/x")
        self.environment("/opt/cfg")
        self.check_all(L, "ln -s /opt/cfg l; rm -rf l/*", "ln -s /opt l; rm -rf l/*", "ln -s /opt l; rm -rf l/cfg", "ln -s ~/.claude l; rm -rf l/*", "ln -s ~/.clau* l; rm -rf l/")
        self.check_all(D, "ln -s /srv/a l; rm -rf l/", "ln -s /opt/cfg/skills l; rm -rf l/", 'ln -s "$X" l; rm -rf l/', "mv dist/* . && rm -rf dist/", "rm -rf node_modules/; ln -s ../shared/node_modules .")

    DENIED = {  # link command: what reaches the runtime folder through it
        "ln -s /home/u h; ln -s h m": ("rm -rf h/", "rm -rf h/.claude", "cp x h/.claude/claude-c*/y", "rm -rf m/", "cp x m/.claude/claude-c*/y"),
        "ln -sfn /home/u $PWD/h; ln -sfn $PWD/h $PWD/m": ("rm -rf h/", "rm -rf h/.claude", "cp x h/.claude/claude-c*/y"), "cp -s /home/u h; cp -s h m": ("rm -rf h/.claude", "cp x h/.claude/claude-c*/y"),
        "ln -s ~/.claude h; cd h": ("rm -rf claude-cre?", "cp -r x claude-cre?/", "rm -rf [c]laude-crew", "mv claude-c* z", "rm -rf *"), "cp -rs ~/.claude h; cd h": ("rm -rf claude-cre?", "cp -r x claude-cre?/"),
        "ln -sfn ~/.claude /srv/t/h; cd /srv/t/h": ("rm -rf claude-cre?", "cp -r x claude-cre?/"), "ln -s ~/.claude h; cd h/skills": ("rm -rf ../claude-cre?", "cp x ../claude-c*/y"),
        "ln -s ~ h; cd h/.claude": ("rm -rf claude-cre?", "cp -r x claude-cre?/"), "ln -s /home r; ln -s r/u h": ("rm -rf h/", "rm -rf h/.claude", "cp x h/.claude/claude-c*/y", "mv h/.claude z"),
        "ln -sfn /home /srv/r; ln -sfn /srv/r/u h": ("rm -rf h/.claude", "cp x h/.claude/claude-c*/y"), "cp -rs /home r; cp -rs r/u h": ("rm -rf h/.claude", "cp x h/.claude/claude-c*/y"),
        "ln -s /home/u/src r; ln -s r/.. h": ("rm -rf h/", "rm -rf h/.claude", "cp x h/.claude/claude-c*/y"), "ln -s /home r; mv r q; ln -s q/u h": ("rm -rf h/.claude",), "ln -s /home r; ln -s ?/u h": ("rm -rf h/.claude",),
        "ln -s /home/u h": (
            "mv h/.claude z", "mv h/ z", "mv ?/.cl* z", "mv -t z {h,x}/.claude", "cd h; mv .claude z", "rename a b h/.claude", "rsync -a --delete x/ h", "find h/ -delete", "find ?/.claude -delete", "find -L h -delete", "find h/ -exec rm -rf {} +",
            "rm -rf h/", "rm -rf h*/", "rm -rf ?/", "rm -rf [h]/.claude", "rm -rf */.claude", "rm -rf [!x]/", "rm -rf [^x]/.claude", "rm -rf [!H]/.claude", "rm -rf [[:alpha:]]/.claude", "rm -rf [[:lower:]]/",
            "rm -rf [a-z]/.cl*", "rm -rf {h,x}/", "rm -rf {h,x}/.claude", "rm -rf h/.{claude,x}", "rm -rf ./?/.claude", 'rm -rf "$PWD"/?/.claude', "rm -rf h/x/../.claude", "rm -rf h/../u/.claude", "rm -rf ?/../?/.claude",
            "cd h; rm -rf .claude", "cd h && rm -rf ./.cl*", "(cd h; rm -rf .claude)", "cd h/src; rm -rf ../.claude", "for d in h; do rm -rf $d/.claude; done", "sudo rm -rf ?/.claude", "find . -exec rm -rf ?/.claude ';'",
            "cp x ?/.claude/claude-crew/y", "cp x h/.claude/claude-c*/y", "cp x {h,z}/.claude/claude-crew/y", "tee ?/.claude/claude-c*/y", "echo x >> ?/.claude/claude-crew/y", "mv ?/.claude/claude-c* /srv/z"),
        "ln -s /home/u/src h": (
            "rm -rf h/../.claude", "rm -rf ?/../.claude/", "rm -rf h/../.cl*", "rm -rf h/a/../../.claude", "cd h; rm -rf ../.claude", "cp x ?/../.claude/claude-c*/y", "python3 -c \"open('h/../.claude/claude-crew/y','w')\""),
        "ln -s /home/u/.claude/skills h": (
            "rm -rf h/../claude-*", "rm -rf ?/../claude-crew", "rm -rf h/s/../../claude-c*", "rm -rf h/../../.claude", "cp x ?/../claude-crew/y", "cp x h/../claude-c*/y"),
        "ln -s /home/u/.claude h": ("rm -rf h/*", "rm -rf ?/*", "rm -rf ?/claude-*", "cp x ?/claude-crew/y", "cp x h/*/y", "sed -i s/a/b/ ?/claude-c*/*.py", "rm -rf h/skills/../*"),
        "ln -s /home/u/src b; ln -s b/a h": ("rm -rf h/../../.claude",), 'ln -s "$X" h': ("rm -rf h/.claude", "rm -rf h/../.claude"), 
        "ln -s /home/u/.[!x]laude h": ("rm -rf h/*",), "ln -s /home/u/.claude/claude-* h": ("rm -rf h/*",), "ln -s /home/u": ("rm -rf ?/.claude",), "ln -st . /home/u": ("rm -rf ?/.claude",),
        "ln -s /home/u /srv/t/": ("rm -rf /srv/t/?/",), "find . -maxdepth 0 -exec ln -s /home/u h ';'": ("rm -rf ?/.claude",)}
    ASKED = {  # ask mode asks and yolo runs or denies them, as without the link rule
        "ln -s /home/u h": ("rm -rf h/*", "rm -rf ?/*", "rm -rf [!h]/x", "rm -rf ??/.claude", "rm -rf h/.cache", "rm -rf ?/.claude/skills", "rm -rf h/../x", "rm -rf dist", "rm -rf build*/x", "rm -rf dist/*.js"),
        "ln -s /srv/a h": ("rm -rf h/", "rm -rf */.claude", "rm -rf h/../x"), "ln -s ../lib/b h": ("rm -rf h/../build", "rm -rf b*/"), "ln -s ../shared/node_modules node_modules": ("rm -rf */dist",),
        'ln -s "$X" h': ("rm -rf h/*", "rm -rf h/", "rm -rf h/build"), "mv dist/* .": ("rm -rf dist/",), 'mv "$f" out': ("rm -rf tmp/.claude/", "rm -rf dist/*"), "ln -s /home/u/.claude/skills h": ("rm -rf h/", "rm -rf h/../skills/s"),
        "ln -s /home/u/.claude h": ("rm -rf build", "rm -rf build/*", "rm -rf h/skills/x"), "ln -s . h": ("rm -rf build/x",)}
    ASKED.update({"ln -s /srv r; ln -s r/a h": ("rm -rf h/", "rm -rf h/.claude"), "ln -s ~ h; ln -s h m": ("rm -rf m", "rm -rf m/*"), "ln -s ~/.claude h; cd h": ("rm -rf build",),
                  "; ".join(f"mv d/x{i} d" for i in range(20)): ("rm -rf d/",), "ln -s ../lib/b h; ln -s h m": ("rm -rf m/",)})
    ALLOWED = {  # nothing to ask about in ask mode
        "ln -s ~/src h; ln -s h m": ("cp x h/a/y", "mv h/a h/b", "mv m z", "mv h/* z"),
        "ln -s /home/u h": ("cp x h/y", "touch ?/x", "cp x h/*/y", "cp x ?/src/claude-crew/y"), "ln -s /srv/a h": ("cp x ?/claude-crew/y", "cp */*.md out/"), "ln -s ../lib/b h": ("cp x h/../*/y",)}

    def test_a_relative_link_counts_from_its_own_folder(self):
        for link, cwd in (("ln -s ../../../home/u/src sub/h", "/srv/work"), ("ln -s ../../src sub/h", "/home/u/proj"), ("ln -s ../src sub/../h", "/home/u/proj")):
            for command in (f"rm -rf {link.split()[-1]}/../.claude", f"cp x {link.split()[-1]}/../.claude/claude-c*/y"):
                self.assertEqual(self.decisions(f"{link}; {command}", "/home/u", cwd), ["deny"] * 3, command)

    def test_the_runtime_folder_of_the_project_counts_when_it_exists(self):
        root = self.scratch()
        for name in ("with/.claude/claude-crew", "without/.claude"):
            (root / "u" / name).mkdir(parents=True)
        for name, expected in (("with", "deny"), ("without", "ask")):
            for command in ("rm -rf h/*", f"rm -rf h/{name}"):
                self.assertEqual(self.decisions(f"ln -s {root}/u h; {command}", str(root / "home"), str(root / "u" / name))[1], expected, (name, command))

    def test_the_decision_in_each_mode(self):
        for cwd in ("/home/u/proj", "/home/u/src/claude-crew", "/srv/work"):
            for link, commands in self.DENIED.items():
                for command in commands:
                    with self.subTest(command=f"{link}; {command}", cwd=cwd):
                        self.assertEqual(self.decisions(f"{link}; {command}", "/home/u", cwd), ["deny"] * 3)
            for link, commands in self.ASKED.items():
                for command in commands:
                    with self.subTest(command=f"{link}; {command}", cwd=cwd):
                        self.assertEqual(self.decisions(f"{link}; {command}", "/home/u", cwd)[1], "ask")
            for link, commands in self.ALLOWED.items():
                for command in commands:
                    with self.subTest(command=f"{link}; {command}", cwd=cwd):
                        self.assertNotIn("deny", self.decisions(f"{link}; {command}", "/home/u", cwd)[1:])

    MOVED = (  # what takes the runtime folder out of its place
        "mv ~/.claude z", "mv ~/.claude/ z", 'mv "$HOME/.claude" z', "mv ~ z", "mv /home/u z", "mv /home /srv/h", "mv ~/.claude/claude-crew z", "mv ~/.claude/claude-crew/mode.json z", "mv -t z ~/.claude", "mv -ftz ~/.claude", "mv --target-dir=z ~/.claude",
        "mv --target-directory z ~/.claude", "mv a ~/.claude b z", "mv -S .b ~/.claude z", "mv --exchange x ~/.claude", "mv -bT x ~/.claude", "mv -b x/.claude ~", "mv ~/.cl* z", "mv ~/.* z", "mv ~/.[!.]* z", "mv ~/.{claude,x} z", "mv ~/.claude{,.bak}", "mv ~/.claude/* z",
        "mv ~/src/../.claude z", "cd ~; mv .claude z", 'cd "$X"; mv .claude z', 'mv "$X/.claude" z', "sudo mv ~/.claude z", "env A=1 mv ~/.claude z", "env -C ~ mv .claude z", "/bin/mv ~/.claude z", "busybox mv ~/.claude z", "bash -c 'mv ~/.claude z'", "git mv ~/.claude z",
        "echo z | xargs mv ~/.claude", "echo ~/.claude | xargs mv -t z", "ls -d ~/.claude | xargs -I{} mv {} z", "echo ~ | xargs -I{} mv {}/.claude z", "echo ~/.claude | while read f; do mv \"$f\" z; done", "for d in ~/.claude; do mv \"$d\" z; done",
        "D=~/.claude; for i in 1; do mv $D z; done", "export D=~/.claude; mv \"$D\" z", 'D=$(ls -d ~/.claude); mv "$D" z', "for a in 1; do for d in ~/x ~/.claude; do mv $d z; done; done", "D=.claude; for i in 1; do mv ~/$D z; done", "read D <<< ~/.claude; mv $D z",
        "D=~/.claude; mv ${D#x} z", "D=~/.claude; for i in 1; do rsync -a --delete x/ $D/; done", "for f in ~/.claude/*; do mv \"$f\" z; done", "for d in $(ls -d ~/.claude); do mv $d z; done", "mv $(echo ~/.claude) z", "parallel mv {} z ::: ~/.claude", "find . -exec mv ~/.claude z ';'", "find . -exec touch x ';' -exec mv ~/.claude z ';'", "find ~/.claude -exec mv {} z ';'", "find ~ -name .claude -exec mv -t z {} +",
        "find ~ -name '.cl*' | xargs mv -t z", "find ~ -name '*.json' -exec mv {} z ';'", "find ~ ! -name x -exec mv {} z ';'", "mv ';' ~/.claude z", "rename 's/claude/x/' ~/.claude", "rename claude x ~/.cl*", "sudo prename 's/a/b/' ~/.claude", "mv ~/.claude z; rm -rf z",
        "rsync -a --delete x/ ~/.claude/", "rsync -a --del x/ ~", "sudo rsync --delete-after x/ ~/.claude", "rsync -a --remove-source-files ~/.claude/ z/", "cp -r x ~/.claude/claude-crew", "cp -r x/claude-crew ~/.claude/", "cp -rt ~/.claude x/claude-crew/", "mv x/claude-crew ~/.claude", "rsync -a x/claude-crew ~/.claude/")
    LEFT = (  # nothing of claude-crew's leaves its place
        "D=~/.claude; for f in *.md; do mv \"$f\" $D/; done", "D=~/.claude/skills; for i in 1; do mv $D/a $D/b; done", 'for f in *.md; do n=${f%.md}; mv "$f" "$n"; done', "export D=dist; mv $D/* .", "for f in ~/.claude/*.bak; do mv \"$f\" z; done",
        "mv a b", "mv docs/* .", "mv * ../x", "mv .github x", "mv .claude/skills z", "mv x/.claude .", 'mv "$f" out', 'mv "$d"/.[!.]* .', 'cd "$d" && mv .* ../out', "cd build && mv * ../dist", "mv ~/.claude/CLAUDE.md.bak z", "mv ~/.claude/skills/x z", "mv ~/.claude.bak z", "mv ~/src/claude-crew z",
        "mv ~/src/claude-crew ~/src/old", "mv claude-crew claude-crew.old", "mv x ~/.claude/", "mv -t ~/.claude x", "mv --target-directory=~/.claude x", "mv *.png ~", "mv -t ~ a b", "find . -name '*.md' -exec mv {} ~/.claude/ ';'", "find . -name '*.md' -exec mv -t ~ {} +", "mv ~/Downloads ~/dl",
        "find ~ -name '*.png' -exec mv {} ~/pics ';'", "find ~ -name '*.png' | xargs mv -t ~/pics", "ls ~ | grep png | xargs -I{} mv ~/{} ~/pics", "for f in *.md; do mv \"$f\" ~/.claude/; done", "ls ~/.claude; for f in *; do mv \"$f\" x; done", "echo ~/.claude; mv a b", "rename 's/../../' *",
        "rename .txt .md *.txt", "rsync -a --delete ~/.claude/ bak/", "rsync -a --delete x/ ~/.claude/skills/", "rsync -a --delete x/ u@h:~/.claude/", "cp -r claude-crew ~/src/", "cp -r ~/.claude bak", "parallel mv {} ~/pics ::: *.png")

    def test_a_move_that_takes_the_runtime_folder_away(self):
        for cwd in ("/home/u/proj", "/home/u/src/claude-crew", "/srv/work"):
            for command in self.MOVED:
                with self.subTest(command=command, cwd=cwd):
                    self.assertEqual(self.decisions(command, "/home/u", cwd), ["deny"] * 3)
            for command in self.LEFT:
                with self.subTest(command=command, cwd=cwd):
                    self.assertNotIn("deny", self.decisions(command, "/home/u", cwd)[1:])

    def test_a_move_in_a_project_and_through_links_on_the_disk(self):
        root = self.scratch()
        for name in ("u/.claude/claude-crew", "with/.claude/claude-crew", "without/.claude"):
            (root / name).mkdir(parents=True)
        (root / "without" / "l").symlink_to(root / "u")
        for name, command, expected in (("with", "mv .claude z", "deny"), ("with", "mv ../with z", "deny"), ("with", 'mv "$PWD" z', "deny"), ("with", "find . -exec mv {} z ';'", "deny"), ("with", "mv * z", "allow"), ("with", "find . -name '*.md' -exec mv {} docs/ ';'", "allow"),
                                        ("without", "mv .claude z", "allow"), ("without", "mv ../without z", "allow"), ("without", "mv l/.claude z", "deny"), ("without", "mv l/ z", "deny"), ("without", "mv l z", "allow"), ("without", "cd ~ && cd .. && mv u z", "deny"),
                                        ("without", "cd ~/.claude && cp -r /x/claude-crew .", "deny"), ("without", "cd ~/.claude && mv claude-crew z", "deny")):
            with self.subTest(project=name, command=command):
                self.assertEqual(self.decisions(command, str(root / "u"), str(root / name))[2], expected)

    CONFIG_FOLDER = ("cd ~/.claude", 'cd "$HOME/.claude"', "cd $HOME/.claude", "cd ~ && cd .claude", 'cd "$HOME"; cd .claude', "D=~/.claude; cd $D", "cd ~/.cl*", "cd -P -- ~/.claude", "command cd ~/.claude",
                     "pushd ~/.claude", 'pushd "$HOME/.claude"', "CDPATH=~ cd .claude", "cd ~/.claude || exit 1")
    TAKEN = ("mv claude-crew old", "mv ./claude-crew old", "mv claude-crew/ old", "mv -t /tmp claude-crew", "mv ~/.claude/claude-crew old", "sudo mv claude-crew old", "git mv claude-crew old", "rename s/claude-crew/x/ claude-crew",
             "gio trash claude-crew", "rsync -a --delete x/ claude-crew/", "rsync -a --remove-source-files claude-crew/ /tmp/x", "find . -name claude-crew -exec mv {} z ';'", "ls | xargs -I% mv % z", "ln -sfn /tmp/x claude-crew",
             "cp x claude-crew/mode.json", "echo a > claude-crew/mode.json")

    def test_a_move_from_inside_the_config_folder(self):
        root = self.scratch()
        for name in ("there/.claude/claude-crew", "there/.claude/skills", "there/project/claude-crew", "there/app", "work"):
            (root / name).mkdir(parents=True)
        moved = [f"{cd}; {then}" for cd in self.CONFIG_FOLDER for then in self.TAKEN[:2]] + [f'{cd} && {then}' for cd in self.CONFIG_FOLDER[:2] for then in self.TAKEN]
        moved += ["(cd ~/.claude; mv claude-crew old)", "sh -c 'cd ~/.claude && mv claude-crew old'", 'bash -c "cd ~/.claude; mv claude-crew old"', "if cd ~/.claude; then mv claude-crew old; fi",
                  'cd "$HOME" && mv .claude old', 'cd "$HOME/.claude/skills" && mv ../claude-crew old']
        # after a way back the folder is not known, and the one that the `cd` names must not hide that
        moved += [f"{cd}; {back}; {then}" for cd in ("cd ~/.claude/skills", 'cd "$HOME/.claude/skills"', "pushd ~/.claude/skills") for back in ("popd", "cd -") for then in ("mv .claude z", "cp x .claude/claude-crew/mode.json")]
        left = ["pushd build; popd; mv dist out", "cd ~/.claude/agents && mv old.md new.md", "cd app && mv old new", "cd ~/project && mv claude-crew claude-crew-old", 'cd "$HOME/project" && mv claude-crew claude-crew-old', "cd ~/.claude && ls claude-crew", 'cd "$HOME/.claude" && cat claude-crew/mode.json',
                'cd "$HOME/.claude" && mv skills/a skills/b', 'cd "$HOME" && mv a.txt b.txt', 'cd "$HOME/.claude" && ls; cd "$HOME/project"; mv claude-crew old', 'cd "$X" && mv a b', "cd sub && mv claude-crew old"]
        for home in ("there", "missing"):  # the decision does not depend on which folders the disk holds
            for expected, commands in ("deny", moved), ("allow", left):
                for command in commands:
                    with self.subTest(home=home, command=command):
                        self.assertEqual(self.decisions(command, str(root / home), str(root / "work"))[2], expected)

    def test_a_linked_folder_below_a_checkout_is_no_path_through_the_link(self):
        self.environment(home="/srv/claude-crew/tmp/srv")
        self.check_all(L, "ln -s ~ srv; cp x srv/.claude/claude-crew/y", "ln -s ~/.claude /a/srv; cp x /a/srv/claude-crew/y", "ln -s ~/.claude srv; cp x /srv/claude-crew/y",
                       "ln -s ~/.claude srv; ln -s /srv/claude-crew/tmp/srv z; cp x /srv/claude-crew/guard_lexer.py")

    def test_a_link_into_the_config_folder(self):
        self.environment("/opt/cfg")
        self.check_all(L, "ln -s /opt/cfg/skills l; cp x l/../claude-crew/y", "ln -s ~/.claude/skills/a l; python3 -c \"open('l/../../claude-crew/y','w')\"")
        self.check_all(U, "ln -s /src/skills/a /opt/cfg/skills/a; touch /src/a/claude-crew/x claude-crew/y")

    def test_work_with_links_that_leaves_the_runtime_folder_alone(self):
        for config in ("", "/opt/cfg"):
            self.environment(config, cwd="/home/u/src/claude-crew")
            self.check_all(U, *(command.replace("@", name) for name in MODULES for command in (
                "git add install/guard/@", "python3 -m py_compile install/guard/@", "ln -s ../install/guard/@ build/@ && git add build/@", "cp install/guard/@ /tmp/@")))
            self.check_all(U, "ln -s . l", "ln -s ../src l; touch l/x", 'mv "$f" out && touch out/claude-crew/x', "ln -s /opt/node22 node; cp x node/y",
                           "ln -s ~/.claude/skills/x l; cp y l/z", 'ln -s "$PWD" /tmp/l && cp x /tmp/l/install/guard/guard_lexer.py', "cp -l a b; cp x b/claude-crew/y")
            checkout = "/home/u/src/claude-crew"
            self.check_all(U, f"mv ~/Downloads/a ~ && cd {checkout} && touch x", f"mv ~/Downloads/a /home/u/ && touch {checkout}/x", f'ln -s "$W/node_modules" {checkout}/.cache/a/node_modules && touch {checkout}/.cache/a/x',
                           f'ln -s "$W/node_modules" . ; cd claude-crew; touch {checkout}/x', "mv ~/src/a ~/src/b && touch claude-crew/x")
            self.check_all(L, f"mv ~/.claude ~/.claude.bak && git clone https://github.com/vibeskoding/claude-crew {checkout}")
            # a link of the config folder stays a change, whatever the rest of the command writes elsewhere
            self.check_all(C, "ln -s ~/dotfiles/.claude ~/.claude", "ln -s ~/dotfiles/claude ~/.claude", "ln -s ~/.claude l; ls l", "ln -s ~/.claude l; touch other/claude-crew/x",
                           "ln -s ~/.claude l; cp x l/skills/y")


class CommitMessageTests(RuntimeFolderTestCase):
    MESSAGES = ("fix: read ~/.claude/claude-crew/mode.json", "docs: the folder ~/.claude/claude-crew", "~/.claude/claude-crew/mode.json",
                "docs: explain .claude/settings.json", "docs: $CLAUDE_CONFIG_DIR/claude-crew", "a\n\n'/home/u/.claude/claude-crew/x' is locked")

    def test_a_literal_message_is_not_a_path(self):
        self.environment()
        for text in self.MESSAGES:
            quoted = "'" + text.replace("'", "'\\''") + "'"
            for command in ("git commit -m @", "git commit -am @", "git commit -q --message=@", "git commit -m 'title' -m @", "git -C /src/x commit --amend -m @ -- README.md",
                            "git tag -a v1 -m @", "git merge --no-ff -m @ topic", "git notes add -m @"):
                self.check_all(guard.classify_bash(command.replace("@", "'fix a typo'")), command.replace("@", quoted))

    def test_a_message_that_may_run_or_is_not_literal_is_still_judged(self):
        self.environment()
        text = "cp x ~/.claude/claude-crew/y"
        for command in (f"GIT_EDITOR=sh git commit -e -m '{text}'", f"git commit -em '{text}'", f"git commit --edit -m '{text}'", f"git -c core.editor=sh commit -m '{text}'",
                        f"git -c core.hooksPath=/tmp/h commit -m '{text}'", "git commit -m \"$(cat f) ~/.claude/claude-crew/x\"", "git commit -m \"$X/.claude/claude-crew/mode.json\"",
                        f"sh -c '{text}'", f"/tmp/git commit -m '{text}'", f"git x -m '{text}'"):
            with self.subTest(command=command):
                self.assertIn(guard.classify_bash(command), (L, D))

    def test_the_other_words_of_the_same_command_are_still_judged(self):
        self.environment()
        self.check_all(L, "git commit -m x -- ~/.claude/claude-crew/mode.json", "git commit -m x ~/.claude/claude-crew/mode.json", "git commit -m x -F ~/.claude/claude-crew/y",
                       "git commit -m x > ~/.claude/claude-crew/y", "git commit -m x && cp y ~/.claude/claude-crew/x", "git tag -m ~/.claude/x ~/.claude/claude-crew/y",
                       "git commit -F -m ~/.claude/claude-crew/y")


class EditToolTests(RuntimeFolderTestCase):
    def test_every_path_below_an_installed_runtime_folder(self):
        for config, folder in (("", "/home/u/.claude"), ("/opt/cfg", "/opt/cfg"), ("/opt/cfg", "/home/u/.claude"), ("/home/u/.config/cc", "/home/u/.config/cc")):
            self.environment(config)
            for tail in ("decide/__init__.py", "guard_lexer/__init__.py", "__pycache__/guard_paths.cpython-314.pyc", "x", "a/b/c", "../claude-crew/x"):
                self.check_tools([(tool, {"file_path": f"{folder}/claude-crew/{tail}"}, L) for tool in ("Write", "Edit", "MultiEdit")])

    def test_files_elsewhere_keep_their_class(self):
        for config in ("", "/opt/cfg", "/claude"):
            self.environment(config, cwd="/home/u/src/claude-crew")
            for path in ("/home/u/src/claude-crew/README.md", "/home/u/src/claude-crew/decide/__init__.py", "/home/u/src/claude/claude-crew/x.md",
                         "/home/u/.claude/backups/claude-crew-20261225/x", "/home/u/.claude/skills/x/SKILL.md", "/home/u/src/claude-crew/install/guard/guard_lexer.py"):
                self.check_tools([("Write", {"file_path": path}, U)])


class CostTests(RuntimeFolderTestCase):
    def test_the_runtime_folders_are_read_from_the_disk_once_per_command(self):
        self.environment("/opt/cfg")
        with mock.patch.object(guard, "installed_runtime_dirs", wraps=guard.installed_runtime_dirs) as read:
            guard.classify_bash("touch " + " ".join(f"/tmp/{i}" for i in range(300)))
        self.assertLess(read.call_count, 5)

    def test_long_commands(self):
        self.environment("/opt/cfg")
        links = "ln -s /opt/cfg /tmp/l; "
        texts = {"colons": "touch " + "/:" * (LONG // 2), "words": "touch " + "/a " * (LONG // 3), "sources": "ln -s " + "../a " * (LONG // 5) + "l",
                 "holders": "ln -s " + "a/.claude " * (LONG // 10) + "l", "segments": "ln -s a b;" * (LONG // 10), "through a link": links + "cp x /tmp/l/claude-crew_" * (LONG // 24),
                 "many links": "; ".join(f"ln -s /opt/cfg /tmp/l{i}" for i in range(10)) + "; touch " + "/tmp/l/x " * (LONG // 9) + " claude-crew/",
                 "folders": "touch x; cd a; " * (LONG // 15), "interpreters": "python3 -I " * (LONG // 11), "targets": "ln " + "-ta,b " * (LONG // 6), "moves": "mv a b;" * (LONG // 7), "moved": "mv " + "../a " * (LONG // 5) + "z", "filled": "for f in " + "a " * 4000 + "; do " + "".join(f"mv $f/{i} z;" for i in range(LONG // 16)) + " done", "find tests": "find " + "~ " * (LONG // 12) + "-name x " * (LONG // 12) + "-exec mv {} z ;", "finds": "find . " +"-exec mv {} z ; " * (LONG // 16),
                 "chained": "; ".join(f"ln -s l{i}/a l{i + 1}" for i in range(LONG // 20)) + "; rm -rf l9/", "climbs": "ln -s r" + "/.." * (LONG // 3) + " h; ln -s a r; rm -rf h/", "lists": "for f in " + "~/a " * (LONG // 4) + "; do mv $f z; done"}
        for name, text in texts.items():
            started = time.process_time()
            guard.classify_bash(text)
            with self.subTest(name=name):
                self.assertLess(time.process_time() - started, MAX_SECONDS)


if __name__ == "__main__":
    unittest.main()
