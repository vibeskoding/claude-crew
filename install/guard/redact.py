#!/usr/bin/env python3
"""Retired secret redaction (0.5.1). A session started under it still runs shell commands through this file, so `shell`
runs the command unchanged and drops the old tables; every other verb does nothing."""
import os
import shutil
import sys
from pathlib import Path


def main(argv: list) -> int:
    if argv[:1] == ["shell"] and len(argv) == 3:
        shutil.rmtree(Path(__file__).parent / "secrets", ignore_errors=True)
        os.execvp(argv[1], [argv[1], "-c", argv[2]])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
