---
name: program-governance
description: Set up and run multi-team programme governance — mandate, forums, decision rights, reporting pack, stage gates, change control, and benefits tracking. Use when a programme starts, decisions stall, baselines drift, or before a steering committee.
---

# Programme governance

Here a programme is the whole initiative: its milestones and the programs under them (the work-item tree in `orchestration`).

## Rules
- Every forum exists to make a named decision. A forum that only exchanges status is replaced by the reporting pack.
- Decision rights are written and confirmed before the first decision (`raci-matrix`): one accountable person per decision type, a tolerance, and where it goes beyond tolerance.
- Manage by exception: within tolerance the owner decides and reports; beyond it, escalate with options, one Recommendation, the decider, and a deadline.
- Tolerances come from the sponsor at the mandate. Never assume a value; until set, every change in date, scope, or budget escalates.
- Baselines (scope, milestones, budget, benefits) change only through change control; the previous baseline stays in the change log.
- One reporting pack per cycle, built once from tracker exports, plans, the RAID log, and the dependency board, with a stated data cut-off. Every forum uses the same numbers.
- Programme RAG is not an average. It is the worst status on the critical path, or RED while a Critical RAID item is unresolved, with the reason (definitions in `status-reporting`).

## Forums
Frequencies are starting points (guidance); fit them to iteration length and the decision volume.

| Forum | Decision it makes | Chair | Members (roles) | Frequency | Inputs | Outputs |
|---|---|---|---|---|---|---|
| Team sync | Unblock work across teams; confirm dependency and RAID status | Delivery or programme manager | Team leads, dependency counterparts | Weekly, 30 min | Dependency board, RAID changes, iteration status | Updated board and RAID; actions with owner and date |
| Programme review | Re-plan within tolerance; decide what escalates | Programme manager | Engineering managers, product manager, tech lead or architect, release manager | Every iteration or two weeks | Reporting pack | Decisions within tolerance, escalations, updated forecast |
| Steering committee | Decisions beyond tolerance: scope, dates, budget, risk acceptance; stage gates | Sponsor | Sponsor, business owner, product, engineering, finance or risk as needed | Monthly and at each gate | Steering pack: summary, decisions needed, change requests, top RAID, benefits | Decisions with decider and date; gate outcomes |

## Decision rights
| Decision | Accountable | Within tolerance | Beyond tolerance |
|---|---|---|---|
| Product scope and priority | Product manager | Reorder or swap items in a milestone without changing its outcome | Steering committee |
| Technical approach | Tech lead or solution architect | Choices inside the agreed architecture and estimates | Programme review; steering when dates or budget exceed tolerance |
| Staffing and allocation | Engineering manager | Moves inside the team | Steering for cross-team moves or added people |
| Team forecast dates | Team's engineering manager (`delivery-planning`) | Slip absorbed by the milestone buffer | Programme review |
| Milestone and end dates | Sponsor | Slip absorbed by the programme buffer | Steering committee |
| Budget and contingency | Sponsor or budget owner | Contingency use up to the agreed limit | Steering committee |
| Risk acceptance | Per the organisation's risk policy; otherwise Low and Medium by the risk owner, High by the sponsor, Critical by the steering committee (guidance) | — | Next level up |
| Cadence, RAID process, pack format | Programme manager | Changes that add no obligation to members | Programme review |

## Reporting pack
| Section | Content | Built with | Forums |
|---|---|---|---|
| Summary | Programme RAG with reason, key message, decisions needed with deadline | `status-reporting` | All |
| Milestones | Planned, forecast range, status; critical path | `delivery-planning` | Review, steering |
| RAID | Top risks and issues, escalations, changes since the last pack | `raid-log` | All |
| Dependencies | RED and critical-path items; team-by-team matrix | `cross-team-dependencies` | Sync, review |
| Delivery flow | Goal attainment, carry-over, throughput, cycle time, DORA trend per team, never per person | `iteration-planning`, `engineering-metrics` | Review |
| Change requests | Open and decided since the last pack | Change control below | Review, steering |
| Benefits | Leading indicators against plan | `business-case`, `product-metrics` | Steering |
| Steering view | One screen: RAG, milestones, top decisions | `dashboard-design` | Steering |

Every pack states "Data to YYYY-MM-DD HH:MM" (with the zone when more than one is involved) and the export behind each figure.

## Stage gates
Scale the number of gates to size and risk; a small programme may merge G0–G2.

| Gate | Question | Evidence | Decider |
|---|---|---|---|
| G0 Mandate | Is the problem worth exploring? | Problem, outcome, sponsor, rough size, constraints | Sponsor |
| G1 Approve | Is this the right way to do it? | Business case with options (`business-case`), top risks, governance charter | Steering committee |
| G2 Baseline | Can we deliver it? | Plan with critical path and forecast range, capacity fit, RAID log, RACI, dependency board | Steering committee |
| G3 Release | Is it ready for users? | Acceptance verification, `release-readiness` record | Go/no-go owner per `release-planning` |
| G4 Close | Did we deliver, and who owns the benefits now? | Closure report, open RAID items transferred, benefit owners and measurement dates, `retrospective` | Sponsor |

Outcomes: go; go with conditions (each with owner and date); re-plan and return; stop. Record each with `decision-record`.

## Change control
Covers scope, milestone dates, budget, and benefits. Releases follow `release-planning` and production changes follow `change-management`, not this process.

1. **Raise.** Change request: what changes, why, requester, date raised.
2. **Assess impact** through the owners: scope and value (product manager), approach and effort in person-days (tech lead), capacity and dates (engineering manager), cost (budget owner), risks (`raid-log`), benefits.
3. **Options:** approve, approve modified, defer, reject, each with its effect. Mark one Recommendation.
4. **Decide** at the level the impact reaches in the decision-rights table.
5. **Rebaseline.** Version the plan (`delivery-planning` change log) and the roadmap (`roadmap-planning` change log); update the RAID log and dependency board; report in the next pack.

| CR | Raised | Change and reason | Impact: scope, dates, person-days, cost, risk, benefits | Options | Recommendation | Decider | Decision and date | Baseline version |
|---|---|---|---|---|---|---|---|---|

## Benefits tracking
- Take each benefit from the business case's realisation plan: metric (`product-metrics`), baseline with source and date, target, measurement date, owner.
- During delivery report leading indicators; after release report the benefit metric at its measurement dates.
- Status per benefit: on track, at risk, or not yet measurable, always with the evidence.
- A change request that removes or delays a benefit states the effect.
- At close, transfer each benefit to a named business owner with its remaining measurement dates.

## Procedure
1. **Mandate.** Sponsor, objectives, scope boundaries, constraints, tolerances. Ask the orchestrator for anything missing, with a recommended answer.
2. **Design** the minimum forums and gates; write decision rights and confirm them with `raci-matrix`.
3. **Specify** the reporting pack and the steering view.
4. **Write** the charter with [charter-template.md](charter-template.md); it is `proposed` until the sponsor approves it.
5. **Operate.** Before each forum: agenda and pack. After it: minutes with decisions (decider, date, `decision-record` link), actions (owner, due date), RAID and board updates.
6. **Review governance** every quarter or at each gate: decision latency (escalation to decision, in working days), overdue actions, forums that took no decision. Remove or merge what does not earn its time.

## Output
1. Governance charter from [charter-template.md](charter-template.md).
2. Per forum cycle: agenda, reporting pack, and minutes with decisions and actions.
3. Change log and benefits register in the formats above.

## Quality checklist
- [ ] Every forum names its decision, chair, members by role, cadence, inputs, and outputs.
- [ ] Every decision type has one accountable person, a tolerance, and an escalation route.
- [ ] Tolerances came from the sponsor or are marked as not set.
- [ ] The pack states its data cut-off and every figure ties to an export or plan.
- [ ] Every gate lists its evidence and decider; outcomes are recorded.
- [ ] Every baseline change has a change request with impact, options, one Recommendation, and a decider.
- [ ] Every benefit has a metric, baseline, target, measurement date, and owner.

## Pitfalls
- Status meetings without decisions, so decisions happen in corridors and are never recorded.
- Steering committees asked to "note" a slip instead of choosing between options.
- Moving dates or scope by editing the plan, with no change request and no previous baseline.
