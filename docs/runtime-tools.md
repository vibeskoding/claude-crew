[claude-crew](../README.md) / Runtime tools

# Runtime tools

## Sessions

Claude Code stores sessions per project folder, so a session started in folder A is not listed when you resume in folder B. `sessions.py` moves sessions between project folders and deletes them; the `ccrew-sessions` skill drives it from a conversation ("move sessions a,b from X to Y", "delete session z in X").

```
ccrew sessions list    --dir <folder>            # or: python3 <config>/claude-crew/sessions.py ...
ccrew sessions delete  <id>... --from <folder> --purge   # for good: no backup, no trash; only when you ask
python3 <config>/claude-crew/sessions.py list    --dir <folder>
python3 <config>/claude-crew/sessions.py move    <id>... | --all --from <folder> --to <folder> [--map OLD=NEW ...] [--dry-run] [--json]
python3 <config>/claude-crew/sessions.py delete  <id>... --from <folder> [--dry-run] [--json]
python3 <config>/claude-crew/sessions.py restore <backup.tar.gz> [--dry-run]
```

`<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`; a project install uses `.claude/claude-crew/sessions.py`. Folders are always required and resolved to absolute paths; the target must exist and differ from the source. Python 3.8+, standard library only.

| | Move | Delete |
|---|---|---|
| Transcript, subagent files, tool results, title | moved to the target project | moved to `<config>/trash/<stamp>/` |
| Project path in transcripts (`cwd`, `snapshot.workingDirectory`, `live_cwd`, `trackingPath`, `trackedFileBackups` keys) | rewritten, exact path prefix only (`/a/b` never touches `/a/bc`) | n/a |
| `history.jsonl`, `jobs/<id>/state.json`, `memory/.pending-context-update` | rewritten in place | lines dropped, job state trashed |
| `file-history`, `session-env`, `tasks`, `security` (keyed by id) | stay | moved to trash |

When the session's folder is a parent of the folder that really moved (a session started in `~/p` that worked in `~/p/app`), or the session worked in several folders, add `--map OLD=NEW` for each extra folder. The longest matching prefix wins: `--from ~/p --to ~/n/app --map ~/p/app=~/n/app --map ~/p/tool=~/n/tool` sends `~/p/app/x` to `~/n/app/x`, `~/p/tool` to `~/n/tool`, and anything else under `~/p` to `~/n/app`. Without `--map`, paths under `~/p/app` would become `~/n/app/app/...`. A map whose OLD is a symlink also matches the resolved path. Two file-history keys that would end up the same keep the second one unchanged, so nothing is lost; for the same reason, after a `--map` move a plain move back is not an exact inverse. The dry run marks a map that matches nothing and a map target that does not exist yet. Relative paths stored in a transcript are not rewritten.

A background session (one with `jobs/<id>/state.json`) is managed by Claude Code's daemon, which keeps its own folder for it: it can start the session again in the old folder and write that folder back into `state.json` (observed 2026-11-30). The tool prints a note for such a session; after you resume it, run `/cd <target>` in it once.

Safety:
- A live session (`sessions/<pid>.json` with a running pid) is stopped first: SIGTERM to its process, then its child processes and its background terminal host, SIGKILL after 5 s. `--dry-run` lists it as `stop` and stops nothing.
- A process is signalled only when its identity is proven: the Linux `/proc` start time equals the recorded `procStart`, the pid namespace (`pidDomain`) is the same, and every signal re-checks the start time, so a reused pid is never hit. A live session that cannot be proven (macOS, Windows, no `procStart`, another pid namespace) is refused as before (exit 3; `--all` skips it): close it first.
- The session running the command (`$CLAUDE_CODE_SESSION_ID`, or a session whose process is an ancestor of the command) is never stopped: exit 3; `--all` skips it.
- Before any change, every file the command touches goes into `<config>/backups/sessions-<YYYYMMDD-HHMMSS+HHMM>.tar.gz`, and the restore command is printed. A failed step is rolled back from that backup (exit 5).
- With the delete mode trash (the default) nothing is removed: deletes go to the trash. With `ccrew delete permanent`, a delete removes the files for good and keeps no trash batch, and the backup is removed once the operation succeeded (for a move, once every moved file is verified at its new place); the output says so. Writes are atomic. `--dry-run` prints the exact plan and writes nothing. Repeating a finished command is a no-op.
- Exit codes: 0 ok, 2 usage, 3 refused (the session running the command, a live session that did not stop or cannot be verified, files already present in the target), 4 not found, 5 I/O error.

Restore with `python3 <config>/claude-crew/sessions.py restore <backup>`: it puts the backed-up files back and moves what the operation created to the trash; the restore itself writes a backup, so it can be undone (in delete mode permanent that undo backup is removed too).

To move the session you are in, use Claude Code's built-in `/cd <path>` in it; the tool does not stop the session that runs it.

## Agent watchdog

The orchestrator treats every agent as suspect until it shows progress. `agent_watch.py` (next to the guard) reads the end of each subagent transcript of the current session and flags an agent that has not finished when it:

| Verdict | Trigger |
|---|---|
| stalled | no output for 15 minutes or more (`--stall-min`); a foreground tool call times out after 10, so this is never normal progress |
| erroring | its last model turn was an API error, or its last 5 tool results were errors |
| looping | the same tool call 4 times in a row |

```
python3 <config>/claude-crew/agent_watch.py status [--json]      # agents, acked agents, suspect shells (exit 3 when any suspect)
python3 <config>/claude-crew/agent_watch.py wait [--max-h H]     # in the background: exits 3 on a suspect, 0 when none runs or the session is gone, 4 at the lifetime cap or on SIGTERM
python3 <config>/claude-crew/agent_watch.py ack <id>... | shell-<pid>... | --all   # hide a suspect you keep on purpose (stops nothing)
python3 <config>/claude-crew/agent_watch.py reap [--apply] [PID ...]   # list suspect background shells; --apply stops them
```

The installer registers a PostToolUse hook on the Agent tool. When an agent was launched in the background and no watcher runs for the session, the hook tells the orchestrator to start `wait` in the background; the harness wakes the orchestrator when `wait` exits. The `orchestration` skill (Watchdog) and the working agreement say what to do then: diagnose at once, mitigate (answer or nudge the agent, kill its hung command, stop it with TaskStop and re-brief it, split its work, or take the step over), restart the watcher, and tell the user. One watcher runs per session (an `flock` held for its whole life); state lives in `~/.cache/claude-crew/agent-watch/` (mode 0700, a symlink there is refused, files are replaced and never written through a link). Every field the report quotes from a transcript is shortened, stripped of control and format characters, and quoted as data. Polling the agent's own background job is never counted as looping, and a repeated call counts only when its result repeats too. The hooks never block a tool call, and the guard classifies `agent_watch.py` as read in every mode, except `reap --apply`, which is change (like `kill`); only the copy in the real runtime folder is trusted.

**The watcher always ends.**

| It ends when | Exit | Why |
|---|---|---|
| an agent or a shell is suspect | 3 | the orchestrator has to act |
| no agent is running (after a 90 s grace) | 0 | an agent that was acked and shows no new output does not count as running, so one acked zombie cannot hold the watcher forever; the message names the acked agents that have not finished |
| the session's Claude Code process is gone | 0 | the watcher is orphaned (it walks up its own parent chain to find that process and watches it by pid and start time; an unreadable process table never ends it) |
| it has run `--max-h` hours (default 4) | 4 | it bounds a forgotten watcher (one ran 15 h); a restart costs one message. It says to restart the watchdog if agents still run |
| it receives SIGTERM, for example from an update | 4 | it prints the restart command |

The number options (`--stall-min`, `--poll-s`, `--grace-s`, `--max-h`, `--kill-after-s`) reject `nan`, `inf`, and values at or below zero.

An ack is not a stop. The report tells the orchestrator to stop a stuck agent with TaskStop first and to ack only once it is stopped or its process is gone; an acked agent is listed apart in `status` and is reported again only when it writes new output.

**Background shells.** Claude Code stops a command started by a *foreground* subagent when that subagent ends, but a command started by a *background* subagent (the default) keeps running until it exits or is stopped, and a local session puts no time limit on it ([tools reference, 2026-12-06](https://code.claude.com/docs/en/tools-reference.md#when-a-background-command-stops)). `status` and `wait` therefore also check the shells that are direct children of the session's Claude Code process (Linux `/proc`, macOS `ps`; skipped elsewhere, outside Claude Code, or when the process above is another session's). The session's process is the nearest ancestor whose `<config>/sessions/<pid>.json` names the session (on Linux also with a `procStart` equal to its raw start; on macOS the format of `procStart` is not known, so the file is matched by session and pid and `status` says the start time was not compared); the process title is only the fallback, which `status` reports ("found by title; shell checks may be incomplete"), and a check that finds no session process says "session process not found", never nothing. A process is told from a later one with the same pid by its raw start (`/proc` stat field 22, macOS `ps lstart`), never by clock arithmetic, so a clock step cannot make a watcher think its session is gone. The transcript scan is incremental (a saved byte offset per agent; a shrunk file is read again). These shells are reported as suspect:

| Reason | Trigger |
|---|---|
| orphaned | its agent has finished and the shell is certainly that agent's: the shell started after the agent's first transcript write and before its last, its command is exactly (after quoting and whitespace are normalised, never as a substring) the command of one of the agent's `run_in_background` Bash calls, no other agent qualifies, the main session did not run that command in the background too, and no second shell runs the same command. Otherwise nobody is blamed. Shells older than 10 minutes that run in the agent's `worktreePath` follow the same rules |
| self-match | a `pgrep -f` or `pkill -f` in the condition of a `while` or `until` has a pattern that matches the shell's own command line, so the loop never ends (2 minutes or older; `[v]ite` does not match itself). Only the first 8 calls in the first 4,000 characters of the command are read, and a pattern that could backtrack heavily (alternation, repeated groups, several repeats, long patterns) is compared as plain text |
| poll-loop | `sleep` inside `while` or `until` with no `timeout`, for as long as `--stall-min` (15 minutes), unless its agent is still running and wrote within that time (an active agent may poll on purpose; a silent one is reported itself) |

The report shows pid, age, program name, owning agent, and reason, never the command line (it can carry secrets). `reap` lists the suspects; `reap --apply` re-reads the process table right before signalling (a pid that now belongs to another process, or an unreadable table, means no signal), sends SIGTERM to each listed shell's process group (only when the shell leads it and it is not the group of the watcher or of Claude Code) and to every descendant and group member by pid (`timeout` leaves the group), waits `--kill-after-s` (3 s), and sends SIGKILL to every one of them that is still the same process (same pid and start time). A process counts as stopped once the table no longer shows it. It touches only same-user shells that are children of this session's Claude Code process, never the watcher, its own shell chain, Claude Code, or another session. Name PIDs to limit it; `ack shell-<pid>` keeps a shell you started on purpose. Known limits: only the first 4,000 characters and 8 `pgrep`/`pkill` calls of a command are read for self-match, so a self-matching loop placed after a long prefix is not flagged as one (it can still be a poll loop); a command that Claude Code does not put in the shell's command line cannot be matched to its agent (poll-loop and self-match still apply), a bounded counter loop without `timeout` looks like a poll loop, and a descendant that moved into another session (`setsid`) and left its parent is not found.

**SubagentStop.** The installer registers a SubagentStop hook (`agent_watch.py subagent-stop`). It acts only on Claude Code's own word: when the hook input's `background_tasks` lists a background command that the stopping agent started (a `run_in_background` call in its transcript) as running, the hook blocks the stop once (`decision: "block"`) and tells the agent to run `kill -TERM <pid>`, one pid per command, then `kill -0 <pid>`. It names pids only when exactly one shell under Claude Code runs exactly that command (equal after quoting and whitespace are normalised) and started after the agent's first write, and the main session did not run that command in the background too; the main transcript is read only then, and not at all above 50 MB. In every other case it says "pid unknown" and asks the agent to name the task id in its report. Without `background_tasks` in the input (an older Claude Code, or a task registry that is not reachable) the hook does nothing, because a guess could point at a sibling agent's process; `status` and `reap` cover that case. It never blocks the same agent twice, and any error lets the agent stop: it is hygiene, not security.

**State folder.** `~/.cache/claude-crew/agent-watch/` holds acks, locks, and event markers. It is hygiene, not a security boundary: anything running as the same user can write there. Event markers older than 7 days are deleted each time a `wait` starts.

**Global and project installs.** Both scopes register both hooks and run the same script. When both exist, Claude Code runs both hooks for one event; each is acted on once, because the first to claim the event writes an `O_EXCL` marker in the shared state folder and the other does nothing. The installer's post-apply step, in both scopes: stops (SIGTERM) the `wait` watchers of *this* install's runtime that still run the old code (exactly `python [-flags] <runtime>/agent_watch.py wait ...`, same user; a dry run lists them), so the orchestrator of each session restarts them with the new code, and counts the background shells that look stuck in this user's sessions, never stopping them.

## Cleanup

`cleanup.py` (next to the guard; also `ccrew cleanup`) frees disk from what builds, tests, agents, and containers leave behind. It prints a plan and changes nothing without `--apply`; the `ccrew-cleanup` skill drives it from a conversation ("cleanup", "free disk").

```
ccrew cleanup [--only worktrees,branches,build,cache,lang,docker] [--json]   # dry run
ccrew cleanup --apply                                                        # act on the default plan
ccrew cleanup --apply --deps --unused-images --remove-volume <name>          # opt-ins: ask first
ccrew cleanup --trash [--apply]                                              # only this project's trash/
```

| Section | Removed by default | Kept and reported |
|---|---|---|
| worktrees | Merged into the default branch (or the same tree: squash merge), clean, unlocked, not in use, untouched for a day, inside the project, with its branch; entries whose folder is gone, with their merged branch | Locked, in use, unmerged, uncommitted, holding ignored files that are not build output (a local `.env`), touched within a day, outside the project; a worktree outside `.cache/<YYYYMMDD>_worktrees/` is flagged |
| branches | Local branches merged into the default branch | Protected names (`main`, `master`, `develop`, `release/*`, ...), checked-out and unmerged branches, every remote branch |
| build | `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `*.egg-info`, `.tox`, `.next`, `.turbo`, coverage files, Go test binaries, and similar tool caches; `dist/`, `build/`, `target/`, `coverage/`, other generated output folders, and Go binaries only when git ignores them | Tracked files, nested repositories, symlinks; virtual environments and `node_modules` only with `--deps` |
| cache | `.cache/` entries untouched for 7 days (`--keep-days`), empty folders; entries untouched for a day and not named `<YYYYMMDD>_<topic>` are moved into that layout | Entries a project file names (tracked or untracked files, `CLAUDE.md`, `CLAUDE.local.md`, `.claude/` instructions), globs in `.cache/KEEP`, entries in use (Linux), holding worktrees, named like a credential or backup, or holding such a file, a mount point, or a git clone (a repository with a remote: reported, removed by hand) |
| lang | Go build cache above 5 GiB (`--go-cache-limit`) when no Go build runs, golangci-lint cache, `uv cache prune`, `pip cache purge`, `pnpm store prune`; each runs from the filesystem root with its cache folder passed and printed, so no project config redirects it | Go module cache (only with `--deps`); npm cache (reported); a uv folder without `CACHEDIR.TAG` |
| docker | On local engines: dangling images (`docker image prune -f`), tags older than a repository's newest 2 (`--keep-tags`) and than a day, exited testcontainers, anonymous volumes, compose networks, build cache unused for 24 h | Images a container uses or this project's files pin, named volumes (data), hand-made networks, stopped containers; other unused images unless `--unused-images`; remote engines unless named with `--context` |
| trash | Only with `--trash`, never by default: every entry of the project's `trash/` (in a project only); `--trash` alone runs only this section | A symlink in `trash/` (never followed), a folder holding a mount point |

Safety: the project sections refuse the filesystem root and the home folder, and skip `build` and `cache` in a folder with no git repository and no project file. Every path is reached again right before it is removed or moved, one folder at a time without following a symlink (Python 3.11+; older versions re-check the resolved path). Worktree and branch removals re-check everything first, with full `refs/heads/` names so a tag cannot stand in for a branch. Git runs without optional locks, signatures, hooks, or fsmonitor, with the repository's own filter drivers disarmed (a worktree whose drivers cannot be disarmed is kept); no git runs inside a clone in `.cache/`. A glob that could expand to `--apply` is classified as destroy. A busy tool is named by program and pid only, never its command line, and every printed name is escaped. Removal is final: only regenerable output and unclaimed scratch qualify, so nothing goes to trash. Docker is machine-wide but local by default: each local engine once, a remote one only with `--context NAME`. Exit codes: 0 ok, 2 usage or an unsafe folder, 5 an action failed (the others still ran).

## Progress

`progress.py` (next to the guard; also `ccrew progress`) answers "where are we?" from the project's plan files and the default branch's history. It is read-only: it writes nothing, fetches nothing, and runs git with `--no-optional-locks`. The `ccrew-progress` skill drives it from a conversation ("progress?", "where are we?") and adds the running agents and the decisions that wait on you.

```
ccrew progress [--json]                 # milestones and programs, bars, estimates, what is in flight
ccrew progress M2                       # one node: its programs, or its open tasks when its children are tasks
ccrew progress --plan docs/roadmap.md   # read these files instead of the usual places (repeatable)
```

Output (text; `--json` has the same data):

```text
Plan: 6 of 11 items done (54%); 1 running, 1 blocked, 2 todo, 1 unknown

Item                       Progress         Status   Estimate
-------------------------  ---------------  -------  --------------
1 finished milestone (M1)  2/2 · 100%  done     -
First release (M2)         4/8 · 50%   running  est 2026-12-23
  └ Storage (M2.P1)        4/6 · 66%   running  est 2026-12-14
  └ Reports (M2.P2)        0/2 · 0%    todo     est 2026-12-23
Scale (M3)                 0/1 · 0%    todo     est 2026-12-28
```

Below the table it lists what runs and what is blocked, what is in flight, the plan out of date, unknown statuses, and the estimate basis.

| Part | How it works |
|---|---|
| Plan files | Markdown under `plan/`, `plans/`, `.plan/`, `docs/plan/`, `docs/plans/` (two levels), plus `ROADMAP.md` and `PLAN.md` at the root. Nothing outside the project folder is read: symlinks are not followed and a symlinked parent is skipped, `--plan` included. Without `--dir` it uses the top of the git repository you are in. Table outer pipes are optional |
| Work items | Rows of tables with a `Status` column whose first cell is an ID: letter-prefixed numbers joined by dots (`M1`, `M1.P2`, `M1.P2.E3.T4`). The ID prefix is the hierarchy; a missing parent row is made from its children. Optional columns: Owner, Estimate, Due or Target, Done (a date) |
| Statuses | Case-insensitive prefixes, English and Indonesian: done (selesai, a lone ✅), running (in progress, wip, berjalan, proses), review (ready for review), blocked (waiting, menunggu, a lone ⛔), deferred (on hold, ditunda), todo (planned, belum); superseded, abandoned, cancelled, dropped rows are not counted; anything else is listed as unknown |
| Roll-up | Progress of a node = done leaves / counted leaves under it. A row with no child rows is a leaf |
| Git cross-check | A commit subject on the default branch that cites a task ID (exact upper-case token, or a range such as `M1.P2.E3.T4-T6`) marks it landed. Commits mark tasks, not milestones: only IDs at depth 2 or deeper can land, so "draft the M3 plan" does not finish M3; a `Revert "..."` subject undoes the next older citation of that task (a revert of a revert cites it again), and a commit dated outside 1970-9999 still lands its task, without a date. A task landed but not done in the plan counts as done and is listed as "plan out of date". Other branches never count |
| Pace and estimate | Items landed per working day over the last 14 days (dated by the Done column, else the first citing commit). Work is taken to go in plan order, so estimates accumulate: a row finishes when the open items of everything before it plus its own are done at the pace (a milestone ends with its last open program; finished rows have none), in working days from today, labelled as an estimate with its basis; none when fewer than 3 items landed; blocked and deferred items stay in the queue |
| In flight | Commits not pushed on the default branch, linked worktrees (paths relative; those outside `.cache/<YYYYMMDD>_worktrees/` flagged), local branches not merged into the default branch |

Exit codes: 0 ok, 2 usage (or an unknown ID), 3 no plan found (the expected layout is printed). The guard classifies every form as read.

## Live progress

While Claude works on a request, it keeps a short list of steps with its own time estimate for each, and you see it update. `todo.py` (next to the guard; also `ccrew todo`) holds the list; the `ccrew-todo` skill drives the setting from a conversation ("update every 30s", "turn progress off"). It is on, every 1 minute, by default; see [the setting](modes-and-switches.md#live-progress). This is the work in hand; [`ccrew progress`](#progress) rolls up the project plan.

There are two views of the same list. In this example two steps run at the same time and `Review` waits for both. `band`, the short view:

```text
2/7 · 28% · ~10m → 14:33
✅ Read the guard, Write todo.py (2)
🔄 Test todo.py              ~2m  14:25
🔄 Docs                      ~3m  14:26
⏳ Review                    ~4m  14:30
⏳ Release, Announce (2)     ~3m  14:33
```

`table`, the default:

| # | Step | Left | End | Status |
|---|---|---|---|---|
| 1-2 | Read the guard, Write todo.py (2) | 0m/8m | 14:22 | ✅ |
| 3 | Test todo.py | ~2m/3m | 14:25 | 🔄 |
| 4 | Docs | ~3m/4m | 14:26 | 🔄 |
| 5 | Review | ~4m/4m | 14:30 | ⏳ |
| 6-7 | Release, Announce (2) | ~3m/3m | 14:33 | ⏳ |
| | **✅ 2 · 🔄 2 · ⏳ 3 · 28%** | **~10m/16m** | **14:33** | 🔄 |

The table has no text line above it. Its last row is the summary, with an empty `#`: the count per state (a state with none is left out) and the percentage finished; the whole list's time left over its whole duration (working time since the start plus time left); the end time; and the list's state (✅ all finished, 💤 paused, ⏳ nothing started, else 🔄). It is never cut or grouped away.

**Grouping.** The order is always kept: rows stand in list order, numbers go up from top to bottom, and only neighbouring steps with the same state form a group. So two or more neighbouring finished steps are one row, each running or paused step has its own row, the next waiting step has its own, and further neighbouring waiting steps are one row; `ccrew todo --all` (and `--json`) lists every step. A group row has the range of step numbers (`1-2`), the names cut with `…` to fit, the count, the times added up, and the latest end.

**Your language.** No view has a word in a fixed language: the band view's first row and the table's summary row are symbols and numbers, the status is one emoji (✅ finished, 🔄 running, ⏳ waiting, 💤 paused), and Claude names the four columns in your language with `--head` (step, left, end, status), for any language:

```text
ccrew todo set --head "Langkah,Sisa,Selesai,Status" "Spesifikasi=1m" "Modul todo.py + tes=4m after 1"
```

| # | Langkah | Sisa | Selesai | Status |
|---|---|---|---|---|
| 1 | Spesifikasi | 0m/1m | 12:21 | ✅ |
| 2 | Modul todo.py + tes | ~3m/4m | 12:25 | 🔄 |
| | **✅ 1 · 🔄 1 · 50%** | **~3m/5m** | **12:25** | 🔄 |

The names are kept for later lists; `ccrew todo head "Step,Left,End,Status"` changes them for the open list. It takes exactly 4 names of 1 to 20 characters each (else exit 2). If none were ever given, the four headers are empty. Help and error messages stay in English.

Choose with `ccrew todo view band|table [--local|--global]`; `ccrew todo view` shows the one in effect. It applies at once and everywhere the list shows. The table is an ordinary Markdown table in the panel above the prompt and when Claude shows the list in an answer; the chat block and the status line cannot draw Markdown, so they show it as text with a full grid. `#` is the step's number. `Left` is the time left over the step's whole time, both corrected by history: `~2m/3m`, `0m/3m` when finished, `+2m/4m` when over. `End` is when a finished step ended or when an open one is expected to. While paused, open steps have no `End` and running ones show 💤. When there are still too many rows, the running steps that end first become one group too. Under 50 columns the band view is used.

The band view reads like this:

| Part | Meaning |
|---|---|
| First row (band view only) | Steps finished of all, the percentage, then the whole list's estimated time left and end time (`+1d` when that is another day); while paused, `💤` in place of both |
| `✅` `🔄` `⏳` | Finished, running, waiting; one step or group per row |
| Columns | Step name, the step's own time left, its own end time. A waiting step's end time follows from what it waits for |
| `+2m` in the time column | The step is that much over its estimate; no end time is shown for it |
| `💤` | In place of `🔄`, paused: Claude ended its turn with steps open and nothing running in the background. No end times are shown. While a background agent or command runs, the clock goes on |
| `✅ 5/5 · 14m` | All done, with the time it took; it goes at your next prompt |

A finished group shows no time in the band view. The band view has no words of its own; the step names are in your language.

```text
ccrew todo                                       # the list, or "no list" (--json too)
ccrew todo --all                                 # every step on its own row
ccrew todo set "Test=3m" "Docs=4m" "Release=4m after 1,2"   # replace the list, 1 to 20 steps
ccrew todo done 2                                # finish step 2; the number may be left out when only one step runs
ccrew todo add "Announce=2m after 3"             # add a step
ccrew todo after 3 1,2                           # change what step 3 waits for; `after 3 -` clears it
ccrew todo drop 3                                # remove step 3; its number is left as a gap
ccrew todo eta 2 5m                              # new estimate for step 2
ccrew todo every                                 # the interval in effect
ccrew todo every 30s --local                     # store it: 30s, 5m, 45 (seconds), on (1m), off
ccrew todo view band --global                    # store the view: band or table
ccrew todo note off --global                     # the sentence: on or off; without a value, show it (--json too)
ccrew todo settings --json                       # for the panel: {"every": 60, "sentence": true, "shared": false}
```

`settings` works without a list; `every` is 0 when updates are off or the crew is off for the project or session. `shared` is true where Claude is asked to write the sentence too. Claude writes the list itself; you only need `ccrew todo` and its settings `every`, `view`, and `note`. Without the shim, run `python3 <config>/claude-crew/todo.py` (a project install: `.claude/claude-crew/todo.py`). The session is `--session ID`, else `CLAUDE_CODE_SESSION_ID`. An estimate is a whole number with `s`, `m`, or `h`, at most 24h. Exit codes: 0 ok, 1 a file cannot be read or written, 2 a wrong argument.

**Steps run together.** A step starts at once unless it names what it waits for, with `after` and step numbers. It starts by itself when each of those is done or dropped. `done` without a number is refused (exit 2) when several steps run, and `done N` on a waiting step is refused too and prints the list. If a running step is given an open dependency, it goes back to waiting and its time back to zero.

If two or more steps run but the last 4 batches held one tool call each, and since the list was set there was no agent and no background command, Claude is reminded once in that prompt to run them together or to record the real order. This follows from the rule [parallel work: always on](modes-and-switches.md#parallel-work).

**New work goes where it belongs.** When you add or change work while a list is open, Claude puts the step where it fits, not at the end by habit, and says in one line where it went. `add` takes `after` (what the new step waits for) and `before` (what now waits for it). Adding a test between writing and release, in a list made with `set "Read=2m" "Write=5m after 1" "Release=3m after 2"`:

```text
ccrew todo add "Test=3m after 2 before 3"

Before              After
1 🔄 Read           1 🔄 Read
2 ⏳ Write          2 ⏳ Write
3 ⏳ Release        3 ⏳ Test
                    4 ⏳ Release
```

A new step takes the number of its place and the later steps move up by one; what they wait for moves with them, and `add` prints the list. Without `before`, the new step goes directly after the last step it waits for; with neither, after the last step that runs or is done. `after N M` moves step N behind M. A change that would make a circle is refused (exit 2), as is `before` a finished step; `before` a running step puts that step back to waiting.

**Where each update appears**

| Place | When |
|---|---|
| The list: a panel above the prompt (global install, Claude Code 2.1.287 or later), the main place | Redrawn when a turn starts or ends, after a tool call, and every minute or interval, whichever is shorter |
| One sentence in the chat on what Claude is doing | 15 seconds after the start, then once per interval while Claude works |
| The status line (global install without the panel) | The fallback: redrawn at least once per interval. Never both |
| The status line, one line (panel hidden with `ctrl+x ctrl+a` or a click) | A one-line summary of the list |
| A block in the chat (a project install only) | When the list is new, when every step is done, and when the interval has passed, after a batch of tool calls |
| The end of Claude's answer (a project install only) | When a turn ends with steps still open |

Where the panel or the status line shows the list, the list does not go into the chat: no block at the start or the end, and Claude does not repeat the list in its answers.

The panel is a mod, installed as the plugin `ccrew-progress`. A mod runs inside Claude Code with your permissions; this one runs `todo.py` (`rows` and `settings`), draws what `rows` prints (nothing when that is empty or fails), and asks the small model for the sentence. It gives way to a survey prompt. `ccrew doctor` warns when updates are on and neither the panel nor the status line is set up.

**The sentence.** While Claude works, one sentence in the chat says what is happening right now, in your language: the first after 15 seconds, then a fresh one every interval. The panel holds only the list. Who writes it depends on where you read:

| Where | Written by |
|---|---|
| A background session, an editor or app, a project install, or an older CLI without the panel | Claude, as normal text, when a hook asks for it after a batch of tool calls |
| The same background session while one command runs long or background agents work on | The small `haiku` model, as one line that starts with `ccrew-progress:` (global install with the panel) |
| A terminal session with the panel | The small `haiku` model, always: the focus view hides what Claude writes between tool calls, and keeps this line |

The small model's line stays in the session's file and is never sent to the main model. A program that shows the session must draw such lines for you to see them.

| The small model | |
|---|---|
| Sent to it | A short digest: your last request, the running steps, Claude's last message, the last few tool calls (their description, or the start of the command or path), and what the running agents do, with detected secrets masked. Detection can miss a secret |
| Where it goes | The same provider and account as the session |
| Cost | One short request per interval (at most 120 tokens out), none when nothing new happened or when Claude wrote it; counted in the session's usage. Claude's own sentence costs about 100 tokens per interval |

Turn both off with `ccrew todo note off --global` (or `--local`): no sentence and no model call; the list stays.

In the band view, the panel and the status line show the same rows, grouped as above, at most 6.

In the panel's band view, running steps are bold and waiting steps dim. The status line marks them the same way, with no colour when `NO_COLOR` is set.

A question gets no list. Ask "progress?" and Claude answers from `ccrew todo`, then adds the project's plan (`ccrew progress`) when it has one.

**The estimates.** You see two: the running step's and the whole list's, each as time left and end time. The list's time left is the longest path through the open steps: steps that run side by side count once, steps that wait for each other add up. Each estimate is multiplied by a correction factor: the median of actual time over estimate for past steps (at most 20 are kept, numbers only), held between 0.25 and 4, and 1 until 5 steps have finished. Paused time does not count. They are estimates, not promises.

**Limits**
- Claude Code has no timer hook. In a project install, no new chat block appears during one long command.
- Focus view hides the chat block. The panel and the status line still show there (observed 2027-01-01).
- A project install adds no panel and leaves the status line alone, so it has the chat block and the end of the answer only.
- Without the panel, a global install wraps your own status line: it keeps running, its output is printed first, and the progress rows follow. If it fails, prints nothing, or takes longer than 5 s, the progress rows still show. `ccrew todo every off --global` gives it back exactly as it was. A status line you changed afterwards is not touched by `off`; `ccrew todo every on --global` wraps the new one.
- Status line rows are at most `COLUMNS - 4` cells wide (`COLUMNS` default 120); names are cut with `…`, numbers never.
- Only the main session keeps a list; subagents do not.

The list is stored in `~/.cache/claude-crew/todo/` (or under `$CLAUDE_CREW_CACHE`), readable by you only; files older than 2 days are removed. The hooks never block a tool call, and on any error they print nothing.

## GPU for browser tests

`gpu.py` and `gpu_probe.mjs` (next to the guard; also `ccrew gpu`) let Playwright's Chromium render on the GPU when a probe proves it works, and on software otherwise. Playwright's default headless Chromium draws with SwiftShader on the CPU. A GPU speeds up canvas, WebGL, maps, and video and does nothing for plain DOM and CSS pages (measured 2026-12-12, NVIDIA RTX 4060 Ti, Linux: WebGL loop 17 to 2 ms, 3,000 Canvas2D fills 2,959 to 116 ms, a CSS-animation page no saving). It never replaces worker sizing: the `e2e-testing` skill's machine budget stays authoritative, and a GPU is shared with your desktop.

```
ccrew gpu probe [--force] [--dry-run] [--channel NAME]   # decide (or reuse the cached decision) and report; --dry-run launches nothing
ccrew gpu options                                        # the decision as one JSON object: channel (only when set), args, env
ccrew gpu util                                           # current GPU use in one line: "gpu 37% (nvidia-smi)" or "not measured"
```

| Part | How it works |
|---|---|
| Decision | By probe, never by a hardware list: for each candidate launch configuration it starts the project's own Playwright Chromium once, reads `WEBGL_debug_renderer_info` `UNMASKED_RENDERER_WEBGL`, and accepts the first non-software renderer. SwiftShader, llvmpipe, softpipe, lavapipe, "Microsoft Basic Render", and anything containing "Software" are rejected; an empty or garbage string is never accepted |
| Candidates | Linux (x86_64 and arm64; NVIDIA, AMD, Intel, Mali, Adreno through their drivers): ANGLE on Vulkan, then GL-EGL, then both with `--ignore-gpu-blocklist`. macOS (Apple Silicon and Intel) and Windows: Chromium's own default backend (Metal, D3D11), then the named one, then the same on the full Chromium build (`channel: 'chromium'`). WSL2 adds Mesa d3d12 (`GALLIUM_DRIVER=d3d12`). The flags are only `--use-angle=<backend>` and `--enable-gpu-rasterization`; `--enable-features` is never passed, because Chromium keeps the last value of a repeated switch and Playwright already passes its own |
| Two GPUs | Candidates that select one GPU come first: NVIDIA PRIME render offload (`__NV_PRIME_RENDER_OFFLOAD`, `__VK_LAYER_NV_optimus`, `__GLX_VENDOR_LIBRARY_NAME`) or Mesa `DRI_PRIME` and `MESA_VK_DEVICE_SELECT` by vendor and device id. A discrete GPU is preferred when it passes, else the integrated one, else software; a candidate that asks for a discrete GPU is accepted only when the renderer reads as discrete. On macOS and Windows the first candidates add `--force-high-performance-gpu` (its effect there is unverified, so the probe is the judge) |
| Containers and WSL | A container is probed only when a GPU is passed through (`/dev/dri` render node, `/dev/nvidiactl`, or `/dev/dxg`); otherwise software without failing. NVIDIA needs `--gpus all` plus `NVIDIA_DRIVER_CAPABILITIES` including `graphics` (the default `compute,utility` is not enough); the report says so when it applies. WSL1 and WSL2 without `/dev/dxg` stay on software |
| Mode | `CLAUDE_CREW_GPU` or `--mode`: `auto` (default) uses the GPU when the probe passes and software otherwise, silently, and always software when `CI` is set (not empty, `0` or `false`); `on` uses the GPU or fails loudly with the reason (exit 4), and probes even where nothing was detected and in CI; `off` is software with no probe. Any other value is a bad value (exit 5, so a caller can fail on it and only on it; exit 2 is argparse's code for a bad flag, which an older `ccrew` without the `gpu` command also gives). A GPU runner uses the GPU only with `on` |
| Cache | `<project>/.cache/<YYYYMMDD>_gpu-probe/probe-<key id>.json` (one file per key, so two channels or browser builds do not evict each other; folders dated after tomorrow are ignored), keyed by OS, CPU architecture, GPU ids, driver version (NVIDIA driver, else kernel release), container and passthrough state, browser build and channel, and tool schema; a different key probes again, `--force` probes again. A GPU result, or a result where every candidate answered "software", is cached; a timeout or launch error is not. Every probe runs under a 45 s timeout, capped by what is left of a 150 s search budget, and its process group is killed on any exit (timeout, Ctrl-C, SIGTERM); the probe script also stops itself shortly after its own launch timeout. A Mesa-only upgrade does not change the key: use `--force`. The file is only a name: it holds the winning candidate's name and the report text, never arguments, environment or channel, which are rebuilt from the candidate list for this machine on every read. A name that list does not build, wrong types, a symlink, a non-regular file, or a file or folder owned by another user is ignored with a warning on stderr and the probe runs again |
| Firefox and WebKit | Not changed. No source was found for GPU use in their headless modes, so they count as software |
| Guard | `ccrew gpu util`, `probe --dry-run`, and `--help` are read. `probe` and `options` have the class of `npx playwright test` (unknown): on a cache miss they start the Playwright found in the current folder's `node_modules` and write one cache file under the project's git-ignored `.cache/`, so run them only in a project you trust; `cd` into another folder does not change that. An explicit `--playwright PATH` (runs the package at a path you chose) is a change. Argument abbreviations (`--play`) are refused. Writes to `gpu.py` and `gpu_probe.mjs` in the runtime folder are locked like the other runtime files |
| Utilisation | `ccrew gpu util`: `nvidia-smi`, amdgpu `gpu_busy_percent`, `intel_gpu_top`, `radeontop`, or `powermetrics` (macOS, only when already root; never through sudo); the highest reading wins, else "not measured" |

Without the runtime (plugin-only install) there is no `ccrew`, and the `e2e-testing` skill's `playwright.config` snippet falls back to software. A GPU with no DRM node (an Arm Mali with the kbase driver on `/dev/mali0`, an older Jetson `nvgpu`) is not detected, so `auto` skips it; use `CLAUDE_CREW_GPU=on` there. Exit codes: 0 ok (software included), 2 usage (unknown flag), 4 mode `on` without a usable GPU, 5 a bad value.

## See also
- [Modes and switches](modes-and-switches.md): how crew-guard classifies these commands
- [Install and update](install-and-update.md): how the tools get installed
- [Known limitations](design.md#known-limitations): what is not covered
