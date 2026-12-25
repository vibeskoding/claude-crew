"""Tests for read programs whose flags start another program: ripgrep's --pre runs a command on every file it
searches, so it is a destroy; every other ripgrep use stays a read.

Run: python3 -m unittest discover -s install -p 'test_exec_flags.py'

Every row runs as its own subTest. Python 3.8+, standard library only.
"""
import time
import unittest

import test_guard as base

guard = base.guard

ROWS = {
    "destroy": ["rg --pre sh x f", "rg --pre=sh x f", "rg --pre-glob '*.gz' --pre zcat x", "rg -n --pre ./conv x .",
                "rg -e --pre x",
                "rg --hostname-bin=sh x", "rg --hostname-bin sh x", "rg --pr? x", "rg --hostname-b* x",
                "rg --pr*=sh x", "rg --hostname-b*=sh x",
                "rg --pre?sh x", "rg --pr[=]sh x", "rg --pre*sh x", "rg --pre=* x", "rg *=sh x"],  # the last one searches for "--pre"; refused on purpose (fail closed)
    "read": ["rg foo", "rg -n foo .", "rg -- foo", "rg -l x src", "rg --no-pre x", "rg foo | head", "rg -uu x .", "rg --pre-glob '*.gz' x", "rg -z x", "rg --hyperlink-format default x", "rg --pret* x", "rg 'foo*' src", "rg -g '*.yml' foo", "rg -e '-[0-9]+' x"],
}


# RIPGREP_CONFIG_PATH loads flags (including --pre) from a file: a risky assignment, never a read
CONFIG_PATH = ["RIPGREP_CONFIG_PATH=./x rg foo", "env RIPGREP_CONFIG_PATH=./x rg foo"]


# G-07: a risky variable set by a declaring builtin reaches the later commands of the call, like a prefix assignment
EXPORTS = {
    "unknown": ["export LD_PRELOAD=x; ls", "export PAGER='sh -c id'; man ls", "export RIPGREP_CONFIG_PATH=x; rg foo",
                "declare -x LD_PRELOAD=x; ls", "typeset -x LD_PRELOAD=x; ls", "typeset -gx DYLD_INSERT_LIBRARIES=x; ls",
                "readonly -x LD_PRELOAD=x; ls", "local -x LD_PRELOAD=x", "declare LD_PRELOAD=x; ls", "local IFS=,",
                "export A=1 LD_PRELOAD=x B=2; ls", "export -- LD_PRELOAD=x; ls", "export PATH=/tmp/x:$PATH; ls",
                "export NODE_OPTIONS=--require=/tmp/x.js; node app.js", "export PYTHONPATH=src; pytest -q",
                "export PATH=\"$PATH:/x\"", "export BASH_ENV=/tmp/x; bash x.sh", "builtin export LD_PRELOAD=x; ls",
                "set -a; LD_PRELOAD=x; ls", "LD_PRELOAD=x; ls", "export LD_PRELOAD=$X; ls",
                # an append counts like an assignment: never below unknown, never destroy for an everyday PATH append
                "export LD_PRELOAD+=x; ls", "declare -x PATH+=:/tmp/x; ls", "PATH+=:/opt/bin", "export PATH+=:/opt/bin",
                "LD_PRELOAD+=x ls",
                # ENV and BASH_ENV name a file, whatever program the name spells
                "export ENV=local; docker compose up -d", "declare -x ENV=local; npm start", "typeset -x ENV=local",
                "readonly ENV=local", "export ENV=env", "export ENV=set; make", "export ENV=export", "export ENV=rm",
                "export ENV=$1", "local ENV=\"$1\"", "local ENV=${1:-dev}", "local ENV=$1 REGION=$2", "declare -g ENV=\"$1\"",
                "export ENV=\"${1:?usage}\"", "readonly ENV=\"${1:-dev}\"", "export ENV=$(git rev-parse --abbrev-ref HEAD)",
                "export BASH_ENV=$(mktemp)", "export BASH_ENV=\"${BASH_ENV:-/etc/bashenv}\"", "export ENV=",
                # a program taken from an expansion or a substitution that is itself harmless
                "export EDITOR=${EDITOR:-vi}", "export EDITOR=\"${EDITOR:-${VISUAL:-vi}}\"", "export EDITOR=\"$1\"",
                "export VISUAL=$EDITOR", "export GIT_EDITOR=\"$EDITOR\"", "local EDITOR=\"${EDITOR:-vi}\"",
                "export EDITOR=$(which vim)", "export EDITOR=`which vim`", "declare -x EDITOR=\"$(which vim)\"",
                "export EDITOR=\"$(command -v nvim || command -v vim)\"", "export PAGER=\"$(command -v bat) -p\"",
                "export PAGER=\"${PAGER:-less}\"", "export GIT_PAGER=\"${GIT_PAGER:-cat}\"", "export BROWSER=$(command -v firefox)",
                "export GIT_SSH_COMMAND=\"$SSH_CMD\"", "export SSH_ASKPASS=\"$(command -v ksshaskpass)\"",
                "export PROMPT_COMMAND=\"history -a; $PROMPT_COMMAND\"", "export PROMPT_COMMAND=\"$PROMPT_COMMAND; history -a\"",
                "export PROMPT_COMMAND=\"${PROMPT_COMMAND:+$PROMPT_COMMAND; }history -a\"",
                # the prefix and the plain form are judged like the declaring one
                "ENV=local", "ENV=local docker compose up -d", "EDITOR=${EDITOR:-vi}", "EDITOR=${EDITOR:-vi} git commit",
                "export LD_PRELOAD"],  # the value came from somewhere else
    "locked": ["export PAGER='$P decide approve x'"],
    "secret": ["export PAGER='cat .env'"],
    "destroy": [
                # what a substitution runs still counts, also in a file name and inside single quotes
                "export EDITOR=$(rm -rf /tmp/x)", "export EDITOR=\"$(rm -rf /tmp/x)\"", "export EDITOR='$(rm -rf /tmp/x)'",
                "export ENV=$(rm -rf /tmp/x)", "export ENV='$(rm -rf /tmp/x)'", "export BASH_ENV='`rm -rf /tmp/x`'",
                "export BASH_ENV='$($X -rf /tmp/x)'",
                # an expansion excuses only its own program word
                "export PROMPT_COMMAND=\"$PROMPT_COMMAND; rm -rf /tmp/x\"", "export PAGER=\"sh -c '$X -rf /tmp/x'\"",
                "export EDITOR=$X; $X -rf /tmp/x",
"export GIT_SSH_COMMAND='rm -rf /tmp/x'; git fetch", "declare -x GIT_SSH_COMMAND='rm -rf /tmp/x'; git fetch",
                "export GIT_SSH_COMMAND=\"rm -rf /tmp/x\" && git fetch", "GIT_SSH_COMMAND='rm -rf /tmp/x' git fetch",
                "export GIT_SSH_COMMAND+='rm -rf /tmp/x'; git fetch", "GIT_SSH_COMMAND+='rm -rf /tmp/x' git fetch"],
    "read": ["export FOO=1; ls", "export FOO=1", "export A=1 B=2", "export -n X", "readonly X=1",
             "declare -r X=1", "typeset -i n=5", "local x", "export MY_LD_PRELOAD=x; ls", "export XPATH=1; ls",
             "export LANG=C.UTF-8; ls", "export EDITOR_THEME=dark; ls", "export FOO+=1; ls", "FOO+=1; ls"],
}


# G-02: read programs with a flag that runs a program or loads code the guard cannot see (literal and abbreviated flags,
# and globs that can spell them)
PROGRAM_FLAGS = {
    "unknown": ["man -P 'sh -c id' ls", "man --pager='sh -c id' ls", "man --pager 'sh -c id' ls", "man --pag=sh ls",
                "man -Psh ls", "man -aP sh ls", "man -H firefox ls", "man --html=firefox ls", "man -C /tmp/x.conf ls",
                "man -P cat ls", "man --pa?er=sh ls", "man -[P] sh ls",
                "sort --compress-program=sh f", "sort --compress-program sh f", "sort --compress=sh f", "sort --com=sh f",
                "sort --compress-progra? sh f", "sort -u --compress-program=gzip f",
                "awk -f prog.awk f", "awk --file=prog.awk f", "awk --fil prog.awk f", "gawk -f prog.awk f",
                "gawk -E prog.awk f", "gawk -i x.awk '{print}' f", "gawk '@include \"x.awk\"; {print}' f", "gawk -l ./ext.so 'BEGIN{}'",
                "gawk --load=./ext.so 'BEGIN{}'", "awk -f- f", "mawk -f prog.awk f",
                # every accepted abbreviation, down to the shortest
                "sort --co=sh f", "sort --o=/tmp/x f", "sort --ou /tmp/x f", "man --co=/tmp/x.conf ls", "man --ht=firefox ls",
                "gawk --e=prog.awk f", "gawk --ex prog.awk f", "gawk --in x.awk '{print}' f",
                "gawk --fil=prog.awk f", "gawk --lo=./ext.so 'BEGIN{}'",
                # the letter later in a short-option cluster, with its value attached
                "man -aP'sh -c id' ls", "man -aPsh ls", "man -aH'firefox' ls", "man -aC/tmp/x.conf ls", "awk -sf prog.awk f",
                "gawk -bE prog.awk f", "gawk -bl./ext.so 'BEGIN{}'", "awk -bf./prog.awk f",
                "gawk -W exec x", "gawk -Wexec x",
                # program text that loads code the guard cannot see
                "gawk -e '@load \"x\"' f", "gawk '@include \"x.awk\"' f", "gawk '@load \"readfile\"; {print}' f"],
    "destroy": ["gawk -e'BEGIN{system(\"id\")}'", "gawk --source='BEGIN{system(\"id\")}'", "gawk --so 'BEGIN{system(\"id\")}'",
                "gawk -e 'BEGIN{system(\"id\")}'", "gawk --sourc='{print > \"x\"}' f"],
    "read": ["man ls", "man 3 printf", "man -k sort", "man -f ls", "man --help", "sort f", "sort -u names.txt",
             "sort -n -k2 f", "sort -c f", "awk '{print $1}' f", "awk -F, '{print $2}' data.csv", "awk 'NR<5' f",
             "awk -F: -v OFS=, '{print $1}' /etc/passwd", "awk -vf=1 '{print}' f", "gawk -e '{print}' f", "info ls",
             "sort -t, -k2 f", "man -k x", "awk -F'\\t' '{print $2}' f", "awk -vFS=, '{print $1}' f",
             "man 5 crontab", "man -aw ls"],
}


class ExecFlagTests(unittest.TestCase):
    def test_a_flag_that_runs_a_program_or_hidden_code_is_not_a_read(self):
        for expected, commands in PROGRAM_FLAGS.items():
            for command in commands:
                with self.subTest(command=command, expected=expected):
                    self.assertEqual(guard.classify_bash(command), expected)

    def test_a_risky_variable_set_by_a_declaring_builtin_is_not_a_read(self):
        for expected, commands in EXPORTS.items():
            for command in commands:
                with self.subTest(command=command, expected=expected):
                    self.assertEqual(guard.classify_bash(command), expected)

    def test_declared_values_past_the_limit_are_a_destroy(self):
        count, size = guard.MAX_DECLARED_VALUES, guard.MAX_DECLARED_CHARS
        for command, expected in (
                ("export " + "PAGER=x " * count, "unknown"), ("export " + "PAGER=x " * (count + 1), "destroy"),
                ("export PAGER=x; " * count, "unknown"), ("export PAGER=x; " * (count + 1), "destroy"),
                ("export PAGER=" + "x" * size, "unknown"), ("export PAGER=" + "x" * (size + 1), "destroy"),
                ("export PAGER='" + "export PAGER=x;" * count + "'", "destroy"),  # nested values count too
                ("export " + "ENV=a " * (count + 1), "unknown"), ("export " + "FOO=1 " * (count + 1), "read"),
                ("PAGER=x " * (count + 1) + "ls", "destroy"),  # the prefix form too
                ("export PAGER=x", "unknown")):  # the count starts again with each command
            with self.subTest(command=command[:40], length=len(command)):
                self.assertEqual(guard.classify_bash(command), expected)

    def test_long_text_with_glob_characters_is_not_a_flag(self):
        text = "does this keep the old behaviour? yes, every row (see [1]) stays. " * 12
        for command, expected in ((f"git tag -a v1 -m '{text}'", "read"), (f"git tag -a v1 -m '[guard] {text}'", "read"),
                                  ("curl 'https://x.invalid/a?" + "k=v&" * 150 + "'", "read"),
                                  ("awk '{a[$1]++} " + "/x/ {print $1, a[$1]} " * 30 + "' f", "read"),
                                  ("man -" + "[P]" + " sh ls", "unknown"), ("man " + "*" * 600 + "P sh ls", "unknown"),
                                  ("man -[" + "xP" * 600 + "] sh ls", "unknown")):
            with self.subTest(command=command[:40]):
                self.assertEqual(guard.classify_bash(command), expected)

    def test_matches_only_longer_agrees_with_fnmatch(self):
        """The shortest text a glob can match, for the forms fnmatch reads in a special way."""
        for pattern, shortest in (("", 0), ("*", 0), ("***", 0), ("a*b", 2), ("?", 1), ("[ab]c", 2), ("[!ab]", 1), ("[]a]", 1),
                                  ("[!]a]", 1), ("[]", 2), ("[!]", 3), ("a[", 2), ("a[b[c", 5), ("[[]", 1), ("[a*?]*", 1),
                                  ("[a]" * 3, 3), ("é?", 2)):
            with self.subTest(pattern=pattern):
                self.assertFalse(guard.matches_only_longer(pattern, shortest))
                self.assertEqual(guard.matches_only_longer(pattern, shortest - 1), True)

    def test_long_inputs_stay_fast(self):
        """Quadratic before: `man -a[a[...` of 24 kB took 10 s, and 12,000 risky exports 2.6 s."""
        for command in ([f"{program} -" + "a[" * 50_000 + " f" for program in ("man", "awk", "sort", "curl")]
                        + ["export " + "PAGER=x " * 12_000, "export PAGER='" + "ls;" * 30_000 + "'"]):
            with self.subTest(command=command[:20]):
                start = time.process_time()
                guard.classify_bash(command)
                self.assertLess(time.process_time() - start, 5)  # measured under 0.7 s; the margin is for a loaded machine

    def test_ripgrep_config_path_is_not_a_read(self):
        for command in CONFIG_PATH:
            with self.subTest(command=command):
                self.assertNotEqual(guard.classify_bash(command), "read")

    def test_ripgrep_pre_runs_a_program(self):
        for expected, commands in ROWS.items():
            for command in commands:
                with self.subTest(command=command, expected=expected):
                    self.assertEqual(guard.classify_bash(command), expected)


if __name__ == "__main__":
    unittest.main()
