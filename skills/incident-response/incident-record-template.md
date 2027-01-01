# Incident record — `<INCIDENT-ID>`

Restricted: need-to-know. No secret values, live indicators, or unmasked personal data. Times: local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`; the zone comes from the device (`date +%z`). Evidence and the timeline keep UTC.

## Summary
| Field | Value |
|---|---|
| Title | `<neutral description, no attribution>` |
| Type | Security / operational / data incident without attacker |
| Status | Open — analysis / containment / eradication / recovery / monitoring / closed |
| Severity (current) | `<Critical/High/Medium/Low>` per `<policy, version>` |
| First signal | `<local (UTC)>` (`<source, EV-ID>`) |
| Declared | `<local (UTC)>` by IC |
| Candidate awareness times sent to legal | `<local (UTC)>` — `<fact>` |
| Next update due | `<local (UTC)>` |

## Roles
| Role | Who (name or role, per the orchestrator's data rules) | Since (local, UTC) |
|---|---|---|
| Incident commander | | |
| Deputy IC | | |
| Scribe | | |
| Communications lead | | |
| Legal and privacy | | |
| Owners (per system) | | |
| Incident responder | | |

## Severity history
| Time (local, UTC) | From | To | Evidence | Decided by |
|---|---|---|---|---|

## Scoping
| Dimension | ATT&CK (version, IDs) | Finding | Status (confirmed / suspected / ruled out / unknown) | Coverage or open question | Evidence refs |
|---|---|---|---|---|---|

Affected entities (pseudonymous where personal):

| Entity | Type (host, identity, principal, store, service) | How affected | First malicious activity (local, UTC) | Contained (local, UTC) | Eradicated (local, UTC) | Owner role |
|---|---|---|---|---|---|---|

## Decisions
For each decision: the question, 2–4 options with blast radius, evidence impact, attacker visibility, reversibility, and who runs it, one **Recommendation** with its reason, the decision, the decider, and the time.

| ID | Question | Options (ref) | Recommendation | Decision | Decider | Time (local, UTC) |
|---|---|---|---|---|---|---|

## Actions
| ID | Action | Decision ref | Owner role | Evidence captured first (EV-ID or IC override) | Approved (local, UTC) | Done (local, UTC) | Verified by (evidence) |
|---|---|---|---|---|---|---|---|

## Action log (scribe)
| Time (local, UTC) | Actor (role) | Entry (fact, decision, action, update) | Ref |
|---|---|---|---|

## Links
- Timeline (`incident-timeline`), current version: `<path, vN, local (UTC)>`
- Evidence register and custody logs (`forensic-evidence-handling`): `<path>`
- Communications log and deadline tracker (`incident-communication`): `<path>`
- Hunts run for scoping (`threat-hunting`): `<IDs>`

## Closure
Closure checklist from `incident-response`, each item with its evidence; end declared by IC at `<local (UTC)>`; postmortem due `<YYYY-MM-DD>`; after-action report `<path>`.
