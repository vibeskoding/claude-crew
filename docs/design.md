[claude-crew](../README.md) / Design

# Design

## Design decisions
| Decision | Choice | Reason |
|---|---|---|
| Packaging | One source (`agents/`, `skills/`), two delivery paths: the installer copies into `.claude/` with bare names; the plugin loads them scoped | The installer allows category selection and project-over-global precedence; the plugin suits quick trials |
| Permissions | One PreToolUse hook (crew-guard) decides from a mode file; no mode rules in settings | Settings rules merge across files and a deny or ask in any file always applies, so a project could never be looser than the global setting. Your config decides, per project or globally; a project-folder file may only tighten, because a repository can write it; it fails closed |
| Installer | Python 3.8+ standard library, plan first, backup before write, managed blocks, manifest with hashes | Deterministic, testable (1,830 tests), reversible with one command |
| Model | Family alias only (`opus`, `sonnet`) | Aliases track the newest version; verified at build: `opus` ran as `claude-opus-5-5`, `sonnet` as `claude-sonnet-5-5` |
| Reasoning depth | `effort` in frontmatter plus a "Reasoning" section in each body | There is no per-agent thinking field; effort is the calibrated control and the body sentence is documented thinking steering |
| Effort tiers | Three profiles (`ccrew profile fast\|balanced\|deep`) from one table; the frontmatter holds `balanced`; `max` only per invocation | Calibrated by measured runs with ground truth, not by role seniority; values and evidence in [Profiles](modes-and-switches.md#profiles) |
| Preloading | Only `operating-principles` | Preloaded skills are injected in full at every spawn; others load on demand |
| Skill names in agent tables | Fully qualified (`agent-crew:<name>`); the installer strips the prefix | Bare names collide with built-in and other plugins' skills (found with `code-review`, so the skill is named `code-change-review`) |
| Skill design | Standalone skills shared across agents | One competency, one skill; 466 agent-to-skill links reuse them |
| Tools | Least privilege per role (table below) | Reviewers cannot write; analysts have no shell; only implementers change code |
| Git | Agents commit locally only when told; never push, open pull requests, or publish | Outward-facing actions belong to the orchestrator after approval |
| Browsers | Agents never drive the user's real browser through browser MCP tools; headless test runners (Playwright, Lighthouse) are allowed within the machine limits | Browser MCP tools act in the user's own browser session |
| Plugin limits | No `hooks`, `mcpServers`, or `permissionMode` in agent files | Claude Code ignores them for plugin agents; safety comes from tool lists and the approval matrix |

### Tool sets
| Set | Tools | Used for |
|---|---|---|
| R | Read, Grep, Glob, Skill, SendMessage | Independent reviewers (quality-compliance-reviewer) |
| D | R + Write, Edit | Document producers without a shell |
| DW | D + WebFetch, WebSearch | Document producers that verify external facts |
| DB | D + Bash (read-only inspection) | Analysis on local material |
| DBW | DB + WebFetch, WebSearch | Read-only investigation with external sources |
| IMP | D + Bash + WebFetch, WebSearch | Implementers: change code and run builds and tests in the working tree, never destructive, never deploy |

## Repository layout
```text
claude-crew/
├── SETUP.md                     install guide that Claude Code follows
├── install/install.py           installer (Python 3.8+, standard library)
├── install/test_install.py      installer tests
├── install/guard/               crew-guard hook, the ccrew command, and the CLI catalog (permissions.json)
├── install/test_guard.py        guard classification tests
├── install/test_runaway.py      runaway-shell check tests (pgrep -f self-match, unbounded loops, never-ending commands)
├── install/test_own_processes.py kill -0 and stopping the session's own processes (fake process tables)
├── install/test_definitions.py  alias and zsh function definitions classified by their value
├── install/test_hidden_verb.py  a verb behind `--` or an option (ccrew -- mode yolo)
├── install/test_exec_flags.py   read programs whose flags start a program (rg --pre)
├── install/test_option_paths.py a runtime path carried by an option or assignment (dd of=, --out=, -tX)
├── install/test_rebinding.py    hash, set -A, and command-table assignments classified by their target
├── install/test_indirection.py  indirection (${!n}, ${(P)n}), assignments in expansions, namerefs
├── install/test_ccrew.py        ccrew tests
├── install/e2e_guard.py         end-to-end check of the guard on real Claude Code (run by hand)
├── install/test_update.py       updater tests (local bare repository, no network)
├── install/test_sessions.py     session mover tests (fake config folder)
├── install/test_agent_watch.py  agent watchdog tests (fake config folder, fake process tables)
├── install/test_cleanup.py      cleanup tests (temporary git repositories, fake docker)
├── install/test_cleanup_qa.py   independent QA tests for cleanup: boundaries, odd names, repository shapes
├── install/test_progress.py     progress tests (temporary git repositories, fixed clock)
├── install/test_decide.py       decision mode tests (fake config folder and project, atomic writes, hook)
├── install/test_gpu.py          GPU probe tests (fake machines, scripted probe, fake Playwright package; no browser)
├── install/test_crewoff.py      crew switch tests (scopes, prompt words, the Agent and Skill gate, name resolution, hooks)
├── install/test_prefs.py        profile, delegation threshold, and delete mode tests (scopes, agent hook, effortLevel writes)
├── install/test_hard_limits.py  crew-guard delete hard limits (.git, home, config, /, secret files, outside the project)
├── install/test_agent_rules.py  rules agent files must carry (a weakened security control is NO-GO)
├── install/categories.json      8 categories and their agents
├── templates/                   CLAUDE.md, CLAUDE.local.md, project-context.md, global-personal.md, settings, .gitignore entries
├── .gitattributes               LF line endings for text; binary rules
├── .claude-plugin/plugin.json   plugin manifest
├── agents/                      36 agent definitions
├── skills/                      187 skill folders: SKILL.md plus optional templates
├── scripts/check-catalog.py     catalog consistency checks
├── scripts/release.py           writes SHA256SUMS
├── SHA256SUMS                   checksums of every file the installer reads
├── LICENSE                      MIT
├── NOTICE.md                    copyright, trademarks, interoperability, privacy
├── README.md                    summary and documentation index
├── CHANGELOG.md                 changes per release
└── docs/                        documentation pages
```

## Authoring rules
**Agent file.** Frontmatter in this order: `name` (equals the file name), `description` (one paragraph: when to use, what it does, what it does not do), `model` (family alias) and `effort` (both equal to the agent's group in the `balanced` profile: `PROFILE_TABLE` in `install/guard/prefs.py`, checked by `install/test_prefs.py`; a new agent gets a group there first), `tools` (least privilege), `skills: [operating-principles]`, `memory: project`, `color`. Body sections, all required: opening paragraph, Reasoning, Responsibilities, Skillset (fully qualified names), When invoked (steps 4–6 standard), Boundaries, Output, Memory.

**Skill file.** `name` equals the folder name; `description` states what it does and when to use it, kept to 250 characters or fewer so more skills keep their description in the session's skill listing (hard limit 1,536). Sections: Rules and Procedure as needed, Output, and always Quality checklist and Pitfalls. Under 500 lines; long templates go to a sibling file linked relatively.

**Never name a skill** after a built-in or common skill: `security-review`, `simplify`, `init`, `run`, `loop`, `schedule`, `review`, `debug`, `help`, `plan`, `status`, `cleanup`, `verify`, `doctor`, `batch`, `ship`, `dataviz`, `systematic-debugging`, and similar.

**Diagrams** are always plain Mermaid in a fenced `mermaid` block: no colours, `style`, `classDef`, or HTML in labels.

**After every change** run `python3 scripts/check-catalog.py`, the installer tests, and `python3 scripts/release.py` to refresh `SHA256SUMS`; the installer refuses a source whose checksums do not match or whose files are missing from `SHA256SUMS`.

**Facts with versions** (standards, frameworks, vendor features) are verified live and cited with the access date. Thresholds that no standard sets are labelled as guidance.

**Jurisdiction-neutral.** The plugin is used in many countries, so no rule defaults to one country's or region's law, regulator, identifier format, currency, or language. Rules say "the applicable law" or "the jurisdictions in scope", and obligations come from `regulatory-mapping`, confirmed by counsel. Specific laws appear only as labelled examples that span several regions (for example EU and UK, the Americas, and Asia-Pacific), never as a single-country list. National identifier, phone, and currency patterns are configurable per jurisdiction, with examples from several countries. Legal text is paraphrased in English. International standards (ISO/IEC, OWASP, PCI DSS, WCAG, NIST frameworks) are fine as references.

## Verification
| Check | Command | What it proves |
|---|---|---|
| Catalog consistency | `python3 scripts/check-catalog.py` | Every table skill exists; names match folders; required sections and standard lines present; links resolve, including relative links and heading anchors in the root and `docs/` pages; README links every `docs/` page and the changelog; orphan skills listed (only the `ccrew-*` slash-command skills are expected there); no collision-prone references; skill descriptions of 250 characters or fewer; every `agent-crew:` reference names an existing agent or skill; every agent has a routing row; README agent and skill counts match; no fields plugins ignore. Exits 1 on any issue |
| Plugin validation | `claude plugin validate .` | Manifest and components load |
| Installer tests | `python3 -m unittest discover -s install -p 'test_*.py'` | 1,830 tests: installer (297: fresh, combine, replace, update, restore safety, rollback, lock, symlinks, managed blocks, line endings and BOM, machine limits, guard, update, decision-mode, and watchdog hooks, skill-rename migration, symlink-safe removals, project mode files, SETUP.md rules), guard (399: 206 in the main suite, including every bypass from the appsec reviews, plus runaway shells 46, stopping the session's own processes 41, alias and function definitions 7, a verb behind `--` 9, rebinding 11, indirection 10, programs that run programs 2, paths carried by options 3, and delete hard limits 64), ccrew (35), updater (80, local bare repository, installer notes), session mover (116), agent watchdog (161), cleanup (90 plus 21 independent QA tests: temporary repositories and a fake Docker engine, one negative test per review finding), progress (117: status words, ID patterns, roll-up, commit tokens and ranges, pace, cumulative estimates and working-day maths, discovery, control characters, read-only proof, temporary repositories and a fixed clock), decision mode (140: scope precedence, set and show, approve and revoke validation, corrupt files, hook, atomic 0600 writes, project and global installs, git-tracked local files, the auto-mode ask gate), crew switch (102: scopes and precedence, prompt words, the Agent, Skill, and schedule gate, name resolution, schedule stores, hooks in both scopes), GPU probe (198: renderer decisions per vendor, candidates per OS, arch, container, and WSL, hybrid preference, cache key and validation, timeouts, modes, CI, util parsers; fake machines and a fake Playwright package, no browser), profile, delegation threshold, and delete mode (73: scope precedence, the agent hook's fill and fail-open, effortLevel writes, SessionStart lines, shadow warnings, the change log, the group table against the frontmatter), agent rules (1: a weakened security control is NO-GO) |
| Guard end to end | `python3 install/e2e_guard.py` | 14 checks on real Claude Code (claude -p, haiku): each mode with read, destroy, and secret calls; default strict; the model cannot loosen the mode; a broken guard blocks every call; a mode switch reaches a running session |
| Checksums | `python3 scripts/release.py --check` | `SHA256SUMS` matches the files |
| Runtime probe | `claude -p --plugin-dir . --model haiku -- "Delegate to agent-crew:<agent> …"` asking for the model used, skills visible, and instruction conflicts | The alias resolves to the newest model, every table skill is visible, no conflicting instructions |

At build time all 36 agents were probed: every one resolved to the expected model and saw every skill in its table; the instruction conflicts the probes found were fixed.

## Known limitations
- Rebinding command names through the shell (aliases, hash, name tables, indirection) is checked fail-closed, best effort; the guard cannot see what a sourced file or a script defines.
- crew-guard trusts claude-crew's own tools (`ccrew`, `sessions.py`, `update.py`, `agent_watch.py`, `cleanup.py`, `progress.py`, `decide.py`, `crewoff.py`, `prefs.py`) only in their real place: a bare `ccrew` or the file PATH runs for it, and scripts inside `<config>/claude-crew/`, `<project>/.claude/claude-crew/`, or the guard's own folder. A same-named file anywhere else is classified like any other program, and after a `cd` in the same command a relative path is never trusted.
- crew-guard reads the command text Claude writes, and shell text can be written in endless ways. It was hardened through three independent bypass reviews, but no text classifier is complete. That is why strict never approves anything and asks about whatever it cannot classify. The guard can't see what a script or interpreter does: `python3 deploy.py`, SQL in a file, or a program that calls `kubectl` itself. In strict those are asked about, and in ask they get Claude Code's normal prompts. Secret detection covers file readers, the Read tool, and MCP path inputs, not every program that can print a file.
- Facts were verified on 2026-11-28; standards move (for example MITRE ATT&CK v20.1, OWASP Top 10:2025, OWASP Top 10 for LLM Applications 2026, CVSS v4.0, WCAG 2.2, ISO/IEC 27001:2022, NIST SP 800-61 Rev. 3). Re-verify before relying on a version-specific detail.
- iso.org, EUR-Lex, eCFR, and some national legislation portals block automated reading; citations from them come from secondary sources and are labelled as such.
- The legal skills give multi-jurisdiction examples, not a complete map of the world's laws. `regulatory-mapping` finds the laws in scope for each case, and counsel confirms them.
- The main session's skill listing is limited to about 1% of the context window, shared with every other installed plugin. With many plugins, some `agent-crew` skills appear by name only (measured 2026-11-28 in this environment, with 175 skills then: 132 name-only). Agents are not affected, because their Skillset tables name each skill in full. To show more descriptions, raise `skillListingBudgetFraction` in settings, or turn off plugins you do not use.
- `legal-compliance-counsel` and `grc-analyst` produce compliance analysis, not legal advice.
- `SHA256SUMS` catches a corrupted or partial download, not a malicious one: it travels in the same repository. Pin the install URL to a tag or commit you trust.
- Global installs get no `CLAUDE.local.md` or `settings.local.json` (Claude Code reads those only in projects). To get replies in another language, add the rule to `## Personal rules` in `~/.claude/CLAUDE.md`, outside the markers.
- With both a global and a project install, the working agreement loads twice: the project `CLAUDE.md` repeats the global block (about 16.4 KB, an estimated 4.1k tokens per session). The copies match, so nothing conflicts, and the project copy keeps the agreement in the repository for teammates without a global install.
- Installed agents use bare names (`backend-engineer`, `tech-lead`), which other repositories may also use. Claude Code does not watch the `.claude/agents/` of folders added with `/add-dir`; after a global install or update in a running session, those agents can drop out until the session restarts, and the ones that share a name with a global agent then resolve to the global version (observed 2026-11-28). Restart running sessions after an install, start Claude from the root of a repository that has its own agents, or use the plugin, whose names are scoped.
- Agent teams are experimental in Claude Code; with `--agent-teams`, every subagent Claude names starts as a teammate.
- The profile hook returns `updatedInput` without a permission decision. In Claude Code's `auto` permission mode the docs say such a changed call can be denied once ("a hook changed this call's input after auto mode reviewed it"); Claude may then repeat the call with the filled values. Not probed in `auto` mode.
- The delegation threshold is an estimate Claude makes before it starts; nothing counts the calls.
- Some settings win over the profile (Claude Code docs, sub-agents and environment variables, checked 2026-12-22): `CLAUDE_CODE_EFFORT_LEVEL` beats every effort, including a per-call one; `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` drops every per-call and frontmatter model; an `availableModels` list or a `maxEffortLevel` cap limits what the profile can pick. `ccrew status` and `ccrew doctor` name the one in force. `CLAUDE_CODE_SUBAGENT_EFFORT` does not shadow it: it applies only when no effort is set.
- A headless `claude -p --agent <name>` session (the whole session as one agent) makes no Agent call, so the profile hook never runs, and in a probe on Claude Code 2.1.348 (2026-12-22) it did not take the agent's frontmatter effort either: `appsec-engineer` ran at medium while its frontmatter at the time and the user's `effortLevel` both said high. The docs say such a session takes the agent's tools and model, and do not mention effort. Pass `--effort` (and `--model`) explicitly for headless `--agent` runs.
- The delete hard limits check only `rm`, `rmdir`, `unlink`, `shred`, and `srm` (directly or behind a wrapper). Not covered, so they keep their usual class (yolo runs them): `find -delete`, `rsync --delete`, `mv`, `git clean`, code (`python3 -c 'shutil.rmtree(...)'`), and a delete program behind a word the guard cannot resolve (`$X -rf ~` with an unknown `X`, destroy class). Also open: zsh `AUTO_CD` (a bare folder name changes the folder, so a later relative delete is judged from the wrong place), and a nested repository reached only through a glob (`rm -rf su?` where `sub/.git` exists). Do not rely on the guard to stop a delete the working agreement forbids.
- A folder swapped for a symlink between the guard's check and the moment `rm` runs cannot be caught: a PreToolUse hook sees the command before it runs, not the file system while it runs. Accepted by the owner on 2026-12-22, to be reviewed by 2027-03-31. Use the Claude Code sandbox if that matters to you.
- Text piped into a shell is not inspected: `echo 'rm -rf ~' | bash` (or `sh`, `zsh`): the guard does not read the command the pipe feeds the shell, so no hard limit applies to it.
- Locked in every mode, so you remove these yourself with `!` when you really mean it: anything under `.git` (`rm .git/index.lock` after a crashed git command), the project root (`rm -rf ./`, `rm -rf *` in the root), a folder holding a repository, and anything in `~/.ssh` or another secret folder (`rm ~/.ssh/known_hosts`).
- New asks in yolo, where 0.3.10 ran the command: a delete in a command with any other non-read part (`git push && rm x`, `make && rm -rf build`), `find ... -exec rm {} +`, a delete after `cd` or in a loop (`for f in *.log; do rm "$f"; done`), `xargs rm`, and `rm` after `env -C`, `sudo -D`/`-i`, or `su -`. A path written out from the project folder, in a command of its own, is judged normally. A project's `additionalDirectories` no longer widen where deletes skip the prompt; only your user settings and managed settings do. Folders added with `--add-dir` are not visible to the hook, so a delete there is asked about.
- `ccrew profile` is all or nothing: it checks the settings file and `prefs.json` first, writes `effortLevel`, then the profile, and restores the settings file if the second write fails. It refuses to write through a symlinked settings file (a dotfiles link, either scope) or a project `.claude` folder whose real path leaves the project; it exits 1 and prints the `effortLevel` line to set by hand.

## See also
- [Agent catalog](agents.md): the agents these decisions shape
- [Skill catalog](skills.md): the skills these rules apply to
- [Modes and switches](modes-and-switches.md): the settings behind the limitations
