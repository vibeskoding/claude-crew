---
name: change-management
description: Run change enablement for a production change — change request, type and risk class, approval by the change authority, windows, freezes, and post-implementation review. Use when preparing, classifying, scheduling, or reviewing a production change.
---

# Change management

## Rules
- One change request, one change. An approval covers the scope, artifact version or digest, and window as written; a change to any of them, a missed window, or a second change needs its own approval.
- The requester never approves their own change. Agents draft, classify, and check; the change authority approves; the orchestrator submits, announces, and executes.
- Emergency is a type, not a shortcut: use it only when waiting for the next window causes more harm (an incident in progress, an exploited vulnerability). Never relabel a change as emergency to escape a window or a freeze.
- Every emergency change gets its full record within 2 working days and a post-implementation review (guidance; use the organisation's limit where one exists).
- No secret values in a change request; name the secret and where it lives.
- Dates and times are absolute. Times are 24-hour local time, with the short offset when more than one time zone is involved (`2026-11-28 17:08`, `17:08 +7`, `operating-principles` §9); a time copied from a log or tool keeps its UTC value beside it.

## Terms
ITIL 4 Foundation glossary (PeopleCert, official training materials, accessed 2026-11-28):

| Term | Definition |
|---|---|
| Change | "The addition, modification, or removal of anything that could have a direct or indirect effect on services." |
| Change enablement practice | "The practice of ensuring that risks are properly assessed, authorizing changes to proceed and managing a change schedule in order to maximize the number of successful service and product changes." |
| Change authority | "A person or group responsible for authorizing a change." |
| Change model | "A repeatable approach to the management of a particular type of change." |
| Change schedule | "A calendar that shows planned and historical changes." |
| Post-implementation review (PIR) | "A review after the implementation of a change, to evaluate success and identify opportunities for improvement." |

ITIL (Version 5), announced by PeopleCert in January 2026, still lists change enablement as a practice (en.wikipedia.org/wiki/ITIL, accessed 2026-11-28); its practice guide was not checked, so newer wording is **[UNVERIFIED]**.

## Change types
| Type | ITIL 4 definition | Authorisation | Schedule | Review |
|---|---|---|---|---|
| Standard | "A low-risk, pre-authorized change that is well understood and fully documented, and which can be implemented without needing additional authorization." (glossary) | Once, when its change model is created or changed | Logged on the schedule | Model reviewed after any failure; a failed standard change runs as normal until the model is fixed |
| Normal | Changes "that need to be scheduled, assessed, and authorized following a process" (ITIL 4 Foundation text, quoted from a secondary source) | Change authority for its risk class | In an approved window | PIR when High or Critical, or when it failed |
| Emergency | "A change that must be introduced as soon as possible." (glossary) | Emergency change authority, expedited | Recorded on the schedule afterwards | PIR always |

A change qualifies as standard only if it matches an approved change model exactly: same procedure, same component class, within the model's limits. Anything else is normal.

## Risk class
Score likelihood of failure and impact if it fails on the scales of `risk-assessment` (1–5 each; class by L × I: Low 1–4, Medium 5–9, High 10–16, Critical 20–25). Raise likelihood or impact for:

| Factor | Lower | Higher |
|---|---|---|
| Blast radius | One service, few users | Shared platform, all users, other teams' services |
| Reversibility | Rollback tested, minutes, floor unchanged | Untested rollback, one-way migration, roll-forward only |
| Data | No data change | Schema contract, bulk rewrite, deletion |
| Novelty | Done before with this procedure | First time, new tool or vendor |
| Evidence | Rehearsed in a production-like environment | Not rehearsed |
| Timing | Low-traffic window, full on-call | Peak period, freeze period, reduced staff |
| Security and compliance | No trust-boundary change | IAM, keys, network exposure, regulated data |

## Approvals by class
Guidance; replace with the organisation's change policy and record which applies.

| Class | Change authority | Minimum approvals | Announce before window | Window |
|---|---|---|---|---|
| Standard | Change model owner (once) | None per instance | Per the model | Any time the model allows |
| Low | A peer who is not the requester | 1 | 1 working day | Standard window |
| Medium | Service owner | 2 (service owner and a technical reviewer) | 2 working days | Standard window |
| High | Change advisory board or designated senior authority; security review for trust-boundary changes | Board decision | 5 working days | Low-traffic window, all owners on call |
| Critical | As High, plus the accountable business owner's risk acceptance | Board decision and acceptance | 5 working days | As High |
| Emergency | Emergency change authority: a small group able to judge the business risk | 1 senior approver, recorded at the time | As soon as possible, before work starts where safe | Immediately |

## Windows, freezes, and conflicts
- A change runs only inside its approved window. Set the abort time: window end minus the measured rollback duration. If the change is not verified by then, roll back unless the approver extends the window before it ends.
- Freeze periods (peak trading, financial close, holidays) allow only emergency changes and standard changes whose model permits it. Each freeze has a start, end, time zone, and owner on the change schedule.
- Before scheduling, check the schedule for changes to the same service, its dependencies, and shared platforms in the same window, for vendor maintenance, and for on-call cover.

## Procedure
1. **Collect evidence:** ticket, diff or saved plan, deployment plan (`deployment-strategy`), runbook (`runbook-writing`), test and rehearsal evidence, the change schedule.
2. **Draft the request** with [change-request-template.md](change-request-template.md). Every field is filled or marked N/A with a reason.
3. **Type:** standard only on an exact model match; emergency only with the harm of waiting stated; otherwise normal.
4. **Risk class:** score with the factors above; one line of rationale per factor rated higher.
5. **Route:** name the change authority and approvals for the class; confirm the requester is not an approver.
6. **Schedule:** window with abort time, freeze check, conflict check.
7. **Announce:** draft the announcement for the class's lead time: what, why, when, expected impact, rollback trigger, contact role, channel. Draft the start, completion, and rollback notices.
8. **Hand over** to the orchestrator for submission; record each approval decision with role and timestamp.
9. **Close:** record the outcome (successful, successful with issues, failed, rolled back) with verification evidence; run the PIR where required (`retrospective` for failed and emergency changes); feed the outcome into change failure rate (`engineering-metrics`).

## Post-implementation review
Required for every emergency change, every failed or rolled-back change, and every High or Critical change. Covers: objective met (evidence), incidents caused, deviations from plan and window, rollback used and its duration, approvals followed, what the change model or process should change, and actions with an owner and a date. The change closes only after its review.

## Output
The completed change request, then the classification (type, L, I, class, rationale), the approval table (role, decision, timestamp), the schedule entry, the announcement drafts marked "DRAFT — not sent", and, after the change, the outcome and PIR.

## Quality checklist
- [ ] Every field of the request is filled or marked N/A with a reason.
- [ ] Type and risk class are justified; standard only on an exact model match.
- [ ] Approvers fit the class, exclude the requester, and cover this change's scope, digest, and window only.
- [ ] The window has an abort time and clears freeze periods and conflicting changes.
- [ ] Announcements are drafted for before, start, completion, and rollback.
- [ ] Emergency, failed, and High or Critical changes have a PIR before closure.

## Pitfalls
- One approval reused for a second deploy, a new candidate, or a moved window.
- An emergency change that never gets its record or review.
- A rollback plan that does not fit inside the window.
