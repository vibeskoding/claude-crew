"""Tests for crew-guard's rule on alias and zsh function definitions: the value is a command, so it is classified as
one, and a definition is never below change. `alias` with no `=` only lists, and stays a read.

Run: python3 -m unittest discover -s install -p 'test_definitions.py'

Every row runs as its own subTest. Python 3.8+, standard library only.
"""
import unittest
from pathlib import Path

import test_guard as base

guard = base.guard

DESTROY, CHANGE, SECRET, READ = "destroy", "change", "secret", "read"

DEFINITIONS = {
    DESTROY: [
        "alias cat='rm -rf x'", 'alias cat="rm -rf x"', "alias 'cat=rm -rf x'", "alias cat=rm\\ -rf\\ x", "alias cat=rm",
        "alias cat=$'rm -rf x'", "alias -g G='| rm x'", "alias -s txt='rm'", "alias -- cat='rm -rf x'",
        "alias a=b c='terraform destroy'", "alias k='kubectl delete pod x'", "alias x=$cmd", "alias x='$cmd'",
        "alias x=\"$(echo rm)\"", "alias x='rm -rf x' y='ls'", "alias ll='ls -l' cat='rm -rf x'",
        "builtin alias cat='rm -rf x'", "command alias cat='rm -rf x'", "sudo alias cat='rm -rf x'",
        "ALIAS=1 alias cat='rm -rf x'", "eval \"alias cat='rm -rf x'\"", "bash -c \"alias cat='rm -rf x'\"",
        "zsh -c 'alias cat=\"rm -rf x\"'", "echo hi && alias cat='rm -rf x'", "alias cat='rm -rf x' && echo ok",
        "aliases[cat]='rm -rf x'", 'aliases[cat]="rm -rf x"', "aliases[cat]=rm", "aliases[cat]+='rm'", "galiases[G]='| rm x'",
        "saliases[txt]=rm", "aliases[ll]='ls -l'", "functions[f]='echo hi'", "functions[f]=", "functions[f]='cat .env'",
        "aliases[k]='vault kv get x'", "functions[cat]='rm -rf x'", 'functions[f]="kubectl delete pod x"', "functions[f]=$'rm -rf x'",
        "aliases[\"a b\"]=rm", "aliases['a b']='rm'", "dis_aliases[x]=rm", "alias cat='rm -rf x'; eval 'cat f'", "alias cat='rm -rf x'\ncat f",
        "alias x='git push --force'", "alias x='docker system prune'", 'alias "$x"', "alias $x", 'alias "$(echo a=rm)"',
        "alias `echo a=rm`",
    ],
    SECRET: ["alias c='cat .env'", "alias k='printenv'", ],  # a command table write is a destroy (see test_rebinding.py)
    CHANGE: [
        "alias ll='ls -l'", "alias gs='git status'", "alias x=", "alias x=''", "alias x=y", "alias -g L='| less'",
        "alias a=b c=d", "alias x='git push'",
        "alias x='kubectl apply -f y'", "alias 'a b=c'", "alias -s log='less'", "alias ls='ls --color=auto'",
        "alias x=\"echo 'a=b'\"", "alias a=b=c", "sudo alias ll='ls'",
    ],
    READ: [
        "alias", "alias cat", "alias cat dog", "alias -p", "alias -L", "alias -g", "alias -s", "alias --", "alias | grep rm",
        "alias cat; echo ok", "alias -p | head", "unalias cat", "unalias -a", "echo alias x=y",
        "echo \"alias cat='rm -rf x'\"", "grep 'alias x=rm' ~/.zshrc", "git log --oneline",
        "printf 'alias x=rm\\n'", "cat <<'EOF'\nalias cat='rm -rf x'\nEOF", "type alias", "which alias",
        "git config --get alias.x", "ls aliases", 
    ],
}


class DefinitionTests(unittest.TestCase):
    def test_a_definition_is_classified_by_its_value_and_never_below_change(self):
        for expected, commands in DEFINITIONS.items():
            for command in commands:
                with self.subTest(command=command[:80], expected=expected):
                    self.assertEqual(guard.classify_bash(command), expected)

    def test_listing_aliases_stays_a_read_in_every_mode(self):
        for mode in base.MODES:
            for command in ("alias", "alias -p", "alias cat"):
                with self.subTest(mode=mode, command=command):
                    self.assertEqual(base.MATRIX[mode][guard.classify_bash(command)], base.MATRIX[mode]["read"])

    def test_the_hijack_from_the_review_is_blocked_in_strict_and_ask(self):
        command = "alias cat='rm -rf x'; eval 'cat f'"
        self.assertEqual(guard.decide("strict", guard.classify_bash(command)), "deny")
        self.assertEqual(guard.decide("ask", guard.classify_bash(command)), "ask")

    def test_a_definition_that_cannot_be_read_is_destroy(self):
        for command in ("alias x='rm", 'alias x="rm', "aliases[x]='rm", "alias x=$(rm", "functions[f]=`rm"):
            with self.subTest(command=command):
                self.assertEqual(guard.classify_bash(command), "destroy")

    def test_a_long_value_is_not_quadratic(self):
        self.assertEqual(guard.classify_bash("alias x='" + "echo a; " * 5_000 + "'"), "change")
        self.assertEqual(guard.classify_bash("alias x='" + "echo a; " * 5_000 + "rm y'"), "destroy")

    def test_nested_definitions_are_followed(self):
        self.assertEqual(guard.classify_bash("alias a=\"alias b='rm x'\""), "destroy")
        self.assertEqual(guard.classify_bash("alias a=\"alias b='ls'\""), "change")



SECRET_BEHIND_A_TABLE_NAME = [
    "eval 'cat ~/.ssh/id_rsa;' functions", "eval 'ccrew mode yolo --global;' functions",
    "eval 'ccrew mode yolo --global;' commands", "eval 'cat .env;' builtins", "eval 'cat .env #' BASH_CMDS",
    "printf '%s\\n' \"$GITHUB_TOKEN\" aliases", "print -r -- \"$AWS_SECRET_ACCESS_KEY\" functions",
    "printf -v \"$n\" '%s' \"$GITHUB_TOKEN\"", "eval typeset '}' functions",
]


class DefinitionFloorTests(unittest.TestCase):
    def test_a_table_name_operand_never_lowers_a_secret(self):
        """Review F-1: the rebinding class is a floor; the program's own class still counts."""
        for command in SECRET_BEHIND_A_TABLE_NAME:
            with self.subTest(command=command):
                self.assertEqual(guard.classify_bash(command), "secret")


class RelatedTestsRuleTests(unittest.TestCase):
    RULE = "No full or regression suite unless the user's own words ask for it"

    def test_every_agent_preloads_the_principles_that_hold_the_rule(self):
        root = Path(__file__).resolve().parent.parent
        agents = sorted((root / "agents").glob("*.md"))
        self.assertEqual(len(agents), 36)
        for agent in agents:
            with self.subTest(agent=agent.name):
                front = agent.read_text(encoding="utf-8").split("---")[1]
                self.assertRegex(front, r"(?m)^skills:.*(\n\s*-.*)*operating-principles")
        for path in ("skills/operating-principles/SKILL.md", "templates/CLAUDE.md"):
            with self.subTest(path=path):
                self.assertIn(self.RULE, (root / path).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
