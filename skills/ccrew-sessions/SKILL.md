---
name: ccrew-sessions
description: Move or delete Claude Code sessions between project folders with a backup and restore. Use when the user wants sessions listed in another folder, or old sessions removed. Stops a live session first; never the one running the command.
---

# ccrew sessions

## Rules
- No runtime (neither `ccrew` on PATH nor a `sessions.py` listed under CLI; a plugin-only load has none): say so and point to the Install section of the claude-crew `README.md` (one prompt that runs `SETUP.md`). Do not emulate the tool by hand.
- Folders are required input: a source folder, and for a move a target folder. Never guess or default them (not the working directory, not "the other project"); ask.
- Session ids come only from `list` output. Never invent, shorten, or pattern-match an id.
- Always run the command with `--dry-run` first and show the plan. Apply only after the user answers an explicit yes to that plan. A request to move or delete is not that yes.
- A live session (open in another terminal or running in the background) is stopped by the tool before the change: SIGTERM, then SIGKILL after 5 s, with its child processes. The dry run lists it as `stop`; name it in the confirmation. Unsaved work in that session ends with it. A live session whose process cannot be verified (macOS, Windows, an old record) is refused (exit 3): ask the user to close it.
- The session running the command is never stopped (exit 3; skipped with `--all`). To move it, the user runs the built-in `/cd <path>` in it.
- Never edit files under the config directory by hand and never run `rm`; the tool writes a backup first and moves deleted files to `<config>/trash/`. With the delete mode permanent (`ccrew delete`), the tool itself removes a delete's files, its trash batch, and its backup once it succeeded; a move keeps its backup until every moved file is verified, then removes it. There is then no restore command to report.
- Never touch `~/.claude.json`.
- After applying, report the backup path and the restore command exactly as the tool printed them.
- Prefer `ccrew sessions …` when `ccrew` is on PATH; it is the same tool. Delete for good (`--purge`: no backup, no trash) only when the user asked for exactly that.
- crew-guard treats a move as change and a delete as destroy: strict mode blocks them and ask mode asks. When the guard blocks the apply step, do not work around it: show the user the exact command and ask them to run it themselves with `!` at the start of their message.

## CLI
Use the first path that exists: `.claude/claude-crew/sessions.py` (project install), then `<config>/claude-crew/sessions.py` (global install; `<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`).

| Purpose | Command |
|---|---|
| List sessions of a folder | `python3 <cli> list --dir <folder>` (add `--json` to parse) |
| Move chosen sessions | `python3 <cli> move <id> [<id> ...] --from <folder> --to <folder> [--dry-run]` |
| Move all movable sessions | `python3 <cli> move --all --from <folder> --to <folder> [--dry-run]` |
| Move when a subfolder moved elsewhere | add `--map <old subfolder>=<new folder>` per extra folder (longest prefix wins) |
| Delete sessions | `python3 <cli> delete <id> [<id> ...] --from <folder> [--dry-run]` |
| Undo from a backup | `python3 <cli> restore <backup.tar.gz> [--dry-run]` |

Exit codes: 0 ok, 2 usage, 3 refused (the session running the command, a live session that did not stop or cannot be verified, files already present in the target), 4 not found, 5 I/O error (rolled back).

## Procedure
1. **Parse the request.** Examples: "move sessions a,b from X to Y", "move all sessions from X to Y", "delete session z in X". Extract the action, source folder, target folder (move only), and session ids. Expand `~` and relative paths to absolute paths.
2. **Ask for what is missing**, in one AskUserQuestion call where possible:
   - Missing source or target folder: ask for the path (options: folders the user named earlier in the conversation, plus "Other"). Never pick one yourself.
   - Missing session ids: run `list --dir <source>` and ask a multi-select question. Give up to 4 options per question, most recent first: label = id prefix and title; description = last activity and first prompt. "Other" lets the user type ids or ask for older sessions; with more than 4 sessions, ask again for the next 4 until the user is done.
3. **Check the target** for a move: it must be an existing folder different from the source. If not, say so and ask again.
   **Check where the session worked** (read-only): `grep -o '"cwd":"[^"]*"' <config>/projects/<encoded source>/<id>.jsonl | sort | uniq -c`. When the source is a parent folder (for example `~/Developer/personal`) and the work sits in a subfolder that moves too, add `--map <source>/<sub>=<its new folder>` for each such subfolder; otherwise its paths become `<target>/<sub>/...`.
4. **Dry run.** Run the command with `--dry-run` and show the plan: sessions, live sessions to stop, files moved or trashed, how many lines are rewritten, skipped or refused sessions. If the exit code is not 0, report the message and stop.
5. **Confirm.** Ask a yes/no question that names the action, the sessions, the folders, and any live session that will be stopped. With the delete mode permanent, say that a delete cannot be undone (no trash, no backup kept). Anything but an explicit yes ends the procedure with no change.
6. **Apply.** Run the same command without `--dry-run`. On exit 5 the tool has already rolled back; report that and the error.
7. **Report.** State what changed, then give the backup path and the restore command, or relay the tool's note that none was kept (delete mode permanent). For a move, add: open the target folder and resume there (`claude --resume`). Relay every `Note:` line: a background session must get `/cd <target>` once after it is resumed, because Claude Code's daemon keeps its old folder. For the session running the command, add: use `/cd <path>` in it.
8. **Re-run is safe.** Repeating a finished move or delete prints "already ..." and changes nothing.

## What the tool changes
| Item | Move | Delete |
|---|---|---|
| Transcript and session directory (subagents, tool results, title) | moved to the target project | moved to trash |
| Project path inside transcripts and subagent files | rewritten (exact path prefix only) | n/a |
| `history.jsonl` lines of the session | `project` rewritten | lines dropped |
| `jobs/<id>/state.json` | `cwd` and `linkScanPath` rewritten | moved to trash |
| `memory/.pending-context-update` | path rewritten | lines dropped |
| `file-history`, `session-env`, `tasks`, `security` entries of the session | left in place (keyed by id) | moved to trash |
| Project `memory/` folder | never moved | never touched |

With the delete mode permanent, "moved to trash" reads "removed for good", and the backup is removed once the operation succeeded (a move's once every moved file is verified).

## Quality checklist
- [ ] Source (and target for a move) came from the user, not from a guess.
- [ ] Every id came from `list` output.
- [ ] A dry-run plan was shown and an explicit yes was received before the real run.
- [ ] The backup path and restore command were reported, or, in delete mode permanent, that none was kept.
- [ ] Live sessions to stop were named in the confirmation; the session running the command was not touched, and `/cd` was mentioned for it.

## Pitfalls
- Treating "move my sessions" as permission to choose the folders or to skip the dry run.
- Passing the id of the session running the command: it is refused; the fix is `/cd` in it, not a retry.
- Stopping a live session without saying so: the dry run shows `stop` lines; carry them into the confirmation.
- Expecting `restore` to keep edits made after the backup: it puts the backed-up files back and moves anything the operation created to the trash.
