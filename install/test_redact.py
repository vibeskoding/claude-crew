"""A session started under 0.5.1 still runs commands through the retired script: they must run unchanged."""
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = str(Path(__file__).parent / "guard" / "redact.py")


def run(*argv):
    return subprocess.run([sys.executable, "-I", SCRIPT, *argv], capture_output=True, text=True, timeout=30)


class Retired(unittest.TestCase):
    def test_a_command_runs_unchanged_with_its_exit_status(self):
        done = run("shell", "sh", "echo password=hunter2hunter2; exit 3")
        self.assertEqual((done.returncode, done.stdout), (3, "password=hunter2hunter2\n"))

    def test_the_old_hooks_say_nothing(self):
        for verb in ("pre", "post", "prompt", "end"):
            done = run(verb)
            self.assertEqual((done.returncode, done.stdout), (0, ""), verb)


if __name__ == "__main__":
    unittest.main()
