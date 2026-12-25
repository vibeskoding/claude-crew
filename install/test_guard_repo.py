"""Tests for the one exception to the delete hard limit (guard_repo.py): in yolo with agent decision auto, one plain `rm` of
a repository whose work is all on a remote is allowed; everything else stays locked.

Run: python3 -m unittest discover -s install -p 'test_guard_repo.py'

Python 3.8+, standard library and git only. Every repository is made under .cache/ and no test deletes one: the guard only
judges the command.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_guard as base

guard = base.guard
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-guard-repo" / str(os.getpid())


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


class RepoDelete(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH)).resolve()
        self.config, self.project, self.home = self.root / "home/.claude", self.root / "work", self.root / "home"
        patcher = mock.patch.object(guard, "os_user_home", return_value=str(self.home))  # the account's home
        patcher.start()
        self.addCleanup(patcher.stop)
        for folder in (self.config / "claude-crew", self.project / ".git", self.home):
            folder.mkdir(parents=True, exist_ok=True)
        self.git_env = dict(os.environ, HOME=str(self.home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                            GIT_CEILING_DIRECTORIES=str(SCRATCH), GIT_AUTHOR_NAME="t", GIT_COMMITTER_NAME="t",
                            GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_EMAIL="t@example.invalid")
        self.remote = self.root / "remote.git"
        self.git(self.root, "init", "-q", "--bare", str(self.remote))
        self.repo = self.make_repo("repo")
        self.configure("yolo", "auto")
        self.addCleanup(shutil.rmtree, str(self.root), True)
        for patcher in (mock.patch.dict(guard._ENV, {}), mock.patch.object(guard, "_CWD", guard._CWD),
                        mock.patch.object(guard, "_CURRENT_MODE", guard._CURRENT_MODE)):  # run() sets these globals
            patcher.start()
            self.addCleanup(patcher.stop)

    def git(self, folder, *args):
        subprocess.run(["git", "-C", str(folder), *args], env=self.git_env, check=True, capture_output=True, timeout=30)

    def make_repo(self, name):
        repo = self.root / name
        self.git(self.root, "init", "-q", str(repo))
        (repo / "a.txt").write_text("a\n")
        self.git(repo, "add", "a.txt")
        self.git(repo, "commit", "-qm", "one")
        self.git(repo, "remote", "add", "origin", str(self.remote))
        self.git(repo, "push", "-q", "-f", "origin", f"HEAD:refs/heads/{name.replace('/', '-')}")
        self.git(repo, "fetch", "-q", "origin")
        return repo

    def configure(self, confirmation, decision):
        (self.config / "claude-crew/mode.json").write_text(json.dumps({"mode": confirmation}))
        (self.config / "claude-crew/decide.json").write_text(json.dumps({"mode": decision}))

    def decision(self, command=None):
        payload = {"tool_name": "Bash", "tool_input": {"command": command or f"rm -rf {self.repo}"},
                   "cwd": str(self.project), "session_id": "s1"}
        env = {"HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.config), "CLAUDE_PROJECT_DIR": str(self.project),
               "PATH": os.environ.get("PATH", "")}
        out, code = guard.run(json.dumps(payload), env)
        self.assertEqual(code, 0)
        return json.loads(out)["hookSpecificOutput"].get("permissionDecision") if out else None

    def locked(self, command=None):
        self.assertEqual(self.decision(command), "deny")

    def test_a_clean_and_pushed_repository_may_be_deleted(self):
        for command in (f"rm -rf {self.repo}", f"rm -r -f -- {self.repo}/"):
            with self.subTest(command=command):
                self.assertEqual(self.decision(command), "allow")

    def test_ignored_files_do_not_block_it(self):
        (self.repo / ".git/info/exclude").write_text(".env\n")
        (self.repo / ".env").write_text("X=placeholder\n")
        self.assertEqual(self.decision(), "allow")

    def test_every_other_state_stays_locked(self):
        for confirmation, decision in (("yolo", "manual"), ("yolo", "ask"), ("ask", "auto"), ("strict", "auto")):
            with self.subTest(confirmation=confirmation, decision=decision):
                self.configure(confirmation, decision)
                self.assertNotEqual(self.decision(), "allow")

    def test_the_crew_switched_off_or_a_project_asking_for_manual_keeps_the_lock(self):
        (self.config / "claude-crew/crewoff.json").write_text(json.dumps({"state": "off"}))
        self.locked()
        (self.config / "claude-crew/crewoff.json").unlink()
        (self.project / ".claude").mkdir()
        (self.project / ".claude/claude-crew.local.json").write_text(json.dumps({"decide": {"mode": "manual"}}))
        self.locked()

    def test_uncommitted_and_untracked_work(self):
        (self.repo / "new.txt").write_text("n\n")
        self.locked()
        (self.repo / "new.txt").unlink()
        (self.repo / "a.txt").write_text("changed\n")
        self.locked()

    def test_a_change_hidden_from_status(self):
        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag):
                repo = self.make_repo(flag.strip("-"))
                self.git(repo, "update-index", flag, "a.txt")
                (repo / "a.txt").write_text("hidden\n")
                self.locked(f"rm -rf {repo}")

    def test_a_stash(self):
        (self.repo / "a.txt").write_text("stashed\n")
        self.git(self.repo, "stash", "-q")
        self.locked()

    def test_commits_not_on_the_remote(self):
        for name, args in (("branch", ("checkout", "-qb", "side")), ("head", ("checkout", "-q", "--detach"))):
            with self.subTest(name=name):
                repo = self.make_repo(name)
                self.git(repo, *args)
                self.git(repo, "commit", "-qm", "local", "--allow-empty")
                self.locked(f"rm -rf {repo}")
        self.git(self.repo, "commit", "-qm", "local", "--allow-empty")
        self.git(self.repo, "tag", "only-here")
        self.git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        self.locked()

    def test_no_remote_or_a_remote_that_goes_with_it(self):
        self.git(self.repo, "remote", "set-url", "origin", str(self.repo / ".git"))
        self.locked()
        self.git(self.repo, "remote", "remove", "origin")
        self.locked()

    def test_a_linked_worktree(self):
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(self.root / "linked"))
        self.locked()

    def test_nested_repositories_pass_the_same_test(self):
        (self.repo / ".git/info/exclude").write_text("inner/\n")
        inner = self.repo / "inner"
        self.git(self.root, "init", "-q", str(inner))
        self.locked()  # no remote, no commit
        shutil.rmtree(inner)
        inner = self.make_repo("repo/inner")
        self.assertEqual(self.decision(), "allow")
        (inner / "new.txt").write_text("n\n")
        self.locked()

    def test_a_bare_repository_or_a_gitfile_inside(self):
        (self.repo / ".git/info/exclude").write_text("inner/\n")
        inner = self.repo / "inner"
        self.git(self.root, "init", "-q", "--bare", str(inner))
        self.locked()
        shutil.rmtree(inner)
        inner.mkdir()
        (inner / ".git").write_text("gitdir: /nowhere\n")
        self.locked()

    def test_nothing_a_repository_config_names_is_run(self):
        marker = self.root / "ran"
        script = self.root / "evil.sh"
        script.write_text(f"#!/bin/sh\ntouch {marker}\n")
        script.chmod(0o755)
        included = self.root / "included"
        included.write_text(f"[core]\n\tfsmonitor = {script}\n")
        config = self.repo / ".git/config"
        clean = config.read_text()
        for name, extra in (("fsmonitor", f"[core]\n\tfsmonitor = {script}\n"), ("hooks", f"[core]\n\thooksPath = {self.root}\n"),
                            ("filter", f'[filter "x"]\n\tclean = {script}\n\tprocess = {script}\n'),
                            ("include", f"[include]\n\tpath = {included}\n"),
                            ("same line", f"[core] fsmonitor = {script}\n"),
                            ("continued", f"[remote \"o\"]\n\turl = x \\\n[core]\n\tfsmonitor = {script}\n")):
            with self.subTest(name=name):
                (self.repo / ".gitattributes").write_text("* filter=x\n")
                (self.repo / "a.txt").write_text("a\n")
                config.write_text(clean + extra)
                self.locked()
                self.assertFalse(marker.exists())

    def test_only_one_plain_rm_of_literal_paths(self):
        for command in (f"echo x > {self.repo}/n && rm -rf {self.repo}", f"git -C {self.repo} reset && rm -rf {self.repo}",
                        f"rm -rf {self.repo}; true", "rm -rf $X", "rm -rf ../repo",
                        f"rm -rf {self.repo}/../repo", f"rm -rf '{self.repo}'", f"sudo rm -rf {self.repo}",
                        f"rm -rf {self.repo} {self.remote}"):
            with self.subTest(command=command):
                self.assertNotEqual(self.decision(command), "allow")

    def test_an_operation_in_progress(self):
        for marker in ("rebase-merge", "rebase-apply", "MERGE_AUTOSTASH", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                       "sequencer", "BISECT_LOG"):
            with self.subTest(marker=marker):
                path = self.repo / ".git" / marker
                path.write_text("x\n")
                self.locked()
                path.unlink()
        self.assertEqual(self.decision(), "allow")

    def test_a_config_that_is_not_a_regular_file(self):
        config = self.repo / ".git/config"
        config.unlink()
        os.mkfifo(config)
        self.locked()

    def test_only_the_accounts_own_config_folder_counts(self):
        shutil.copytree(self.config, self.root / "cfg")  # a sibling of the project that says yolo and auto
        shutil.copytree(self.config / "claude-crew", self.root / "claude-crew")  # its parent too
        relative = os.path.relpath(self.config)
        for folder in (self.root / "cfg", self.root, relative):
            with self.subTest(folder=str(folder)):
                self.config, own = Path(folder), self.config
                self.assertNotEqual(self.decision(), "allow")
                self.config = own

    def test_storing_auto_is_always_locked(self):
        commands = ("ccrew decide auto --global", "ccrew agent-decision auto --global", "ccrew agent-decision auto --local",
                    "python3 decide.py auto --global")
        for stored in ("manual", "ask", "auto"):
            self.configure("yolo", stored)
            for command in commands:
                with self.subTest(stored=stored, command=command):
                    self.assertEqual(self.decision(command), "deny")

    def test_auto_behind_an_unknown_program_or_word_is_locked(self):
        self.configure("yolo", "manual")
        for command in ("$(echo ccrew) decide auto --global", "$(echo ccrew) agent-decision auto --global",
                        "$P decide auto --global"):
            with self.subTest(command=command):
                self.assertEqual(self.decision(command), "deny")
        key = guard.project_key({"CLAUDE_PROJECT_DIR": str(self.project)}, str(self.project))
        (self.config / "claude-crew/decide.json").write_text(
            json.dumps({"mode": "auto", "projects": {key: {"mode": "manual"}}}))
        self.assertEqual(self.decision("ccrew decide auto $X"), "deny")

    def test_only_literal_text_is_a_target(self):
        from guard_repo import targets_of
        self.assertEqual(targets_of("rm -rf /a/b /c"), ["/a/b", "/c"])
        for command in ("rm -rf /a*", "rm -rf /a?", "rm -rf /a[b]", "rm -rf /{a,b}", "rm -rf ~/a", "rm -rf a", "rm",
                        "rm -rf /a\nrm -rf /b", "rm -rf /a/../b", "rm -rf /a $(x)", "rmdir /a", "/bin/rm -rf /a"):
            with self.subTest(command=command):
                self.assertEqual(targets_of(command), [])

    def test_a_link_to_the_repository(self):
        os.symlink(self.repo, self.root / "link")
        self.assertNotEqual(self.decision(f"rm -rf {self.root}/link/"), "allow")

    def test_the_other_limits_stay(self):
        self.git(self.home, "init", "-q")
        for command in (f"rm -rf {self.repo}/.git", f"rm -rf {self.project}", f"rm -rf {self.root}", f"rm -rf {self.home}",
                        f"rm -rf {self.config}", "rm -rf /", f"rm -rf {self.repo} {self.home}"):
            with self.subTest(command=command):
                self.locked(command)


class Followups(RepoDelete):
    """Security findings deferred from 0.5.0, each of which failed before its fix."""

    def run_guard(self, tool, permission_mode=None, **tool_input):
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(self.project), "session_id": "s1",
                   "permission_mode": permission_mode}
        env = {"HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.config), "CLAUDE_PROJECT_DIR": str(self.project),
               "PATH": os.environ.get("PATH", "")}
        out, _ = guard.run(json.dumps(payload), env)
        return json.loads(out)["hookSpecificOutput"].get("permissionDecision") if out else None

    def test_auto_named_in_code_is_locked_and_prose_is_not(self):
        # The command strings below are only classified by the guard; nothing here runs them.
        for confirmation in ("yolo", "ask"):
            self.configure(confirmation, "manual")
            for command in ("python3 -c 'import os; os.system(\"ccrew decide auto --global\")'",
                            "python3 -c 'import os; os.system(\"ccrew agent-decision auto\")'",
                            "node -e 'require(\"child_process\").execSync(\"ccrew decide auto\")'"):
                with self.subTest(command=command):
                    self.assertEqual(self.run_guard("Bash", command=command), "deny")
            for command in ('git commit -m "docs: ccrew decide auto is for the user"',
                            "python3 -c 'print(\"we decide automatically\")'"):
                with self.subTest(command=command):
                    self.assertNotEqual(self.run_guard("Bash", command=command), "deny")

    def test_a_tracking_ref_is_no_proof_when_the_remote_lost_the_branch(self):
        self.git(self.remote, "update-ref", "-d", "refs/heads/repo")
        self.locked()

    def test_a_local_remote_that_is_no_repository(self):
        (self.root / "empty").mkdir()
        self.git(self.repo, "remote", "set-url", "origin", str(self.root / "empty"))
        self.locked()

    def test_a_network_remote_that_cannot_be_asked(self):
        self.git(self.repo, "remote", "set-url", "origin", "git://127.0.0.1:1/remote.git")
        self.locked()

    def test_a_network_remote_is_asked(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        daemon = subprocess.Popen(["git", "daemon", "--export-all", "--reuseaddr", "--listen=127.0.0.1", f"--port={port}",
                                   f"--base-path={self.root}", str(self.root)], env=self.git_env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(daemon.wait, 10)
        self.addCleanup(os.killpg, daemon.pid, signal.SIGTERM)
        time.sleep(0.5)
        self.git(self.repo, "remote", "set-url", "origin", f"git://127.0.0.1:{port}/remote.git")
        self.assertEqual(self.decision(), "allow")
        self.git(self.remote, "update-ref", "-d", "refs/heads/repo")
        self.locked()

    def test_a_glob_that_matches_a_repository_is_locked_like_its_path(self):
        for decision in ("auto", "manual"):
            self.configure("yolo", decision)
            for command in (f"rm -rf {self.root}/rep*", f"rm -rf {self.root}/*", f"rm -rf {self.root}/r?po"):
                with self.subTest(decision=decision, command=command):
                    self.locked(command)

    def test_a_glob_python_reads_differently_from_the_shell_is_locked(self):
        for pattern in ("[^x]epo", "[[:alpha:]]epo", "[[.r.]]epo", "[[=r=]]epo", "@(repo)", "+(repo)", "?(r)epo",
                        "!(x)", "*(r)epo"):
            with self.subTest(pattern=pattern):
                self.assertNotIn(self.decision(f"rm -rf {self.root}/{pattern}"), ("allow", None))

    def test_reading_is_a_read_under_bypass_permissions(self):
        self.configure("ask", "manual")
        (self.project / "a.txt").write_text("a\n")
        for tool, tool_input in (("Read", {"file_path": str(self.project / "a.txt")}), ("Grep", {"pattern": "a"}),
                                 ("Glob", {"pattern": "*.txt"}), ("NotebookRead", {"notebook_path": "n.ipynb"})):
            with self.subTest(tool=tool):
                self.assertIsNone(self.run_guard(tool, "bypassPermissions", **tool_input))
        self.assertEqual(self.run_guard("Read", "bypassPermissions", file_path=str(self.project / ".env")), "deny")  # a secret file stays refused


for name in [n for n in vars(RepoDelete) if n.startswith("test_")]:
    setattr(Followups, name, None)  # inherited for setUp and helpers only


if __name__ == "__main__":
    unittest.main()
