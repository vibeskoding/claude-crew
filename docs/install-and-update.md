[claude-crew](../README.md) / Install and update

# Install and update

> The repository moved to [github.com/vibeskoding/claude-crew](https://github.com/vibeskoding/claude-crew) on 2026-12-25. Old URLs redirect, and installs migrate their update source automatically on their next update run.

## Install
Ask Claude Code, in any session:

```text
install claude setup from https://raw.githubusercontent.com/vibeskoding/claude-crew/main/SETUP.md
```

This command never changes: `main` always means "the newest release". `SETUP.md`:
1. finds the newest release tag (`vMAJOR.MINOR.PATCH`);
2. shows the repository and commit, and asks you to confirm before running anything;
3. asks up to four questions, including how claude-crew should update itself (see [Updates](#updates));
4. shows a dry run, and applies the plan only after you agree.

Unreleased commits on `main` are never installed.

To pin a version, put a release tag or a commit SHA in the URL instead of `main`. Auto-update never moves a pin:

```text
install claude setup from https://raw.githubusercontent.com/vibeskoding/claude-crew/v0.3.0/SETUP.md
```

Requirements: `git` 2.18 or later, Python 3.8 or later (`python3` on PATH, for the permission guard and the updater), and Claude Code 2.1.295 or later.

### Scenarios
| Scenario | You choose | Result |
|---|---|---|
| a. Global | Global, then bare minimum or full with categories | `~/.claude/CLAUDE.md`, `~/.claude/settings.json`, and, for full, agents and skills in `~/.claude/agents/` and `~/.claude/skills/`. No local files, `.gitignore`, `.cache/`, or `trash/` |
| b. Project, bare minimum | Project, then bare minimum | `.claude/settings.json`, `.claude/settings.local.json`, `CLAUDE.md`, `CLAUDE.local.md`, `.gitignore` entries, `.cache/`, `trash/` |
| b. Project, full | Project, then full, then categories | The bare minimum plus the agents of the chosen categories, the skills in their Skillset tables, and the skills those reference directly (for example 72 skills for `agent-platform`, 131 for `security`, 189 for all) |
| b. Project, global already installed | Project, then bare minimum (`SETUP.md` recommends it when the global profile is full) | The project files of the bare minimum; agents and skills come from the global install. Choose full only for categories the global install lacks, or when teammates who clone the repository without a global install should get the agents |
| Existing setup | Combine (recommended) or replace | Combine merges and keeps your values. Replace swaps the configuration and keeps agent memory, `CLAUDE.local.md`, `settings.local.json`, auto memory, and your own agents |
| Update | Automatic by default (see Updates), or run the same prompt again; it installs the newest release | Detected from `.claude/.claude-crew.json`; `SETUP.md` shows the previous profile, categories, and agent-teams choice and offers to keep them; saved limits are reused; files you edited are kept unless you choose otherwise |

Categories (`python3 install/install.py --list-categories`):

| Id | Category | Agents |
|---|---|---|
| `leadership` | Leadership and architecture | 4 |
| `product` | Product and design | 2 |
| `business` | Business, data, and knowledge, including FinOps (`finops-analyst`) | 6 |
| `engineering` | Software engineering | 5 |
| `infrastructure` | Infrastructure and operations, including cloud cost optimisation | 5 |
| `security` | Security | 9 |
| `governance` | Governance, quality, and legal | 4 |
| `agent-platform` | Agent platform | 1 |

Same names resolve differently for agents and skills (Claude Code docs, checked 2026-11-28):

| Kind | Wins | Loses |
|---|---|---|
| Agents | Project `.claude/agents/` | User `~/.claude/agents/`, then plugin |
| Skills | User `~/.claude/skills/` | Project `.claude/skills/` |

Plugin agents and skills are scoped (`agent-crew:`), so they never collide with bare names.

### What the installer guarantees
- **Dry run first**: `--dry-run` prints every file it would create, update, or remove, and changes nothing.
- **Backup before write**: every changed or removed file is stored first in `backup.zip` inside `trash/<YYYYMMDD-HHMMSS+HHMM>-claude-backup/` (project) or `~/.claude/backups/claude-crew-<YYYYMMDD-HHMMSS+HHMM>/` (global), in local time with its UTC offset. `MANIFEST.json` records file modes, symlinks, and the hash of every file as written, and the folder holds nothing Claude Code could load.
- **Rollback**: a failed write rolls back automatically (exit code 6). One command restores a backup: `python3 install/install.py --restore <backup folder>` (add `--dry-run` to preview it). A restore never discards a file: A restore to a version without compiled code removes `guard-*.cache`; after a project install is removed, its cache in your config folder goes at the first write that is 30 days later.
  - a file you changed since the install is first saved into `pre-restore-<n>.zip`;
  - installed files still as written move into `parked-<n>.zip`;
  - installed files you changed, such as `settings.local.json`, stay in place.
- **Managed blocks**: in `CLAUDE.md`, `CLAUDE.local.md`, and `.gitignore`, the installer owns only the text between its `claude-crew` markers. Everything outside them is yours. If you edit inside a block, the installer keeps your version and reports a conflict (`--on-conflict replace` overwrites it); unbalanced markers stop the run with exit code 5.
- **State is never replaced**: `.claude/agent-memory*/`, `CLAUDE.local.md` text, `.claude/settings.local.json`, auto memory in `~/.claude/projects/`, credentials, sessions, and plugins.
- **Idempotent**: a second run with the same choices changes nothing.
- **Live progress**: the installer adds an allow rule for `ccrew todo` to `permissions.allow` and keeps your own entries. A global install also adds a panel above the prompt: a mod (Claude Code 2.1.287 or later), installed as a plugin, `ccrew-progress`. A mod runs inside Claude Code with your permissions; this one runs `todo.py` and writes a sentence per interval in the chat on what Claude is doing, asked from the small `haiku` model, when Claude does not write it itself (`ccrew todo note off --global` turns that off). With the panel your `statusLine` setting is not changed. On an older CLI, or when enabling the mod fails, the installer wraps your `statusLine` instead; yours keeps running, and `ccrew todo every off --global` gives it back. Update, rollback, and uninstall undo exactly what was added. A project install adds neither. See [Live progress](runtime-tools.md#live-progress).
- **One run at a time**: a lock file `<.claude>/.claude-crew.lock` stops a second run (exit code 3).
- **Symlinks kept**: a linked `CLAUDE.md` or `settings.json` is updated through the link; a dangling link stops the run.
- **Line endings and BOM kept**: CRLF files stay CRLF; a BOM stays.
- **Machine limits**: the installer measures CPU cores and RAM, within the process's CPU affinity and cgroup v2 limits so a container's quota counts, and writes the caps into `CLAUDE.md` and `env.CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` (subagents = 20, Claude Code's own default, whatever the machine: subagents run inside Claude Code and cost tokens, not local CPU or RAM; heavy jobs = max(1, min(cores ÷ 2, (RAM GB − 4) ÷ 2)), leaving half the CPU and 4 GB of RAM to the user). Heavy jobs assume about 2 GB each. When you ask for N agents, the working agreement spawns all N, in waves above the cap. Override with `--max-agents N` and `--max-heavy-jobs N`. In combine mode, a `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` you already set wins: `CLAUDE.md` shows it and the manifest saves it as your override.
- **Integrity**: files are checked against `SHA256SUMS` before anything is planned, and every file under `agents/`, `skills/`, `templates/`, `install/`, and `.claude-plugin/` must be listed there (`__pycache__` and `.pyc` excepted).

### Manual use
```bash
python3 install/install.py --list-categories
python3 install/install.py --scope project --target . --profile full --categories engineering,security --dry-run
python3 install/install.py --scope project --target . --profile full --categories engineering,security
python3 install/install.py --scope global --profile minimal --mode combine
python3 install/install.py --restore trash/<stamp>-claude-backup
```
Flags:
- `--mode auto|fresh|replace|combine` (default `auto`).
- `--on-conflict keep|replace`, for agent or skill files, or managed blocks, that you changed.
- `--agent-teams` / `--no-agent-teams`, remembered on later runs.
- `--auto-update auto|notify|off`, how claude-crew updates itself; omit it to keep the current policy (off when none was chosen).
- `--permissions strict|ask|yolo`, the permission mode crew-guard enforces; omit it to keep the current mode (none at all means strict).
- `--max-agents N|auto` and `--max-heavy-jobs N|auto`, which override the default agent cap (20) and the measured heavy-job limit; overrides are remembered and `auto` clears them.
- `--dry-run`, also with `--restore`.
- `--json`.

Exit codes:
- 0: done.
- 2: usage error.
- 3: an existing setup needs `--mode`, or another run holds the lock.
- 4: integrity failure in the source.
- 5: a file the installer must read is invalid, including broken `claude-crew` markers or a dangling symlink.
- 6: a file operation failed; the output says whether the changes were rolled back.
- 130: interrupted, after an automatic rollback.

### Use as a plugin
```bash
claude --plugin-dir /path/to/claude-crew        # load the plugin for one session
claude plugin validate /path/to/claude-crew     # manifest and component validation
```
As a plugin, agents and skills are scoped: `@agent-agent-crew:tech-lead`, `/agent-crew:risk-assessment`. The installer instead copies them under their bare names. The plugin is named `agent-crew`, not `claude-crew`, because Claude Code reserves plugin names that start with `claude-` for Anthropic's own plugins (`claude plugin validate`, 2026-11-28).

## Updates
claude-crew updates itself to the newest release, meaning a tag shaped `vMAJOR.MINOR.PATCH`. Unreleased `main` commits and pre-releases are never installed.

| Policy | What happens | Choose |
|---|---|---|
| `auto` (recommended) | At most once per 24 h, at session start, a detached background run installs the newest release; the next session shows a one-line result | `--auto-update auto` |
| `notify` | The next session says a release is available; you run `ccrew update` | `--auto-update notify` |
| `off` | Nothing runs; update by running the install prompt again | `--auto-update off` |

To change the policy later, run `ccrew update policy auto|notify|off`. To update now, run `ccrew update`; to only check, run `ccrew update --check`. The policy and the last result live in `<.claude>/claude-crew/update.json`, which is git-ignored in a project and kept per user. The last run's output is in `update.log` beside it.

**How an update runs**:
1. `git ls-remote` finds the newest tag.
2. The tag is cloned shallowly into `~/.cache/claude-crew/<YYYYMMDD>_<tag>`.
3. The checked-out commit must equal the tag's commit.
4. That release's installer runs in `--mode combine`, with your earlier choices.

When a release renames a skill, the installer removes the old copy of every skill you never edited (the result says "renamed to <new>"). If you edited one, the whole old skill is kept and a note names the file; move your changes and delete it. The installer also reports, without editing them, a `CLAUDE.md` or `CLAUDE.local.md` text outside the claude-crew block or a settings permission rule that still names an old skill. Plugin installs need nothing: a skill's name is its folder name. `ccrew update` and the next session's one-line report also show the installer's notes (the first 5, then "+M more"), so these reach you without running the installer by hand.

An update never blocks or delays a session: the hook returns in milliseconds and has a 10 s limit.

**Risk.** Auto-update runs new code from the repository on your machine, unattended: the installer of the new release. These safeguards apply:

| Safeguard | What it covers |
|---|---|
| Release tags only | Work in progress on `main` never reaches you |
| Tag and commit must match | A moved or substituted ref is refused |
| `SHA256SUMS` check by the installer | A damaged or partly altered download is refused (exit code 4). The check can't prove the release itself is honest, because the checksums come from the same repository |
| Backup before write, one-command restore | Every changed file is stored first; the result line and `update.log` name the restore command |
| Your changes kept | Files you edited are not overwritten; the result line lists them |
| Single run, at most daily, no deletes | Two sessions never update at once, and the updater deletes nothing itself |

If that's not acceptable, choose `notify` or `off`, or pin a tag or commit in the install URL; a pinned install should use `off`. In a project, an update changes tracked files (`.claude/`, `CLAUDE.md`), so review it with `git diff` before you commit.

## See also
- [Install guide](../SETUP.md): the steps Claude Code follows
- [Modes and switches](modes-and-switches.md): what to set after installing
- [Changelog](../CHANGELOG.md): what each release changes
