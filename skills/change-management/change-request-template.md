# Change request template

Fill every field or write "N/A — <reason>". Roles, not names, unless the change policy requires a named approver. No secret values.

```markdown
# CHG-<id>: <verb + object, for example "Upgrade the orders database to <version>">

| Field | Value |
|---|---|
| Requester (role) | |
| Owner (role accountable for implementation) | |
| Type | Standard (model <id>) / Normal / Emergency |
| Risk class | Low / Medium / High / Critical — L <n> × I <n> = <score> |
| Status | Draft / Submitted / Approved / Rejected / Implemented / Failed / Rolled back / Closed |
| Linked | Release <version>, ticket, incident, risk IDs, readiness record |

## What
Systems, components, environments; artifact version and digest, or saved plan and its SHA-256; configuration keys changed (names only).

## Why
Driver and the cost of not doing it. Emergency only: the harm of waiting for the next window.

## Impact
Users and services affected, expected downtime or degradation, dependent teams and vendors, data touched.

## Risk
| Factor | Rating | Rationale |
|---|---|---|
| Blast radius | | |
| Reversibility | | |
| Data | | |
| Novelty | | |
| Evidence | | |
| Timing | | |
| Security and compliance | | |

## Plan
Steps or runbook link with its last-tested date; who executes each step (role); point of no return.

## Verification
Checks, health gates, and dashboards that prove success; who verifies; how long to watch.

## Rollback
Trigger (signal, threshold, window); steps; measured duration; rollback floor; what does not roll back (data, messages, external calls) and its remedy.

## Window
Start and end (YYYY-MM-DD HH:MM, 24-hour local time, with the short offset such as `+7` when more than one time zone is involved); abort time; freeze-calendar check; conflicting changes checked; on-call (roles).

## Communication
| When | Audience | Channel | Message draft |
|---|---|---|---|
| Before (lead time per class) | | | |
| Start | | | |
| Completion | | | |
| Rollback | | | |

## Approvals
| Role | Decision | Conditions | Timestamp (ISO 8601 with offset) |
|---|---|---|---|

## Outcome and review
Result with evidence; incidents caused; deviations; PIR link and actions (owner, date).
```
