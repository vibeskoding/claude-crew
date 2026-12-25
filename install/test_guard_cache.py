"""Tests for the guard's stored code (crew_guard.py, guard_cache.py): it is used for exactly the files it was made from, and
whatever is wrong with it, the hook decides from the source or denies.

Run: python3 -m unittest discover -s install -p 'test_guard_cache.py'

Most cases run the real entry with small stand-ins for the guard's modules: what a call prints then says which code ran.
Python 3.8+, standard library only.
"""
import importlib.util
import json
import marshal
import os
import shutil
import subprocess
import signal
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

GUARD_DIR = Path(__file__).resolve().parent / "guard"
SCRATCH = GUARD_DIR.parent.parent / ".cache" / "test-guard-cache"
ENTRY = GUARD_DIR / "crew_guard.py"
STAND_INS = {
    "guard_lexer.py": "SAYS = 'source'\n",
    "guard_paths.py": "", "guard_options.py": "", "guard_vars.py": "", "guard_moves.py": "", "guard_repo.py": "",
    "guard_core.py": "import sys\nfrom guard_lexer import SAYS\n\n\ndef main():\n    sys.stdin.read()\n    print(SAYS)\n    return 0\n",
    "permissions.json": "{}",
}
AS_WRITTEN = ("same",) if sys.version_info >= (3, 11) else ("same", "uncompared", "written")  # what a second look says
OTHER_PYTHONS = [path for path in map(shutil.which, ("python3.9", "python3.10", "python3.11", "python3.12", "python3.13", "python3.14")) if path]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard_cache = load(GUARD_DIR / "guard_cache.py", "guard_cache_under_test")


class CacheFixture(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.config = self.root / "cfg"
        self.runtime = self.config / "claude-crew"
        self.make_runtime(self.runtime)
        self.trusted = self.root / "trusted"
        self.trusted.mkdir()
        shutil.copy(str(ENTRY), str(self.trusted / "crew_guard.py"))
        shutil.copy(str(GUARD_DIR / "guard_cache.py"), str(self.trusted / "guard_cache.py"))

    def make_runtime(self, folder: Path) -> None:
        folder.mkdir(parents=True)
        folder.chmod(0o755)  # whatever the umask is
        shutil.copy(str(ENTRY), str(folder / "crew_guard.py"))
        for name in ("guard_lazy.py", "guard_cache.py"):
            shutil.copy(str(GUARD_DIR / name), str(folder / name))
        for name, text in STAND_INS.items():
            (folder / name).write_text(text)

    def real_runtime(self) -> Path:
        """A runtime folder with the real guard."""
        folder = self.root / "real"
        folder.mkdir()
        folder.chmod(0o755)
        for name in ("crew_guard.py", "permissions.json", *(path.name for path in GUARD_DIR.glob("guard_*.py"))):
            shutil.copy(str(GUARD_DIR / name), str(folder / name))
        return folder

    def env(self, **more) -> dict:
        """The environment of a session in some project; a value of None leaves the variable out."""
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir(exist_ok=True)
        env = {"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.config), "PATH": os.environ.get("PATH", ""),
               "CLAUDE_PROJECT_DIR": str(elsewhere), **more}
        return {name: value for name, value in env.items() if value is not None}

    def hook(self, runtime=None, python=sys.executable, cwd=None, **env) -> str:
        """What one call says: the text of the code that ran, or the reason of a deny. Never a traceback."""
        done = subprocess.run([python, "-I", str((runtime or self.runtime) / "crew_guard.py")], input="{}", env=self.env(**env),
                              cwd=str(cwd or self.root), capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        if not done.stdout.startswith("{"):
            return done.stdout.strip()
        answer = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(answer["permissionDecision"], "deny")
        return answer["permissionDecisionReason"]

    def tool(self, verb: str, runtime=None, caches=None, python=sys.executable):
        """(exit code, state, path) of guard_cache.py, run as the installer and doctor run it: the trusted one, with the
        entry next to it, reads the files of `runtime`."""
        done = subprocess.run([python, "-I", str(self.trusted / "guard_cache.py"), verb, str(runtime or self.runtime),
                               str(caches or self.config / "claude-crew")], env=self.env(), capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", done.stderr)
        state, _, path = done.stdout.strip().partition(" ")
        return done.returncode, state, Path(path) if path else None

    def store(self, runtime=None) -> Path:
        code, state, path = self.tool("write", runtime)
        self.assertEqual((code, state), (0, "written"))
        return path

    def plant(self, path: Path, says: str) -> None:
        """Put well-formed code that is not that of the source at `path`, so that a call shows whether the cache is used."""
        entry = self.entry()
        sources = dict({f"{name}.py": b"" for name in entry.MODULES}, **{name: text.encode() for name, text in STAND_INS.items()})
        sources["guard_lazy.py"] = (GUARD_DIR / "guard_lazy.py").read_bytes()
        sources["guard_lexer.py"] = f"SAYS = {says!r}\n".encode()
        self.put(path, guard_cache.compiled(entry, sources))

    def entry(self):
        with mock.patch.object(guard_cache, "HERE", self.trusted):
            return guard_cache.load_entry()

    def put(self, path: Path, body: bytes) -> None:
        """A cache file with a right header and a right hash, whatever its body is."""
        entry = self.entry()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o755)
        path.write_bytes(entry.CACHE_FORMAT + entry.hashed(body) + body)
        path.chmod(0o600)


class UsedTests(CacheFixture):
    def test_without_a_cache_the_source_decides_and_nothing_is_written(self):
        before = sorted(self.config.rglob("*"))
        self.assertEqual(self.hook(), "source")
        self.assertEqual(sorted(self.config.rglob("*")), before)

    def test_a_stored_cache_is_used_and_doctor_sees_other_code_in_it(self):
        """Also the plain answer to "what protects against a cache with the right header and other code": nothing in the
        file. Only its owner, its mode, and the locked name do; doctor and the next install find it afterwards."""
        path = self.store()
        self.assertEqual(path.parent, self.runtime)
        self.assertRegex(path.name, r"\Aguard-[0-9a-f]{16}\.cache\Z")  # what guard_moves.MADE_UP expects
        self.assertEqual((self.hook(), self.tool("check")[1] in AS_WRITTEN), ("source", True))
        self.plant(path, "cache")  # the control for every case that expects "source"
        self.assertEqual(self.hook(), "cache")
        if sys.version_info >= guard_cache.STABLE_SINCE:
            self.assertEqual(self.tool("check")[:2], (1, "different"))
            self.assertEqual(self.tool("write")[:2], (0, "replaced"))  # what an install and an update do
        else:
            self.assertEqual(self.tool("check")[:2], (0, "uncompared"))
            self.assertEqual(self.tool("write")[:2], (0, "written"))
        self.assertEqual(self.hook(), "source")

    def test_writing_again_changes_nothing(self):
        path = self.store()
        stamp = path.stat().st_mtime_ns
        for _ in range(4):  # each a new process, with its own order of sets
            self.assertIn(self.tool("write")[1], AS_WRITTEN)
        if sys.version_info >= guard_cache.STABLE_SINCE:
            self.assertEqual(path.stat().st_mtime_ns, stamp)

    def test_the_real_guard_compiles_to_the_same_bytes_in_every_process(self):
        """What doctor relies on to call a cache different."""
        real = self.real_runtime()
        for python in (sys.executable, *OTHER_PYTHONS):
            with self.subTest(python=python):
                caches = Path(tempfile.mkdtemp(dir=str(self.root)))
                self.assertEqual(self.tool("write", real, caches, python)[:2], (0, "written"))
                states = {self.tool("check", real, caches, python)[1] for _ in range(4)}
                self.assertLessEqual(states, {"same", "uncompared"} if python.endswith(("3.9", "3.10")) else {"same"})

    def test_a_change_of_any_file_leaves_the_cache_unused(self):
        path = self.store()
        self.plant(path, "cache")
        for name in ("guard_lazy.py", *STAND_INS, "crew_guard.py"):
            with self.subTest(name=name):
                text = (self.runtime / name).read_text()
                (self.runtime / name).write_text(text + "\n")
                self.assertEqual((self.hook(), self.tool("check")[1]), ("source", "missing"))
                (self.runtime / name).write_text(text)
                self.assertEqual(self.hook(), "cache")

    def test_an_edited_source_is_what_runs(self):
        self.store()
        (self.runtime / "guard_lexer.py").write_text("SAYS = 'edited'\n")
        self.assertEqual(self.hook(), "edited")

    def test_a_missing_or_broken_module_denies_also_when_a_cache_exists(self):
        self.store()
        for name in ("guard_lexer.py", "guard_core.py", "permissions.json"):
            with self.subTest(missing=name):
                text = (self.runtime / name).read_text()
                (self.runtime / name).unlink()
                reason = self.hook()
                self.assertIn("cannot load one of its own modules (FileNotFoundError", reason)
                self.assertIn(name, reason)
                self.assertIn("installer again", reason)
                (self.runtime / name).write_text(text)
        (self.runtime / "guard_core.py").write_text("def main(:\n")
        self.assertIn("cannot load one of its own modules (SyntaxError", self.hook())

    def test_an_importer_gets_the_same_guard_from_the_cache_and_from_the_source(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import crew_guard as guard\n"
                "assert guard.main.__globals__ is vars(guard)\nprint(guard.SAYS, bool(guard.stored_codes))\n")
        def imported(**env):
            done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(self.runtime)], env=self.env(**env), capture_output=True, text=True, timeout=60)
            self.assertEqual(done.stderr, "")
            return done.stdout.strip()
        self.assertEqual(imported(), "source False")
        self.store()
        self.assertEqual(imported(), "source True")
        self.assertEqual(imported(CREW_GUARD_SOURCE="1"), "source False")  # what ccrew does, so that doctor never runs a cache


class CostTests(CacheFixture):
    """The hook runs for every tool call, so what it builds is counted: files compiled, patterns compiled, modules imported.
    Times would depend on the machine."""
    MAX_PATTERNS = {"Read": 25, "Bash": 80}  # 11 and 50 on Python 3.14; without guard_lazy 246 and 289
    NOT_NEEDED = {"shlex", "shutil", "string", "subprocess", "tempfile", "dataclasses", "inspect", "argparse"}
    COUNTER = """
import sys
compiled, patterns = [], []
sys.addaudithook(lambda event, args: compiled.append(args[1]) if event == "compile" else None)
import re
builder = sys.modules.get("re._compiler") or sys.modules["sre_compile"]
build = builder.compile
builder.compile = lambda pattern, flags=0: patterns.append(1) or build(pattern, flags)
__file__, before = sys.argv[1], set(sys.modules)
entry = compile(open(__file__, "rb").read(), __file__, "exec")
compiled.clear()
try:
    exec(entry)
finally:
    import json
    names = [str(name).rsplit("/", 1)[-1] for name in compiled]
    print(json.dumps([[name for name in names if name.startswith("guard_")], len(patterns), sorted(set(sys.modules) - before)]), file=sys.stderr)
"""

    def built(self, folder: Path, tool: str, data: dict) -> list:
        """[files of the guard that were compiled, number of patterns, imported modules] of one call that the guard judges."""
        event = json.dumps({"tool_name": tool, "tool_input": data, "cwd": str(self.root)})
        done = subprocess.run([sys.executable, "-I", "-c", self.COUNTER, str(folder / "crew_guard.py")], input=event, env=self.env(),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, ""))  # strict leaves a read to Claude Code's own rules
        return json.loads(done.stderr)

    def test_a_call_builds_only_what_it_needs(self):
        folder = self.real_runtime()
        calls = {"Read": {"file_path": "/srv/a.txt"}, "Bash": {"command": "git status --short && git log --oneline -5"}}
        files, _, _ = self.built(folder, "Read", calls["Read"])
        self.assertEqual(files, [f"{name}.py" for name in self.entry().MODULES])  # the control: no cache, so every file is compiled
        self.assertEqual(self.tool("write", folder, folder)[:2], (0, "written"))
        for tool, data in calls.items():
            with self.subTest(tool=tool):
                files, patterns, modules = self.built(folder, tool, data)
                self.assertEqual(files, [])
                self.assertLessEqual(patterns, self.MAX_PATTERNS[tool])
                self.assertEqual(self.NOT_NEEDED & set(modules), set())


class NothingOfTheInspectedFolderRunsTests(CacheFixture):
    """The installer writes and doctor checks with their own guard_cache.py: the files of the other folder are data."""

    def test_writing_and_checking_run_no_code_of_the_folder(self):
        mark = self.root / "ran"
        planted = f"open({str(mark)!r}, 'a').close()\n"
        for name in ("crew_guard.py", "guard_cache.py", *(name for name in STAND_INS if name.endswith(".py")), "guard_lazy.py", "json.py", "marshal.py", "tempfile.py"):
            (self.runtime / name).write_text(planted)
        code, state, path = self.tool("write")
        self.assertEqual((code, state, self.tool("check")[:2]), (0, "written", (0, "same")))
        self.assertFalse(mark.exists())
        self.hook()
        self.assertTrue(mark.exists())  # the control: these files do leave the mark when they are run

    def test_a_stored_cache_is_never_loaded_by_the_check(self):
        """marshal may crash on made-up data, also behind a right hash."""
        path = self.store()
        with mock.patch.object(marshal, "loads", side_effect=AssertionError("loaded")):
            for body in (b"", b"\xe3" * 64, b"(\xff\xff\xff\x7f", marshal.dumps({"guard_core": 3})):
                with self.subTest(body=body[:8]):
                    self.put(path, body)
                    entry = self.entry()
                    self.assertIn(guard_cache.state_of(entry, str(path), b"other"), ("different", "uncompared"))


class DamagedTests(CacheFixture):
    def test_a_damaged_cache_is_never_run(self):
        path = self.store()
        self.plant(path, "cache")
        whole = path.read_bytes()
        cases = {"empty": b"", "only a header": whole[:27], "cut": whole[:-1], "half": whole[:len(whole) // 2], "longer": whole + b"x",
                 "text": b"not a cache\n", "another format": whole.replace(b"cache 1", b"cache 2", 1), "zeros": bytes(len(whole))}
        for at in {0, 18, 19, 26, 27, 28, *range(40, len(whole), max(1, len(whole) // 12)), len(whole) - 1}:
            cases[f"one bit at {at}"] = whole[:at] + bytes([whole[at] ^ 1]) + whole[at + 1:]
        for case, data in cases.items():
            with self.subTest(case=case):
                path.write_bytes(data)
                self.assertEqual(self.hook(), "source")
                self.assertEqual(self.tool("check")[:2], (0, "damaged"))
        self.assertEqual(self.tool("write")[:2], (0, "written"))
        self.assertIn(self.tool("check")[1], AS_WRITTEN)

    def test_other_things_in_the_place_of_the_cache(self):
        path = self.store()
        path.unlink()
        path.mkdir()
        self.assertEqual(self.hook(), "source")
        path.rmdir()
        path.symlink_to(self.root / "nowhere")
        self.assertEqual(self.hook(), "source")
        path.unlink()
        os.mkfifo(str(path), 0o600)  # opening it would wait for a writer, and a hook that hangs is no answer
        self.assertEqual((self.hook(), self.tool("check")[1]), ("source", "damaged"))

    def test_well_formed_data_that_is_no_code_is_not_run(self):
        path = self.store()
        for data in ([], 7, None, {"guard_core": 3}, {"guard_lexer": b"", "guard_core": b""}):
            with self.subTest(data=data):
                self.put(path, marshal.dumps(data))
                said = self.hook()  # the source decides, or the call is denied
                self.assertTrue(said == "source" or "cannot load one of its own modules" in said, said)

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0, "needs file permissions")
    def test_a_folder_that_cannot_be_written_or_a_file_that_cannot_be_read(self):
        path = self.store()
        path.chmod(0)
        self.assertEqual(self.hook(), "source")
        path.unlink()
        self.runtime.chmod(0o555)
        self.addCleanup(self.runtime.chmod, 0o755)
        self.assertEqual(self.hook(), "source")
        self.assertEqual(self.tool("write")[0], 1)
        self.assertEqual(self.hook(), "source")


class OtherPythonTests(CacheFixture):
    def test_the_cache_of_another_python_is_not_used(self):
        path = self.store()
        self.plant(path, "cache")
        guard, whole = self.entry(), path.read_bytes()
        guard.MAGIC_NUMBER = b"\x01\x02\r\n"  # another Python hashes with its own number
        body = whole[len(guard.CACHE_FORMAT) + guard.HASH_BYTES:]
        path.write_bytes(guard.CACHE_FORMAT + guard.hashed(body) + body)
        self.assertEqual(self.hook(), "source")

    def test_each_python_has_its_own_cache(self):
        paths = {}
        for python in OTHER_PYTHONS:
            with self.subTest(python=python):
                self.assertEqual(self.hook(python=python), "source")
                code, state, path = self.tool("write", python=python)
                self.assertEqual((code, state in ("written", "same")), (0, True))
                self.assertEqual((self.hook(python=python), self.tool("check", python=python)[1]), ("source", "same" if "3.9" not in python and "3.10" not in python else mock.ANY))
                paths[python] = path
        self.assertEqual(len(set(paths.values())), len({path.name for path in paths.values()}))


class PlaceTests(CacheFixture):
    """A cache never comes with a checkout: not from the project folder, whatever the variables say, and only from a folder
    that nobody else can write."""

    def setUp(self):
        super().setUp()
        self.project = self.root / "project"
        self.installed = self.project / ".claude" / "claude-crew"
        self.make_runtime(self.installed)

    def in_project(self, **env) -> str:
        return self.hook(self.installed, cwd=self.project, **{"CLAUDE_PROJECT_DIR": str(self.project), **env})

    def test_a_project_install_uses_the_config_folder(self):
        path = self.store(self.installed)
        self.assertEqual(path.parent, self.config / "claude-crew")
        self.plant(path, "cache")
        self.assertEqual(self.in_project(), "cache")

    def test_a_cache_that_a_repository_brings_is_not_used(self):
        name = self.store(self.installed).name
        (self.runtime / name).unlink()
        self.plant(self.installed / name, "planted")
        link, tail = self.root / "link", Path("claude-crew") / name
        link.symlink_to(self.project)
        self.plant(self.project / "cfg" / tail, "planted")
        cases = {"as installed": {}, "its .claude as the config folder": {"CLAUDE_CONFIG_DIR": str(self.installed.parent)},
                 "another folder of it": {"CLAUDE_CONFIG_DIR": str(self.project / "cfg")}, "through a link": {"CLAUDE_CONFIG_DIR": str(link / "cfg")},
                 "with dots": {"CLAUDE_CONFIG_DIR": f"{self.config}/../project/cfg"}, "relative": {"CLAUDE_CONFIG_DIR": "cfg"},
                 "as the home folder": {"CLAUDE_CONFIG_DIR": None, "HOME": str(self.project)}, "no home": {"CLAUDE_CONFIG_DIR": None, "HOME": None},
                 "the project by a link": {"CLAUDE_PROJECT_DIR": str(link), "CLAUDE_CONFIG_DIR": str(self.project / "cfg")}}
        for unknown in (None, "", ".", str(self.root / "nowhere")):
            cases[f"the project is {unknown}"] = {"CLAUDE_PROJECT_DIR": unknown, "CLAUDE_CONFIG_DIR": str(self.installed.parent)}
        for case, env in cases.items():
            with self.subTest(case=case):
                self.assertEqual(self.in_project(**env), "source")
        self.assertEqual(self.in_project(CLAUDE_PROJECT_DIR=str(self.root / "elsewhere")), "planted")  # the control: a cache that works

    def test_a_repository_cannot_point_the_users_own_hook_to_its_cache(self):
        name = self.store().name
        self.plant(self.runtime / name, "own")
        self.plant(self.project / "cfg" / "claude-crew" / name, "planted")
        for variable in ("CLAUDE_CONFIG_DIR", "HOME"):
            with self.subTest(variable=variable):
                self.assertEqual(self.hook(CLAUDE_PROJECT_DIR=str(self.project), **{variable: str(self.project / "cfg")}), "own")

    def test_the_home_folder_of_the_system_counts_when_it_is_the_project_or_when_no_project_is_named(self):
        own = self.root / ".claude" / "claude-crew"
        own.mkdir(parents=True)
        entry = self.entry()
        for project, home, expected in ((str(self.root), self.root, own), (None, self.root, own), (str(self.root), self.project, None), (None, self.project, None)):
            env = {name: value for name, value in {"HOME": str(self.root), "CLAUDE_PROJECT_DIR": project}.items() if value}
            with self.subTest(project=project, home=home), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch("pwd.getpwuid", return_value=mock.Mock(pw_dir=str(home))):
                if expected:
                    self.assertEqual(entry.cache_folder(), str(expected))
                else:
                    self.assertRaises(LookupError, entry.cache_folder)

    def test_a_file_or_folder_that_others_may_write_is_not_used_until_it_is_written_again(self):
        path = self.store()
        self.plant(path, "cache")
        for place in (path, self.runtime):
            usual = stat.S_IMODE(place.stat().st_mode)
            for more in (0o020, 0o002, 0o022):
                with self.subTest(place=place.name[:9], more=oct(more)):
                    place.chmod(usual | more)
                    self.assertEqual((self.hook(), self.tool("check")[:2]), ("source", (0, "open")))
                    place.chmod(usual)
                    self.assertEqual(self.hook(), "cache")
        self.runtime.chmod(0o777)
        self.assertEqual(self.tool("write")[0], 0)
        self.assertEqual((stat.S_IMODE(self.runtime.stat().st_mode), self.tool("check")[1] in AS_WRITTEN), (0o755, True))

    def test_a_file_or_folder_of_another_user_is_not_used(self):
        path, entry = self.store(), self.entry()
        self.assertTrue(entry.stored_body(str(path)))
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1), self.assertRaises(PermissionError):
            entry.stored_body(str(path))
        real = os.stat
        def folder_of_another(place, **more):
            found = real(place, **more)
            return mock.Mock(st_uid=found.st_uid + 1, st_mode=found.st_mode) if place == str(self.runtime) else found
        with mock.patch.object(os, "stat", side_effect=folder_of_another), self.assertRaises(PermissionError):
            entry.stored_body(str(path))

    def test_a_system_that_names_no_owner_uses_the_source(self):
        """Windows: no owner to compare, so no cache."""
        path, entry = self.store(), self.entry()
        with mock.patch.object(os, "geteuid", side_effect=AttributeError), self.assertRaises(AttributeError):
            entry.stored_body(str(path))


class WritingTests(CacheFixture):
    def test_a_write_that_is_killed_leaves_no_cache_and_the_next_one_works(self):
        """The process stops itself with SIGKILL right after half of the file, and right before the file gets its name."""
        for case, patch in {"half written": "import os; real = os.fdopen\ndef half(handle, mode):\n    os.write(handle, b'crew-guard cache 1\\nhalf'); os.kill(os.getpid(), 9)\nos.fdopen = half",
                            "before it is renamed": "import os\nos.replace = lambda *names: os.kill(os.getpid(), 9)"}.items():
            with self.subTest(case=case):
                code = f"{patch}\nimport sys, runpy; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
                done = subprocess.run([sys.executable, "-I", "-c", code, str(self.trusted / "guard_cache.py"), "write", str(self.runtime), str(self.runtime)],
                                      env=self.env(), capture_output=True, timeout=60)
                self.assertEqual(done.returncode, -signal.SIGKILL)
                left = list(self.runtime.glob("guard-*.cache"))
                self.assertEqual([path.name.startswith(guard_cache.TEMPORARY) for path in left], [True])
                self.assertRegex(left[0].name, r"\Aguard-[0-9a-f-]+\.cache\Z")  # a name the guard locks
                self.assertEqual((self.hook(), self.tool("check")[1]), ("source", "missing"))
                for path in left:
                    os.utime(path, (time.time() - guard_cache.DAY_S - 60,) * 2)
                path = self.store()
                self.assertEqual(list(self.runtime.glob("guard-*.cache")), [path])  # what the killed one left is gone after a day
                path.unlink()

    def test_many_sessions_write_and_read_at_once(self):
        command = [sys.executable, "-I", str(self.trusted / "guard_cache.py"), "write", str(self.runtime), str(self.runtime)]
        writers = [subprocess.Popen(command, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(8)]
        while any(writer.poll() is None for writer in writers):
            self.assertEqual(self.hook(), "source")
        for writer in writers:
            out, err = writer.communicate(timeout=60)
            self.assertEqual((writer.returncode, err, out.split(" ")[0] in ("same", "written")), (0, "", True))
        self.assertEqual(len(list(self.runtime.glob("guard-*.cache"))), 1)
        self.assertIn(self.tool("check")[1], AS_WRITTEN)
        self.plant(next(self.runtime.glob("guard-*.cache")), "cache")
        self.assertEqual(self.hook(), "cache")  # the name they agreed on is the one the hook reads

    def test_a_session_start_stores_only_what_is_missing(self):
        def start():
            with mock.patch.object(guard_cache, "HERE", self.runtime), mock.patch.dict(os.environ, self.env(), clear=True):
                guard_cache.write_when_missing()
        start()
        path, = self.runtime.glob("guard-*.cache")
        self.assertIn(self.tool("check")[1], AS_WRITTEN)
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("written again")):
            start()
        self.runtime.chmod(0o775)
        start()  # closes the folder to others
        self.assertIn(self.tool("check")[1], AS_WRITTEN)
        path.write_bytes(b"damaged")
        start()
        self.assertIn(self.tool("check")[1], AS_WRITTEN)


class WhileFilesChangeTests(CacheFixture):
    def setUp(self):
        super().setUp()
        self.lock = self.config / ".claude-crew.lock"

    def test_files_that_no_cache_knows_deny_while_an_installer_runs(self):
        self.store()
        (self.runtime / "guard_lexer.py").write_text("SAYS = 'new'\n")  # the new module next to the old core
        self.lock.write_text("{}")
        reason = self.hook()
        for text in ("being installed or updated", "in a few seconds", str(self.lock), "disableAllHooks"):
            self.assertIn(text, reason)
        self.lock.unlink()
        self.assertEqual(self.hook(), "new")  # the next call is judged

    def test_a_complete_set_of_files_is_judged_while_an_installer_runs(self):
        self.store()
        self.lock.write_text("{}")
        self.assertEqual(self.hook(), "source")

    def test_a_session_start_stores_nothing_while_an_installer_runs(self):
        def start():
            with mock.patch.object(guard_cache, "HERE", self.runtime), mock.patch.dict(os.environ, self.env(), clear=True):
                guard_cache.write_when_missing()
        self.lock.write_text("{}")
        start()
        self.assertEqual(self.tool("check")[1], "missing")
        self.lock.unlink()
        start()
        self.assertIn(self.tool("check")[1], AS_WRITTEN)


class ToolTests(CacheFixture):
    def test_old_caches_go_and_recent_ones_stay(self):
        old, recent, other = (self.runtime / name for name in ("guard-cpython-39-aa.cache", "guard-cpython-39-bb.cache", "mode.json"))
        for path in (old, recent, other):
            path.write_bytes(b"x")
        for path, age in ((old, guard_cache.UNUSED_AFTER_S + 60), (recent, guard_cache.UNUSED_AFTER_S - 60), (other, 10 * guard_cache.UNUSED_AFTER_S)):
            os.utime(path, (time.time() - age,) * 2)
        self.store()
        self.assertEqual([path.exists() for path in (old, recent, other)], [False, True, True])

    def test_wrong_use_is_one_line(self):
        for words in (["erase", "a", "b"], ["check", "a"], []):
            self.assertEqual(subprocess.run([sys.executable, "-I", str(self.trusted / "guard_cache.py"), *words], capture_output=True, timeout=60).returncode, 2)
        self.assertEqual(self.tool("check", self.root / "nowhere")[0], 1)


if __name__ == "__main__":
    unittest.main()
