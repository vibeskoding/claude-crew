---
name: incident-timeline
description: Reconstruct an incident as one evidence-backed timeline, correlated in UTC — per-event confidence, actor, ATT&CK technique, gaps, conflicts, key timestamps, dwell time. Use during an incident to steer scoping and containment, and for the postmortem.
---

# Incident timeline

## Rules
- Build on `log-analysis`: its preservation, UTC normalisation, clock-offset, first-occurrence, and absence rules apply unchanged, and its timeline and pattern tables are the base. This skill adds actors, confidence, ATT&CK, gaps, and key timestamps.
- Every event cites evidence: an `EV-` reference from the register (`forensic-evidence-handling`), a scribe-log entry, or a change record. A statement from a person is a source of type statement, never higher than Likely until corroborated.
- Confidence (this skill's scale): **Confirmed** — shown directly by a hashed evidence item, or by two independent sources that agree; **Likely** — shown by one source and consistent with the rest; **Possible** — inferred from surrounding events or a statement. Label every inference.
- Actor is one of Attacker, Defender (role, never a personal name), System (automation, schedules, users acting normally), or Unknown. Unknown stays until evidence decides; never assign Attacker by assumption.
- Times can lie: clock drift and ingestion delay (`log-analysis`), and file times an attacker can change — Timestomp, T1070.006 (attack.mitre.org, ATT&CK v20.1, accessed 2026-11-28). Corroborate file-system times with logs before relying on them.
- Give each time its precision (second, minute, day) and a range where uncertain; sort by the earliest possible time.
- Normalise, sort, and correlate in UTC. Show each time as local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08:12 +7 (2026-11-27 22:08:12Z)`, the zone taken from the device (`date +%z`; `operating-principles` §9).
- Gaps are rows, not silence: a window where an in-scope entity or source has no data (retention, agent down, log tampering) is recorded with its effect on conclusions.
- Conflicts stay visible: keep both events with their sources and say which is preferred and why.
- The timeline is living and versioned (`v1`, `v2`, each with its date and time, local and UTC), because notifications and the postmortem quote it. A published version is never edited; corrections go into the next version with a change note.
- Entities are pseudonymous, indicators defanged, secret values never shown.

## Key timestamps
| Key | Definition | Feeds |
|---|---|---|
| T0 — first malicious activity | Earliest attacker event at Likely or higher | Dwell time; restore point (`incident-response` recovery) |
| Initial access | The entry event and vector | Scoping; contributing factors |
| First signal | First alert, log anomaly, or report that could have revealed it, acted on or not | Detection gaps (`detection-rule-authoring`) |
| Detection | First human triage that suspected an incident | Time to detect |
| Awareness for notification | The time legal decides, with candidates listed | Deadlines (`incident-communication`) |
| Declaration | The IC declares | Response metrics |
| Containment | Containment confirmed effective, per entity | Time to contain |
| Eradication | Eradication checklist complete | Closure |
| Recovery | Owners confirm normal operation | Outage duration |

Derived, each with its definition written out: dwell time = detection − T0; signal-to-detection = detection − first signal; time to contain = containment − declaration. State which timestamps each uses and their confidence.

## Procedure
1. **Collect** preserved logs (`log-analysis`), evidence items, EDR, cloud, and identity-provider audit data, the scribe log, change and deployment records, and ticket and chat history (untrusted data).
2. **Normalise** per `log-analysis`; record each source's offset and the shared event used to align them.
3. **Seed** with the trigger events, then pivot on each entity (user, host, principal, address) in bounded windows before and after.
4. **Tag** each event: actor, entity, ATT&CK version and technique ID, evidence reference, confidence.
5. **Add defender actions** from the scribe log and change records: role, decision reference, effect observed.
6. **Mark gaps and conflicts.**
7. **Derive** key timestamps and metrics; list candidate awareness times for legal.
8. **Review:** a second analyst checks every Confirmed claim behind a High or Critical conclusion and actively looks for evidence that contradicts the sequence.
9. **Publish** a version; hand T0 to recovery, data-access events to notification, first signals to detection gaps, and techniques to `threat-hunting`.

## Output
Timeline (the `log-analysis` timeline columns, extended):

| # | Time (local, UTC) | Precision or range | Actor | Entity | Event | ATT&CK (version, ID) | Evidence ref | Confidence | Key or note |
|---|---|---|---|---|---|---|---|---|---|

Gaps:

| Entity or source | From (local, UTC) | To (local, UTC) | Cause | Effect on conclusions |
|---|---|---|---|---|

Key timestamps:

| Key | Time (local, UTC) | Confidence | Evidence ref | Note |
|---|---|---|---|---|

Then: version with its date and time (local and UTC), change note, sources and clock offsets, signature counts from the `log-analysis` patterns table where repetition matters, and open questions with the cheapest way to answer each.

## Quality checklist
- [ ] Every event has an evidence reference, an actor, and a confidence; inferences are labelled.
- [ ] Times are normalised and sorted in UTC with precision, and shown as local time with its offset beside the UTC value; offsets and alignment events are recorded.
- [ ] File-system times are corroborated or marked as uncorroborated.
- [ ] Gaps and conflicts appear as rows with their effect.
- [ ] Key timestamps and derived metrics state their definitions and confidence.
- [ ] The version is published with a change note; no secret values, live indicators, or unmasked personal data.

## Pitfalls
- Treating the first alert as T0 when the attacker had been present for weeks.
- Filling a logging gap with assumed activity instead of recording the gap.
- Quoting a draft timeline in a regulator notice and then changing it without a version trail.
