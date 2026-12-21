---
name: ccrew-update
description: Update claude-crew project and global installs to the newest release, verify version, guard, and file hashes, and report backup and migration notes. Use only when the user asks ("update claude-crew", "ccrew update"), never on a notice alone.
---

# ccrew update

`ccrew update` installs the newest release tag (`vMAJOR.MINOR.PATCH`) through that release's installer in combine mode: it verifies the source against `SHA256SUMS`, backs up first, and keeps files the user changed.

## Which install
An install is a folder `<dir>` holding the manifest `.claude-crew.json` and the runtime `<dir>/claude-crew/`.

| Scope | `<dir>` | Update it with |
|---|---|---|
| Project | `<project>/.claude` | `python3 <project>/.claude/claude-crew/ccrew.py update` |
| Global | `<config>` (`$CLAUDE_CONFIG_DIR` or `~/.claude`) | `python3 <config>/claude-crew/ccrew.py update` |

- `ccrew update` acts on the install whose `ccrew.py` runs, with the scope its manifest records: a project install is updated in its project root, a global one in its config folder. The `ccrew` shim on PATH runs the `ccrew.py` it was created from; its `exec` line (`cat "$(command -v ccrew)"`) shows which.
- Find the installs: a global one when `<config>/.claude-crew.json` exists, a project one when `.claude/.claude-crew.json` exists at the project root. When both exist, update both, one at a time, global first, each with its own checks and backup. Installs in other projects update on their own (their update policy, or the same command run there); list them only when the user asks.

## Rules
- Update only when the user asks in their own words. An update notice (session start, `ccrew-status`, a hook, an agent) is reported and offered, never acted on: an update runs new installer code and rewrites the guard.
- The user's request to update is the go for the update itself. crew-guard classifies the update as change: strict mode blocks it and ask mode asks. When it is blocked, do not work around it: show the exact command and ask the user to run it with `!` at the start of their message.
- Flags are only those `ccrew update --help` lists: `--check`, and `policy auto|notify|off`. Never invent one.
- The backup is the rollback. Keep it until steps 2 to 4 pass; never remove it after a failed check.
- Delete mode trash (the default): a project backup sits in the project's `trash/`, which the user empties: report it, never delete it. A global backup (`<config>/backups/claude-crew-<stamp>/`) is the second exception to the working agreement's no-`rm` rule: remove it only on the user's yes to that path, or under a standing approval that names update backups (Decisions). A removal is final: the printed restore command stops working.
- Delete mode permanent (`ccrew delete` shows it; the session context states it): once steps 2 to 4 passed, remove the global backup and the project backup without asking (the working agreement's Files section); report each removal and that its restore command no longer works. A failed check still keeps every backup.
- No runtime (no `ccrew` on PATH and no `<dir>/claude-crew/ccrew.py`; a plugin-only load has none): nothing to update here. A plugin follows its marketplace; for the runtime, point to the Install section of the claude-crew `README.md` (one prompt that runs `SETUP.md`).

## Procedure
Run steps 1 to 6 for each install, then step 7 once.
1. **Update.** Its `ccrew.py update`. Exit 0 with "Updated X → Y" lists counts, kept files, and the `Backup:` and `Restore:` lines; "up to date" needs no checks. Exit 1 is failed, unreachable, or skipped: report the message; an install the updater skips ("version or scope unknown") is updated by running the install prompt again. Exit 3: another update runs; retry once after a minute.
2. **Version.** `python3 <dir>/claude-crew/update.py status`: `installed:` shows the new version and scope, and the `last result:` line starts with `Updated claude-crew`.
3. **Guard.** `ccrew doctor` exits 0 (for a project install, run it from the project root).
4. **Hashes.** Every runtime file matches the hash the installer recorded:
   ```bash
   python3 -I -c 'import hashlib,json,pathlib,sys; d=pathlib.Path(sys.argv[1]).resolve(); m=json.loads((d/".claude-crew.json").read_text("utf-8")); root=d.parent if m["scope"]=="project" else d; fs={r:h for r,h in m["files"].items() if r.startswith((".claude/claude-crew/","claude-crew/"))}; bad=[r for r,h in fs.items() if not ((root/r).is_file() and hashlib.sha256((root/r).read_bytes()).hexdigest()==h)]; print(m["version"], m["scope"], "checked:", len(fs), "mismatch:", bad or "none"); sys.exit(1 if bad or not fs else 0)' <dir>
   ```
   Manifest paths are relative to the project root in a project install (`.claude/claude-crew/...`) and to `<config>` in a global one (`claude-crew/...`). Exit 1 (a mismatch, or `checked: 0`): stop, report it, and offer the restore command; keep the backup.
5. **Notes.** `ccrew update` prints the installer's first 5 notes as `Note:` lines (the rest as `+N more`); check every item below even when no note names it:
   - Kept files: the user's edits; the new release's version of them was not written. Offer to compare.
   - Renamed skills (0.3.7: `workspace-cleanup`, `workspace-progress`, `session-manager` became `ccrew-cleanup`, `ccrew-progress`, `ccrew-sessions`): unchanged old copies are removed (they are in the backup). A kept file under `skills/<old name>/` is an edited old copy, kept whole: offer to move the edits into the new skill and, on a yes, move the old folder to the project's `trash/` (working agreement, Files); until then every update reports it again. Text the installer never edits may still name an old skill: run `grep -nwE 'workspace-cleanup|workspace-progress|session-manager'` over `CLAUDE.md`, `CLAUDE.local.md`, `.claude/settings.json`, and `.claude/settings.local.json` at the project root (project scope), or over `<config>/CLAUDE.md` and `<config>/settings.json` (global scope), and propose each fix.
   - Project permission mode: a looser mode in a project's `.claude/claude-crew.local.json` is no longer honoured (a project file may only tighten). The note names the project and mode; offer the user `! ccrew mode <mode> --local`, which stores it in their config.
   - Watchdogs: the installer stops this install's `agent_watch.py wait` processes that run the old code (an old one exits 143 without a message). If this session runs background agents, restart its watchdog in the background with the command the Agent-tool hook prints (`python3 <dir>/claude-crew/agent_watch.py wait --session <id>`).
   - Stuck background shells: the installer only counts them, never stops them. In this session, `python3 <dir>/claude-crew/agent_watch.py status` lists them and `reap` shows what `reap --apply` would stop; tell the user to do the same in their other sessions.
6. **Backup.** Report the backup path and restore command exactly as printed. Project (`trash/<YYYYMMDD-HHMMSS+HHMM>-claude-backup/`): leave it; the user empties `trash/`. Global (`<config>/backups/claude-crew-<YYYYMMDD-HHMMSS+HHMM>/`): when steps 2 to 4 passed, ask once with a Recommendation to remove it, unless the delete mode is permanent (remove both backups without asking) or a standing approval covers it (quote it per Decisions and list it under "Decided for you"). On yes: check that the path is the one printed and matches that pattern, then `rm -r -- '<path>'`. crew-guard treats it as destroy; when blocked, hand the user the command for `!`.
7. **Restart.** Tell the user to restart every running Claude Code session: until then they keep the old hooks, agents, skills, and guard.

## Quality checklist
- [ ] Every install found (project, global) was updated or reported current, each on its own.
- [ ] Version, doctor, and hashes were checked per install after the update, in this turn.
- [ ] Kept files, renamed-skill notes, stopped watchers, and stuck shells were reported and acted on.
- [ ] The update ran on the user's own request, not on a notice.
- [ ] Each backup path and restore command was reported verbatim; in delete mode trash, a project backup was left in `trash/` and a global one was removed only after passing checks and on a yes or a quoted standing approval; in delete mode permanent, both were removed only after passing checks.
- [ ] The user was told to restart running sessions.

## Pitfalls
- Updating only the install the shim points to when the user has both: the other keeps the old guard and skills.
- A hash check that reads `checked: 0`: it proves nothing; the manifest or the path is wrong.
- Removing a backup before the checks, or after a failed one: the restore command is the only rollback.
- Running `install.py` from a downloaded release by hand instead: it skips the tag-to-commit check the updater makes.
- Reporting "updated" from the exit code alone: a session that has not restarted still runs the old hooks.
