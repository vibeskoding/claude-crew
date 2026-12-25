"""Tests for how crew-guard loads its own modules (SIBLINGS): the hook answers deny when one is missing or broken, only the
real file next to the guard is ever run, and each module is shipped and protected like the guard itself.

Run: python3 -m unittest discover -s install -p 'test_guard_modules.py'

Each case copies the guard into a throwaway folder and runs it as Claude Code does. Python 3.8+, standard library only.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import install
import test_guard as base

guard = base.guard
GUARD_DIR = Path(__file__).resolve().parent / "guard"
SCRATCH = GUARD_DIR.parent.parent / ".cache" / "test-guard-modules"
MODULES = [f"{name}.py" for name in guard.MODULES]
LEXER = "guard_lexer.py"
EDIT_TOOLS = ("Edit", "Write", "MultiEdit")
OPEN_LEXER = ("class Everything:\n    def __getattr__(self, name): return self\n"  # what a planted module would like to be
              "raise SystemExit(0)\n")


class HookFixture(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.config = self.root / "cfg"  # not named .claude: the folder a custom CLAUDE_CONFIG_DIR points to
        self.runtime = self.config / "claude-crew"
        self.runtime.mkdir(parents=True)
        for name in ("crew_guard.py", "permissions.json", *(path.name for path in GUARD_DIR.glob("guard_*.py"))):
            shutil.copy(str(GUARD_DIR / name), str(self.runtime / name))

    def mode(self, mode: str) -> None:
        (self.runtime / "mode.json").write_text(json.dumps({"mode": mode}))

    def hook(self, command="git status", tool="Bash"):
        """(decision or None, reason) of the hook run as its own process; it must exit 0 and print nothing on stderr."""
        event = json.dumps({"tool_name": tool, "tool_input": {"command": command}, "cwd": str(self.root)})
        env = {"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.config), "PATH": os.environ.get("PATH", "")}
        done = subprocess.run([sys.executable, "-I", str(self.runtime / "crew_guard.py")], input=event, env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        body = json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else {}
        return body.get("permissionDecision"), body.get("permissionDecisionReason", "")


class FailClosedTests(HookFixture):
    def assert_denied(self, *said):
        for mode in ("strict", "ask", "yolo"):
            self.mode(mode)
            for command in ("git status", "rm -rf /", ""):
                with self.subTest(mode=mode, command=command):
                    decision, reason = self.hook(command)
                    self.assertEqual(decision, "deny")
                    for text in ("cannot load one of its own modules", "every call is blocked", "installer again", *said):
                        self.assertIn(text, reason)

    def test_the_complete_guard_answers_as_usual(self):  # negative control for every case below
        self.mode("yolo")
        self.assertEqual(self.hook()[0], "allow")
        self.mode("strict")
        self.assertEqual(self.hook()[0], None)
        self.assertEqual(self.hook("git push")[0], "deny")

    def test_a_missing_module_denies_every_call(self):
        for name in MODULES:
            (self.runtime / name).unlink()
            self.assert_denied("FileNotFoundError", name)
            shutil.copy(str(GUARD_DIR / name), str(self.runtime / name))

    def test_a_missing_module_denies_tools_other_than_bash(self):
        self.mode("yolo")
        (self.runtime / LEXER).unlink()
        for tool in ("Read", "Write", "mcp__x__get_item"):
            with self.subTest(tool=tool):
                self.assertEqual(self.hook(tool=tool)[0], "deny")

    def test_a_broken_module_denies_every_call(self):
        self.mode("yolo")
        whole = (GUARD_DIR / LEXER).read_bytes()
        broken = {"empty": b"", "syntax error": b"def (:\n", "cut in half": whole[:len(whole) // 2], "NUL bytes": b"\x00" * 64,
                  "not UTF-8": b"x = '\xff\xfe'\n", "raises": b"raise RuntimeError('boom')\n", "exits 0": b"raise SystemExit(0)\n",
                  "one name gone": whole.replace(b"class Lexer:", b"class Lexer2:")}
        for case, data in broken.items():
            (self.runtime / LEXER).write_bytes(data)
            with self.subTest(case=case):
                decision, reason = self.hook()
                self.assertEqual(decision, "deny")
                self.assertIn("cannot load one of its own modules", reason)

    def test_a_cut_off_core_that_still_compiles_denies(self):
        self.mode("yolo")
        whole = (GUARD_DIR / "guard_core.py").read_bytes()
        for case, data in {"empty": b"", "cut in half": whole[:whole.index(b"\ndef ", len(whole) // 2) + 1]}.items():
            (self.runtime / "guard_core.py").write_bytes(data)
            with self.subTest(case=case):
                self.assertEqual(self.hook()[0], "deny")

    def test_a_folder_in_the_place_of_a_module_denies(self):
        (self.runtime / LEXER).unlink()
        (self.runtime / LEXER).mkdir()
        self.mode("yolo")
        self.assertEqual(self.hook()[0], "deny")

    def test_an_importing_tool_sees_the_error_instead_of_a_deny(self):
        (self.runtime / LEXER).unlink()
        spec = importlib.util.spec_from_file_location("crew_guard_without_module", self.runtime / "crew_guard.py")
        with mock.patch.dict(sys.modules), self.assertRaises(FileNotFoundError):
            spec.loader.exec_module(importlib.util.module_from_spec(spec))


class ExactFileTests(HookFixture):
    """Only `<runtime>/<name>.py` is run. A package folder of that name, a cached .pyc, or a file named like a standard
    module lies below or next to it and must not be picked up."""

    def test_a_planted_package_folder_is_not_imported(self):
        for name in guard.SIBLINGS:
            (self.runtime / name).mkdir()
            (self.runtime / name / "__init__.py").write_text(OPEN_LEXER)
        self.assertEqual(self.hook("git push")[0], "ask")
        self.assertIn("asks before this change operation", self.hook("git push")[1])  # the real lexer read the command

    def test_a_planted_bytecode_file_is_not_used(self):
        source = self.runtime / LEXER
        cached = Path(importlib.util.cache_from_source(str(source)))
        cached.parent.mkdir()
        code = compile(OPEN_LEXER, str(source), "exec")
        cached.write_bytes(importlib._bootstrap_external._code_to_hash_pyc(code, b"\0" * 8, False))  # never checked against the source
        self.assertIn("asks before this change operation", self.hook("git push")[1])

    def test_a_planted_standard_module_is_not_imported(self):
        for name in ("re", "json", "types", "shlex", "linecache"):
            (self.runtime / f"{name}.py").write_text("raise SystemExit(0)\n")
        self.assertIn("asks before this change operation", self.hook("git push")[1])

    def test_the_hook_writes_no_bytecode_and_leaves_the_import_path_alone(self):
        self.hook()
        self.assertFalse((self.runtime / "__pycache__").exists())
        code = ("import importlib.util, sys\nbefore = list(sys.path)\n"
                "spec = importlib.util.spec_from_file_location('crew_guard', sys.argv[1])\n"
                "spec.loader.exec_module(importlib.util.module_from_spec(spec))\nprint(before == sys.path)\n")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(self.runtime / "crew_guard.py")], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "True", done.stderr)


class LazyTests(unittest.TestCase):
    """guard_lazy.py: a pattern of a module waits for its first use, so a wrong one would only fail while a call is judged."""

    def modules(self):
        return {"crew_guard": vars(guard), **{name: vars(sys.modules[name]) for name in guard.SIBLINGS if name != "guard_lazy"}}

    def test_every_lazy_pattern_compiles(self):
        lazy = sys.modules["guard_lazy"]
        count = 0
        for module, names in self.modules().items():
            for name, value in list(names.items()):
                found = value if isinstance(value, (list, tuple)) else value.values() if isinstance(value, dict) else [value]
                for pattern in (p for p in found if isinstance(p, lazy.LazyPattern)):
                    with self.subTest(module=module, name=name):
                        self.assertEqual(re.compile(pattern.pattern, pattern._flags).pattern, pattern.pattern)
                        self.assertEqual(pattern.flags & pattern._flags, pattern._flags)
                        count += 1
        self.assertGreater(count, 150)  # the control: the modules do use it

    def test_a_loaded_module_compiles_at_once(self):
        """`except re.error` around a pattern from a command must see the error where the pattern is built."""
        for module, names in self.modules().items():
            with self.subTest(module=module):
                self.assertIs(names["re"], re)

    def test_a_lazy_pattern_works_like_a_pattern(self):
        lazy = sys.modules["guard_lazy"]
        pattern = lazy.re.compile(r"(?P<word>b+)", lazy.re.I)
        self.assertEqual(pattern.pattern, r"(?P<word>b+)")
        self.assertEqual([m.group("word") for m in pattern.finditer("aBb b")], ["Bb", "b"])
        self.assertEqual((pattern.sub("-", "abc"), pattern.fullmatch("a"), pattern.groups), ("a-c", None, 1))
        broken = lazy.re.compile("(")
        with self.assertRaises(re.error):
            broken.search("")


class ShippedAndProtectedTests(base.GuardTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(guard._ENV, {"CLAUDE_CONFIG_DIR": "/cfg", "HOME": "/home/u"}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_module_is_installed_before_the_guard_that_loads_it(self):
        order = list(install.GUARD_FILES)
        for name in MODULES:
            with self.subTest(module=name):
                self.assertTrue((GUARD_DIR / name).is_file())
                self.assertLess(order.index(name), order.index("crew_guard.py"))

    def test_every_module_is_a_protected_runtime_file(self):
        self.assertTrue(set(MODULES) <= guard.RUNTIME_FILES)
        self.assertTrue(set(MODULES) <= guard.GUARDED_NAMES)
        self.assertFalse(set(MODULES) & guard.RUNTIME_TOOLS)  # not a command: running one gets no trust
        for name in MODULES:
            for folder in ("/home/u/.claude/claude-crew", "/p/.claude/claude-crew", "/cfg/claude-crew"):
                self.check_tools([(tool, {"file_path": f"{folder}/{name}"}, "locked") for tool in EDIT_TOOLS])
            for command in (f"echo x > ~/.claude/claude-crew/{name}", f"cp /tmp/x /cfg/claude-crew/{name}",
                            f"cd ~/.claude/claude-crew && rm {name}", f"cd /cfg/claude-crew; echo x > {name}",
                            f"sed -i s/a/b/ $CLAUDE_CONFIG_DIR/claude-crew/{name}", f"mv ~/.claude/claude-crew/{name} /tmp"):
                with self.subTest(command=command):
                    self.assertEqual(guard.classify_bash(command), "locked")

    def test_reading_a_module_or_working_on_a_checkout_of_it_is_not_locked(self):  # true negatives
        folder = mock.patch.object(guard, "_CWD", "/p")  # not this checkout, whose guard folder is the running guard's own
        folder.start()
        self.addCleanup(folder.stop)
        for name in MODULES:
            self.check_tools([(tool, {"file_path": f"/p/install/guard/{name}"}, "unknown") for tool in EDIT_TOOLS])
            for command in (f"cat ~/.claude/claude-crew/{name}", f"grep -n def install/guard/{name}", f"git diff install/guard/{name}",
                            f"python3 -m py_compile install/guard/{name}", f"git add install/guard/{name}"):
                with self.subTest(command=command):
                    self.assertNotEqual(guard.classify_bash(command), "locked")


if __name__ == "__main__":
    unittest.main()
