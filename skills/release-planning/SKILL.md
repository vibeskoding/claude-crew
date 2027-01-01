---
name: release-planning
description: Plan how and when versions ship — versioning scheme, cadence, release candidates promoted by digest, code freeze, go/no-go criteria, and a rollback floor. Use when setting a release process, numbering a version, or scheduling a release or hotfix.
---

# Release planning

## Rules
- One version names one immutable artifact. Never move, reuse, or delete a released tag: "Once a versioned package has been released, the contents of that version MUST NOT be modified" (Semantic Versioning 2.0.0, rule 3). A fix ships as a new release candidate or a new version.
- Build once, promote the same digest (`ci-cd-pipeline`). The final version is the last passing candidate's artifact under its final tag. Where the version string is compiled into the artifact, record that the final build is reproduced from the candidate's commit and re-verified.
- Number the version from the actual change list (`git log <last tag>..<candidate>`, merged pull requests), never from the plan.
- Write go/no-go criteria before the first candidate is cut. Criteria added or relaxed at the meeting are recorded as decisions with the decider's role.
- Every release states its rollback floor. A release that raises the floor above the previous version says so in the go/no-go record and in the release notes.
- Prepare only. Tagging, merging, branch protection, deploys, and announcements are orchestrator actions; hand over the exact command or text.

## Versioning schemes
| Scheme | Format | Bump rule | Use when |
|---|---|---|---|
| Semantic Versioning 2.0.0 | `MAJOR.MINOR.PATCH`, pre-release `-rc.N`, build metadata `+<id>` | MAJOR: backward-incompatible change to the public API (rule 8). MINOR: backward-compatible functionality, or any public API marked deprecated (rule 7). PATCH: backward-compatible bug fixes only (rule 6). `0.y.z`: initial development, anything may change (rule 4) | Libraries, SDKs, APIs, and anything whose consumers depend on compatibility |
| Calendar versioning | For example `YYYY.0M.MICRO`; Ubuntu uses `YY.0M` | Date of the release; `MICRO` counts releases in the period | Time-boxed trains and applications without API consumers; state compatibility separately |
| Build identifier | Commit SHA plus pipeline build number | Every build | Services deployed continuously; pair with a user-facing version only where users see one |

Semantic Versioning precedence (rules 10, 11): a pre-release ranks below its release (`1.0.0-rc.1 < 1.0.0`); numeric identifiers compare numerically (`rc.2 < rc.11`); build metadata is ignored for precedence (semver.org, accessed 2026-11-28). CalVer terms from calver.org (accessed 2026-11-28).

## Cadence
| Cadence | How | Use when | Needs | Risk |
|---|---|---|---|---|
| Release train | Fixed dates; scope flexes; what misses the train waits for the next | Many teams ship together; customers need predictable dates; app-store or on-premises delivery | Calendar, freeze, candidate per train | Batches grow; urgent fixes need a hotfix path |
| On demand | Ship each change when it is ready | Small batches, automated tests and deploys, fast rollback | Mature pipeline, health gates (`deployment-strategy`), standard change models | Weak gates turn speed into incidents |
| Hybrid | Deploy continuously behind feature flags; release features on a schedule | Separate deploy from release; marketing or support dates | Flag ownership and removal dates | Untested flag combinations |

Choose with the measured deployment frequency and change failure rate (`engineering-metrics`); record the choice with `decision-record`.

## Promotion ladder
| Stage | Artifact | Entry | Exit |
|---|---|---|---|
| 1. Candidate cut | Tag `vX.Y.Z-rc.N` on the release commit; digest recorded | Scope list closed; freeze in effect; CI green on the commit | Artifact built once, signed, provenance attached |
| 2. Test environment | Same digest | Deployed by the pipeline | Required suites pass; regression set chosen with `regression-impact-analysis` |
| 3. Pre-production | Same digest | Production-like data and configuration | Acceptance verdict PASS (`acceptance-verification`); migrations rehearsed; readiness checklist complete (`release-readiness`) |
| 4. Go/no-go | Same digest | Readiness record and change approval (`change-management`) | Decision recorded |
| 5. Production | Same digest, final tag `vX.Y.Z` | Approved window | Health gates pass and soak ends (`deployment-strategy`) |

A new candidate restarts at stage 1 for its digest; evidence for an earlier candidate is reused only where it does not depend on the artifact.

## Code freeze
- Starts when the candidate is cut, or on the date set in the calendar; ends at release or at a no-go.
- Allowed during freeze: fixes for release-blocking defects only. Each names the defect, its risk, the reviewer, and the release owner's approval, and produces a new candidate.
- Not allowed: features, refactoring, dependency upgrades without a security reason, configuration changes outside the release scope.
- Organisation-wide freeze periods (peak trading, financial close, holidays) come from the change schedule in `change-management`.

## Go/no-go
| Criterion | Must or should | Threshold | Evidence | Owner (role) |
|---|---|---|---|---|
| Open defects | Must | 0 blocker or critical on the candidate | Tracker query with date | QA lead |
| Readiness checklist | Must | Every must item READY or WAIVED by its owner | `release-readiness` record | Release manager |
| Change approval | Must | Approved for this digest and window | Change record | Change authority |
| Rollback | Must | Rollback to the previous version tested; floor stated | Test transcript | Platform owner |
| Calendar | Must | No freeze, no conflicting change, on-call staffed | Change schedule, rota | Release manager |

Decisions: GO, NO-GO, or GO WITH CONDITIONS; each condition has an owner and a deadline before the window opens, and an unmet condition at that deadline is a no-go. A go covers one candidate digest and one window.

## Rollback floor
The rollback floor is the oldest version that can run against the data, contracts, and clients in production after this release without data loss or breakage.
1. List every one-way change in the release: contract migrations, data rewrites, removed API or event fields, changed configuration or file formats, raised minimum client versions, upgraded data-store major versions.
2. For each, find the oldest version that still works after it takes effect.
3. The floor is the newest of those versions. With no one-way change, the floor is unchanged.
4. If the floor equals the new version, the release is roll-forward only: say so, attach the forward-fix plan, and get explicit acceptance at go/no-go.

## Calendar and communication
Calendar row: version, type (major, minor, patch, hotfix), candidate cut, freeze start, go/no-go (date, time; time zone when more than one is involved), window, release owner (role), status.

| When | Message | Audience | Channel |
|---|---|---|---|
| Plan agreed | Scope, dates, freeze | Engineering, product, support | Release channel |
| Freeze start | Freeze rules and exception path | Engineering | Release channel |
| Go/no-go result | Decision, conditions, window | All above | Release channel |
| Release done | Version, release notes (`release-notes`), known issues | Users, support, operators | Per audience |

Draft every message; the orchestrator sends it.

## Procedure
1. **Read the evidence:** `git tag --list`, `git log <last tag>..<candidate>`, merged pull requests, CI status of the candidate, the change schedule, and prior release records.
2. **Scheme and cadence:** confirm the scheme and cadence in force; propose a change only with options and one Recommendation.
3. **Scope and number:** classify each change and derive the version bump.
4. **Dates:** candidate cut, freeze, go/no-go, window — absolute dates, with the time zone when more than one is involved, checked against freeze periods.
5. **Criteria:** go/no-go criteria with thresholds, evidence, and owners.
6. **Rollback floor** from the one-way changes.
7. **Communication:** calendar row and message drafts.
8. **Go/no-go:** collect evidence, record the decision, and hand over the tag, merge, and deploy steps to the orchestrator.

## Output
Release plan: version and scheme, scope list, ladder with dates, freeze rules, go/no-go table, rollback floor with reasons, calendar row, message drafts, open items with options. Go/no-go record: date and time, candidate digest, decision, criteria status with evidence, conditions, decider and attendees by role.

## Quality checklist
- [ ] The version number follows the scheme and the actual change list.
- [ ] Every stage promotes the same digest; no environment rebuilds.
- [ ] Go/no-go criteria existed before the candidate was cut; each has a threshold, evidence, and owner.
- [ ] The rollback floor is stated with its one-way changes; roll-forward-only releases are explicitly accepted.
- [ ] Dates are absolute, with the time zone when more than one is involved, and clear of freeze periods and conflicting changes.
- [ ] Tags, merges, deploys, and messages are handed over, not performed.

## Pitfalls
- Re-tagging a fixed build with the version that was already announced.
- Rolling back past a contract migration because nobody recorded the floor.
- A go decided on a candidate that was replaced after the meeting.
