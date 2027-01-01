---
name: ccrew-status
description: Report the claude-crew runtime in one answer — permission mode, guard, CLIs, doctor, crew switch, decision mode, approvals, profile, delegation, delete mode, version, and update. Use on "ccrew status", "is the guard on?", or "any update?".
---

# ccrew status

Five commands crew-guard classes as read, one answer. `ccrew` is the shim on PATH; without it, run `python3 <runtime>/ccrew.py`. `<runtime>` is `.claude/claude-crew/` in a project install, `<config>/claude-crew/` in a global one (`<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`). The shim acts on the install it was created from; for another install, call that install's `ccrew.py`.

## Rules
- Run, never recall: every value in the answer comes from a command run in this turn.
- crew-guard treats all five commands as read in every mode. Change nothing here: a mode switch, an update, or a fix goes to `ccrew-agent-decision`, `ccrew-update`, or the user.
- `ccrew update --check` contacts the release repository (15 s limit) and records the result in `<runtime>/update.json`; it installs nothing.
- No runtime (neither `ccrew` on PATH nor `<runtime>/ccrew.py`; a plugin-only load has none): say the guard, decision mode, and updater are not installed, and point to the Install section of the claude-crew `README.md` (one prompt that runs `SETUP.md`; the bare-minimum profile installs the runtime). Do not emulate the tools by hand.
- `ccrew decide` exits 2 with "invalid choice" on a runtime older than 0.3.7: report "decision mode: needs update" and offer `ccrew-update`.

## Procedure
1. `ccrew status --json`: mode and its source, registered guard hooks, CLIs found, `prefs` (`profile`, `delegate`, `delete`, `todo_note` (text line `Progress sentence: on (default)`), each with `value` and `source`; `last_delete_change`; `shadows`: what overrides the profile), and `crew` (`off`, `source`, `file`, `warnings`): the crew switch. When it is off, say so first: claude-crew's agents and skills are denied, crew-guard is unaffected, and only the user turns it on (`! ccrew on --local|--global`, or their words "ccrew on" for a session, or unset `CLAUDE_CREW_OFF`). A session's own switch is not in this output. A project file may only tighten the permission mode; a looser one is ignored and reported in the `ignored` field (a `Warning:` line in text output): report it, and offer the user `! ccrew mode <mode> --local`, which stores it in their config.
2. `ccrew doctor`: exit 0 is healthy; list every `FAIL` and `warn` line verbatim.
3. `ccrew decide status --json`: `mode`, `source` (local: this project; global; or default), `approvals` (`number`, `scope`, `text`, `at`), `warnings`. Both scopes live in `<config>/claude-crew/decide.json`.
4. For each install found (project: `.claude/.claude-crew.json` at the project root; global: `<config>/.claude-crew.json`), `python3 <runtime>/update.py status`: installed version, scope, update policy, last result.
5. For each install, `python3 <runtime>/ccrew.py update --check`: exit 0 prints "is available" or "is up to date"; exit 1 is unreachable or failed (say so; it is not an error of the install); exit 3 means another update runs.

## Output
One table, then a note under it with every `FAIL` line and warning verbatim, then at most three lines of action:

| Item | Value |
|---|---|
| Version | per install: X.Y.Z (project or global); newest A.B.C, update available or up to date |
| Permission mode | strict, ask, or yolo (local, global, or default) |
| Guard | registered in (files); doctor OK or n FAIL |
| CLIs found | count and names |
| Crew switch | on or off (env, project file, global, project, or default); crew-guard stays on either way |
| Decision mode | ask or auto (source); n standing approvals |
| Profile, delegation, delete | fast, balanced, or deep; N tool calls; trash or permanent (each with its source); any "profile shadowed by" warning |
| Progress sentence | on or off (source) |
| Update policy | per install: auto, notify, or off; last result |

Actions: the fixes for those lines and any available update, each with one Recommendation (for example "update with `ccrew-update`?"; it updates the project and the global install alike). Offer an update; never start one from here.

## Quality checklist
- [ ] All five commands ran in this turn, or the missing runtime was reported with the install pointer.
- [ ] Every `FAIL` and warning is listed verbatim with a fix.
- [ ] Standing approvals are counted; their text is shown only when the user asks.

## Pitfalls
- Reading `update.json` or the manifest by hand instead of running the commands: the commands validate what they read.
- Calling an unreachable release repository a broken install.
- Treating `ccrew status` alone as health: only `ccrew doctor` checks that the guard fails closed.
