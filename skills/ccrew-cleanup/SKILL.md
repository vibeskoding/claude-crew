---
name: ccrew-cleanup
description: Free disk from build output, Go and Python caches, stale .cache scratch (reorganised; what the project needs stays), merged worktrees and branches, and unused Docker images, volumes, networks. Use on "cleanup", "free disk", or after a release.
---

# ccrew cleanup

`ccrew cleanup` (or `python3 <runtime>/cleanup.py`) plans every removal, prints it, and acts only with `--apply`. `<runtime>` is `.claude/claude-crew/` in a project install, `<config>/claude-crew/` in a global one (`<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`). Run it from the project root, or pass `--dir`.

## Rules
- No runtime (neither `ccrew` on PATH nor `<runtime>/cleanup.py`; a plugin-only load has none): say so and point to the Install section of the claude-crew `README.md` (one prompt that runs `SETUP.md`). Do not emulate the tool by hand.
- Dry run first, every time. Read every `remove`, `move`, and `clean` line before applying.
- The user's request to clean up is the go for the default plan: regenerable output, stale scratch, merged worktrees and branches, dangling and superseded images, anonymous volumes, unused compose networks, old build cache. Ask in one batch, with a Recommendation, before the opt-ins: `--deps`, `--unused-images`, `--remove-volume NAME` (named volumes hold data), and `--keep-days` below 7.
- Removal is final; nothing goes to trash. That is why the tool removes only what a build, a pull, or the tool itself recreates, plus `.cache/` scratch nobody named, touched, or kept.
- `--trash` empties the project's `trash/` (alone it runs only that section; dry run without `--apply`; never part of the default plan). `trash/` holds files the user expected to get back, so in either delete mode it is emptied only on the user's yes: show the `--trash` dry run (what goes, how much), then run `--trash --apply` only after an explicit yes to that list. After a switch to `ccrew delete permanent`, offer this once; otherwise only when the user asks to empty the trash. The delete mode never widens the default plan or skips the opt-in questions above.
- Never remove by hand what the tool keeps. Its keep reasons are the policy: in use, locked, unmerged, uncommitted, named by a project file, listed in `.cache/KEEP`, named like a credential or backup, a named volume, a hand-made network, a stopped container.
- Never delete a remote branch, a tag, the default branch, or another project's files. Remote branches are only reported.
- Docker is touched only on local engines (unix or npipe sockets). A remote engine (an SSH or TCP context, `DOCKER_HOST` pointing elsewhere) needs `--context NAME` and the user's yes for that engine: it may be production.
- The project sections refuse the filesystem root and the home folder, and skip `build` and `cache` in a folder with no git repository and no project file. Run the tool from the project root; for the machine-wide sections alone use `--only lang,docker`.
- crew-guard treats the dry run as read and `--apply` as destroy: strict mode blocks the apply step and ask mode asks. When it is blocked, do not work around it: show the exact command and ask the user to run it with `!` at the start of their message.

## Sections
| Section | Removed by default | Kept (reported) |
|---|---|---|
| `worktrees` | Merged into the default branch (or same tree: squash merge), clean, unlocked, not in use, untouched for a day, inside the project; its branch too. Entries whose folder is gone are pruned, with their merged branch | Locked, in use, unmerged commits, uncommitted changes, ignored files that are not build output (a local `.env`, a database), touched within a day, outside the project. Any worktree outside `.cache/<YYYYMMDD>_worktrees/` is flagged |
| `branches` | Local branches merged into the default branch | Default and protected names (`main`, `master`, `develop`, `release/*`, `hotfix/*`, `local/*` ...), checked-out branches, unmerged branches, every remote branch |
| `build` | `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `*.egg-info`, `.tox`, `.next`, `.turbo`, coverage files, Go test binaries, and similar tool caches; `dist/`, `build/`, `target/`, `coverage/`, other generated output folders, and Go binaries when git ignores them | Tracked files, nested repositories, symlinks. Virtual environments and `node_modules` only with `--deps` |
| `cache` | `.cache/` entries untouched for `--keep-days` (7); empty folders. Entries untouched for a day and not named `<YYYYMMDD>_<topic>` are renamed into that layout | Named by a project file (tracked or untracked, `CLAUDE.md`, `CLAUDE.local.md`, `.claude/` instructions), listed in `.cache/KEEP`, in use, holding worktrees, named like a credential or backup, holding a file named like a credential, a mount point, or a git clone (a repository with a remote: report-only, remove it by hand once pushed), recent |
| `lang` | Go build cache over `--go-cache-limit` (5 GiB) when no Go build runs, golangci-lint cache, unused uv entries, pip cache, unreferenced pnpm packages. Each tool runs from the filesystem root with its cache folder passed explicitly and printed, so a project's config cannot point it elsewhere | Go module cache (only with `--deps`), npm cache (reported), a uv folder without `CACHEDIR.TAG`, anything whose tool is running |
| `docker` | Dangling images; tags older than the newest `--keep-tags` (2) of a repository and older than a day; exited testcontainers; anonymous volumes; compose networks; build cache unused for 24 h | Images any container uses, newest tags, images this project's files pin, named volumes, hand-made networks, stopped containers, remote engines |
| `trash` | Only with `--trash`, never by default: every entry of the project's `trash/` (in a project only) | A symlink in `trash/` (never followed); a folder holding a mount point |

Docker is machine-wide: every local engine, each counted once even when several contexts point at it. Two consequences to state in the report: an anonymous volume of a stack that is down goes with the other anonymous volumes, and a superseded tag of a locally built image cannot be pulled back, only rebuilt.

## Procedure
1. **Survey.** `ccrew cleanup --json` (add `--only worktrees,cache` and so on to narrow). Note `disk_free.before`.
2. **Review `.cache`.** For each `remove` or `move` line, decide whether the project still needs the entry: a tool, a log the project keeps on purpose, evidence of an open finding, an export someone made by hand. If it does, add its name or a glob to `.cache/KEEP` (one per line, `#` comments) and run the dry run again. When unsure and the entry is large or old, ask; otherwise keep it.
3. **Review the rest.** A `keep` line that blocks a big win (a worktree with uncommitted work, an unmerged branch, an orphaned named volume whose compose folder is gone) goes to the user with options and a Recommendation. Never force it.
4. **Apply.** `ccrew cleanup --apply` with the same options. Pass an opt-in only after the user's yes to the listed items.
5. **Verify.** Exit 0 means every action ran; exit 5 lists the failed ones with their message. Run the dry run again: what remains must be only `keep` and `info` lines, or explained.
6. **Report** in one table: section, items removed, space freed (the tool's numbers; images and caches are estimates), what was kept and why, and the free disk before and after. List the decisions that wait on the user.

## Worktrees
Worktrees belong in `.cache/<YYYYMMDD>_worktrees/<name>/`: `git worktree add .cache/<YYYYMMDD>_worktrees/<name> -b <branch>`, and give the agent that path. `.cache/` is git-ignored, so the main checkout stays clean, and this section removes the worktree once its branch is merged. A worktree elsewhere is flagged; move an idle one with `git worktree move <path> .cache/<YYYYMMDD>_worktrees/<name>`.

## Quality checklist
- [ ] A dry run was read before `--apply`, and `.cache` remove and move lines were judged one by one.
- [ ] Every opt-in had the user's yes for the listed items.
- [ ] `--trash --apply` ran only after the user's yes to the dry-run list, in either delete mode.
- [ ] Nothing the tool kept was removed by hand; no remote branch, tag, or named volume went without a yes.
- [ ] The report gives space freed, free disk before and after, what was kept and why, and the open decisions.

## Pitfalls
- Running `--apply` straight away: a hand-made export in `.cache/` older than 7 days goes with the scratch.
- Treating "unused" as "unneeded" for named volumes: a stack that is down still owns its data.
- Running a blanket `docker system prune -a --volumes` instead: it removes named volumes, pinned base images, and other projects' leftovers the tool keeps.
- Cleaning while a build runs: the tool skips the Go cache, the uv cache, the pnpm store, and the Docker build cache while their tools run; run it again later.
- Pasting a process's command line into the report: the tool names a busy program by name and pid only, because command lines can carry secrets. Keep it that way.
