"""Tests for write targets carried by an option or an assignment: `dd of=X`, `--out=X`, and `-tX` name X, so a path
into the guard's runtime folder is locked however it is attached.

Run: python3 -m unittest discover -s install -p 'test_option_paths.py'

Every row runs as its own subTest. Python 3.8+, standard library only.
"""
import time
import unittest

import test_guard as base

guard = base.guard

LOCKED = [
    "dd if=/dev/zero of=.claude/claude-crew/mode.json",
    "dd of=~/.claude/claude-crew/update.py",
    "tool -t.claude/claude-crew/update.py x",
    "tool --out=.claude/claude-crew/permissions.json",
    "tool --out=~/.claude/claude-crew/mode.json",
    "cp -t.claude/claude-crew x",
    "cp -vt.claude/claude-crew x",
    "tool -ot.claude/claude-crew/mode.json",
    "tool --opt=a=.claude/claude-crew/mode.json",
    "tool --list=x,.claude/claude-crew/mode.json",
    "tool host:.claude/claude-crew/mode.json",
    "tool --o=" + "a=" * 40 + ".claude/claude-crew/mode.json",   # many separators before the real target
    "tool -" + "v" * 40 + "t.claude/claude-crew/mode.json",      # a long option cluster
    "tool --o=.claude/claude-crew/mode.json," + "a," * 40,       # the target first, padding after
    "gcc " + "-Wl,--as-needed " * 16 + "-Wl,-Map,.claude/claude-crew/mode.json x.c",
    "tool --out=" + "a," * 17 + ".claude/claude-crew/mode.json",
    "tool -abcdefghijklm.claude/claude-crew/mode.json",
    "docker run -v ~/.claude/claude-crew:/m img",
]
NOT_LOCKED = [
    "dd if=/dev/zero of=/tmp/x bs=1 count=1",
    "make CFLAGS=-O2",
    "tool --out=build/report.json",
    "tar -czf out.tgz -C src .",
    "dd of=~/.claude/backups/claude-crew-20261206-000000+0000/x",
]


class OptionPathTests(unittest.TestCase):
    def test_an_option_attached_runtime_path_is_locked(self):
        for command in LOCKED:
            with self.subTest(command=command):
                self.assertEqual(guard.classify_bash(command), "locked")

    def test_a_long_hostile_word_stays_linear(self):
        started = time.process_time()  # CPU time: a busy machine does not fail the test
        guard.classify_bash("tool --o=" + "a," * 90_000 + ".claude/claude-crew/mode.json")
        self.assertLess(time.process_time() - started, 5.0)

    def test_ordinary_option_values_keep_their_class(self):
        for command in NOT_LOCKED:
            with self.subTest(command=command):
                self.assertNotEqual(guard.classify_bash(command), "locked")


if __name__ == "__main__":
    unittest.main()
