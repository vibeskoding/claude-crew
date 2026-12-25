"""Tests for crew-guard's rule on a verb hidden behind `--` or an option.

`ccrew -- mode yolo --global` used to be unknown while `ccrew mode yolo --global` is secret, so a `--` before the verb
dodged the mode-loosening check. Now a `--` before the first positional word gives the catalog entry's worst class
(for every program with subcommand rules), and claude-crew's own tools do the same for a leading option that no
verb-less rule (`--help`) accepts. `ccrew mode` itself reads `--` and a leading option too.

Run: python3 -m unittest discover -s install -p 'test_hidden_verb.py'

Every row runs as its own subTest. Python 3.8+, standard library only.
"""
import unittest
import unittest.mock

import test_guard as base

guard = base.guard

HIDDEN_VERB = {
    "secret": [
        "ccrew -- mode yolo --global", "ccrew -- mode yolo", "ccrew -- mode ask", "ccrew -- mode yolo --local",
        "ccrew --foo mode yolo", "ccrew --foo mode yolo --global", "ccrew -x -- mode yolo", "ccrew --local mode yolo",
        "ccrew -- mode --global yolo", "ccrew.py -- mode yolo --global", "python3 ccrew.py -- mode yolo",
        "echo x | xargs ccrew -- mode yolo", "ccrew -- mode $m", "ccrew -- mode \"$m\" --global",
        "python3 install.py -- --permissions yolo", "python3 install.py --permissions yolo",
        "ccrew -- mode yolo; ccrew mode strict", "ccrew -- mode strict; ccrew -- mode yolo",
        "sudo ccrew -- mode yolo", "env ccrew -- mode yolo", "nohup ccrew --foo mode yolo",
    ],
    # the ccrew entry's worst class is locked (`ccrew decide approve`), so a hidden verb is locked
    "locked": [
        "ccrew --help -- mode yolo", "ccrew -- status", "ccrew --foo status", "ccrew -x x", "ccrew -- sessions delete x", "ccrew -- cleanup --apply",
        "ccrew -- update", "ccrew --foo", "ccrew -- --help", "ccrew -- -h", "ccrew -- version",
    ],
    "read": [
        # tightening, listing, help: unchanged
        "ccrew mode", "ccrew mode strict", "ccrew -- mode strict", "ccrew --foo mode strict", "ccrew status", "ccrew doctor",
        "ccrew --help", "ccrew -h", "ccrew --version", "ccrew update --check", "ccrew sessions list", "ccrew cleanup",
        "ccrew progress", "ccrew -h mode yolo", "ccrew --version --foo",
        "echo ccrew -- mode yolo", "grep 'ccrew -- mode yolo' README.md",
    ],
}

# `--` before the verb of a program with subcommand rules: the entry's worst class. The commands with a verb in front
# of `--`, which every program uses (`git log -- path`, `kubectl exec pod -- ls`), keep their old class.
HIDDEN_BY_DASHES_WORST = {
    "git -- status": "secret", "git -- push": "secret", "kubectl -- get pods": "secret", "kubectl -- delete pod x": "secret",
    "docker -- ps": "secret", "docker -- run x": "secret", "terraform -- plan": "secret", "aws -- s3 ls": "secret",
    "gcloud -- compute instances list": "secret", "vault -- kv get x": "secret", "helm -- list": "destroy",
    "gsutil -- ls": "destroy", "systemctl -- status x": "destroy", "http -- x": "destroy", "npm -- test": "secret",
    "cargo -- build": "destroy", "uv -- run x": "change", "service -- x status": "change",
    "git -- status; git status": "secret",
}
UNCHANGED = {
    "git log -- README.md": "read", "git status -- f": "read", "git diff -- a b": "read", "git checkout -- f": "unknown",
    "git commit -m x -- f": "unknown", "kubectl exec pod -- ls": "change", "kubectl get pods -- x": "unknown",
    "kubectl logs pod -- x": "unknown", "docker run img -- x": "unknown", "docker exec c -- ls": "unknown",
    "npm test -- --watch": "unknown", "npm run build -- --x": "unknown", "rm -- f": "destroy", "ls -- -x": "read",
    "cat -- f": "read", "gh pr list -- x": "read", "terraform plan -- x": "read", "helm list -- x": "read",
    "aws s3 ls -- x": "read", "ccrew mode -- yolo": "secret", "ccrew cleanup --apply": "destroy",
    "kubectl -n prod get pods": "read", "kubectl --context x get pods": "read", "git -C . status": "read",
    "git -c a=b status": "read", "docker -H x ps": "read", "aws --profile x s3 ls": "read",
    "gcloud --project x compute instances list": "read", "terraform -chdir=x plan": "read", "terraform --help": "read",
    "npm --help": "unknown", "npm --prefix x test": "unknown", "ccrew": "unknown", "agent_watch.py status": "unknown",
}


class HiddenVerbTests(unittest.TestCase):
    def check(self, table):
        for command, expected in table.items():
            with self.subTest(command=command[:80], expected=expected):
                self.assertEqual(guard.classify_bash(command), expected)

    def test_a_verb_behind_dashes_or_an_option_gets_the_worst_class_and_ccrew_mode_is_still_seen(self):
        for expected, commands in HIDDEN_VERB.items():
            for command in commands:
                with self.subTest(command=command[:80], expected=expected):
                    self.assertEqual(guard.classify_bash(command), expected)

    def test_dashes_before_the_verb_give_the_entrys_worst_class(self):
        self.check(HIDDEN_BY_DASHES_WORST)

    def test_everything_with_a_verb_before_the_dashes_is_unchanged(self):
        self.check(UNCHANGED)

    def test_the_loosening_check_is_relative_to_the_current_mode(self):
        for mode, current_expected in (("strict", "secret"), ("ask", "secret"), ("yolo", "read")):
            with self.subTest(mode=mode), unittest.mock.patch.object(guard, "_CURRENT_MODE", mode):
                self.assertEqual(guard.classify_bash("ccrew -- mode yolo --global"), current_expected)
                self.assertEqual(guard.classify_bash("ccrew --foo mode yolo"), current_expected)
        with unittest.mock.patch.object(guard, "_CURRENT_MODE", "ask"):
            self.assertEqual(guard.classify_bash("ccrew -- mode ask"), "read")
            self.assertEqual(guard.classify_bash("ccrew -- mode strict"), "read")
            self.assertEqual(guard.classify_bash("ccrew -- mode yolo"), "secret")

    def test_agent_watch_dashes_and_options_give_change_once_it_has_a_change_rule(self):
        exact = guard.catalog()[0]
        entry = dict(exact["agent_watch.py"])
        entry.pop("worst", None)
        entry["rules"] = entry["rules"] + [guard.Rule(["read", "reap"]), guard.Rule(["change", "reap", ["--apply", "--a*"]])]
        with unittest.mock.patch.dict(exact, {"agent_watch.py": entry}), \
                unittest.mock.patch.object(guard, "own_tool", return_value=True):
            self.check({
                "agent_watch.py -- reap --apply": "change", "agent_watch.py --foo reap --apply": "change",
                "agent_watch.py -x -- reap --apply": "change", "python3 agent_watch.py -- reap --apply": "change",
                "agent_watch.py -- status": "change", "agent_watch.py --foo": "change",
                "agent_watch.py reap --apply": "change", "agent_watch.py reap": "read", "agent_watch.py status": "read",
                "agent_watch.py --help": "read", "agent_watch.py -h": "read", "agent_watch.py reap --apply --help": "read",
            })

    def test_a_lookalike_tool_elsewhere_is_still_just_unknown(self):
        self.check({"./agent_watch.py -- reap --apply": "unknown", "/tmp/ccrew.py -- status": "unknown"})

    def test_the_worst_class_is_taken_from_the_entry_and_cached(self):
        entry = guard.lookup("ccrew")
        entry.pop("worst", None)
        self.assertEqual(guard.entry_worst(entry), "locked")
        self.assertEqual(entry["worst"], "locked")
        sql = {"rules": [guard.Rule(["sql", "x"]), guard.Rule(["change", "y"])], "unknown_verb": "read"}
        self.assertEqual(guard.entry_worst(sql), "change")  # a class that is not a severity does not break it

    def test_entries_without_subcommand_rules_are_not_affected(self):
        self.check({"rm -- -rf": "destroy", "ls -- x": "read", "cat -- x": "read", "curl -- x": "read"})

    def test_an_unreadable_command_is_at_least_destroy(self):
        # the raw sweep reads the first and the last without their quote, and finds the hidden verb
        for command, wanted in {"ccrew -- mode yolo 'x": "secret", "ccrew --foo mode $(": "destroy", "git -- 'x": "secret"}.items():
            with self.subTest(command=command):
                self.assertEqual(guard.classify_bash(command), wanted)


if __name__ == "__main__":
    unittest.main()
