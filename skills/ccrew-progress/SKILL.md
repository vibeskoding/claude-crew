---
name: ccrew-progress
description: Answer "progress?" or "where are we?" in one screen from the plan files, git, and running agents: summary, table of milestones and programs with labelled estimates, what runs, what is blocked, decisions waiting on the user.
---

# ccrew progress

`ccrew progress` (or `python3 <runtime>/progress.py`) reads the plan files and the default branch's history and prints a roll-up. It never writes, fetches, or changes anything, and crew-guard treats it as read in every mode. `<runtime>` is `.claude/claude-crew/` in a project install, `<config>/claude-crew/` in a global one (`<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`). Run it from the project root, or pass `--dir`.

Two sources, one answer: `ccrew progress` is the whole plan (milestones, days, read from the plan files), `ccrew todo` the work in hand (steps, minutes, this session). "progress?" gets both, the work in hand first; leave out the one that does not exist, without a word about it. Neither changes the other.

## Rules
- No runtime (neither `ccrew` on PATH nor `<runtime>/progress.py`; a plugin-only load has none): say so and point to the Install section of the claude-crew `README.md` (one prompt that runs `SETUP.md`). Do not emulate the tool by hand.
- Gather first, never guess. Every figure in the answer comes from the tool, the watchdog, or a plan file you read in this turn. If a source is missing, say which one.
- Every estimate is labelled as an estimate and carries its basis (the tool prints it). Where the date depends on a user action (a sign-off, a purchase, access), write "depends on you" instead of a date.
- A running agent is a fact, not a forecast: say it runs, name what it works on, and never predict its result or finish time.
- Status words, in the user's language (in the table an emoji, see Output): Done, Running, Review, Waiting for your decision, Not started, Deferred. The tool's `blocked` becomes "Waiting for your decision" only when the blocker is the user's; otherwise it is a blocker you are fixing (see Blocked below). `unknown` is never shown as a status: list it as a plan problem and propose the fix.
- Plain names first, the ID in brackets after: `Storage engine (M2.P1)`. No file names, commands, flags, or tool narration in the answer.
- Items the tool did not count (superseded rows) stay out of every figure; mention how many only when it changes the story.
- Read-only means read-only: do not edit the plan to make the numbers look right. A plan that is out of date is a finding to report, with the fix proposed.

## Procedure
First the work in hand: run `ccrew todo`; an open list goes on top of the answer, as it is printed. Then the plan:
1. **Plan and git.** `ccrew progress --json`. Exit 3 means no plan was found: with an open list, that list is the whole answer; without one, say so, show the layout below, and offer to draft one. Do not invent progress from memory. With an ID the user names (`M2`, `M2.P1`), run `ccrew progress ID --json`.
2. **Running agents.** `python3 <runtime>/agent_watch.py status` and `ListAgents`. Note which agents run, on what, and for how long.
3. **Open decisions.** Search the plan files and the briefs for choices that wait on the user (approvals, scope, sign-off, money, legal, production access). Items the tool lists as `blocked` are the starting point; read their rows.
4. **Compare.** Items in `plan_out_of_date` landed on the default branch but the plan still says otherwise: count them as done and report the drift. `in_flight` tells whether the default branch is pushed, which worktrees exist (and which sit outside `.cache/<YYYYMMDD>_worktrees/`), and which local branches are unmerged.
5. **Answer** in the shape below, in the user's language, in one screen.

## Output
In the user's language; high level, short, quantitative.

1. **Summary**, at most two sentences: whether work is running or stopped, what landed since the last report, and whether the default branch is pushed.
2. **Table** `Item | Progress | Status | Estimate`, column names in the user's language, status as one emoji (✅ done, 🔄 running, ⏳ not started, 👀 review, ❓ waiting for your decision, ⛔ blocked, 💤 deferred; explain 👀 ❓ ⛔ 💤 in one line under the table when they appear), in plan order:
   - Finished milestones collapse into one row.
   - The active milestone has one indented row per program: `└ Storage engine (M2.P1)`.
   - Later milestones get one row each.
   - Progress is a count and a percentage (`4/11 · 36%`), from the tool; no bar of block characters.
   - The last row is the summary: items done of all, percentage, latest estimate.
   - One line under the table gives the estimate basis (items landed per working day over the last 14 days, and that estimates add up in plan order with blocked and deferred items still in the queue). With fewer than 3 landed items there is no estimate: say why.
3. **In progress**, at most five bullets in plain words: what is being built now, by whom (agents and owners), in review or waiting for review.
4. **Blocked**: each blocker with the fix already in motion. "None" when there is none.
5. **Decisions for you**: numbered. Each says why it matters (what it blocks, by when), lists 2 to 4 options with their trade-offs, and marks exactly one **Recommendation** with a one-line reason. Only choices that are the user's: scope, sign-off, money, legal, production. "None" when there are none. Never a command for the user to run.

With an ID argument: the rows are that node's children, then the same sections for that node only. For a node whose children are all leaves, show its open items only, with owners, and one line with the count of finished ones.

## Plan layout the tool reads
Any Markdown table with a `Status` column whose first cell is a hierarchical ID is read. Recommended layout for a new project:

- `plan/README.md`: the tree, one row per milestone and program.

  | ID | Name | Owner | Status | Target |
  |---|---|---|---|---|
  | M1 | First release | team | Running | 2027-01-31 |
  | M1.P1 | Core API | team | Done | |
  | M1.P2 | Reports | team | Running | |

- `plan/<program>.md` (one file per program): its task table, with a `Done` date when a task finishes.

  | ID | Task | Owner | Status | Estimate | Done |
  |---|---|---|---|---|---|
  | M1.P2.T1 | Report schema | owner-a | Done | 2d | 2027-01-12 |
  | M1.P2.T2 | Export job | owner-b | In progress | 3d | |

IDs are letter-prefixed numbers joined by dots (`M1`, `M1.P2`, `M1.P2.E3`, `M1.P2.E3.T4`); the hierarchy is the prefix. Status words: done, in progress, review, blocked, deferred, todo (and the Indonesian selesai, berjalan or proses, menunggu, ditunda, belum; a lone check mark means done, a lone no-entry sign blocked); superseded, abandoned, cancelled, and dropped rows are not counted. Commit subjects on the default branch that cite a task ID (`M1.P2.T2`, or a range `M1.P2.T2-T4`) mark it landed. Commits mark tasks, not milestones: only IDs at depth 2 or deeper can land, so a subject such as "draft the M3 plan" does not finish M3; a `Revert "..."` subject undoes the next older citation of that task.

## Quality checklist
- [ ] The tool, the watchdog, and `ListAgents` were all run in this turn.
- [ ] Every estimate is labelled, with its basis, or has a stated reason for being absent.
- [ ] No prediction about a running agent.
- [ ] Out-of-date plan items are reported as drift, not silently fixed.
- [ ] Every decision is the user's, with why it matters, 2 to 4 options, and exactly one Recommendation; none asks the user to run a command.
- [ ] One screen: two-sentence summary, the table, at most five in-progress bullets.

## Pitfalls
- Reporting the plan's percentage without the git cross-check: work that landed but is not ticked off makes the plan look behind.
- Reading a branch other than the default branch as landed: only the default branch counts.
- Treating a commit that names a milestone as progress: commits mark tasks, not milestones.
- Presenting the estimates as independent: they add up in plan order at one shared pace, so a later row never finishes before an earlier one. If the team really works in parallel, say that the dates are pessimistic.
- Listing a decision the team can take itself: only the user's choices go under "Decisions for you".
- Paraphrasing a row's status from memory instead of the tool's output: an unknown status is a plan defect to report.
