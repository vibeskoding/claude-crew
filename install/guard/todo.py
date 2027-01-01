#!/usr/bin/env python3
"""todo: live progress of the current work: the steps, what is done, what is left, and when it ends.

    todo.py [show] [--all|--json]               the progress as chosen by `view`, every step, or JSON; or `no list`
    todo.py set [--head "a,b,c,d"] "text=3m" "text=5m after 1" ...
                                                replace the list (1..20 steps); every step without `after` starts
    todo.py done [N ...]                        finish the steps N, or the running one when exactly one runs
    todo.py add "text=3m after 2 before 4" ...  insert work where it belongs (both optional); prints the list
    todo.py drop N ...  |  eta N 5m             change the list; numbers go up along it, `drop` leaves a gap
    todo.py after N M[,M ...]  |  after N -     what step N waits for, or nothing; circles are refused
    todo.py head "step,left,end,status"         the table's column names in the user's language, also for later lists
    todo.py every [30s|1m|5m|45|on|off --local|--global]        show or set how often the progress is updated
    todo.py view [band|table --local|--global]                  show or set how the progress is drawn
    todo.py note [on|off --local|--global]                      show or set the sentence in the chat on what Claude does
    todo.py prompt | tick | stop               hooks UserPromptSubmit, PostToolBatch, Stop (JSON on stdin), always exit 0
    todo.py line                                the status line (JSON on stdin): the user's own one, then the progress
    todo.py rows [--session ID] [--json] [--max-rows N]         the progress for the band; nothing without a list
    todo.py settings [--session ID] [--json]                    the interval and the sentence switch for the band

`ccrew todo ...` runs the same. The verb is the first argument and matches exactly (crew-guard reads the same word);
`--session ID` (else CLAUDE_CODE_SESSION_ID) and the other options follow it.

State: <CLAUDE_CREW_CACHE or ~/.cache/claude-crew>/todo/<session>.json (folder 0700, file 0600, replaced atomically,
links refused, changed only under a lock, pruned after 2 days), history.json (at most 20 [estimate, actual] pairs), and
head.json (the column names given last).
The hooks never decide or block: on any error they print nothing and exit 0.

Exit codes: 0 ok, 1 a file cannot be read or written, 2 a wrong argument.

The code is in todo_core.py: Python compiles a script on every run but reuses a module's compiled copy, and each hook
is a new process. Standard library only; Python 3.8+.
"""
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:  # python -I leaves the script folder off sys.path
    sys.path.insert(0, HERE)

from todo_core import KEEP, band_present, format_interval, main, surface_sync, wrapped_statusline  # noqa: E402

__all__ = ["KEEP", "band_present", "format_interval", "main", "surface_sync", "wrapped_statusline"]

if __name__ == "__main__":
    sys.exit(main())
