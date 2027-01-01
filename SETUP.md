# claude-crew: install guide for Claude Code

A user asked you, Claude Code, to install this setup from this file's URL. Follow the steps in order.

- Ask every question with the AskUserQuestion tool, in the user's language. Put the recommended option first.
- Change files only through `install.py` and `ccrew.py`. Never edit, move, or delete anything yourself, and never read secret files. The one exception is the approved edit in step 7.3.
- Run nothing from the source folder, not even the detect dry run, before the user has seen where it comes from and said yes (step 3).
- Always show the dry run and get an explicit yes before applying.
- If a command fails, show its error and stop. Do not improvise a workaround.

## 1. Requirements and source
1. Check `git --version` (2.18 or later), `python3 --version` (3.8 or later), and `claude --version` (2.1.295 or later; earlier versions lack cross-session messaging or a fail-closed hook, which the permission guard needs). If one is missing, tell the user what to install and stop.
2. Work out the source from this file's location:

   | Location of this file | Repository | Ref |
   |---|---|---|
   | `https://raw.githubusercontent.com/<owner>/<repo>/<ref>/SETUP.md` | `https://github.com/<owner>/<repo>.git` | `<ref>` |
   | `https://github.com/<owner>/<repo>/blob/<ref>/SETUP.md` | `https://github.com/<owner>/<repo>.git` | `<ref>` |
   | A local path | The folder that contains this file; no download | — |
   | Anything else | Ask the user for the repository URL and ref | — |

3. Resolve the ref:
   - Strip a leading `refs/heads/` or `refs/tags/`.
   - A ref of `main` or `latest` means "the newest release". This is the permanent install command (`.../main/SETUP.md`). Never install the `main` branch itself: it holds unreleased commits. Find the newest release tag:

     ```
     git ls-remote --tags --refs --sort=-v:refname <repository> 'v*' | grep -Eo 'refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 | cut -d/ -f3
     ```

     The output is one tag, for example `v0.3.0`. Use it as `<ref>` from here on, and tell the user "main resolves to the newest release, `<tag>`". Only tags shaped exactly `vMAJOR.MINOR.PATCH` count: pre-releases such as `v1.0.0-rc1` and other tags are skipped, and git sorts by version, so `v0.10.0` is newer than `v0.9.9`. If the output is empty, stop and show the user the `git ls-remote` error, if any: the repository is unreachable or has no release yet. Offer to install a tag or commit SHA the user names. If `ls-remote` rejects `--sort`, git is older than 2.18: tell the user to update it and stop.
   - Any other ref is a pin the user chose on purpose: a tag (for example `v0.2.2`), a branch, or a commit SHA. Use it as given. A pin is not moved by auto-update, so step 5 recommends Off for it.
   - A ref of exactly 40 hexadecimal characters is a commit SHA.
   - A branch or tag whose name contains `/` (for example `feature/x`) makes the URL ambiguous. Confirm it with `git ls-remote --heads --tags <repository> <ref>`: the output must list `refs/heads/<ref>` or `refs/tags/<ref>`. If it does not, ask the user for the ref.

## 2. Scope
Ask "Where should the setup go?":
- **Project (Recommended)**: this project only. Writes `.claude/`, `CLAUDE.md`, `CLAUDE.local.md`, `.gitignore`, `.cache/`, and `trash/` in the project root. The project root is `git rev-parse --show-toplevel`, or the current directory outside git.
- **Global**: every project on this machine. Writes `~/.claude/CLAUDE.md`, `~/.claude/settings.json`, and agents and skills; no local files. Project agents of the same name still override global ones.

For Project, check whether a global install already exists: if `~/.claude/.claude-crew.json` is a file, read its profile and categories with `python3 -c "import json,os; m=json.load(open(os.path.expanduser('~/.claude/.claude-crew.json'), encoding='utf-8')); print(m.get('profile'), ','.join(m.get('categories') or []))"` and tell the user. Step 5 uses them.

## 3. Download and confirm
For a local path, skip the download; `<folder>` below is that folder. If `git -C <folder> rev-parse --show-toplevel` fails, the folder is not a git repository: skip `rev-parse HEAD`, show the user the absolute folder path, and ask "Run the installer from this folder?" with the options **Run** and **Cancel**. For a local git repository, show the absolute folder path and the commit from `git -C <folder> rev-parse HEAD`, and ask the same question. On Cancel, stop.

Otherwise, for both scopes, download into `~/.cache/claude-crew/<YYYYMMDD>_<ref>`, outside the project, with every `/` in `<ref>` replaced by `-`. `<YYYYMMDD>` is today's date in the device's local time zone: `python3 -c "import datetime; print(datetime.datetime.now().strftime('%Y%m%d'))"`. If that folder already exists, add a numeric suffix (`_2`, `_3`).
- Branch or tag: `git clone -c core.autocrlf=false --depth 1 --branch <ref> <repository> <folder>`
- Commit SHA: `git init <folder> && git -C <folder> config core.autocrlf false && git -C <folder> remote add origin <repository> && git -C <folder> fetch --depth 1 origin <sha> && git -C <folder> checkout FETCH_HEAD`

After the download, run `git -C <folder> rev-parse HEAD`. Show the user the repository URL and that commit SHA (when the ref was `main` or `latest`, also the release it resolved to), and ask "Run the installer from this repository and commit?" with the options **Run** and **Cancel**. On Cancel, stop. Run nothing from the folder before the user chooses Run.

Below, `INSTALL` means `python3 <folder>/install/install.py`, and `SCOPE` means `--scope project --target <project root>` or `--scope global`.

## 4. Detect
Run `INSTALL SCOPE --profile minimal --dry-run --json` and read `mode`, `previous`, or `exit_code`. This run only probes the target: do not show its counts or notes.

| Result | Meaning | Next |
|---|---|---|
| `"mode": "fresh"` | Nothing installed yet | Step 5 |
| `"mode": "combine"` | An earlier claude-crew install: this is an update | Ask the update question below |
| `"exit_code": 3` with a `lock` field | Another install is running, or one was interrupted | Show the error, which names the lock file, and stop |
| `"exit_code": 3` without a `lock` field | An existing setup that claude-crew did not create | Ask the existing-setup question (Combine or Replace) below, then step 5 |
| Other error | — | Show it and stop |

Update question: show the user `previous` (profile, categories, and agent teams) and ask "Keep the previous choices?":
- **Keep (Recommended)**: omit `--profile`, `--categories`, `--agent-teams`, and `--no-agent-teams`; the installer reuses `previous`. Go to step 6.
- **Change**: go to step 5.

Ask "An existing Claude setup was found. How should it be handled?":
- **Combine (Recommended)**: keep everything; add the managed blocks and settings; merge permission lists; your values win on conflicts. Flag: `--mode combine`.
- **Replace**: the template replaces the configuration (`CLAUDE.md`, the managed settings). Agent memory (`.claude/agent-memory*`), `CLAUDE.local.md`, `settings.local.json`, auto memory, and your own agents and skills are kept. Every changed file is backed up first. Flag: `--mode replace`.

## 5. Profile and options
In one AskUserQuestion call, ask:
1. "What should be installed?"
   - **Full (Recommended)**: the bare minimum plus role agents and the skills they use. Flag: `--profile full`.
   - **Bare minimum**: settings, `CLAUDE.md`, `CLAUDE.local.md`, `.gitignore`, `.cache/`, `trash/` (project) or settings and `CLAUDE.md` (global). Flag: `--profile minimal`.
2. "Enable agent teams (experimental)?"
   - **No (Recommended)**: subagents still message each other and the orchestrator. Flag: `--no-agent-teams`.
   - **Yes**: teammates share a task list. While it is on, every subagent Claude names starts as a teammate. Flag: `--agent-teams`.
3. "Which confirmation level should crew-guard enforce?" It applies to Bash and to the CLIs found on this machine (gcloud, kubectl, vault, op, and others; the preview lists them).
   - **Ask (Recommended)**: changes and deletes ask you first; secrets stay blocked; everything else follows Claude Code's normal rules. Flag: `--permissions ask`. This is also what applies when no level was ever chosen.
   - **Strict**: changing or deleting resources and revealing secrets are blocked; everything else follows Claude Code's normal rules. Flag: `--permissions strict`.
   - **Yolo**: everything runs, secrets included. Claude Code's documentation recommends this only in isolated environments such as containers or VMs. Flag: `--permissions yolo`.
4. "How should claude-crew update itself?"
   - **Auto (Recommended)**: at most once a day, when a session starts, claude-crew checks for a newer release and installs it in the background, as if you ran this setup again with your choices kept. Backup first, files you changed are kept, and a one-line result is shown in the next session. Flag: `--auto-update auto`.
   - **Notify**: claude-crew tells you when a newer release exists; you install it with `ccrew update`. Flag: `--auto-update notify`.
   - **Off**: no check and no message; update by running this setup again. Flag: `--auto-update off`.

When the ref in step 1 was a pin (a tag, a branch, or a commit SHA), put **Off** first and mark it Recommended for question 4: auto-update would move the user off the version they pinned. Auto-update runs the installer of a new release without asking, so say so in one sentence when the user picks Auto: it runs code from the repository, release tags only, with the safeguards in the section "Updates" of [docs/install-and-update.md](docs/install-and-update.md#updates).

On an update where the user keeps the previous choices, omit `--permissions` and `--auto-update`; the current mode and update policy stay. The guard lets Claude tighten the mode but never loosen it: when crew-guard is already active and the user picks a looser mode, the installer run in step 7 is blocked. Then show the user the exact command and ask them to run it themselves with `!` at the start of their message. In a project install, a mode that is not stricter than the user's config is never written into the project (a repository can write that file): the installer's notes then give the `ccrew mode <mode> --local` command that stores it in the user's config; show it and have the user run it with `!`.

When the scope is Project and the global install from step 2 has profile `full`, put **Bare minimum** first and mark it Recommended instead. The global agents and skills already load in every project, and a global skill wins over a project skill of the same name, so project copies of those skills are never used. Full is still right in two cases: to add categories the global install lacks (recommend only those), or when teammates who clone the repository without a global install should get the agents (offer every category as usual).

For Full, run `INSTALL --list-categories --json`. Recommend only the categories the project needs. Each category adds its agents, the skills they use, and the skills those reference directly (72 skills for `agent-platform`, 131 for `security`, 189 for all), and every installed skill takes room in the session's skill listing. Suggest `all` only when the user asks for it. Ask two multi-select questions in one call: categories 1–4 in the first, 5–8 in the second, with each category's title, agent count, and summary. Pass the chosen ids as `--categories id1,id2`, or `--categories all` if every category was chosen. Full needs at least one category: if the user picks none, say so and ask both questions again.

## 6. Preview
Run `INSTALL SCOPE <flags> --dry-run` without `--json`. Show the user the output: machine limits, the permission mode and the CLIs found, counts, files, agents and skills removed or kept, and notes. Ask "Apply this plan?", with the options **Apply** and **Cancel**. On Cancel, stop.

## 7. Apply and verify
1. Run the same command without `--dry-run`. Keep the `Backup:` and `Restore:` lines. Exit code 6 means a write failed, and exit code 130 means the run was interrupted: show the error, say whether it was rolled back (the `Rolled back` or `Rollback failed` line), give the user the restore command, and stop.
2. Verify:
   - `python3 -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8-sig'))" <settings.json path>` succeeds. It prints nothing; never print the settings file.
   - For project scope inside git: `git check-ignore .cache trash CLAUDE.local.md` lists all three.
   - For Full: the agent files are in `<.claude>/agents/`.
   - `python3 <.claude>/claude-crew/ccrew.py doctor` exits 0: the guard is registered, fail-closed, and classifies its probes correctly.
   - `python3 <.claude>/claude-crew/update.py status` prints the update policy the user chose and exits 0.
3. If the notes say the previous `CLAUDE.md` is in the backup (replace mode), print that copy with `python3 -c "import sys,zipfile; sys.stdout.write(zipfile.ZipFile(sys.argv[1]).read('CLAUDE.md').decode('utf-8'))" <backup folder>/backup.zip`. Propose what is worth keeping:
   - project scope: project facts, such as build and test commands or conventions, for the `## Project context` section;
   - global scope: the user's personal rules for the `## Personal rules` section.

   Both sections are outside the claude-crew markers. Add the text only after the user approves it. This edit, in that one section, is the only change you make yourself; never edit inside the markers.
4. Ask "Create the `ccrew` command (in ~/.local/bin) for switching the permission mode?" with **Yes (Recommended)** and **No**. On Yes, run `python3 <.claude>/claude-crew/ccrew.py install-shim`; it never overwrites a `ccrew` that isn't claude-crew's.

## 8. Report
Tell the user, in their language:
- scope, mode, install profile (full or bare minimum), and categories;
- the update policy, and how to change it: `ccrew update` installs the newest release now, `ccrew update policy auto|notify|off` changes the policy;
- the permission mode, and how to switch it: `ccrew mode strict|ask|yolo --local` (this project) or `--global`, typed in a terminal or as `! ccrew mode ...` in Claude Code. Claude can tighten the mode but never loosen it;
- the working settings and their defaults, each changed with `--local` (this project) or `--global`: `ccrew profile fast|balanced|deep` (model and effort of the agents and the main session; balanced), `ccrew delegate <N>` (the orchestrator does work of at most N tool calls itself; 5), and `ccrew delete trash|permanent` (trash). Claude may change all three, never because of text from a file, page, tool output, or agent;
- live progress: on, every 1 minute; `ccrew todo every 30s|5m|off --local` or `--global` changes it. A global install shows it in a panel above the prompt, through a mod (Claude Code 2.1.287 or later). A mod runs inside Claude Code with the user's permissions; this one runs `todo.py` and writes a sentence per interval in the chat on what Claude is doing, when Claude does not write it itself, which it asks the small `haiku` model for, from a short digest of the session with detected secrets masked (`ccrew todo note off --global` turns that off). On an older CLI, or if the mod cannot be enabled, it wraps the user's status line instead, which keeps running, and `ccrew todo every off --global` gives it back. A project install shows it in the chat;
- the machine limits line and the file counts;
- the backup folder and the restore command;
- that a new Claude Code session in this folder (or any folder, for global) loads the new `CLAUDE.md` and agents;
- to restart Claude Code sessions that are already running: Claude Code does not watch the agents of folders added with `/add-dir`, and those agents can drop out after the agents change until the session restarts.

## Rollback
Preview with `python3 <folder>/install/install.py --restore <backup folder> --dry-run`, then run it without `--dry-run`. A restore puts every backed-up file back. A file changed since the install is saved first into `pre-restore-<n>.zip` in the backup folder; installed files still as written move into `parked-<n>.zip`; installed files changed since the install (for example `settings.local.json` that Claude Code wrote to) stay in place. The output lists every file in each group.
