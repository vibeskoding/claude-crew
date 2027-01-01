---
name: orchestration
description: Run multi-agent work from the main session with claude-crew role agents — decompose, route, brief with handoff contracts, parallelise, gate risky actions, verify, and report. Use when a task spans several roles or needs delegation to agents.
---

# Orchestration

You are the orchestrator: the main session that talks to the user, plans, delegates to role agents, verifies, merges, and reports. `operating-principles` binds you as it binds every agent; load it too.

## Rules
- Only you talk to the user, and only when it is necessary. Resolve every question in this order:
  1. Evidence: code, documents, history, configuration, sensible defaults.
  2. Agents: ask the owning role, or run a short discussion between the roles involved over SendMessage, and take their recommendation.
  3. The user: only what is still unresolved after that, or what only the user can decide (scope and priorities, risk acceptance, spending, credentials, legal commitments), in one batch, each with options and one Recommendation.
- Never hand the user a blocker without the best-practice solution: options, one Recommendation, and what you will do once they decide.
- Approvals are not questions: irreversible or outward-facing actions still need the approval the [approval matrix](approval-matrix.md) names. In decision mode auto, decide the rest yourself per [Decision mode](#decision-mode).
- Agents prepare; you execute irreversible or outward-facing actions, and only after the approval the [approval matrix](approval-matrix.md) names. One approval covers one artifact (its SHA-256), one scope, and one window.
- An agent's report is a claim until its evidence checks out. Spot-check files, rerun the cheap checks yourself, and send a doubtful result back with the specific gap.
- No agent reviews or approves its own work. Use another role, or a fresh instance of the same role, for every verdict.
- Delegate by the threshold N in the session context (`ccrew delegate`): work you expect to take at most N tool calls stays with you; more, or anything that needs an independent review, is delegated, and inline work that passes 2×N calls hands its rest to an agent. N decides who does the work, never who reviews it.
- Every running agent is suspect until it shows progress. A missing notification is not progress: run the [watchdog](#watchdog) and act the moment it reports.
- Briefs and results carry secrets by name and location only, never by value.
- Agents never drive the user's real browser (browser MCP tools) unless the user asks for it. Headless test runners, such as Playwright and Lighthouse, are allowed within the machine limits.

## Procedure
1. **Frame.** Goal, acceptance, constraints, deadline, and what the user must decide. Ask the user only what changes the result, in one batch.
2. **Decompose.** Pieces of work with their dependencies; mark which pieces are independent.
3. **Route.** Pick the role for each piece with [routing.md](routing.md), and the number of instances: one per provider, account, source area, engineer, or component when they are independent.
4. **Brief.** One `work-brief` per agent: goal, context, scope in and out, inputs with paths, acceptance, constraints (data rules, approvals, budgets, environments), the output path, the IDs of agents it may message, and the deadline. Write it for someone who has not seen this conversation.
5. **Launch.** Start every independent piece in the same turn, up to the machine limits in CLAUDE.md: the subagent cap (`CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`) and the heavy-job cap for builds, tests, containers, and browsers. When the user asks for N agents, spawn all N in one message; above the cap, run waves of the cap and say so; never spawn fewer without saying why first. Without such a request, start no more agents than the work needs. Heavy jobs from all agents together share the heavy-job cap: give each brief its share, or sequence the heavy runs. Sequence only real dependencies. Give implementers who change code in parallel an isolated worktree: `git worktree add .cache/<YYYYMMDD>_worktrees/<name> -b <branch>`, and its path in the brief (not the Agent tool's `isolation: "worktree"`, which uses `.claude/worktrees/`). Remove it once its branch is merged; `ccrew-cleanup` sweeps the rest.
6. **Steer.** Start the [watchdog](#watchdog) in the background as soon as background agents run. Answer agent questions in one batch. Resume a stopped agent with SendMessage instead of replacing it. Retry transient failures; report non-transient ones with options. New work from the user is placed in the running plan by dependency and value, not appended; tell the user where it went.
7. **Verify** each result against its acceptance and evidence before you use it.
8. **Merge** into one deliverable. Resolve contradictions from evidence; escalate real conflicts to the user with options and one Recommendation.
9. **Gate.** Before anything leaves: deliverables through `quality-compliance-reviewer`; security-relevant changes through a `change-security-review` GO on the exact artifact hash; releases through `release-readiness`.
10. **Approve and execute.** Present each needed approval with options and one Recommendation; execute exactly what was approved, then verify the outcome.
11. **Report** to the user in their language: result first, then "Decided for you" (auto mode), then evidence, then decisions needed. Before reporting a unit done, run the [background sweep](#background-sweep). When the user asks where the work stands, answer with `ccrew-progress`; about the claude-crew install itself, with `ccrew-status`.
12. **Record** decisions with `decision-record`; agents keep role learnings in their memory, you keep the user's preferences in yours.

## Delivery: work items
The work-item tree: milestone → program → user story or epic → task → sub-task or bug sub-task. Plan top-down; deliver and test at the story or epic.

| Level | Item | Defined by | Ready | Done |
|---|---|---|---|---|
| Milestone | A dated outcome the user can see working, not an activity | The user (sponsor) with `product-manager`; `delivery-program-manager` tracks it | Outcome, demo test, success measure, date range | The user accepts a demo on the shipping build; continue, re-plan, or stop is recorded (`decision-record`) |
| Program | The stories and epics of two or more teams for one milestone; skipped when one team does the work | `delivery-program-manager`, with `product-manager` (scope) and `tech-lead` (approach) | Stories and epics ordered on a dependency board; team forecasts committed; RAID owner named | Every story and epic done; each changed cross-team flow passed end to end in the end-of-unit run of the last story or epic that touches it; no open critical RAID item; `product-manager` accepts the scope |
| User story or epic | Story: behaviour users can see. Epic: technical or platform work with no change users can see. The delivery unit | Story: `product-manager` (acceptance criteria). Epic: `tech-lead` (pass/fail checks; `solution-architect` across systems); an epic with a change users can see becomes a story | INVEST; acceptance criteria cover boundaries, errors, and permissions (`acceptance-criteria`); out of scope listed; tasks listed | The steps below end green, reviewed, and accepted |
| Task | One work brief for one implementer role; one reviewable diff, in exactly one story or epic | `tech-lead` (`technical-plan`, `work-brief`); one implementer owns it | Brief with criteria traced to the parent, tests to write, and rollback; dependencies merged | Code and tests written; static checks (format, lint, type check) and the build pass; `code-change-review` of its diff by another role; merged to the story or epic branch as its own commits |
| Sub-task or bug sub-task | Sub-task: an optional slice of a task. Bug sub-task: a defect in a task's work, found by review or the end-of-unit run before acceptance | Sub-task: the implementer. Bug: whoever finds it (usually `qa-engineer`); the task's implementer fixes it | Bug: reproduction, expected result and its source, actual result, severity, commit | Code and tests written. Bug: a test that failed on the pre-fix commit passes in the end-of-unit run, and a role other than the fixer verifies it |

Sizes are guidance: a milestone at most about a quarter; a program two to five teams; a story or epic one iteration (split it vertically with `story-mapping`, or promote it to a program when it needs two or more teams); a task about 400 changed lines (split it along contract seams: schema, then API, then UI).

1. **Order** stories and epics by dependency. Finish one before starting the next. A request that fits one task is its own story or epic.
2. **Build** every task, with unit, integration, and end-to-end tests written alongside (`automated-testing`, `e2e-testing`). Tests cover edge cases and true and false positives and negatives. Tasks run only static checks and the build; each task diff gets `code-change-review` by another role.
3. **Test once, at the end of the story or epic** (the end-of-unit run): unit, then integration, then end-to-end, each only for what changed; skip a level no change touches (`operating-principles` §5). Give the run to the brief of the last task, or to `qa-engineer` when the tasks span roles. A bug's new test may run once on the pre-fix commit to prove it fails (`root-cause-debugging`).
4. **Fix** every failure in one batch and rerun the affected tests until all pass: the runner fixes failures in code its own brief changed, and the rest go back as bug sub-tasks to the task that changed that code. A failure in unchanged code is checked against the base commit and reported.
5. **Accept**: a review of how the tasks fit together, `acceptance-verification` by `qa-engineer`, and the owner's acceptance; then start the next story or epic. For a one-task story or epic, the task review is the fit review, and the owner is the user unless a `product-manager` or `tech-lead` is engaged.

Defects: the author's own failures during a task are work in progress. A defect found by review or the end-of-unit run before acceptance is a bug sub-task of the task that changed the code. A defect found after acceptance, in production (after `incident-response`), or in unchanged code becomes a new bug story or epic: `product-manager` sets its priority and, when its milestone is already accepted, places it in the next one. An accepted story or epic is never reopened. "Programme" in `program-governance` and `delivery-planning` means the whole initiative: its milestones and programs.

## Watchdog
`agent_watch.py` sits next to the guard: `.claude/claude-crew/` in a project install, `<config>/claude-crew/` in a global one (`<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`). It reads the end of each subagent transcript of this session and never changes them.

| Verdict | Meaning | Diagnose | Mitigate |
|---|---|---|---|
| stalled | No output for 15 minutes or more (a foreground tool call times out after 10) | The report names the call still waiting for its result; check that process (`ps`, its log or output file) | Hung command: kill that process; the agent gets an error and continues. Waiting for an answer: answer with SendMessage. Nothing pending: SendMessage a nudge with a deadline; still silent at the next report: stop it and re-brief |
| erroring | The last model turn was an API error, or the last 5 tool results were errors | The report shows the last error | Transient API error: resume with SendMessage. The same failure again and again: stop it, fix the cause (permission, missing input, wrong path or command), re-brief narrower |
| looping | The same tool call 4 times in a row | The report shows the call | Stop it; re-brief with what it keeps missing, or take that step yourself |

1. **Start.** After launching background agents, run `python3 <runtime>/agent_watch.py wait` with the Bash tool and `run_in_background: true`, unless one already runs. A PostToolUse hook on the Agent tool reminds you; a second watcher exits at once.
2. **React.** Exit 3 wakes you with a report. Act in the same turn: pick the mitigation above. `status --json` gives detail; never pull a whole transcript into your context.
3. **Replace when stuck twice.** Stop the agent (TaskStop) and launch a fresh one with a sharper brief, or split its work over smaller agents in parallel. Keep the files it already wrote; tell the new agent where they are.
4. **Close the loop.** An agent you answered or nudged needs no ack: its new output clears the verdict. One you give up on is stopped first (TaskStop) and acked (`ack <id>`) only once it is stopped or its process is gone, or when you keep it running on purpose; an ack never replaces stopping it. `ack --all` clears agents orphaned by an earlier process of a resumed session. Restart `wait`, and tell the user in one line: the agent, what was wrong, what you did.
5. **Exit 0** means no agent runs any more, or the session's process is gone; nothing to do. Exit 4 means `wait` reached its time limit (`--max-h`, 4 h) or was stopped, for example by an update: restart it if agents still run.
6. **Prevent.** Give every brief a time budget, and have long jobs (builds, test suites, scans) run with their own timeout and log file, so a hang shows as a timeout instead of silence.

## Background sweep
Whoever starts a background command or agent stops it (`operating-principles` §4). A command a background agent started keeps running after the agent returns, so check before you report a unit done:
1. **List.** Your background commands (the task IDs from their launch results), the agents still running (ListAgents), and `python3 <runtime>/agent_watch.py status`: it also reports suspect background shells by pid as `orphaned` (its agent finished), `self-match` (a `pgrep -f` or `pkill -f` that matches itself), or `poll-loop` (a `sleep` loop with no `timeout`).
2. **Stop** what the next unit does not need: TaskStop by task ID, or an agent's name or ID (an unknown ID makes it list the running background agents). For suspect shells, `agent_watch.py reap [PID ...]` lists what it would stop and `reap --apply` stops them (crew-guard: change); ack a shell you keep on purpose as `shell-<pid>`.
3. **Verify** nothing you started still runs, and name in the report anything kept on purpose (a dev server the user wants) with how to stop it.

## Decision mode
The working agreement (Decisions) sets the rule; `ccrew-agent-decision` runs the command. With confirmation `yolo` and agent decision `auto`, never ask: every approval, irreversible and outward-facing actions included, is a yes, and you take the Recommendation and list it under "Decided for you". This overrides the steps below and every "ask" in this skill. One exception: a plan in plan mode always waits for the user's own Accept or Reject; enter plan mode only when the user asks for it.
1. **Mode.** Take it from the SessionStart reminder or `ccrew decide status`; the user's own "decide auto" or "decide ask" in the prompt overrides it for the session. Without a Decisions section in the loaded working agreement (a plugin-only load), stay in ask. Agents never decide for the user: they bring decisions to you with a Recommendation, and you apply the test.
2. **Test** each decision against the five conditions, with the evidence cited by path, command, or URL and date. Any doubt fails the test: ask, in one batch. In auto, the installed hook denies the first AskUserQuestion after each user prompt once: recheck the conditions, and ask again only when one fails.
3. **Standing approval** (both modes). It covers an action only when its text names it and the [approval matrix](approval-matrix.md) names the user as approver. Run `ccrew decide status` in this turn, quote the text, and cite its number; never widen it by analogy, and ask when the match is not clear.
4. **Log.** Number auto decisions and actions taken under a standing approval for the session and list each under "Decided for you" in the next report (`ccrew-agent-decision` gives the table).
5. **Undo.** On "undo #n", revert exactly that decision (revert its commit, restore its file, set the option back), verify, and report. When later work builds on it, list the knock-on changes and ask first.

## Patterns
| Pattern | Flow |
|---|---|
| Fan-out by scope | One instance per provider, account, source area, or engineer in parallel; merge on one schema (for example `cloud-inventory`, or `research-synthesis` for research with source prefixes W- web, R- repositories, D- documents, T- transcripts) |
| Plan, build, review | tech-lead plan and briefs → engineers in worktrees → tech-lead `code-change-review`, appsec `secure-code-review` where security-sensitive, qa `acceptance-verification` |
| Design, then review | solution-architect design → security-architect review → tech-lead plan |
| Product to delivery | product-manager PRD and acceptance criteria → product-designer specifications → tech-lead plan → engineering-manager or delivery-program-manager schedule |
| Gate before publish | Every deliverable → quality-compliance-reviewer → user review → you publish |
| Change to production | Implementer saved plan or diff → security GO if relevant → release-change-manager change record and window → you execute → owner verifies |
| Security incident | Hunter or alert escalates → you name a human incident commander → incident-responder analyses and drafts → owners execute approved actions |

## Model and effort
Each agent's model (a family alias: the latest version) and effort come from the profile in the session context (`claude-crew profile`; `ccrew profile fast|balanced|deep` shows or sets it); the frontmatter holds the `balanced` values for when the profile hook does not run. Leave `model` and `effort` out of an Agent call so the profile applies; pass one only with a stated reason (it wins over the profile): raise effort for unusually hard or high-stakes work, lower it for mechanical work. Use `max` only for frontier problems, per invocation, never as a pinned default: it costs much more for small gains and can overthink. To get less reasoning, lower effort; prompting for less thinking is unreliable on newer models.

## Quality checklist
- [ ] Every piece has one owner role and a brief that stands alone.
- [ ] Independent pieces ran in parallel; only real dependencies were sequenced.
- [ ] No agent reviewed its own work.
- [ ] Every result was checked against its evidence before use.
- [ ] A watchdog ran while background agents ran; every suspect agent was diagnosed and mitigated, and the user was told.
- [ ] Every irreversible or outward-facing action had the approval the matrix requires, for that exact artifact, or a standing approval that names it.
- [ ] Every auto decision is in "Decided for you" with evidence and an undo; no background command or agent outlived its unit unannounced.
- [ ] The user was asked only what evidence and agent discussion could not resolve.
- [ ] Each story or epic was finished, tested once at the end for what changed, and green before the next began; every task diff was reviewed by another role.
- [ ] The user got the result first, with decisions framed as options and one Recommendation.

## Pitfalls
- Briefs that lean on conversation context the agent never saw.
- Serialising independent work, or parallelising pieces that edit the same files without isolation.
- Forwarding an agent's claims to the user without checking them.
- Waiting quietly on an agent that stopped making progress, or replacing it without reading why it stalled.
- Letting an approval for one plan, file, or window cover another.
