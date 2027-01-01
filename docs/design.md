[claude-crew](../README.md) / Design

# Design

## Design decisions
| Decision | Choice | Reason |
|---|---|---|
| Packaging | One source (`agents/`, `skills/`), two delivery paths: the installer copies into `.claude/` with bare names; the plugin loads them scoped | The installer allows category selection and project-over-global precedence; the plugin suits quick trials |
| Permissions | One PreToolUse hook (crew-guard) decides from a mode file; no mode rules in settings | Settings rules merge across files and a deny or ask in any file always applies, so a project could never be looser than the global setting. Your config decides, per project or globally; a project-folder file may only tighten, because a repository can write it; it fails closed |
| Installer | Python 3.8+ standard library, plan first, backup before write, managed blocks, manifest with hashes | Deterministic, testable (2,276 tests), reversible with one command |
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
├── install/guard/               crew-guard: crew_guard.py is the small entry that every tool call runs, guard_core.py the guard, guard_*.py its modules, guard_cache.py its compiled code; the ccrew command and its tools (todo.py: live progress); the CLI catalog (permissions.json)
├── install/test_guard.py        guard classification tests
├── install/test_guard_cache.py  the guard's compiled code: used for exactly these files and this Python, else the source decides
├── install/test_guard_modules.py how the guard loads its own modules: deny when one is missing or broken, only the real file
├── install/test_runaway.py      runaway-shell check tests (pgrep -f self-match, unbounded loops, never-ending commands)
├── install/test_own_processes.py kill -0 and stopping the session's own processes (fake process tables)
├── install/test_definitions.py  alias and zsh function definitions classified by their value
├── install/test_hidden_verb.py  a verb behind `--` or an option (ccrew -- mode yolo)
├── install/test_exec_flags.py   read programs whose flags start a program (rg --pre)
├── install/test_option_paths.py a runtime path carried by an option or assignment (dd of=, --out=, -tX)
├── install/test_rebinding.py    hash, set -A, and command-table assignments classified by their target
├── install/test_lexer.py       the shell lexer: where nested commands end, ANSI-C escapes, arrays, glob groups, limits
├── install/test_unsure.py       text the shells read differently or evaluate later: raw sweep, quoted subscripts, unreadable text
├── install/test_unreadable.py  a command the guard cannot read, or not in full, runs in no mode without a question
├── install/test_indirection.py  indirection (${!n}, ${(P)n}), assignments in expansions, namerefs
├── install/test_options.py      the option reader and the awk and sed scanners
├── install/test_option_classes.py the classes that options, awk programs, and sed scripts get
├── install/test_variables.py    every way to set a variable, crossed with a risky name of each kind
├── install/test_continuations.py line continuations inside words and operators, in both shell readings
├── install/test_deny_reasons.py the text of a locked deny: every cause, each file once, and a way forward
├── install/test_guard_paths.py  the matcher for claude-crew's own folder, and its look-alikes
├── install/test_runtime_globs.py a glob that is meant for that folder (`claude*`) counts as the folder
├── install/test_guard_runtime_folder.py how that folder is protected: roles of words, links made in the command, edits
├── install/test_guard_moves.py  what programs that move, copy, or list files do with their words
├── install/test_inert_commands.py everyday commands that only read and stay free
├── install/test_differential.py the harness of scripts/guard_diff.py, and a fixed sample of it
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
├── install/test_todo.py         live progress tests
├── install/categories.json      8 categories and their agents
├── templates/                   CLAUDE.md, CLAUDE.local.md, project-context.md, global-personal.md, settings, .gitignore entries
├── .gitattributes               LF line endings for text; binary rules
├── .claude-plugin/plugin.json   plugin manifest
├── agents/                      36 agent definitions
├── skills/                      189 skill folders: SKILL.md plus optional templates
├── scripts/check-catalog.py     catalog consistency checks
├── scripts/guard_diff.py        differential fuzz of the guard against real shells
├── scripts/release.py           writes SHA256SUMS
├── SHA256SUMS                   checksums of every file the installer reads
├── LICENSE                      MIT
├── NOTICE.md                    copyright, trademarks, interoperability, privacy
├── README.md                    summary and documentation index
├── CHANGELOG.md                 changes per release
└── docs/                        documentation pages
```

## How crew-guard works
crew-guard gives every tool call one class: read, unknown, change, destroy, secret, or locked. The class and the [permission mode](modes-and-switches.md#permission-modes) give the decision. It only reads the text of a command and, for links and folders, the disk; it runs nothing.

| Module (`install/guard/`) | Job |
|---|---|
| `crew_guard.py` | The entry that every tool call runs: loads the modules below, from compiled code when it matches the files |
| `guard_core.py` | The guard: finds the mode, gives each call its class, checks the delete hard limits and runaway shells, and writes the decision and its reason |
| `guard_repo.py` | The one exception to the delete hard limit: whether a repository may go while confirmation is yolo and agent decision is auto |
| `guard_lexer.py` | Splits a command into simple commands, and finds the commands nested in it (`$(...)`, `${...}`, heredocs, arithmetic). Knows where bash and zsh read a word differently |
| `guard_paths.py` | One matcher for claude-crew's own folder in any spelling, and for links to it that the same command makes |
| `guard_options.py` | Reads the options of a program from a table: which one writes a file, runs a program, or loads code. Also scans awk programs and sed scripts |
| `guard_vars.py` | Every way a shell sets a variable, which names are risky (`PAGER`, `LD_PRELOAD`, `PATH`, ...), and which values the command gives them |
| `guard_moves.py` | What programs that move, copy, or list files do with their words, also through `find`, `fd`, `xargs`, and `parallel` |
| `guard_lazy.py` | Builds regular expressions and imports only when a call needs them |
| `guard_cache.py` | Writes and checks the compiled code of the guard |

The data is in `permissions.json`: the CLI catalog, the options, and the risky variables. The guard loads its modules by their exact path, from the source or from compiled code that matches it, so a file planted elsewhere cannot replace one. When a module is missing or broken, every call is denied.

**The reading rule.** All checks follow the same four steps:
1. A command is split into its simple commands, the nested ones included. Each one is judged.
2. A word can have more than one reading: bash and zsh differ, a variable has several known values, a placeholder stands for each listed path, an option may take the next word or not. Every reading is judged. A further reading is added to the ones before it and never replaces one, so it can only raise the class.
3. The worst class counts, for each simple command and for the whole.
4. What the guard cannot read, or what would take more work than its limits allow, never counts as a read. A command it cannot read is a destroy; yolo denies it too, and every mode denies it when it may touch claude-crew's own folder. A path it cannot work out counts as claude-crew's own folder when it may lead there.

A program or an operand that is only unknown (`mv "$f" out`) is not unreadable: it keeps the class of the program.

Two short lists of exceptions keep everyday reads free: a literal `jq`, `yq`, `grep`, or `rg` command whose text happens to look like a shell table (`jq '.functions[0]' f.json`), and commands whose every part only reads claude-crew's own folder. They hold only for text that every shell reads the same way.

## Live progress hooks
`todo.py` runs three hooks, each with a 10 s limit. They never block, decide, or exit non-zero; on any error they print nothing.

| Event | Command | What it does |
|---|---|---|
| UserPromptSubmit | `todo.py prompt` | Resolves the setting, the crew switch, and which install owns the hooks into the session's state; resumes a paused clock; gives Claude one line about the open list, or a reminder to make one |
| PostToolBatch | `todo.py tick` | Shows the chat block when it is due and no panel or status line shows the list; reminds Claude once when a prompt's work has no list, once when a step runs over twice its estimate, and once per prompt when steps that run together are worked one by one |
| Stop | `todo.py stop` | Pauses the clock, unless a background task still runs; prints nothing |

`tick` and `stop` run often, so they import only `json`, `os`, `sys`, and `time` and read only the state file. They ignore subagents.

A step names what it waits for (`after`); a circle is refused and the list keeps every step behind what it waits for, so one forward pass gives the longest path. The count of one-call batches for the reminder is kept in the state. The [parallel work](modes-and-switches.md#parallel-work) rule itself is a line of the session context, present while the crew is on whatever `todo_every` says; it is an instruction, and no hook enforces it.

**The panel.** `install/guard/band/` (installed as `<runtime>/band/`) is a marketplace folder with one plugin, `ccrew-progress`. It is a mod: it runs inside Claude Code with the user's permissions. It holds no estimate logic: it runs `todo.py` through an argument list, never a shell string. `rows` runs at most once a second; `rows --json` with `--max-rows N` gives the view and its text, the headline (`line`), and the running steps (`running`). The band view draws at most 6 rows; the table view, the default, is drawn with the native `Markdown` element. `settings --json`, asked at each turn start and end, gives the interval and whether the sentence is on (`sentence`). A global install on Claude Code 2.1.287 or later enables the panel; otherwise the status line is wrapped. Never both. `prompt` stores which of these exists, so the chat block appears only where neither does.

**The sentence.** With `todo_note` on, Claude tells the person in the chat what it is doing. `tick` asks for it once per interval through `additionalContext` (`told` in the state holds the last time), 15 seconds after the prompt at the earliest, so it reaches every program that shows the transcript. A hook only speaks after a batch of tool calls, and the terminal's focus view hides text between tool calls. So a terminal session (`CLAUDE_CODE_ENTRYPOINT=cli`) with the panel is not asked (`asks`), and the mod writes there alone. Every other session is asked, a background one (`CLAUDE_JOB_DIR`) included, and there the mod fills only the intervals in which Claude wrote nothing (`shared` in `settings --json`).

**The mod's line.** While a turn or a background agent runs and `todo_note` is on, the mod asks the small model (`haiku`) 15 seconds after the start and then once per interval, through the session's own provider and account, and only when something new happened. It sends the last request, the running steps, Claude's last message, the last few tool calls, and what the running agents do, each cut short and with detected secrets masked, and takes at most 120 tokens back. What the small model reads is marked as data. Only a text between `<update>` and `</update>` that ends its answer counts, so a model that thinks aloud shows nothing; one with a link or a command in it is dropped. The rest goes into the chat with `$.ui.log` as one line of plain text: the CLI keeps it in the session's file as a notice and never sends it to the main model. The panel never holds it. Three failures in a row end the requests for the session.

| Stored file | Holds |
|---|---|
| `~/.cache/claude-crew/todo/<session>.json` | The session's list and setting (`$CLAUDE_CREW_CACHE` replaces `~/.cache/claude-crew`) |
| `~/.cache/claude-crew/todo/history.json` | At most 20 pairs of estimated and actual seconds, numbers only |
| `<runtime>/statusline.json` | Your own status line object, so `off` can give it back (global install without the panel) |

The folder is mode 0700 and the files 0600, replaced atomically; a symlinked folder or file is refused. The settings are `todo_every`, `todo_view`, and `todo_note` in `<config>/claude-crew/prefs.json`.

## Authoring rules
**Agent file.** Frontmatter in this order: `name` (equals the file name), `description` (one paragraph: when to use, what it does, what it does not do), `model` (family alias) and `effort` (both equal to the agent's group in the `balanced` profile: `PROFILE_TABLE` in `install/guard/prefs.py`, checked by `install/test_prefs.py`; a new agent gets a group there first), `tools` (least privilege), `skills: [operating-principles]`, `memory: project`, `color`. Body sections, all required: opening paragraph, Reasoning, Responsibilities, Skillset (fully qualified names), When invoked (steps 4–6 standard), Boundaries, Output, Memory.

**Skill file.** `name` equals the folder name; `description` states what it does and when to use it, kept to 250 characters or fewer so more skills keep their description in the session's skill listing (hard limit 1,536). Sections: Rules and Procedure as needed, Output, and always Quality checklist and Pitfalls. Under 500 lines; long templates go to a sibling file linked relatively.

**Never name a skill** after a built-in or common skill: `security-review`, `simplify`, `init`, `run`, `loop`, `schedule`, `review`, `debug`, `help`, `plan`, `status`, `cleanup`, `verify`, `doctor`, `batch`, `ship`, `dataviz`, `systematic-debugging`, and similar.

**Diagrams** are always plain Mermaid in a fenced `mermaid` block: no colours, `style`, `classDef`, or HTML in labels.

**After every change** run `python3 scripts/check-catalog.py`, only the tests that cover the changed code and its direct dependents (the full suite only when the user asks), and `python3 scripts/release.py` to refresh `SHA256SUMS`; the installer refuses a source whose checksums do not match or whose files are missing from `SHA256SUMS`.

**Facts with versions** (standards, frameworks, vendor features) are verified live and cited with the access date. Thresholds that no standard sets are labelled as guidance.

**Jurisdiction-neutral.** The plugin is used in many countries, so no rule defaults to one country's or region's law, regulator, identifier format, currency, or language. Rules say "the applicable law" or "the jurisdictions in scope", and obligations come from `regulatory-mapping`, confirmed by counsel. Specific laws appear only as labelled examples that span several regions (for example EU and UK, the Americas, and Asia-Pacific), never as a single-country list. National identifier, phone, and currency patterns are configurable per jurisdiction, with examples from several countries. Legal text is paraphrased in English. International standards (ISO/IEC, OWASP, PCI DSS, WCAG, NIST frameworks) are fine as references.

## Verification
| Check | Command | What it proves |
|---|---|---|
| Catalog consistency | `python3 scripts/check-catalog.py` | Every table skill exists; names match folders; required sections and standard lines present; links resolve, including relative links and heading anchors in the root and `docs/` pages; README links every `docs/` page and the changelog; orphan skills listed (only the `ccrew-*` slash-command skills are expected there); no collision-prone references; skill descriptions of 250 characters or fewer; every `agent-crew:` reference names an existing agent or skill; every agent has a routing row; README agent and skill counts match; no fields plugins ignore. Exits 1 on any issue |
| Plugin validation | `claude plugin validate .` | Manifest and components load |
| Installer tests (full suite, only when the user asks) | `python3 -m unittest discover -s install -p 'test_*.py'` | 2,276 tests before 0.5.0: installer (304: fresh, combine, replace, update, restore safety, rollback, lock, symlinks, managed blocks, line endings and BOM, machine limits, guard, update, decision-mode, and watchdog hooks, skill-rename migration, symlink-safe removals, project mode files, SETUP.md rules), guard (830 tests: the main suite, including every bypass from the appsec reviews, plus one suite per module and per topic, listed under Repository layout), ccrew (40), updater (81, local bare repository, installer notes), session mover (116), agent watchdog (161), cleanup (90 plus 21 independent QA tests: temporary repositories and a fake Docker engine, one negative test per review finding), progress (117: status words, ID patterns, roll-up, commit tokens and ranges, pace, cumulative estimates and working-day maths, discovery, control characters, read-only proof, temporary repositories and a fixed clock), decision mode (140: scope precedence, set and show, approve and revoke validation, corrupt files, hook, atomic 0600 writes, project and global installs, git-tracked local files, the auto-mode ask gate), crew switch (104: scopes and precedence, prompt words, the Agent, Skill, and schedule gate, name resolution, schedule stores, hooks in both scopes), GPU probe (198: renderer decisions per vendor, candidates per OS, arch, container, and WSL, hybrid preference, cache key and validation, timeouts, modes, CI, util parsers; fake machines and a fake Playwright package, no browser), profile, delegation threshold, and delete mode (73: scope precedence, the agent hook's fill and fail-open, effortLevel writes, SessionStart lines, shadow warnings, the change log, the group table against the frontmatter), agent rules (1: a weakened security control is NO-GO) |
| Guard against real shells | `python3 scripts/guard_diff.py install/guard --rows N --seed N` | Random harmless text runs in bash, dash, and zsh; the guard judges the same text with a delete in the place of the harmless part and must not class it lower than the shells show. `--baseline` compares with an older guard. Release run of 0.4.9: seeds 126, 137, 148 (51,000 rows), 8 misses, 4 lower than 0.4.7 and fixed, 4 equal to 0.4.7; the run was made before the last changes, and seed 159 stopped with an error of the harness. |
| Guard end to end | `python3 install/e2e_guard.py` | 14 checks on real Claude Code (claude -p, haiku): each mode with read, destroy, and secret calls; default ask; the model cannot loosen the mode; a broken guard blocks every call; a mode switch reaches a running session |
| Checksums | `python3 scripts/release.py --check` | `SHA256SUMS` matches the files |
| Runtime probe | `claude -p --plugin-dir . --model haiku -- "Delegate to agent-crew:<agent> …"` asking for the model used, skills visible, and instruction conflicts | The alias resolves to the newest model, every table skill is visible, no conflicting instructions |

At build time all 36 agents were probed: every one resolved to the expected model and saw every skill in its table; the instruction conflicts the probes found were fixed.

## Known limitations
**crew-guard**
- Rebinding command names through the shell (aliases, hash, name tables, indirection) is checked fail-closed, best effort; the guard cannot see what a sourced file or a script defines.
- crew-guard trusts claude-crew's own tools (`ccrew`, `sessions.py`, `update.py`, `agent_watch.py`, `cleanup.py`, `progress.py`, `decide.py`, `crewoff.py`, `prefs.py`) only in their real place: a bare `ccrew` or the file PATH runs for it, and scripts inside `<config>/claude-crew/`, `<project>/.claude/claude-crew/`, or the guard's own folder. A same-named file anywhere else is classified like any other program, and after a `cd` in the same command a relative path is never trusted.
- crew-guard reads the command text Claude writes, and shell text can be written in endless ways. It was hardened through independent bypass reviews and random tests against real shells, but no text classifier is complete. That is why strict never approves anything and asks about whatever it cannot classify. The guard can't see what a script or interpreter does: `python3 deploy.py`, SQL in a file, or a program that calls `kubectl` itself. In strict those are asked about, and in ask they get Claude Code's normal prompts. Secret detection covers file readers, the Read tool, and MCP path inputs, not every program that can print a file.
- Text that is put together from pieces inside code, or that comes from a file, a pipe, or another program, is not seen. This also holds for text piped into a shell: `echo 'rm -rf ~' | bash` (or `sh`, `zsh`) is a destroy, but the guard does not read what the pipe feeds the shell, so no hard limit applies and yolo runs it. Accepted by the owner on 2026-12-25, to be reviewed by 2027-03-31.
- The delete hard limits check `rm`, `rmdir`, `unlink`, `shred`, and `srm` (directly or behind a wrapper), and `find -delete`. Not covered, so they keep their usual class (yolo runs them): `rsync --delete`, `mv`, `git clean`, and code (`python3 -c 'shutil.rmtree(...)'`), except on claude-crew's own folder (next item). Also open: zsh `AUTO_CD` (a bare folder name changes the folder, so a later relative delete is judged from the wrong place). A delete glob that now matches a repository is locked like its path. Do not rely on the guard to stop a delete the working agreement forbids.
- claude-crew's own folder is also locked against moves: `mv`, `rename`, `trash`, `gio trash`, `mmv`, `zmv`, `rsync --delete` and `--remove-source-files`, also through a link, `find -exec`, `fd -x`, `xargs`, and `parallel`, when they take away that folder, one that holds it, or something in it, or put another `claude-crew` in its place. Not covered: moves by code (`python3 -c 'shutil.move(...)'`), names that only a file or another program knows (`xargs -a list mv -t z`, `locate`, a name that `sed` changes on the way), a name put together from two substitutions (`~/.$(echo cl)$(echo aude)`), the folder of a found file when a loop takes it with `mv "$(dirname "$f")"` (a rule for it would also stop `mv "$f" "$(dirname "$f")/new"`), a list that `xargs -d` splits at another character, options of `parallel` that are set outside the command (its configuration file, or `PARALLEL` in the environment) or that an unquoted value brings along (`-j $N` where `N` holds more than a number), a listed value or a `dirname` that starts with `-` and so becomes an option, what a mover prints through stderr into the next program (`2>&1 |`), a glob for any name below the config folder (`~/.claude/*/x`; one that is meant for the folder, such as `~/.claude/claude*/x`, is covered), and `fd` without `-H`, which is taken to skip dot folders.
- Harmless commands that are denied in every mode, because the guard cannot tell them from a move of claude-crew's own folder. A loop over the output of `ls` for files directly in the home or config folder that names their folder with `dirname` (`for f in $(ls ~/*.txt); do mv "$f" "$(dirname "$f")/new"; done`); a glob in the loop is free (`for f in ~/*.txt; do ...`). A move or copy that `parallel` starts with any option outside a list of plain ones (`-j`, `-k`, `-0`, `-a`, `-I`, `-N`, `-L`, `--bar`, `--eta`, `--joblog`, `--retries`, `--halt`, `--dry-run`, and the like), or with a `PARALLEL` variable set in the command, whatever it moves: `--plus`, `--rpl`, `--header`, `--wd`, or `-d` with anything but `'\n'` can change what a placeholder stands for. The same holds for a short form of a long option (`--job 4`), for `-i` and `--replace`, for a variable in the place of an option (`parallel $OPTS mv ...`) or as the string of `-I`, and for a glob, `"$@"`, or a whole array as a value. A variable or a substitution as the value of a plain option is free (`-j$(nproc)`, `-j "$N"`, `--joblog "$LOG"`). A separator (`-d '\n'`, or `--colsep`, `-C` with a tab, a space, or one plain sign such as `,`, `;`, or `:`) is free only when the command has one `parallel`, with one separator option, no `-I`, and nothing in front of it (no `sudo`, `env`, `do`, or `then`, and not inside `sh -c`); in any other place, and with a variable, a letter, `/`, or a pattern (`'\|'`, `'\s+'`), it is denied. A move of files directly in the home folder by a script that `xargs`, `find -exec`, `fd -x`, or `parallel` starts and that uses `dirname` outside the words of a `mv`, `cp`, `ln`, or `mkdir` (`xargs -I% sh -c 'd=$(dirname %); mv % $d/new'`), because what other programs do with the folder is not known. The same holds when that program may print its words (`mv -v`, `-i`, or an option the guard does not know) or stands behind a wrapper with options (`sudo -n mv`; a plain `sudo mv` keeps its class). `sh -c 'mv % $(dirname %)/new; echo done'` is free, except behind `xargs` or `parallel` in a session that runs in the home folder itself. A long list for two placeholders in one word, when both are in its folder part, the second one can bring a folder of its own (`{2}/{1}` or `{1}{2}` with `docs/a.md` in the list; `{2}/{1/}` is free), a link to the home or config folder is in a folder that the word names, or the same command makes a link or has another `mv`.
- Harmless commands that count as a destroy or a secret, so strict denies them: `eval "$(lesspipe)"`, `awk '{print | "sort"}' f`, `git -- status`, and `cd x && jq '.functions[0]' f` (without the `cd` it is a read). The owner accepted on 2026-12-25 that these four stay blocked, to be reviewed by 2027-03-31. Also a file whose name can be a sed command, such as `e` or `1e5.log`, behind a glob or a variable (`sed -n p *.txt 1e5.log`), because that word becomes the script when the glob matches nothing. Write such a file first, or as `./1e5.log`.
- Harmless commands that count as a destroy because the guard does not follow every value of a program name: an array that is run as a command (`a=(ls -l); "${a[@]}"`), also one that a loop fills; a name built with `+=` (`cmd=ls; cmd+=" -l"; $cmd`); and a shell whose option is a variable (`bash -$X script.sh`). strict denies them, ask asks, and yolo runs them. Write the command out.
- yolo runs a delete inside a folder that a launcher or container names (`docker run -v "$PWD":/app -w /app IMAGE sh -c 'rm -rf dist && npm run build'`, `npm --prefix web exec -- sh -c 'rm -rf dist'`) only when that call stands alone or beside a few programs that move nothing (`cd`, `echo`, `mkdir`, `head`, `tail`, and similar). Beside any other program it is denied, because that one could put a link in the place of the folder. Give the build a command of its own.
- A script file that `find -exec sh`, `bash /dev/stdin`, or `sh -s` runs is not read, also when the found files are claude-crew's own.
- A program that writes under a folder by names it takes from its input (`unzip -d ~/.claude`, `patch -d`, `curl --output-dir`, `7z -o`, `cp --parents`, `rsync -R`, a container mount) is not judged by those names.
- A loop over a list of 126 or more words that deletes each one is a destroy, not a hard limit, even when the home folder is in the list: strict denies it, ask asks, and yolo denies it. Not followed at all, with the same result for a delete: how the shell splits a list at `IFS`, the zsh loop `for x (a b)`, and the arguments of an anonymous zsh function.
- A note written with a heredoc that names a schedule file, followed by `cat ~/file` in the same command, can be denied by the [crew switch](modes-and-switches.md#crew-switch) gate. Use two commands.
- The random tests ran with bash 5, dash, and zsh on Linux. bash 3.2 and the awk of macOS, and gawk, were not tested.
- A folder swapped for a symlink between the guard's check and the moment `rm` runs cannot be caught: a PreToolUse hook sees the command before it runs, not the file system while it runs. Accepted by the owner on 2026-12-22, to be reviewed by 2027-03-31. Use the Claude Code sandbox if that matters to you.
- Locked in every mode, so you remove these yourself with `!` when you really mean it: anything under `.git` (`rm .git/index.lock` after a crashed git command), the project root (`rm -rf ./`, `rm -rf *` in the root), a folder holding a repository (except the yolo and auto case in [modes and switches](modes-and-switches.md)), and anything in `~/.ssh` or another secret folder (`rm ~/.ssh/known_hosts`).
- yolo denies some ordinary deletes, because it cannot be sure what they reach and never asks: `find ... -exec rm {} +`, `find ... -delete`, a delete in a loop (`for f in *.log; do rm "$f"; done`), `xargs rm`, and `rm` after `env -C`, `sudo -D`/`-i`, or `su -`. strict denies them like every delete, and ask asks. A literal path from the project folder, in a command of its own, is judged normally. A project's `additionalDirectories` do not widen where deletes are free; only your user settings and managed settings do. Folders added with `--add-dir` are not visible to the hook, so a delete there counts as outside the project.

**Everything else**
- Facts were verified on 2026-11-28; standards move (for example MITRE ATT&CK v20.1, OWASP Top 10:2025, OWASP Top 10 for LLM Applications 2026, CVSS v4.0, WCAG 2.2, ISO/IEC 27001:2022, NIST SP 800-61 Rev. 3). Re-verify before relying on a version-specific detail.
- iso.org, EUR-Lex, eCFR, and some national legislation portals block automated reading; citations from them come from secondary sources and are labelled as such.
- The legal skills give multi-jurisdiction examples, not a complete map of the world's laws. `regulatory-mapping` finds the laws in scope for each case, and counsel confirms them.
- The main session's skill listing is limited to about 1% of the context window, shared with every other installed skill. The installer lists its role skills by name only (`skillOverrides`, all but `orchestration` and `ccrew-*`); a value you set is kept, and `"on"` shows a description again. Claude Code does not apply `skillOverrides` to skills of a marketplace plugin ([skills](https://code.claude.com/docs/en/skills), 2026-12-26), so a plugin install is unaffected. Agents are not affected, because their Skillset tables name each skill in full.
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
- `ccrew profile` is all or nothing: it checks the settings file and `prefs.json` first, writes `effortLevel`, then the profile, and restores the settings file if the second write fails. It refuses to write through a symlinked settings file (a dotfiles link, either scope) or a project `.claude` folder whose real path leaves the project; it exits 1 and prints the `effortLevel` line to set by hand.

## See also
- [Agent catalog](agents.md): the agents these decisions shape
- [Skill catalog](skills.md): the skills these rules apply to
- [Modes and switches](modes-and-switches.md): the settings behind the limitations
