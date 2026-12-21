"""Rules agent definitions must carry, checked as text.

Run: cd install && python3 -m unittest test_agent_rules

Python 3.8+, standard library only.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Every role that gives security GO or NO-GO verdicts, and the shared verdict table they follow.
VERDICT_SOURCES = ("agents/appsec-engineer.md", "agents/security-architect.md", "agents/cloud-security-engineer.md",
                   "skills/security-architecture-review/severity-scale.md")
PARTS = (re.compile(r"remov|weaken", re.I), re.compile(r"existing security control|existing control|security control", re.I),
         re.compile("NO-GO"), re.compile("severity label"))


def has_rule(text: str) -> bool:
    """One sentence or table row that names a removed or weakened control, NO-GO, and the severity label."""
    return any(all(p.search(s) for p in PARTS) for s in re.split(r"(?<=\.)\s+|\n", text))


class SecurityVerdictTests(unittest.TestCase):
    def test_a_weakened_control_is_no_go_whatever_its_severity_label(self):
        """The effort eval (2026-12-22) saw "GO, no Critical/High" on a commit that removed a traversal check."""
        for rel in VERDICT_SOURCES:
            with self.subTest(file=rel):
                self.assertTrue(has_rule((ROOT / rel).read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
