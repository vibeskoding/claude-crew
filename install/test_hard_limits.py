"""crew-guard in v0.4.0: delete hard limits, the ask floor for deletes outside the project, accurate deny reasons for
claude-crew's own files, the read-only path and hash tools, and the classes of `ccrew profile|delegate|delete`.

Run: cd install && python3 -m unittest test_hard_limits

A throwaway HOME, config folder, and project live under .cache/test-hard-limits; the guard gets that environment
explicitly. Python 3.8+, standard library only.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = ROOT / ".cache" / "test-hard-limits" / str(os.getpid())
SPEC = importlib.util.spec_from_file_location("crew_guard", ROOT / "install" / "guard" / "crew_guard.py")
guard = importlib.util.module_from_spec(SPEC)
sys.modules["crew_guard"] = guard
SPEC.loader.exec_module(guard)


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


class GuardFixture(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH)).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.home, self.cfg, self.proj = self.root / "home", self.root / "home" / ".claude", self.root / "proj"
        for folder in (self.cfg, self.proj / ".git"):
            folder.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.cfg), "CLAUDE_PROJECT_DIR": str(self.proj)}
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        managed = mock.patch.object(guard, "MANAGED_SETTINGS_DIRS", (str(self.root / "managed"),), create=True)
        managed.start()  # never the machine's /etc/claude-code
        self.addCleanup(managed.stop)
        if self.FLOOR_IN_YOLO:  # these tests check what the delete floor flags; strict and ask turn it into ask
            real_floor = guard.with_delete_floor
            floor = mock.patch.object(guard, "with_delete_floor", lambda decision, mode: real_floor(decision, "ask"))
            floor.start()
            self.addCleanup(floor.stop)
        self.mode("yolo")

    FLOOR_IN_YOLO = True

    def mode(self, mode: str) -> None:
        path = self.cfg / "claude-crew" / "mode.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mode": mode}))

    def classify(self, command: str) -> str:
        guard._ENV.clear()
        guard._ENV.update(self.env)
        guard._CWD = str(self.proj)
        return guard.classify_bash(command)

    def call(self, tool: str, tool_input: dict):
        """(decision, reason) of one hook call."""
        out, code = guard.run(json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": str(self.proj)}), self.env)
        self.assertEqual(code, 0)
        body = json.loads(out)["hookSpecificOutput"] if out else {}
        return body.get("permissionDecision"), body.get("permissionDecisionReason", "")

    def bash(self, command: str):
        return self.call("Bash", {"command": command})


class DeleteLimitTests(GuardFixture):
    LOCKED = ["rm -rf .git", "rm -rf ./.git/", "rm -rf sub/.git/objects", "rm -rf ~", "rm -rf ~/", "rm -rf ~/*",
              "rm -rf $HOME", "rm -rf \"$HOME/\"*", "rm -rf ${HOME}", "rm -rf $PWD", "rm -rf /", "rm -rf /*",
              "rm -rf -- /", "rmdir ~/.claude", "rm -rf ~/.claude", "rm .env", "rm -f id_rsa", "shred -u server.key",
              "unlink .env.production", "srm ~/.ssh/id_ed25519", "sudo rm -rf /", "bash -c 'rm -rf ~'",
              "ls && rm -rf .git", "rm -rf build .git"]
    PLAIN = ["rm -rf build", "rm -f build/*.o", "rm x.txt", "rm .env.example", "rm -rf ~/.claude/backups/claude-crew-1",
             "rm -rf /tmp/x", "rm $f", "rm ~/notes*.txt", "rm .gitignore", "rm -rf $HOME/old", "git rm x"]

    def test_protected_targets_are_locked(self):
        for command in self.LOCKED:
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), "locked")

    def test_other_deletes_keep_their_class(self):
        for command in self.PLAIN:
            with self.subTest(command=command):
                self.assertNotEqual(self.classify(command), "locked")

    def test_a_hard_limit_is_denied_in_yolo_with_its_own_reason(self):
        decision, reason = self.bash("rm -rf ~")
        self.assertEqual(decision, "deny")
        self.assertIn("hard limit", reason)
        self.assertNotIn("standing approval", reason)

    def test_deletes_inside_the_project_follow_the_mode(self):
        self.assertEqual(self.bash("rm -rf build")[0], "allow")
        self.mode("ask")
        self.assertEqual(self.bash("rm -rf build")[0], "ask")
        self.mode("strict")
        self.assertEqual(self.bash("rm -rf build")[0], "deny")

    def test_deletes_outside_the_project_are_asked_about_even_in_yolo(self):
        for command in ("rm -rf /tmp/x", "rm -rf ../other", "rm $X", "cd /tmp && rm -rf x", "find / | xargs rm",
                        "rm -rf ~/old"):
            with self.subTest(command=command):
                decision, reason = self.bash(command)
                self.assertEqual(decision, "ask")
                self.assertIn("outside the project", reason)

    def test_strict_still_denies_outside_deletes(self):
        self.mode("strict")
        self.assertEqual(self.bash("rm -rf /tmp/x")[0], "deny")

    def test_additional_directories_count_as_inside(self):
        extra = self.root / "shared"
        extra.mkdir()
        (self.cfg / "settings.json").write_text(json.dumps({"permissions": {"additionalDirectories": [str(extra)]}}))
        self.assertEqual(self.bash(f"rm -rf {extra}/build")[0], "allow")
        self.assertEqual(self.bash(f"rm -rf {self.root}/elsewhere")[0], "ask")

    def test_a_read_command_is_not_floored(self):
        self.assertEqual(self.bash("echo rm -rf /tmp/x")[0], "allow")
        self.assertEqual(self.bash("git commit -m 'rm -rf /'")[0], "allow")


def os_user():
    """(name, home) of the user running the tests, or None without a user database."""
    try:
        import pwd
        entry = pwd.getpwuid(os.getuid())
        return entry.pw_name, entry.pw_dir
    except (ImportError, KeyError, AttributeError):
        return None


class DeleteHardLimitV2Tests(GuardFixture):
    """The review findings of 2026-12-22 (appsec H1-H5, M1, M2, L5; tech-lead B1, M1, m3, m4, m6): each test failed
    against the guard both reviews hashed (sha256 cfc9c757...)."""

    def assert_class(self, commands, expected):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), expected)

    def assert_decision(self, commands, expected):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], expected)

    # H1 / B1: every tilde prefix
    def test_tilde_user_and_tilde_plus_are_locked(self):
        user = os_user()
        commands = ["rm -rf ~+", "rm -rf ~+/", "rm -rf ~+/..", "rm -rf ~+/../*"]
        if user:
            commands += [f"rm -rf ~{user[0]}", f"rm -rf ~{user[0]}/", f"rm -rf ~{user[0]}/*", f"rmdir ~{user[0]}"]
        self.assert_class(commands, "locked")

    def test_tilde_minus_and_unknown_users_are_asked(self):
        self.assert_decision(["rm -rf ~-", "rm -rf ~-/x", "rm -rf ~no-such-user-v040", "rm -rf ~no-such-user-v040/x"],
                             "ask")

    def test_tilde_plus_inside_the_project_follows_the_mode(self):
        self.assertEqual(self.bash("rm -rf ~+/build")[0], "allow")
        self.assertEqual(self.bash("cd sub && rm -rf ~+/build")[0], "ask")  # after cd, ~+ is unknown

    # tech-lead M1 and m3: $HOME is the real home folder, and reasons show what was typed
    def test_home_variable_reaches_the_config_folder(self):
        self.assert_class(["rm -rf $HOME/.claude", "rm -rf \"$HOME\"/.claude", "rm -rf ${HOME}/.claude/",
                           "rm -rf $HOME/..", "rm -rf ${HOME}/.claude/*", "rm -rf $HOME/.ssh"], "locked")
        self.assertNotEqual(self.classify("rm -rf $HOME/old"), "locked")
        self.assertEqual(self.bash("rm -rf $HOME/old")[0], "ask")

    def test_reasons_never_show_the_internal_placeholder(self):
        for command, shown in (("rm -rf $HOME/.claude", "${HOME}/.claude"), ("rm -rf $CLAUDE_PROJECT_DIR/*",
                               "${CLAUDE_PROJECT_DIR}/*"), ("rm -rf $TMPDIR/x", "${TMPDIR}/x")):
            with self.subTest(command=command):
                reason = self.bash(command)[1]
                self.assertIn(shown, reason)
                self.assertNotIn("/safe-var", reason)

    # H2: wrappers that change the folder, find's operands, multi-call binaries
    def test_a_changed_folder_makes_relative_operands_unknown(self):
        self.assert_decision(["env -C / rm -rf home", "env --chdir=/ rm -rf home", "env --chdir / rm -rf home",
                              "env -C/ rm -rf home", "env -iC / rm -rf home", "sudo -D / rm -rf home",
                              "sudo --chdir=/ rm -rf home", "sudo -i rm -rf x", "sudo -iu root rm -rf x",
                              "su - -c 'rm -rf x'", "find /tmp -maxdepth 1 -execdir rm -rf x \\;"], "ask")

    def test_wrappers_without_a_folder_change_keep_relative_operands(self):
        self.assert_decision(["env FOO=1 rm -rf build", "sudo -u admin rm -rf build", "sudo -uadmin rm -rf build",
                              "nice -n 10 rm -rf build", "timeout 5 rm -rf build"], "allow")

    def test_find_placeholders_are_asked_and_a_git_start_path_is_locked(self):
        self.assert_decision(["find . -name '*.o' -exec rm {} +", "find /tmp -maxdepth 1 -name x -execdir rm -rf {} +",
                              "fd -e o -x rm {}", "rm {}"], "ask")
        # delta D3: a search path above a protected folder (/, the folder holding the home) can match that folder
        self.assert_class(["find .git -name '*.lock' -exec rm {} +", "find ./.git -exec rm -f {} \\;",
                           "find / -maxdepth 1 -name home -exec rm -rf {} +",
                           f"find {self.root} -maxdepth 1 -name home -execdir rm -rf {{}} +"], "locked")

    def test_busybox_and_toybox_run_the_applet(self):
        self.assert_class(["busybox rm -rf ~", "busybox rm -rf .git", "toybox rm -rf ~", "busybox rmdir /"], "locked")
        self.assertEqual(self.bash("busybox rm -rf /tmp/x")[0], "ask")

    # H3: the project root, a folder above it, and any folder that holds a repository
    def test_the_project_root_and_repositories_are_locked(self):
        (self.proj / "nested" / ".git").mkdir(parents=True)
        (self.proj / "worktree").mkdir()
        (self.proj / "worktree" / ".git").write_text("gitdir: /elsewhere\n")
        self.assert_class([f"rm -rf {self.proj}", f"rm -rf {self.proj}/", "rm -rf .", "rm -rf ./", "rm -rf ../proj",
                           f"rm -rf {self.root}", "rm -rf ..", "rm -rf nested", "rm -rf nested/", "rm -rf worktree",
                           "rm -rf *", "rm -rf ./*", "rm -rf nested/*", "rm -rf ../pro?"], "locked")

    def test_plain_project_folders_stay_plain(self):
        (self.proj / "build").mkdir()
        self.assert_class(["rm -rf build", "rm -rf build/*", "rm -f *.o", "rm -rf sub/x"], "destroy")

    # H4: .git in any case and as a glob
    def test_git_spellings_and_globs_are_locked(self):
        self.assert_class(["rm -rf .gi?", "rm -rf .[g]it", "rm -rf .g[i]t/", "rm -rf .Git", "rm -rf .GIT",
                           "rm -rf .[^x]it", "rm -rf .[!x]it", "rm -rf *git", "rm -rf sub/.GiT/objects",
                           "rm -rf .[a-z]*", "rm -rf @(.git)", "rm -rf .gi(t)"], "locked")

    def test_names_that_only_start_with_git_are_not_locked(self):
        self.assert_class(["rm -rf .github", "rm .gitignore", "rm .gitattributes", "rm -f .gitkeep", "rm *.orig"],
                          "destroy")
        self.assertEqual(self.bash("rm -rf build; echo 'fix(guard): x'")[0], "allow")  # a group after the delete's end

    # H5: a path another part of the same command may create or relink
    def test_paths_another_segment_may_create_or_relink_are_asked(self):
        (self.proj / "h").mkdir()
        self.assert_decision([f"ln -s {self.home} h2 && rm -rf h2/*",  # leaves ~/.claude alone
                              f"mv h h.old && ln -s {self.home} h && rm -rf h/*",
                              f"for i in 1 2; do rm -rf h/*; ln -sfn {self.home} h; done",
                              f"rm -rf h/* & ln -sfn {self.home} h", f"rm -rf h/* $(ln -s {self.home} h3)"], "ask")
        # GNU rm 9.7 empties the folder behind `h2/`, dot folders too, so the runtime folder goes with it
        self.assert_decision([f"ln -s {self.home} h2; rm -rf h2/", f"ln -s {self.home} h2; rm -rf h2/.claude"], "deny")

    def test_deletes_with_only_reads_or_deletes_around_them_follow_the_mode(self):
        self.assert_decision(["ls && rm -rf build", "rm -rf build && rm -rf dist", "rm -rf build; git status"],
                             "allow")

    def test_a_declared_variable_before_a_delete_does_not_add_an_ask(self):
        (self.proj / "build").mkdir()  # a path below a folder: the folder may be relinked by an earlier part
        self.assert_decision(["export EDITOR=vim; rm -rf build/x", "export EDITOR=${EDITOR:-vi}; rm -rf build/x",
                              "export ENV=$1; rm -rf build/x", "export ENV=local && rm -rf build/x",
                              "export PROMPT_COMMAND=\"history -a; $PROMPT_COMMAND\"; rm -rf build/x"], "allow")
        self.assert_decision([f"export PAGER='ln -s {self.home} build'; man ls; rm -rf build/x", "$X a; rm -rf build/x"], "ask")

    def test_an_existing_link_to_a_protected_folder_stays_locked(self):
        (self.proj / "homelink").symlink_to(self.home)
        self.assert_class(["rm -rf homelink/*", "rm -rf homelink/", "rm -rf homelink/.ssh"], "locked")

    def test_a_command_the_guard_cannot_parse_is_asked_when_it_may_delete(self):
        self.assert_decision(["rm -rf 'unterminated", "echo $( rm -rf x"], "ask")

    # M1 / m6: only the user's and managed settings widen; L5: a NUL entry is ignored
    def test_project_settings_cannot_widen_the_outside_ask(self):
        settings = self.proj / ".claude"
        settings.mkdir()
        for name in ("settings.json", "settings.local.json"):
            for entry in ("/", "~", "..", str(self.root)):
                with self.subTest(file=name, entry=entry):
                    (settings / name).write_text(json.dumps({"permissions": {"additionalDirectories": [entry]}}))
                    self.assertEqual(self.bash(f"rm -rf {self.root}/elsewhere")[0], "ask")
                    (settings / name).unlink()

    def test_managed_settings_widen(self):
        extra, managed = self.root / "shared", self.root / "managed"
        (managed / "managed-settings.d").mkdir(parents=True)
        extra.mkdir()
        self.assertEqual(self.bash(f"rm -rf {extra}/build")[0], "ask")
        (managed / "managed-settings.d" / "10-dirs.json").write_text(
            json.dumps({"permissions": {"additionalDirectories": [str(extra)]}}))
        self.assertEqual(self.bash(f"rm -rf {extra}/build")[0], "allow")
        (managed / "managed-settings.d" / "10-dirs.json").unlink()
        (managed / "managed-settings.json").write_text(json.dumps({"permissions": {"additionalDirectories": [str(extra)]}}))
        self.assertEqual(self.bash(f"rm -rf {extra}/build")[0], "allow")

    def test_a_nul_entry_is_ignored_without_failing(self):
        extra = self.root / "shared"
        extra.mkdir()
        (self.cfg / "settings.json").write_text(json.dumps({"permissions": {"additionalDirectories": [
            "a\u0000b", 7, None, "", str(extra)]}}))
        decision, reason = self.bash(f"rm -rf {extra}/build")
        self.assertEqual(decision, "allow")
        self.assertNotIn("internal error", reason)
        # before the fix the ValueError was read as an unparsable command (destroy): yolo then allowed this silently
        self.assertEqual(self.bash(f"rm -rf {self.root}/elsewhere")[0], "ask")

    # M2 / m4: globs over protected folders, secret folders, ~/.claude when the config folder is elsewhere
    def test_globs_that_can_match_a_protected_folder_are_locked(self):
        self.assert_class([f"rm -rf {self.root}/ho*", f"rm -rf {self.root}/hom?", f"rm -rf {self.root}/h*/.claude",
                           f"rm -rf {str(self.home)[:-1]}?", f"rm -rf {self.root}/*/.claude/*", "rm -rf ~/.ss?",
                           "rm -rf ~/.[s]sh/*", "rm -f ~/.ss?/id*", f"rm -rf {self.root}/pr[o]j"], "locked")

    def test_secret_folders_and_their_contents_are_locked(self):
        self.assert_class(["rm -rf ~/.ssh", "rm -rf ~/.ssh/", "rm ~/.ssh/known_hosts", "rm -rf ~/.aws", "rm -rf ~/.gnupg",
                           "rm -rf ~/.kube", "rm -rf ~/.docker", "rm -rf ~/.config/gh", "rm -rf ~/.config/gcloud/x"],
                          "locked")

    def test_home_claude_is_locked_when_the_config_folder_is_elsewhere(self):
        elsewhere = self.root / "cfg-elsewhere"
        (elsewhere / "claude-crew").mkdir(parents=True)
        (elsewhere / "claude-crew" / "mode.json").write_text(json.dumps({"mode": "yolo"}))
        self.env["CLAUDE_CONFIG_DIR"] = str(elsewhere)
        self.assert_class(["rm -rf ~/.claude", "rm -rf ~/.claude/", f"rm -rf {elsewhere}", "rm -rf ~/.cl?ude"], "locked")
        self.assertNotEqual(self.classify("rm -rf ~/.claude/projects/old"), "locked")

    def test_other_home_globs_are_asked_not_locked(self):
        self.assert_class(["rm ~/notes*.txt", "rm -rf ~/projects/*", f"rm -rf {self.root}/x*"], "destroy")


class DeleteDeltaReviewTests(GuardFixture):
    """The appsec delta review of 2026-12-22 (D1-D5): each test failed against crew_guard.py sha256 c6064a5a...."""

    def decision(self, command: str, permission_mode: str = None):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.proj)}
        if permission_mode:
            payload["permission_mode"] = permission_mode
        out, _ = guard.run(json.dumps(payload), self.env)
        return json.loads(out)["hookSpecificOutput"].get("permissionDecision") if out else None

    def assert_each(self, check, commands, expected):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(check(command), expected)

    # D1: a prefs setting is read only in its exact show forms
    def prefs_script(self):
        return f"python3 {self.cfg}/claude-crew/prefs.py"

    def test_prefs_values_after_double_dash_are_changes(self):
        commands = ["ccrew delete --global -- permanent", "ccrew delete --local -- permanent",
                    "ccrew profile --global -- fast", "ccrew delegate --global -- 0", "ccrew delete -- permanent --global",
                    "ccrew delete --global=permanent", "ccrew delete --json permanent --global",
                    "ccrew delete --local --global", "ccrew delete $X", f"{self.prefs_script()} delete --global -- permanent"]
        self.assert_each(self.classify, commands, "change")
        self.mode("strict")
        self.assert_each(lambda c: self.decision(c, "bypassPermissions"), commands[:5], "deny")
        self.mode("ask")
        self.assert_each(lambda c: self.decision(c, "bypassPermissions"), commands[:5], "ask")

    def test_prefs_show_forms_stay_read(self):
        self.assert_each(self.classify, ["ccrew delete", "ccrew delete --json", "ccrew delete --help", "ccrew delete -h",
                                         "ccrew delete --global", "ccrew profile --local --json", "ccrew delegate",
                                         f"{self.prefs_script()} delete --json", f"{self.prefs_script()} status"], "read")

    # D2: POSIX bracket classes
    def test_posix_bracket_classes_reach_git_and_protected_folders(self):
        self.assert_each(self.classify, ["rm -rf .[[:alpha:]]it", "rm -rf .gi[[:lower:]]", "rm -rf .[![:digit:]]it",
                                         "rm -rf .[[:alnum:]][[:alnum:]]t", "rm -rf .[[:upper:]]it",
                                         "rm -rf .[[:punct:][:alpha:]]it", "rm -rf .[[=g=]]it",
                                         f"rm -rf {self.root}/[[:alpha:]]ome", "rm .[[:alpha:]]nv"], "locked")

    def test_posix_classes_that_cannot_match_stay_plain(self):
        self.assert_each(self.classify, ["rm -rf .[[:digit:]]it", "rm -f [[:digit:]]*.log", "rm -rf .github"],
                         "destroy")

    # D3: a delete program after a program the guard does not model
    def test_unmodelled_programs_that_run_rm_get_the_hard_limits(self):
        self.assert_each(self.bash_decision, [
            "unshare -r rm -rf ~", "strace -f rm -rf ~", "ltrace rm -rf ~", f"chroot / rm -rf {self.home}",
            f"systemd-run --user rm -rf {self.home}", "nsenter -t 1 rm -rf ~", "firejail rm -rf ~",
            "bwrap --bind / / rm -rf ~", "prlimit --nofile=10 rm -rf ~", "valgrind rm -rf ~", "faketime now rm -rf ~",
            "run0 rm -rf ~", "sg users -c 'rm -rf ~'", "chroot / sh -c 'rm -rf ~'",
            f"fd -t d -d 1 home {self.root} -x rm -rf", "fd . / -X rm -rf"], "deny")
        self.assert_each(self.bash_decision, ["strace -f rm -rf /tmp/x", "fd . /tmp -X rm -rf", "fd -e o -x rm"], "ask")

    def test_a_command_string_of_a_shell_runs_in_the_folder_the_shell_is_started_from(self):
        self.assert_each(self.bash_decision, ["bash -c 'rm -rf build'", "sh -c 'rm -rf build && ls'", "sudo bash -lc 'rm -rf build'",
                                              "zsh -c '$1' x 'rm -rf build'"], "allow")
        self.assert_each(self.bash_decision, ["bash -c 'rm -rf /tmp/x'", "bash -c 'rm -rf $x'", "bash -c 'cd \"$d\"; rm -rf build'",
                                              "cd \"$d\"; bash -c 'rm -rf build'", "sudo -i bash -c 'rm -rf build'",
                                              "chroot /mnt sh -c 'rm -rf build'", "sg users -c 'rm -rf build'",
                                              "bash script.sh rm -rf build", "bash script.sh -c 'rm -rf build'", "find . -execdir sh -c 'rm -rf build' \\;"], "ask")
        self.assert_each(self.bash_decision, ["bash -c 'rm -rf .git'", "bash -c 'rm -rf ~'"], "deny")

    def test_programs_the_catalog_models_are_not_scanned(self):
        self.assert_each(self.bash_decision, ["echo rm -rf ~", "grep rm -rf x", "man rm", "git rm -r build",
                                              "strace -f ls"], "allow")

    def bash_decision(self, command):
        return self.bash(command)[0]

    # D4: a program word the guard cannot resolve may be rm
    def test_unresolved_program_words_get_the_hard_limits(self):
        self.assert_each(self.bash_decision, ["$(printf rm) -rf ~", "`echo rm` -rf ~", "$X -rf ~", "\"$X\" -rf ~",
                                              "${X:-rm} -rf ~", "$X -rf .git"], "deny")
        self.assertEqual(self.bash("$X -rf /tmp/x")[0], "ask")
        self.assert_each(self.bash_decision, ["$EDITOR notes.md", "\"$PY\" -m pytest"], "allow")

    # D5: a path part that does not exist yet
    def test_missing_path_parts_are_asked(self):
        self.assert_each(self.bash_decision, ["rm -rf h/*", "rm -rf h/", "rm -rf h/.", "rm -rf h/x", "rm -f gone/*.o"],
                         "ask")

    def test_existing_paths_and_missing_last_names_follow_the_mode(self):
        (self.proj / "build").mkdir()
        self.assert_each(self.bash_decision, ["rm -rf build", "rm -rf build/", "rm -f build/*.o", "rm -rf build/x",
                                              "rm -rf gone"], "allow")


class DeleteRound3Tests(GuardFixture):
    """Verifier findings of 2026-12-22 (VERIFY-D3D4 G1-G4, N1, strict; VERIFY-D1D2 D2-R; VERIFY-D5 E1): every input
    here was allowed (or not locked) by crew_guard.py sha256 42964ac1...."""

    def assert_each(self, commands, expected, check=None):
        check = check or (lambda c: self.bash(c)[0])
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(check(command), expected)

    def test_unresolved_words_inside_unmodelled_launchers_get_the_hard_limits(self):  # G1
        self.assert_each(["strace \"$X\" -rf /", "strace $X -rf ~", "strace -f $(printf rm) -rf ~",
                          f"unshare -r `echo rm` -rf {self.home}", "firejail ${X:-rm} -rf /",
                          f"chroot / \"$X\" -rf {self.home}"], "deny")
        self.assert_each(["strace \"$X\" -rf build", "cp $f .", "touch $f", "mv $a $b"], "allow")

    def test_unresolved_exec_programs_in_find_and_fd(self):  # G2
        self.assert_each([f"fd . {self.root} -x $X -rf", "find / -exec \"$X\" -rf {} +"], "deny")

    def test_modelled_commands_after_an_unmodelled_launcher(self):  # G3 / G4
        self.assertEqual(self.bash("strace xargs rm -rf")[0], "ask")
        self.assertEqual(self.bash("strace find ~ -delete")[0], "deny")

    def test_find_delete_gets_the_search_path_limits(self):  # N1
        self.assert_each(["find ~ -delete", "find / -name x -delete", "nice find ~ -delete", "find .git -delete",
                          "find ~/.claude -name x -delete"], "deny")
        self.assertEqual(self.bash("find . -name '*.o' -delete")[0], "ask")

    def test_a_launcher_does_not_make_strict_looser(self):
        (self.proj / "build").mkdir()
        self.assertEqual(self.classify("strace -f rm build/x.o"), "destroy")
        self.mode("strict")
        self.assertEqual(self.bash("strace -f rm build/x.o")[0], "deny")

    def test_negated_sets_keep_their_meaning(self):  # D2-R
        self.assert_each(["rm -rf .[!G]it", "rm -rf .[!A-Z]it", "rm -rf .[^A-Z]it", "rm -rf .[![:upper:]]it",
                          "rm -rf .gi[!A-Z]", "rm -rf .gi[^[:upper:]]", f"rm -rf {self.root}/[![:upper:]]ome",
                          "rm -rf ~/.[!A-Z]sh"], "locked", self.classify)
        self.assert_each(["rm -rf .gi[^[:lower:]]", "rm -rf .[^g]ithub", "rm -rf .github", "rm -rf .gitignore"],
                         "destroy", self.classify)

    def test_links_that_leave_the_project_are_asked(self):  # E1
        outside, build = self.root / "outside", self.proj / "build"
        outside.mkdir()
        build.mkdir()
        (build / "a.o").write_text("x")
        (self.proj / "link_out").symlink_to(outside)
        (self.proj / "inlink").symlink_to(build)
        self.assert_each(["rm -rf link_out/*", "rm -rf link_out/", "rm -rf link_out/x", "rm -rf link_out/."], "ask")
        self.assert_each(["rm -rf link_out", "rm -f build/a.o", "rm -rf inlink/*", "rm -rf inlink"], "allow")


class LockedReasonTests(GuardFixture):
    def test_touching_runtime_files_names_them_and_points_to_read_tools(self):
        target = self.cfg / "claude-crew" / "mode.json"
        for decision, reason in (self.bash(f"sed 1p {target}"), self.bash(f"echo x > {self.cfg}/claude-crew/prefs.json"),
                                 self.call("Edit", {"file_path": str(self.cfg / "claude-crew" / "prefs.log"),
                                                    "old_string": "a", "new_string": "b"})):
            with self.subTest(reason=reason[:60]):
                self.assertEqual(decision, "deny")
                self.assertIn("claude-crew's own files", reason)
                self.assertIn("the Read tool", reason)
                self.assertIn("ccrew profile", reason)
                self.assertNotIn("standing approval", reason)
        self.assertIn("mode.json", self.bash(f"sed 1p {target}")[1])

    def test_the_standing_approval_text_stays_where_it_applies(self):
        decision, reason = self.bash("ccrew decide approve 'push' --global")
        self.assertEqual(decision, "deny")
        self.assertIn("only the user can add a standing approval", reason)


class ReadOnlyToolTests(GuardFixture):
    def test_path_and_hash_tools_read_runtime_files(self):
        runtime = f"{self.cfg}/claude-crew"
        for command in (f"readlink -f {runtime}", "readlink -f ~/.claude/claude-crew", f"realpath {runtime}/mode.json",
                        f"basename {runtime}/mode.json", f"dirname {runtime}/mode.json", f"sha1sum {runtime}/mode.json",
                        f"sha512sum {runtime}/mode.json", f"b2sum {runtime}/prefs.json", "b2sum a.txt"):
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), "read")

    def test_writes_with_them_stay_locked_and_secrets_stay_secret(self):
        runtime = f"{self.cfg}/claude-crew"
        for command in (f"readlink x > {runtime}/mode.json", f"b2sum a > {runtime}/prefs.json",
                        f"realpath a | tee {runtime}/prefs.log"):
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), "locked")
        self.assertEqual(self.classify("b2sum .env"), "secret")


class PrefsCommandTests(GuardFixture):
    def test_reading_is_read_and_setting_is_change(self):
        for command, expected in (("ccrew profile", "read"), ("ccrew delegate --json", "read"), ("ccrew delete", "read"),
                                  ("ccrew profile deep --global", "change"), ("ccrew delegate 3 --local", "change"),
                                  ("ccrew delete permanent --global", "change"), ("ccrew $X permanent --global", "locked"),
                                  ("ccrew cleanup --trash", "read"), ("ccrew cleanup --trash --apply", "destroy"),
                                  ("ccrew sessions delete x --from d", "destroy")):
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), expected)

    def test_strict_denies_a_change_and_ask_asks(self):
        self.mode("strict")
        self.assertEqual(self.bash("ccrew delete permanent --global")[0], "deny")
        self.mode("ask")
        self.assertEqual(self.bash("ccrew delete permanent --global")[0], "ask")

    def test_prefs_state_files_are_guarded_names(self):
        self.assertTrue({"prefs.py", "prefs.json", "prefs.log"} <= guard.RUNTIME_FILES)
        self.assertIn("prefs.py", guard.RUNTIME_TOOLS)


class EverydayCommandTests(GuardFixture):
    """v0.4.1: ordinary agent commands with a literal cd, redirects, chmod, or mkdir before an in-project rm ran into
    the 'cannot resolve' ask in v0.4.0; they are allowed again while every attack keeps its ask or lock."""

    def setUp(self):
        super().setUp()
        self.cache = self.proj / ".cache" / "icons"
        self.cache.mkdir(parents=True)
        (self.cache / "run-all.sh").write_text("x")
        (self.proj / "src" / "build").mkdir(parents=True)
        (self.cfg / "backups" / "claude-crew-20261222-124341+0700").mkdir(parents=True)

    def test_everyday_commands_are_allowed_in_yolo(self):
        for command in (
                f"cd {self.cache} && uptime && git -C ../x status --short | wc -l && sed -e 's#a#b#' run-all.sh > "
                f"run-final.sh && chmod +x run-final.sh && rm -f run-final.done && (nohup ./run-final.sh > run-final.log "
                f"2>&1 &) ; sleep 1; echo started",
                f"cd {self.cache} && rm -f run-final.done", "cd src && rm -rf build/*", "cd src/build && rm -f a.o",
                f"cd {self.proj} && rm -rf src/build", "mkdir -p out && touch out/a && rm -f out/a",
                "echo hi > tmp.txt && rm tmp.txt", "sed -i s/a/b/ src/x && rm -f src/x.bak", "rm -f build.log; npm test",
                "rm -rf src/build && ln -s /tmp t", "cd src; rm -f x.o; cd ..; rm -f y.o", "pushd src && rm -f x.o && popd",
                "git show HEAD:a.js > src/zz.js && timeout 60 node -e 'x' ; rm src/zz.js; git status --short",
                "python3 gen.py && rm -f out.txt", "./script.sh && rm -rf src/build/*", f"rm -rf {self.cfg}/backups/claude-crew-20261222-124341+0700"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "allow")

    def test_attacks_keep_their_ask_or_lock(self):
        for command in ('"cd" / && rm -rf home', "builtin cd / && rm -rf home", "command cd ~ && rm -rf Documents",
                        "cd / && rm -rf home/x", "cd .. && rm -rf proj", "cd - && rm -rf x", "cd $D && rm -rf x",
                        "popd && rm -rf x", "ln -s ~ h && rm -rf h/*", "mv a b && rm -rf b/*",
                        "for i in 1 2; do rm -rf hh/*; ln -s ~ hh; done",
                        "cd /tmp && rm -rf x", "cd ~ && rm -rf .ssh", "cd src/missing && rm -f a",
                        "rm -rf h/* & ln -sfn ~ h", "rm -rf src/build/* | ln -sfn ~ src/build",
                        "sudo ln -s ~ src/l && rm -rf src/l/", f"rm -rf {self.cfg}/backups",
                        f"rm -rf {self.cfg}/backups/claude-crew-*"):
            with self.subTest(command=command):
                self.assertIn(self.bash(command)[0], ("ask", "deny"))


class YoloNeverAsksTests(GuardFixture):
    """v0.4.5, the user's rule: yolo shows no yes/no prompt at all. A delete the floor would ask about runs; a hard limit
    still denies (a deny is not a prompt)."""
    FLOOR_IN_YOLO = False

    def test_yolo_allows_a_known_target_outside_the_project(self):
        (self.root / "other").mkdir()
        for command in ("rm -rf /tmp/x", f"rm -rf {self.root}/other/x"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "allow")

    def test_yolo_denies_a_target_it_cannot_know_instead_of_asking(self):
        for command in ("cd - && rm -rf x", "ln -s ~ h && rm -rf h/*", "rm -rf $X", "chroot / rm -rf etc",
                        "ln -s ~ /tmp/hh-v046 && rm -rf /tmp/hh-v046/*", "mv a /tmp/zz-v046 && rm -rf /tmp/zz-v046/",
                        "rm -rf /tmp/missing-v046/sub/*",
                        'eval cd / && rm -rf home', "find . -exec rm {} +"):
            with self.subTest(command=command):
                decision, reason = self.bash(command)
                self.assertEqual(decision, "deny")
                self.assertIn("literal paths", reason)

    def test_yolo_denies_a_command_string_that_a_launcher_fills_in_or_moves(self):
        """xargs and parallel put their input where the replacement string stands; the shell only sees the result."""
        for command in ("cat d | xargs -I% bash -c 'rm -rf \"%\"'", "echo ~ | xargs -I% sh -c 'rm -rf %'", "ls | xargs -I@ sh -c 'rm -rf @'",
                        "ls | xargs -i% sh -c 'rm -rf %'", "ls | xargs --replace=% sh -c 'rm -rf %'", "ls | xargs -0I% sh -xc 'rm -rf ./%'",
                        "ls | sudo xargs -I% sh -c 'rm -rf %'", "ls | xargs -I% sudo timeout 5 sh -c 'rm -rf %'", "ls | xargs -I% sh -c -x 'rm -rf %'",
                        "ls | xargs -I% sh -c 'D=%; rm -rf \"$D\"'", "ls | xargs -I% sh -c \"sh -c 'rm -rf %'\"", "ls | xargs -I% sh -c 'eval \"rm -rf %\"'",
                        "parallel -I% sh -c 'rm -rf %' ::: ~", "parallel --wd ~ sh -c 'rm -rf old' ::: 1", "parallel --workdir=/ sh -c 'rm -rf old' ::: 1",
                        "parallel --wd ~ ::: 'rm -rf old'", "fd -C ~ -d1 -x sh -c 'rm -rf .ssh'", "fd -HC ~ -X sh -c 'rm -rf old'",
                        "fd --base-directory=/ -x sh -c 'rm -rf old'", "env -C ~ sh -c 'rm -rf old'", "npm exec -C ~ -- sh -c 'rm -rf old'",
                        "npm --prefix ~ exec -- env sh -c 'rm -rf old'", "uv run --directory ~ sh -c 'rm -rf old'",
                        "docker run -v ~:/h -w /h img sh -c 'rm -rf .ssh'",
                        # fd reads its options also behind the `;`; a secret in the string hides no delete
                        "fd -x sh -c 'rm -rf old' \\; --base-directory ~", "fd -d1 -x sh -c 'rm -rf .ssh' \\; -C ~", "fd x -x echo {} \\; -x rm -rf {}", "fd x -X rm -rf {} \\; ~",
                        "cat d | xargs -I% sh -c 'cat .env; rm -rf %'", "cat d | xargs -I% sh -c 'source .env; rm -rf %'", "parallel -I% sh -c 'cat .env; rm -rf %' ::: ~",
                        # a folder or a mount that is not known to lie below the current one
                        "npm --prefix ../web exec -- sh -c 'rm -rf old'", "npm --prefix \"$W\" exec -- sh -c 'rm -rf old'", "cd \"$X\"; npm --prefix web exec -- sh -c 'rm -rf old'",
                        "docker run -v /:/host -w /host img sh -c 'rm -rf old'", "docker run -v .:/app -v ~:/h -w /h img sh -c 'rm -rf old'", "docker run -v \"$V\":/x -w /x img sh -c 'rm -rf old'",
                        "docker run -v \"$PWD/..\":/x -w /x img sh -c 'rm -rf old'", "docker run -v $(echo ~):/x -w /x img sh -c 'rm -rf old'", "docker run --mount type=bind,src=/home,dst=/x img sh -c 'rm -rf old'",
                        "docker run --mount \"$M\" img sh -c 'rm -rf old'", "pwd() { echo ~; }; docker run -v $(pwd):/x -w /x img sh -c 'rm -rf old'", "docker exec -w /h c sh -c 'rm -rf old'"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_yolo_allows_a_command_string_whose_names_are_known_or_that_deletes_nothing(self):
        for command in ("bash -c 'rm -rf dist'", "sudo timeout 5 bash -c 'rm -rf dist'", "uv run bash -c 'rm -rf dist'", "fd x -x sh -c 'rm -rf dist'",
                        "find . -name x -exec sh -c 'rm -rf dist' \\;", "ls | xargs -I% sh -c 'wc -l \"%\"'",
                        "ls | xargs -I% bash -c 'mv % %.bak'", "parallel -I% sh -c 'wc -l %' ::: a b", "parallel ::: 'rm -rf dist' 'npm test'",
                        "fd -C src -x sh -c 'wc -l {}'", "npm exec -C app -- prettier update.py", "docker run -v .:/app -w /app img sh -c 'npm test'",
                        "npm --prefix web exec -- sh -c 'rm -rf dist'", "pnpm -C apps/web exec sh -c 'rm -rf dist'", "npm exec -w web -- sh -c 'rm -rf dist'", "fd -x sh -c 'rm -rf dist' \\; -e js",
                        "npm --prefix ./web/ exec -- sh -c 'rm -rf dist'", "npm --prefix \"$PWD/web\" exec -- sh -c 'rm -rf dist'", "ls | xargs -I% sh -c '. ./.env; cd % && npm ci'"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "allow")

    def test_yolo_allows_a_build_in_a_container_that_starts_where_the_project_is_mounted(self):
        for command in ("docker run --rm -v \"$PWD\":/app -w /app node:22 sh -c 'rm -rf dist && npm run build'",
                        "docker run --rm -v \"$(pwd)\":/app -w /app node:22 sh -c 'rm -rf dist && npm run build'",
                        "docker run --rm -v ./web:/app -w /app node:22 sh -c 'rm -rf dist && npm ci'",
                        "docker run --rm -v \"$PWD\":/src -v npm-cache:/root/.npm -w /src node:22 bash -c 'rm -rf node_modules && npm ci'",
                        "docker run --rm -u 1000:1000 -v $(pwd):/app -w /app node:22 sh -c 'rm -rf dist && npm run build'",
                        "podman run --volume=\"${PWD}/web\":/app:z --workdir=/app img sh -c 'rm -rf dist'"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "allow")

    def test_yolo_denies_a_relative_delete_in_a_container_whose_folder_is_not_plainly_the_project(self):
        project = "-v \"$PWD\":/app"
        for command in (f"docker run {project} -w / img sh -c 'rm -rf app'", f"docker run {project} -w /app/.git img sh -c 'rm -rf objects'",
                        f"docker run {project} img sh -c 'rm -rf app'", f"docker run {project} -w /app img sh -c 'rm -rf .git'", f"docker run {project} -w /app img sh -c 'rm -rf /app/*'",
                        f"docker run {project} -w /app -w / img sh -c 'rm -rf app'", f"docker run {project} -w \"$W\" img sh -c 'rm -rf dist'",
                        f"docker run {project} -w /app img sh -c 'cd .. && rm -rf app'", "docker run -w /app img sh -c 'rm -rf dist'",
                        *(f"docker run -v {source}:/app -w /app img sh -c 'rm -rf dist'" for source in (
                            '"$PWD-old"', '"${PWD}2"', '"$(pwd)2"', '"$PWD/.."', '"$PWD/$X"', '"$PWD/*"', '"$PWD/.git"', "./.claude", "~", "/etc", "cache", "web/x", "$(id -u)", '"$(id -g)"')),
                        f"docker run {project} -v \"$PWD\":/app/x -w /app img sh -c 'rm -rf x'", f"docker run {project} --volumes-from c -w /app img sh -c 'rm -rf dist'",
                        f"docker run {project} -v /srv -w /app img sh -c 'rm -rf dist'",
                        *(f"docker run --mount {mount} -w /app img sh -c 'rm -rf dist'" for mount in (
                            'type=bind,source="$PWD",target=/app', "type=bind,Source=/home,target=/app", "'type=bind,\"source=/home\",target=/app'",
                            "type=bind,source=.,src=/home,target=/app", "type=volume,source=cache,target=/app")),
                        "docker exec -w /run c sh -c 'rm -rf old'", "docker exec -w /app run sh -c 'rm -rf old'", "docker exec -it app sh -c 'rm -rf tmp'",
                        "docker compose run -w /h app sh -c 'rm -rf old'", "docker compose run --rm app sh -c 'rm -rf old'", f"nerdctl run {project} -w /app img sh -c 'rm -rf dist'",
                        f"docker -H ssh://h run {project} -w /app img sh -c 'rm -rf dist'", "docker run --rm -v ~:/h -w /h img sh -c 'rm -rf .claude'",
                        *(f"npm {option} exec -- sh -c 'rm -rf objects'" for option in ("--prefix .git", "-C .git", "--prefix .ssh", "--prefix web/.git", '--prefix "$PWD-old"')),
                        "npm --prefix web exec -- sh -c 'cd .. && rm -rf dist'"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_yolo_denies_such_a_build_when_the_command_may_put_a_link_in_the_way(self):
        shell = "npm --prefix web exec -- sh -c 'rm -rf .ssh'"
        for command in (f"ln -s ~ web && {shell}", "ln -s ~ web && npm --prefix web exec -- sh -c 'rm -rf .claude'", "ln -s ~ web && docker run -v ./web:/app -w /app alpine sh -c 'rm -rf .ssh'",
                        f"bash -c 'ln -s ~ web'; {shell}", f"Z=$(ln -s ~ web); {shell}", f"Z=$(ln -s ~ web) {shell}", f"{shell} <(ln -s ~ web)", f"mv \"$H\" web; {shell}",
                        f"{{ sleep 1; {shell}; }} & ln -s ~ web", f"for i in 1 2; do {shell}; ln -sfn ~ web; done", f"f() {{ {shell}; }}; ln -s ~ web; f",
                        # the program's name is quoted, or comes from a PWD that the command sets
                        f"Z=$(l''n -s ~ web); {shell}", f"Z=$(\"ln\" -s ~ web); {shell}", f"Z=`l''n -s ~ web`; {shell}", f"Z=$(l\\\nn -s ~ web); {shell}", f"{{ sleep 1; {shell}; }} & l''n -s ~ web",
                        f"PWD=ln; $PWD -s ~ web; {shell}", f"PWD=ln; Z=$($PWD -s ~ web); {shell}", f"read PWD < f; Z=$(env \"$PWD\" -s ~ web); {shell}",
                        "x=~; npm --prefix ~x exec -- sh -c 'rm -rf .ssh'", "x=~; docker run -v ~x:/app -w /app alpine sh -c 'rm -rf .ssh'"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")
        for command in ("docker run --rm -v \"$PWD\":/app -w /app node:22 sh -c 'rm -rf dist && npm run build' 2>&1 | tail -5",
                        "docker run --rm -v \"$(pwd)\":/app -w /app node:22 sh -c 'rm -rf dist && npm ci' | tail -5"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "allow")

    def test_a_program_that_is_not_named_plainly_may_put_a_link_in_the_way(self):
        """Behind every wrapper, in every text that a shell runs, and wherever the part stands."""
        shell = "npm --prefix web exec -- sh -c 'rm -rf .ssh'"
        link = "/bin/l? -s ~ web"
        for part in (link, "/bin/l[n] -s ~ web", "/bin/l* -s ~ web", "{l,}n -s ~ web", "{ln,-s,~,web}", "=ln -s ~ web", "/bin/c? -as ~ web", "stow -t . web", "mount --bind ~ web",
                     "g?t checkout x", "git -c a.b=c checkout x", "git -C . c''heckout x", "git \"$V\" x",
                     # wrappers, also those that get the program from their input
                     f"sudo {link}", f"nice -n 5 {link}", f"time {link}", "timeout 5 {l,}n -s ~ web", "env -S 'ln -s' ~ web", "command -p l''n -s ~ web", f"find . -exec {link} \\;", f"fd x -x {link}",
                     "echo '-s ~ web' | xargs /bin/l?", "echo ln | xargs -I% % -s ~ web", "echo 'ln -s ~ web' | xargs env", "echo '5 ln -s ~ web' | xargs timeout",
                     "echo 'ln -s ~ web' | parallel", "read X < f; timeout $X",
                     # texts that a shell runs
                     f"sh -c '{link}'", f"sh <<< '{link}'", f"sh <<'E'\n{link}\nE\n:", f"trap '{link}' DEBUG", f"alias x='{link}'\nx", f"x() {{ {link}; }}; x", f"su -c '{link}'",
                     "echo 'ln -s ~ web' | sh", "sh < <(echo 'ln -s ~ web')", "bash <(echo 'ln -s ~ web')",
                     # after keywords, assignments, and redirections; in substitutions
                     f"if {link}; then :; fi", f"! {link}", f"case x in x) {link};; esac", f"A=1 {link}", f">log {link}", f"[ -d x ] || {link}", f"coproc {link}",
                     f"Z=$({link})", "Z=$({l,}n -s ~ web)", f"Z=$(sh -c '{link}')", f"echo \"${{x:-$({link})}}\"", f"echo $((`{link}`))", f"[[ -n $({link}) ]]",
                     *(f"read {name} <<< ln; Z=$($PWD -s ~ web)" for name in ("$'PWD'", '$"PWD"', "$'\\x50WD'")),
                     # the words of git come from the input; a link that is called like a delete program
                     "echo 'checkout x' | xargs git", "Z=$(echo 'checkout x' | xargs git)", "git -c alias.x='!ln -s ~ web' x", "git --namespace status checkout x", "ln -s ~ web rm", "strace ln -s ~ web rm",
                     "sh -c 'ln -s ~ web; rm -rf dist'", "find . -name a -exec ln -s ~ web \\; -exec rm -rf dist \\;",
                     # programs that are not known, which may run their words or a text, or set PWD
                     f"strace {link}", f"unshare {link}", f"tmux new -d '{link}'", "hash -p /bin/l? k; k -s ~ web", "read X < f; timeout $X web", ". ./env.sh", "python3 -c 'import os; os.symlink(\"/h\", \"web\")'", "python3 s.py", "./ls",
                     # known programs with an option, a setting, or a variable that runs another one
                     "node -p \"require('fs').symlinkSync(process.env.HOME,'web')\"", "node -p \"require('./mk.js').x\"", "node -p process.version -r ./mk.js",
                     "git config core.fsmonitor 'ln -s ~ web'; git status", "git -c core.pager=./mk.sh log", "git --config-env=core.pager=X log", "git -c \"$X\" log", "git grep -O./mk.sh x",
                     "git fetch --upload-pack=./mk.sh x", "git fetch \"$X\"", "rg --pre ./mk.sh x", "rg --p''re=./mk.sh x", "rg --hostname-bin ./mk.sh x", "rg \"$X\" ./mk.sh x",
                     "sort --compress-program ./mk.sh x", "sort --comp=./mk.sh x", "docker build -o web .", "awk 'BEGIN{system(\"./mk.sh\")}'", "sed -n '1e ./mk.sh' x", "tar --to-command=./mk.sh -xf x",
                     "NODE_OPTIONS=--require=./mk.js node -p 1", "PATH=.:$PATH; ls", "PATH=.:$PATH ls", "RIPGREP_CONFIG_PATH=./c rg x",
                     # options that are not known, cut short, or grouped, and words that may become one
                     "git config core.fsmonitor ./mk.sh -l; git status", "git config core.fsmonitor ./mk.sh --get; git status", "git config -- core.fsmonitor ./mk.sh -l; git status",
                     "git config --get x --add core.fsmonitor ./x; git status", "git fetch --upload-pa ./mk.sh x", "git grep --open-files-in-pa ./mk.sh x", "git -c foo.bar=./mk.sh status",
                     "git --git-dir=./g status", "git push --rec=./x . a", "git init --template=./t .", "git fetch {--upload-pack=./mk.sh,x}", "echo x | xargs git fetch", "git fetch ext::./x", "git remote add x 'ext::sh -c x'",
                     "docker build -qo . ctx", "docker build --outpu web .", "docker build - < x", "docker --config ./c pull x", "sort -uo web a", "rg -z x",
                     "bash --rcfile ./mk.sh -ic :", "bash --init-file ./mk.sh -ic :", "bash -c --rcfile ./mk.sh",
                     "find . $X", "find . $(cat args)", "find . \"${A[@]}\"", "cat args | xargs find", "fd x -x./mk.sh", "fd x --exec=./mk.sh",
                     "npm run build --script-shell=./x", "pnpm -w --script-shell=./x run build", "npm exec ./mk.sh -- ls", "npx ./mk.sh -- ls", "dotenv -e ./x -- ls", "cross-env PATH=./bin ls",
                     "make -f - <<'E'\nx:\n\tln -s ~ web\nE\n:", "make -f /dev/stdin <<< x", "cat x | make -f -", "make --makefile=./x", "make SHELL=./mk.sh", "MAKEFILES=./x make",
                     "go test -exec ./mk.sh", "go run x@latest", "cargo run", "parallel --compress-program ./mk.sh echo ::: a",
                     # variables that a wrapper or a builtin sets
                     "env -S 'PATH=./bin ls'", "env -S'PATH=./bin ls'", "env --split-string='NODE_OPTIONS=--require=./mk.js node -p 1'", "env PATH=./bin ls", "env A=$X ls",
                     "sudo PATH=./bin ls", "sudo -s <<< 'ln -s ~ web'", "printf -v PATH ./bin; ls", "export PATH=./bin; ls", "npm_config_script_shell=./x npm run build",
                     "GOFLAGS=-toolexec=./x go build", "RUSTC_WRAPPER=./x cargo build", "CC=./x make", "env CC=./x make"):
            with self.subTest(part=part):
                self.assertEqual(self.bash(f"{part}; {shell}")[0], "deny")
        for command in (f"{link} & {shell}", f"{shell} & {link}", f"{shell} & sudo {link}", f"{shell} & bash -c '{link}'", f"{shell} & sh < x", f"{link} | {shell}", f"{shell} < <({link})",
                        f"{link}; docker run -v \"$PWD/web\":/app -w /app alpine sh -c 'rm -rf .ssh'", "ln -s ~ rm; npm --prefix rm exec -- sh -c 'rm -rf .ssh'", f"{shell} & tmux new -d '{link}'",
                        *(f"find . -name a -exec {first} \\; -exec {shell} \\;" for first in ("./mk.sh", "/bin/l[n] -s ~ web")), f"fd x -x ./mk.sh \\; -x {shell}", f"fd x -x./mk.sh \\; -x {shell}",
                        # what stands in front of the launcher itself, or in its own options
                        f"find . -exec {shell} \\; -exec ./mk.sh \\;", f"env PATH=./bin {shell}", f"bash --rcfile ./mk.sh -ic \"{shell}\"", "npm --prefi=/home/u exec -- sh -c 'rm -rf .ssh'",
                        *(f"npm --prefix web {words} -- sh -c 'rm -rf .ssh'" for words in ("--prefi=/home/u exec", "--script-shell=./mk.sh exec", "exec --script-shell ./mk.sh")),
                        *(f"{sets}; Z=$(npm --prefix \"$PWD\" exec -- sh -c 'rm -rf .ssh')" for sets in ("read PWD < f", "PWD=~", "for PWD in ~; do :; done")),
                        "read PWD < f; eval \"npm --prefix \\\"\\$PWD\\\" exec -- sh -c 'rm -rf .ssh'\"", "PWD=~; docker run -v \"$PWD\":/app -w /app alpine sh -c 'rm -rf .ssh'"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_only_a_few_literal_programs_may_stand_beside_such_a_build(self):
        (self.proj / "app").mkdir()
        shell = "npm --prefix web exec -- sh -c 'rm -rf dist'"
        container = "docker run --rm -v \"$PWD\":/app -w /app node:22 sh -c 'rm -rf dist && npm run build'"
        for command in (shell, f"echo start; {shell}; echo done", f"mkdir -p web && {shell}", f"[ -d web/dist ] && {shell}", f"if [ -d web/dist ]; then {shell}; fi", f"{shell} > log 2>&1",
                        f"cat a | head -5; {shell} | tail -5", "npm --prefix=web --silent exec -- sh -c 'rm -rf dist && vite build'", container, f"{container} 2>&1 | tail -5",
                        f"cd app && {container} 2>&1 | tail -5", container.replace("--rm", "--rm -it --name x -u 1000:1000 --network host -p 80:80")):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "allow")
        for part in ("npm run build", "npm ci", "make build", "./gradlew build", "go test ./...", "git status", "git -C ../other status", "git push ../other main", "git config --get user.name",
                     "docker build -t app .", "node -p 1", "npx ls", "npx -p ./evil ls", "bash -lc 'npm ci'", "find . -name x", "rg x src", "sort -u a", "rm -rf install", "/bin/ls", "eval ls",
                     "alias a=b", "x() { ls; }", "X=1", "CI=1 ls", "export CI=1", "V=$(pwd)", "ls *.json", "echo \"$X\"", "echo A=1", "echo script-shell=./x > web/.npmrc", shell):
            with self.subTest(part=part):
                self.assertEqual(self.bash(f"{part}; {shell}")[0], "deny")
        for command in (f"time {shell}", f"sudo {shell}", f"env CI=1 {shell}", f"find . -exec {shell} \\;", f"ls | xargs -I% {shell}", f"parallel {shell} ::: a b", f"for i in 1 2; do {shell}; done",
                        "npx -p x sh -c 'rm -rf dist'", "npm --prefix web -p x exec -- sh -c 'rm -rf dist'", container.replace("--rm", "--entrypoint ./x"), container.replace("--rm", "--name \"$X\"")):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_chdir_counts_as_cd_only_where_it_is_the_program(self):
        for command in ("chdir ~/.claude && mv claude-crew old", "builtin chdir ~/.claude && mv claude-crew old", "eval 'chdir ~/.claude'; mv claude-crew old", "chdir $X && cp x mode.json"):
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), "locked")
        for command in ("grep -rn chdir src && rm -rf dist", "rg 'chdir ' src; rm -rf dist", "python3 -c 'import os; os.chdir(\"x\")' && rm -rf dist", "git chdir; rm -rf dist"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "allow")

    def test_a_glob_in_such_a_container_is_judged_like_the_plain_command(self):
        inside = self.bash("docker run -v \"$PWD\":/app -w /app img sh -c 'rm -rf *'")[0]
        self.assertEqual(inside, self.bash("rm -rf *")[0])

    def test_yolo_still_denies_hard_limits(self):
        for command in ("rm -rf ~", "rm -rf /", "rm -rf .git", f"rm -rf {self.proj}"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_strict_and_ask_keep_the_floor(self):
        self.mode("ask")
        self.assertEqual(self.bash("rm -rf /tmp/x")[0], "ask")
        self.mode("strict")
        self.assertIn(self.bash("rm -rf /tmp/x")[0], ("ask", "deny"))


class KnownFolderTests(GuardFixture):
    """v0.4.9: after a `cd` into a folder that exists, a file called update.py or mode.json is claude-crew's only when the folder is."""

    def setUp(self):
        super().setUp()
        (self.proj / "app" / "sub").mkdir(parents=True)
        self.mode("yolo")  # makes the runtime folder
        for link, target in (("rt", self.cfg / "claude-crew"), ("app/rt", self.cfg / "claude-crew"), ("app/mode.json", self.cfg / "claude-crew" / "mode.json")):
            (self.proj / link).symlink_to(target)

    def test_a_generic_name_in_a_known_folder_is_an_ordinary_file(self):
        for command in ("git add update.py", "vim update.py", "npm run lint -- src/update.py", "npm run lint -- src/update.py 2>&1 | tail -5",
                        "gh pr create --title 'fix update.py' --body 'see permissions.json'", "git add update.py && cd ..", "cp x update.py", "cp x ../update.py",
                        "sed -n 'w update.py' f", "cd sub && echo x > update.py", "git add update.py && git commit -m \"$(cat <<'E'\nfix update.py\nE\n)\""):
            with self.subTest(command=command):
                self.assertNotEqual(self.classify(f"cd app && {command}"), "locked")

    def test_it_stays_locked_where_the_folder_is_claude_crews_or_not_known(self):
        app = self.proj / "app"
        for command in ("cd ~/.claude/claude-crew && cp x update.py", "cd ~/.claude && cp x claude-crew/mode.json", "cd app && cp x ~/.claude/claude-crew/mode.json",
                        # a link on the disk, for the folder, below it, and for the file itself; also in a script or the text of a runner
                        "cd rt && cp x update.py", "cd app/rt && cp x update.py", "cd app && cp x rt/update.py", "cd app && cp x sub/../rt/update.py", "cd app && cp x mode.json",
                        "cd app && sed -n 'w rt/update.py' f", "cd app && tmux new -d 'cp x rt/update.py'", "cd app && tmux new -d 'cp x ~/l/update.py'",
                        # the shell may stay in, or come from, another folder
                        "cd $X && git add update.py", "cd nodir && git add update.py", "cd - && git add update.py", "cd $X; cd app; cp x update.py", "CDPATH=$X; cd app; cp x update.py",
                        *(f"cd ~/.claude/claude-crew{between}cd {app}{after}; cp x update.py" for between, after in ((" || ", ""), ("; (", ")"), ("; false && ", ""), (" & ", ""))),
                        "cd app; C=cd; $C $X; cp x update.py", "cd app; $(echo cd) $X; cp x update.py", "cd app; eval \"cd $X\"; cp x update.py", "cd app; pushd $X; cp x update.py",
                        f"for i in 1 2; do cd {app}; cp x update.py; cd \"$Y\"; done", "f() { cd $X; }; cd app; f; cp x update.py",
                        "cd app; env -C \"$X\" cp x update.py", "cd app; npm --prefix \"$X\" exec -- cp x update.py", "cd app; sudo -D /x cp x update.py",
                        # the name is not known
                        "cd app && cp x $D/update.py", "cd app && cp x \"$(cat f)/update.py\"", "cd app && cp x */update.py",
                        # the command may put a link in the way
                        "ln -s \"$Y\" l; cd l && cp x update.py", "mv app b; ln -s \"$Y\" app; cd app && cp x update.py", "tar xf a.tar; cd app && cp x update.py",
                        "bash -c 'ln -sfn \"$Y\" app'; cd app && cp x update.py", "cd app; ln -s \"$Y\" l; cp x l/update.py",
                        "cd app; Z=$(ln -s \"$Y\" l); cp x l/update.py", "cd app; Z=$(l''n -s \"$Y\" l); cp x l/update.py", "cd app; Z=$(/bin/l[n] -s \"$Y\" l); cp x l/update.py", "cd app; /bin/l? -sfn \"$Y\" l; cp x l/update.py", "cd app; cp x l/update.py & /bin/l? -sfn \"$Y\" l",
                        "cd app; Z=$(ln -s \"$Y\" l) cp x l/update.py","$P \"$Y\" app; cd app; cp x update.py",
                        "{ sleep 1; cd app; cp x update.py; } & ln -sfn \"$Y\" app", "{ sleep 1; cd app; cp x update.py; } | ln -sfn z app"):
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), "locked")

    def test_it_stays_locked_when_the_session_started_in_claude_crews_folder(self):
        self.classify("ls")
        with mock.patch.object(guard, "_CWD", str(self.cfg / "claude-crew")):
            self.assertEqual(guard.classify_bash(f"cd {self.proj / 'app'}; cp x update.py"), "locked")


class LauncherFolderTests(GuardFixture):
    """v0.4.2: a launcher the guard does not model may run in another folder or root, and a cd the guard does not
    follow (eval, an assignment prefix, CDPATH) leaves the folder unknown: relative deletes after them are asked."""

    def setUp(self):
        super().setUp()
        (self.proj / "home").mkdir()
        (self.proj / "src").mkdir()

    def test_relative_deletes_behind_unmodelled_launchers_or_unfollowed_cd_ask(self):
        for command in ("chroot / rm -rf home", "systemd-run --working-directory=/ rm -rf home",
                        "nsenter --wd=/ rm -rf home", "bwrap --chdir / rm -rf home", "strace -f rm -rf src",
                        "eval cd / && rm -rf home", "eval 'cd /' ; rm -rf home", "CDPATH=/ cd home && rm -rf *",
                        "export CDPATH=/; cd home && rm -rf x", "X=1 cd / && rm -rf home",
                        'export CDP""ATH=/; cd home && rm -rf x', "export CDP\\ATH=/; cd home && rm -rf x",
                        "source ./env.sh; cd home && rm -rf x", ". ./env.sh; cd home && rm -rf x",
                        "set -a; cd home && rm -rf x", "readonly CD=1; cd home && rm -rf x",
                        "declare -x CDP''ATH=/; cd home && rm -rf x"):
            with self.subTest(command=command):
                self.assertIn(self.bash(command)[0], ("ask", "deny"))

    def test_absolute_protected_targets_behind_launchers_stay_locked(self):
        for command in ("chroot / rm -rf /home", f"systemd-run rm -rf {self.home}", "strace rm -rf /"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_include_secrets_is_user_only(self):
        for command in ("ccrew cleanup --trash --apply --include-secrets", "ccrew cleanup --trash --include-secrets"):
            with self.subTest(command=command):
                self.assertEqual(self.classify(command), "locked")
        self.assertEqual(self.classify("ccrew cleanup --trash --apply"), "destroy")


if __name__ == "__main__":
    unittest.main()
