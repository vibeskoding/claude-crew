# Hunt record template

One record per hunt, kept with the hunt backlog at the path the orchestrator names. Replace every `<…>`. Hunt records can hold sensitive detail: share them on a need-to-know basis, keep personal data pseudonymous, defang indicators, and never include secret values. Query windows are in UTC, as in the query text; every other time is local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`.

## 1. Header
| Field | Value |
|---|---|
| Hunt ID | `HUNT-<YYYYMMDD>-<n>`, never reused |
| Title | <behaviour hunted, on what> |
| Method and hunt type | PEAK or TaHiTI; hypothesis-driven, baseline, or model-assisted |
| Owner | <role, never a person's name> |
| Status | backlog, selected, in progress, escalated, closed |
| Created, started, closed | `YYYY-MM-DD` |
| Time box | <hours>; full hunt or micro hunt |

## 2. Abstract
| Field | Value |
|---|---|
| Trigger | <intelligence report ID, coverage gap, abuse case, anomaly, incident, or exercise, with its reference> |
| Hypothesis (ABLE) | Actor: <…>; Behavior: <…>; Location: <…>; Evidence: <…> |
| ATT&CK | Version <20.1>; tactics <TA…>; techniques <T….…>; detection strategy <DET…> if any |
| Priority | Threat <1–3> (<reason>) + Exposure <1–3> (<reason>) = <sum>, <P1/P2/P3> |
| Existing coverage | Rules (ID, status, last true-positive test), suppressions on the technique, past incidents |

## 3. Scope
- Assets and environments in scope, from the inventory (snapshot date): <…>
- Excluded assets and why (no telemetry, out of scope): <…>
- Window: <start, local (UTC)> to <end, local (UTC)>; queries use the UTC values
- Access: identity name(s), granted by the orchestrator on `YYYY-MM-DD`; charged-query approval reference

## 4. Data
| Data component (ATT&CK ID, name) | Source and channel | Fields needed | In-scope assets | Assets sending (share) | Retention covers window | Latency | Access and cost |
|---|---|---|---|---|---|---|---|

## 5. Query plan and execution
| Q-ID | Tests | Source | Query file (SHA-256) | Window (UTC) | Limit | Expected volume or cost | Approval | Known-positive check (result) | Rows returned | Result file (SHA-256) | Executed at (local, UTC) |
|---|---|---|---|---|---|---|---|---|---|---|---|

Checksum manifest: `<path>/SHA256SUMS`.

## 6. Findings
| Finding ID | Entity | Observation | ATT&CK (version, IDs) | Severity (I, C, modifiers) | Evidence references | Outcome | Handed to (local, UTC) |
|---|---|---|---|---|---|---|---|

Evidence references:

| Evidence ID | Data source | Query SHA-256 | Window (UTC) | Limit | Rows | Result file SHA-256 | Executed at (local, UTC) | Identity |
|---|---|---|---|---|---|---|---|---|

## 7. Hypothesis result
Proven, disproven, or inconclusive, with the reasoning in three to five sentences and the evidence IDs that decide it. For disproven: what would have been seen if the hypothesis were true.

## 8. Coverage statement (required for "nothing found")
| Item | Value |
|---|---|
| Data sources and share of in-scope assets sending | <…> |
| Window and retention | <…> |
| Queries and their known-positive results | <…> |
| Known blind spots | <…> |

## 9. Handovers
| Outcome | To (role) | What was handed over | Reference | Time (local, UTC) |
|---|---|---|---|---|

## 10. Lessons and backlog
- What made this hunt faster or slower (data access, tooling, query cost): <…>
- New hypotheses raised: <abstract IDs>
- Re-hunt date and condition (new release, new telemetry, new intelligence): `YYYY-MM-DD` / <…>

## 11. Metrics fields
| Hours spent | Priority | Outcome | Dwell time if compromise (days) | Rules handed over | Visibility gaps found |
|---|---|---|---|---|---|
