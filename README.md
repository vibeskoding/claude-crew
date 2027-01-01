<p align="center"><img src=".claude-plugin/icon.png" alt="claude-crew icon: a penguin crew" width="128"></p>

# claude-crew

[![Sponsor](https://img.shields.io/github/sponsors/ifundeasy?label=Sponsor)](https://github.com/sponsors/ifundeasy)

**36 role-based agents** (senior level and above, modelled on an enterprise IT organisation), the **189 skills** they share, and a **working agreement** for Claude Code. The active session is the orchestrator: it plans, delegates to the agents, verifies their work, and asks the user only what evidence and agent discussion cannot settle, plus approvals for anything irreversible or outward-facing. It is told to run work that does not depend on each other [at the same time](docs/modes-and-switches.md#parallel-work).

| | |
|---|---|
| Version | 0.7.3 |
| Agents | 36 in 8 categories. Model and effort come from the profile in effect (`ccrew profile`; see [Profiles](docs/modes-and-switches.md#profiles)); the frontmatter holds `balanced` |
| Skills | 189, including `operating-principles` (preloaded by every agent), `orchestration` (the main-session playbook), the `ccrew-*` command skills (`ccrew-status`, `ccrew-update`, `ccrew-agent-decision`, `ccrew-sessions` to move or delete sessions, `ccrew-cleanup` to free disk, `ccrew-progress` for where are we, `ccrew-todo` for the live progress list), and `reverse-engineering` (re-implement, fork, or reach parity with another product) |
| Install | One prompt to Claude Code (`SETUP.md`) into a project or globally; or load the folder as a plugin |
| Language | English in every file; replies in English, or in the user's language through `CLAUDE.local.md` |
| Status | Built and verified 2026-11-29 |

If claude-crew helps you, star [the repository](https://github.com/vibeskoding/claude-crew) so others can find it, and fork it to build your own crew.

## Install
Ask Claude Code, in any session:


```text
install claude setup from https://raw.githubusercontent.com/vibeskoding/claude-crew/main/SETUP.md
```

[`SETUP.md`](SETUP.md) asks you to confirm before running anything and shows a dry run before it applies. Details: [Install and update](docs/install-and-update.md).

Requirements: `git` 2.18 or later, Python 3.8 or later (`python3` on PATH, for the permission guard and the updater), and Claude Code 2.1.295 or later.

## Commands at a glance
| Command | What it does |
|---|---|
| [`ccrew mode`](docs/modes-and-switches.md#permission-modes) | Show or set the permission mode (strict, ask, yolo) |
| [`ccrew status`](docs/modes-and-switches.md#permission-modes) | Mode, crew switch, guard registration, CLIs found |
| [`ccrew detect`](docs/modes-and-switches.md#permission-modes) | Catalog CLIs on this machine's PATH |
| [`ccrew doctor`](docs/modes-and-switches.md#permission-modes) | End-to-end check of the guard |
| [`ccrew decide`](docs/modes-and-switches.md#decision-mode) | Decision mode (ask or auto) and standing approvals |
| [`ccrew profile`](docs/modes-and-switches.md#profile-delegation-threshold-and-delete-mode) | Model and effort of the agents and the main session |
| [`ccrew delegate`](docs/modes-and-switches.md#profile-delegation-threshold-and-delete-mode) | Delegation threshold of the orchestrator |
| [`ccrew delete`](docs/modes-and-switches.md#profile-delegation-threshold-and-delete-mode) | Delete mode: trash (default) or permanent |
| [`ccrew off` / `ccrew on`](docs/modes-and-switches.md#crew-switch) | Turn claude-crew's agents and skills off or on |
| [`ccrew update`](docs/install-and-update.md#updates) | Update to the newest release, or set the update policy |
| [`ccrew sessions`](docs/runtime-tools.md#sessions) | Move or delete sessions between project folders |
| [`ccrew cleanup`](docs/runtime-tools.md#cleanup) | Free disk (dry run without `--apply`) |
| [`ccrew progress`](docs/runtime-tools.md#progress) | Read-only roll-up of the project plan |
| [`ccrew todo`](docs/runtime-tools.md#live-progress) | Live table of the current work with time left above the prompt, and in the chat, every interval, one sentence on what Claude is doing (global install); view, update interval, and the sentence on or off |
| [`ccrew gpu`](docs/runtime-tools.md#gpu-for-browser-tests) | GPU for browser tests, decided by a probe |
| [`ccrew install-shim`](SETUP.md) | Put the `ccrew` command in `~/.local/bin` |

## Documentation
| Page | What it covers |
|---|---|
| [Install and update](docs/install-and-update.md) | Scenarios, installer guarantees, flags, plugin use, updates |
| [Modes and switches](docs/modes-and-switches.md) | Permission modes, decision mode, profiles, delegation, delete mode, crew switch |
| [Runtime tools](docs/runtime-tools.md) | Sessions, agent watchdog, cleanup, progress, live progress, GPU for browser tests |
| [Working agreement](docs/working-agreement.md) | How the crew works, operating principles, reverse engineering |
| [Agent catalog](docs/agents.md) | Every agent: when to use it, tools, skills |
| [Skill catalog](docs/skills.md) | Every skill: purpose and how many agents use it |
| [Design](docs/design.md) | Design decisions, repository layout, authoring rules, verification, known limitations |
| [Changelog](CHANGELOG.md) | Changes per release, newest first |

## License
MIT, Copyright (c) 2026 Vibeskoding. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md). Sponsoring is optional: [GitHub Sponsors](https://github.com/sponsors/ifundeasy) or [Saweria](https://saweria.co/ifundeasy).
