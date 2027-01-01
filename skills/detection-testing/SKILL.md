---
name: detection-testing
description: Battle-test detection rules with independent cases from the rule spec — benign triggers, expected alert and routing, negative cases, latency, and a regression suite — plus a go-live gate. Use before promoting a rule or after rule or pipeline changes.
---

# Detection testing

## Rules
- Service fault injection and recovery experiments are `resilience-testing`; a resilience run never counts as a battle test, and one that touches security telemetry uses this skill's cases and authorisation.
- Independence. Derive cases from the rule specification — intent, data source, severity inputs and modifiers, false-positive notes, dedup key, routing key (`detection-rule-authoring`) — the threat model's abuse cases, and the ATT&CK technique's procedures. Do not read the rule's logic (Sigma, platform form, pseudologic) until the case set and its expected results are frozen with SHA-256; afterwards read it only to explain a failure. Never change an expected result to match what fired.
- Authorised environments only. Trigger only where the orchestrator authorises it in writing: approved case set, procedure IDs and versions, targets from the test inventory, a UTC window, stop conditions, a deconfliction contact on the owning team, and a cleanup record ([bt-case-template.md](bt-case-template.md)). Production hosts need their owner's written authorisation and benign procedures; production customer data is never read, copied, or touched.
- Benign triggers only: no real malware, exploit code, destructive or availability-affecting procedures, real credential theft, exfiltration of real data, or disabling of security tools or logging outside disposable hosts. Read every command and cleanup before the run; no payload or prerequisite downloads at run time on a target.
- Test the real path: the sensors, pipeline, rule version, and route production uses. A test host or account that is allow-listed, suppressed, or routed differently invalidates the case; check the suppression register (`suppression-management`) before the run.
- No PASS without evidence another person could repeat: the execution record, the source event, the alert, and the delivery record, each with a UTC timestamp and identifier.
- Run records and evidence keep ISO 8601 UTC. The authorisation window, the plan, and the report show each time as local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`, the zone taken from the device (`date +%z`; `operating-principles` §9).
- Owners set the numbers: latency target, regression cadence, and go-live thresholds come from the detection programme owner, recorded with source and date. A missing target is an open item with options, never a number you choose.
- Report, never fix. Failures go to the detection engineer (logic, severity, suppression, route) or the owner of the failing part, through the orchestrator. Never edit, tune, disable, suppress, or redeploy a rule, route, or suppression, and never disposition a real alert; the owning team dispositions test alerts by BT ID.

## Trigger methods
| Method | Example | Proves | Does not prove |
|---|---|---|---|
| Benign technique emulation on an authorised host | Atomic Red Team test by GUID; a Caldera ability run in manual mode; a CTID micro emulation plan | Sensor → pipeline → rule → route → channel for that procedure | Other procedures of the technique |
| Canary or decoy use | A declared canary credential used, a decoy file opened | Invariant indicators end to end | Behavioural logic |
| Event replay into ingestion | Recorded or synthetic events re-stamped and tagged with the BT ID | Parsing → rule → route → channel | Sensor and agent collection |
| Offline fixture test | The rule's own tests (`detection-rule-authoring`) | Logic only | Anything live; never counts as a BT |

- Atomic Red Team (MIT licence): "Always ask your environment owner for permission before executing an atomic test", and "Executing atomic tests may leave your system in an undesirable state" (github.com/redcanaryco/atomic-red-team wiki, Getting Started; github.com/redcanaryco/invoke-atomicredteam wiki, Home; accessed 2026-11-28). Reference tests by `auto_generated_guid`, which "are guaranteed to not change", and pin the repository commit. Review with `Invoke-AtomicTest <T####> -TestGuids <GUID> -ShowDetails` and `-CheckPrereqs`; run one GUID; then `-Cleanup`. `Invoke-AtomicTest All` is "not recommended"; `-TimeoutSeconds` defaults to 120 and force-terminates the process tree (invoke-atomicredteam wiki, Execute Atomic Tests (Local), accessed 2026-11-28). Invoke-AtomicRedTeam's latest release is v2.3.0 (2025-02-28, GitHub releases, accessed 2026-11-28).
- Caldera and CTID plans: see `purple-team-exercise` for their safety settings.

## Case types
| Type | Proves | Minimum per rule |
|---|---|---|
| Positive | Fires on the documented procedure with the expected rule ID, severity, entity fields, and dedup key | One per procedure and platform in scope |
| Variant | Holds for other procedures of the technique (ATT&CK procedure examples, other Atomic tests), argument, path, case, and encoding variants (`test-case-design`) | One per further procedure the threat model or ATT&CK lists for the in-scope platforms |
| Negative | Stays silent on benign look-alikes from declared admin tools | One per false-positive note in the specification |
| Severity | Each raise-only modifier raises exactly one level; nothing lowers it | One per modifier |
| Route | Reaches the receiver, channel, paging, acknowledgement target, and escalation in the routing matrix (`alert-routing`) | One per severity the rule can produce |
| Dedup | A repeat within the window updates the open alert and does not page again | One per paging rule |
| Restore | Critical and High positives still fire and route after detection content or a log-store snapshot is restored on a non-production copy (`backup-restore`; SIEM snapshot specifics in `siem-operations`) | Per restore drill |

A rule in shadow mode (`test` status) is recorded, not paged: verify its alert record and its routing decision with the router's own test, and run the Route case once it is routed.

## Latency
| Point | Time | Source |
|---|---|---|
| T0 | Trigger executed | Execution log: Invoke-AtomicRedTeam's default CSV logger records execution time (UTC), hostname, technique, test number, and GUID (wiki, Execution Logging, accessed 2026-11-28); the Caldera operation report |
| T1 | Event occurred | Event time in the source record |
| T2 | Event ingested | Ingest or index timestamp in the log store |
| T3 | Alert created | Detection platform alert record |
| T4 | Alert delivered | Receiver's delivery record in the channel (message ID, time) |

- Report T1−T0 (collection), T2−T1 (ingestion), T3−T2 (detection), T4−T3 (routing), and T4−T0 (end to end). Clocks synchronised; record each host's offset.
- Expected bound from the specification: `max_ingestion_delay` + schedule interval S + rule runtime + the route's group wait (`alert-routing`). A measured value above the bound points to the stage that exceeded it.
- PASS when T4−T0 is within the owner's target on every run. Report each value, n, and the maximum; quote a percentile only with its sample size. An alert beyond the target is a Timeliness failure even though it fired.

## Verdicts
| Verdict | Meaning | Must state |
|---|---|---|
| PASS | Every expected outcome observed: fired (or silent), severity, fields, dedup, route, within the latency target | Evidence with SHA-256 |
| FAIL | An outcome differs | Category: Visibility (no event), Logic (event, no alert), Suppression (alert hidden), Severity or fields, Delivery (wrong or no route), Timeliness (late); owner |
| BLOCKED | Could not run: authorisation, environment, prerequisite, data source | What unblocks it and who owns that |
| NOT RUN | Deliberately not run | Reason and who accepted the gap |

A pass after retries is reported with the run count; an intermittent result is a FAIL until its cause is found.

## Regression suite
- Every case that passed joins the suite with its pinned procedure version and frozen expected result.
- Re-run on the owner's cadence and after: a rule version change; a parser, pipeline, agent, or sensor change; a platform upgrade; a routing change; an ATT&CK release re-map; a restore.
- A case that passed before and fails now is a regression: report it to the detection engineer at once, Critical and High rules and broken routes first.
- Keep per case: last run, last pass, and the result history; never overwrite a result.

## Go-live gate
Rule promotion (`test` to `stable`) and programme go-live are the owner's decisions; this skill supplies the evidence and a judgement.

| Criterion | Evidence | Threshold from |
|---|---|---|
| Positive and variant cases pass on every in-scope platform | Case results this cycle | Specification scope |
| Negative cases pass; noise within budget | Case results; the detection engineer's shadow-mode measurement | Specification noise budget |
| Every severity route delivered end to end | Route case delivery records | Routing matrix |
| Latency within target | T4−T0 values | Owner's target |
| Share of in-scope priority techniques rated Tested (`detection-coverage-mapping`) | Coverage map with BT dates | Owner's threshold |
| No open FAIL on a Critical or High rule; regression suite green | Suite results | Owner |
| Restore drill passed within the cycle | Drill record | Owner's cadence |

Judgement: **Ready**, **Ready with conditions** (each condition owned and dated), or **Not ready**, per criterion with `acceptance-verification`. A criterion without an owner-set threshold is an open item, never passed by assumption.

## Procedure
1. **Scope.** Rules (ID, version, status), specifications, threat model, coverage map, routing matrix, owner's targets, and the environment with its authorisation.
2. **Derive** cases from the specification and threat model with the case-type table and `test-case-design`; record each expected result with its source; freeze the set with SHA-256.
3. **Plan** per case: trigger method, procedure ID and version, target from the test inventory, window, stop conditions, deconfliction contact, cleanup; read each command and cleanup; obtain approval through the orchestrator.
4. **Pre-flight.** Clocks synchronised; the target's sources flowing (read-only query); heartbeat route delivering; no suppression or allow-list covering test entities; owning team told the window and BT IDs.
5. **Execute** one case at a time; capture T0; stop at the first stop condition.
6. **Observe** with bounded, read-only queries (`log-analysis`): event, alert, delivery; record T1–T4.
7. **Clean up** each run, verify the state is reverted, record residuals, and get the environment owner's sign-off.
8. **Judge** each case; send failures by category to their owners; scan evidence with `sensitive-data-scan` before sharing.
9. **Maintain** the regression suite; give rule IDs, BT IDs, and dates to `detection-coverage-mapping`; give the gate judgement when asked.

## Output
| BT ID | Rule (ID, version) | ATT&CK (version, ID) | Type | Trigger (method, procedure ID, target) | Expected (fire, severity, fields, route) | Observed | T4−T0 vs target | Evidence (SHA-256) | Cleanup verified | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|

Then: authorisation and case-set SHA-256, failures by category with owner, regression results, stop-condition events, the gate judgement, and open items with options and one **Recommendation**.

## Quality checklist
- [ ] Cases and expected results were frozen with SHA-256 before the rule's logic was read.
- [ ] Every trigger had written authorisation, a window, stop conditions, a deconfliction contact, and a verified cleanup.
- [ ] No procedure used malware, exploit code, destructive steps, real credentials, real data, or run-time downloads.
- [ ] Every PASS has execution, event, alert, and delivery evidence with UTC times; every FAIL has a category and owner.
- [ ] Latency is reported per stage against the owner's target; no target or threshold was invented.
- [ ] Evidence contains no secrets, customer data, or personal data beyond test identities.

## Pitfalls
- Writing the case from the rule's query, so the test proves the logic matches itself rather than the attack.
- Testing from a host that is allow-listed or routed to a test receiver, so a pass says nothing about production.
- Counting an alert on the platform as success when it never reached the on-call channel.
