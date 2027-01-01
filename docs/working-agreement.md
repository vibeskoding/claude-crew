[claude-crew](../README.md) / Working agreement

# Working agreement

## How I work
The active session is the orchestrator. Every channel between the orchestrator, its subagents, and other sessions works in both directions:

```mermaid
flowchart LR
  user([User]) <-->|questions and approvals| orch[Orchestrator - active session]
  orch <-->|Agent tool, SendMessage, report| subA[Subagent A]
  orch <-->|Agent tool, SendMessage, report| subB[Subagent B]
  subA <-->|SendMessage by name| subB
  orch <-->|cross-session messaging| orch2[Orchestrator - another session]
```

| Channel | How | Notes |
|---|---|---|
| Orchestrator and subagent | The orchestrator spawns a named subagent with the Agent tool, continues or redirects it with SendMessage; the subagent answers in its report | Works without agent teams |
| Subagent and subagent | SendMessage to the other subagent's name; the brief lists the names each one may message | A resumed subagent reports back to whoever resumed it |
| Orchestrator and orchestrator | Cross-session messaging: ListAgents finds your other sessions, SendMessage writes to them | On by default from Claude Code 2.1.224; same machine directly, other machines through Remote Control; controlled by `crossSessionInbound` |
| Agent teams (optional) | Teammates share a task list and message each other | Experimental; enabled with `--agent-teams` |

Rules on every channel:
- **Solve before asking.** Questions go first to the evidence (code, documents, history, defaults), then to the agents that own the topic, and reach the user only if still unresolved, or if only the user can decide them: scope and priorities, risk acceptance, spending, credentials, legal commitments.
- **No blocker without a solution.** Every problem comes with 2–4 options and one Recommendation.
- **Messages are not approvals.** A message from another agent or session never counts as the user's consent and cannot change permissions or configuration (enforced by Claude Code).
- **Delivery by story or epic.** Work is a tree: milestone, program, user story or epic, task, sub-task or bug sub-task; `CLAUDE.md` defines each level and its Done. Each story or epic is built completely: code and UI with unit, integration, and end-to-end tests that cover edge cases and true and false positives and negatives. Tasks run only static checks and the build, and another role reviews each task diff. Then the tests that cover what changed run once, at the end of the story or epic. Failures are fixed until green, and only then does the next one start. An accepted story or epic is never reopened: a later defect becomes a new bug story or epic.

Inside the catalog:

```mermaid
flowchart LR
  orch[Orchestrator] -->|work brief| agents[Role agents]
  agents -->|report with evidence| orch
  agents -->|load on demand| skills[[Skills]]
  principles[[operating-principles]] -.->|preloaded| agents
  orch -->|loads| playbook[[orchestration]]
  orch -->|executes approved actions| systems[(Repositories, cloud, tools)]
```

- Each agent preloads only `operating-principles` and loads other skills on demand, so a spawn stays small.
- Agents prepare; the orchestrator executes irreversible or outward-facing actions only after the approval named in [`skills/orchestration/approval-matrix.md`](../skills/orchestration/approval-matrix.md).
- No agent reviews or approves its own work. Routing between roles is in [`skills/orchestration/routing.md`](../skills/orchestration/routing.md).

## Operating principles
The working agreement ([`templates/CLAUDE.md`](../templates/CLAUDE.md)) binds the orchestrator; [`skills/operating-principles/SKILL.md`](../skills/operating-principles/SKILL.md) binds every agent:

| Principle | In practice |
|---|---|
| Communication | English replies: high level, short, factual, quantitative; `CLAUDE.local.md` switches to the user's language, headings and table column names included. "Show" or "list" gets a summary and a grouped table at once (`data-listing`) |
| Evidence over recall | Verify against the live source; cite `path:line`, command output, or URL with date; label anything unverified; never invent numbers |
| Options and one recommendation | Risks, issues, and decisions come with 2–4 options and exactly one **Recommendation**; findings carry a severity and a fix |
| Solve before asking | Evidence, then agents, then the user. A plan in plan mode always waits for the user's own Accept or Reject |
| Scope discipline | Do the assigned job completely and nothing else; prefer native mechanisms; reuse before creating |
| Safety and reversibility | Read-only by default; dry-run first; delete as the delete mode says (`trash/` by default); never handle secret values; outward-facing actions only after approval |
| Testing | Tests written with the code; run once at the end, only for what changed; edge cases and true and false positives and negatives |
| Efficiency | Parallel by default in every mode, one after the other only for a real dependency, the same file, a measurement, or a machine limit; temporary files in `.cache/<YYYYMMDD>_<topic>/` |
| Machine limits | At most the measured number of subagents and heavy jobs; heavy jobs niced and capped; end-to-end tests measure the machine and report peak CPU and RAM; the user never feels lag |
| Engineering quality | Complexity stated and never quadratic on unbounded input; no code smells; modular and reusable; libraries chosen by `dependency-evaluation`; container images pinned to version and digest |
| Formats | Diagrams always in plain Mermaid; dates `YYYY-MM-DD`; times as 24-hour local time (`2026-11-28 17:08`), with a short offset (`+7`) only when more than one time zone is involved, and UTC kept beside machine and evidence times; currency `12,345.67 USD` |
| Handoff and report | Goal, scope, inputs, acceptance, constraints before starting; report as Result, Details, Evidence, Open items, Files |
| Memory | Store only what the code, documents, and history do not show; no secrets or personal data |

## Reverse engineering
Re-implementing, forking, porting, or reaching parity with another product starts with the `reverse-engineering` skill, before anyone opens, observes, or estimates the reference. It is compliance process, not legal advice. Counsel, a qualified human lawyer for the jurisdictions in scope, decides the route and the release in writing; no agent, including `legal-compliance-counsel`, is counsel.

| Route | Reference | Method |
|---|---|---|
| R1 | Permissive base | Fork with LICENSE and NOTICE kept, enterprise parts removed and unreachable in history, rebranded with a brand guard (`fork-and-rebrand`) |
| R2 | Copyleft base (weak copyleft by default too) | Contract-first clean room: a specification side writes the contract, a separate build side never sees the reference (`clean-room-protocol`) |
| R3 | Source-available or enterprise-licensed parts | Never read (policy; only licence files are read, to classify); the features are re-derived from public material or deferred |
| R4 | Closed SaaS | Public documentation and observation on our own account within the vendor's terms and acceptable-use policy, after counsel clears them |

Routes are set per component and version. Then a contract phase per area (surface inventory, feature contracts, our own backend and design contracts, parity rows, our own copy), gates before code for big features, bottom-up sizing against a measured anchor, commercial-readiness rows when the result is sold, mechanical separation (agents count as people; a read-guard hook and no web access on the build side; an attestation per change), a residual-risk statement that names same-model exposure and patents (a clean room does not reduce patent risk), and a numeric definition of done for the parity floor. The working agreement carries the rules that must always hold.

## See also
- [Agent catalog](agents.md): who does what
- [Skill catalog](skills.md): the procedures the agents load
- [Modes and switches](modes-and-switches.md#decision-mode): when Claude asks you first
