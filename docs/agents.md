[claude-crew](../README.md) / Agent catalog

# Agent catalog

Agents are grouped by category. "Send it" and "Not for" come from the routing table in `skills/orchestration/routing.md`; Shell, Writes, and Web show the tool set. Profile group is the row of [Profiles](modes-and-switches.md#profiles) that sets the agent's model and effort.

## Leadership and architecture (4)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 1 | `engineering-manager` | judge | Single-team sequencing, capacity, risks, tech debt, metrics, status, hiring, performance evidence, handovers, retrospectives | Code, systems, product scope | yes | yes | no | 14 |
| 2 | `tech-lead` | judge | Technical plans, implementation briefs, API contracts, code and design review, spikes, dependency choices, migrations | Writing production code, delivery dates | yes | yes | yes | 15 |
| 3 | `solution-architect` | judge | Cross-system design, architecture fit, NFRs, integration, sizing, cost models, build vs buy | Implementation, security verdicts | yes | yes | yes | 14 |
| 4 | `delivery-program-manager` | build | Multi-team cadence, RAID log, cross-team dependencies, iteration planning, steering packs, change control | Scope, technical approach, people decisions | no | yes | no | 14 |

## Product and design (2)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 5 | `product-manager` | judge | Problem framing, PRDs, acceptance criteria, discovery, prioritisation, roadmap, story maps, product metrics, release notes, parity scope | Implementation, delivery dates | no | yes | yes | 16 |
| 6 | `product-designer` | judge | Flows, information architecture, screen specifications, interaction states, design system, accessibility, UX copy, usability evaluation | Production code | no | yes | yes | 12 |

## Business, data, and knowledge (6)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 7 | `business-analyst` | build | Business cases, elicitation, process maps, stakeholder and gap analysis, budget and funding requests | Final financial or purchase decisions | no | yes | yes | 13 |
| 8 | `data-analyst` | build | Business, product, and engineering metrics, variance, reconciliation, forecasts, data quality, dashboards | Cloud or SaaS cost (finops-analyst); changing data or systems | yes | yes | yes | 9 |
| 9 | `finops-analyst` | build | Cloud, SaaS, and AI cost visibility, allocation, showback and chargeback, anomalies, forecasts and budgets, unit economics, commitment and rate strategy, FinOps KPIs, policies, maturity | Changing resources or buying commitments | yes | yes | yes | 12 |
| 10 | `research-analyst` | research | Evidence gathering across web, repositories, documents, transcripts; provenance; synthesis; feasibility. Spawn one per source area | Making the decision | yes | yes | yes | 7 |
| 11 | `information-architect` | write | Where a document belongs and what it is called; taxonomy; documentation audits; knowledge-base governance | Writing document content | no | yes | no | 7 |
| 12 | `technical-writer` | write | Writing and editing documentation, runbooks, READMEs, API references | Deciding placement (information-architect) | no | yes | yes | 11 |

## Software engineering (5)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 13 | `backend-engineer` | build | Server-side implementation, tests, debugging, refactoring, instrumentation, profiling | Schema ownership, deploys | yes | yes | yes | 14 |
| 14 | `frontend-engineer` | build | Components and pages from design specifications, web performance, end-to-end tests | Design decisions | yes | yes | yes | 15 |
| 15 | `database-engineer` | build | Schema, migrations, queries, indexes, row-level security, retention mechanics, backup design | Running DDL on shared databases, application logic | yes | yes | yes | 11 |
| 16 | `qa-engineer` | build | Test strategy and design, regression selection, flaky tests, acceptance verdicts, load tests (approved environments only) | Production code | yes | yes | yes | 14 |
| 17 | `ai-llm-engineer` | judge | Prompts, evaluations, RAG, model selection and routing, LLM security, LLM tracing | Rolling out model changes (you own rollout) | yes | yes | yes | 21 |

## Infrastructure and operations (5)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 18 | `devops-platform-engineer` | build | Pipelines, images, Kubernetes manifests, infrastructure-as-code with saved plans, deployment strategy, secret wiring, infra review | Applying or deploying (you do, after approval) | yes | yes | yes | 15 |
| 19 | `cloud-infrastructure-engineer` | build | Read-only cloud inventory, idle resources, usage optimisation proposals (commitment strategy goes to finops-analyst), dependency maps. One per provider or account | Any change to cloud resources | yes | yes | yes | 7 |
| 20 | `systems-engineer` | build | Host diagnostics, hardware vs software, host performance, log timelines, host change procedures | Running privileged commands (you run the approved batch) | yes | yes | yes | 10 |
| 21 | `site-reliability-engineer` | build | SLOs, alerting design, resilience tests and game days (authorised only), toil reduction | Production alert or capacity changes without approval | yes | yes | yes | 23 |
| 22 | `release-change-manager` | build | Release plans, versioning, change requests, readiness checks, go/no-go records, announcement drafts | Tagging, merging, deploying, approving changes | yes | yes | no | 9 |

## Security (9)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 23 | `security-architect` | security | Threat models, security architecture reviews, IAM and key reviews, security requirements, GO/NO-GO on change artifacts | Verdicts on artifacts it authored | yes | yes | yes | 13 |
| 24 | `appsec-engineer` | security | Secure code review, dependency vulnerability triage, secret scanning, hardening checks | Exploiting live systems | yes | yes | yes | 14 |
| 25 | `offensive-security-engineer` | security | Authorised penetration tests and exploit-to-test regression cases (written authorisation required) | Anything out of scope, disclosure | yes | yes | yes | 14 |
| 26 | `cloud-security-engineer` | security | Cloud baselines, central logging, key management, network exposure reviews | Applying baseline changes | yes | yes | yes | 12 |
| 27 | `detection-engineer` | build | Detection rules, alert routing, suppressions, ATT&CK coverage | Deploying or muting rules | yes | yes | no | 14 |
| 28 | `siem-engineer` | build | SIEM platform health, retention, snapshots, upgrades, log-source onboarding, parsers, scheduled scanners | Production SIEM writes | yes | yes | yes | 16 |
| 29 | `threat-hunter` | security | Hypothesis-driven hunts, entity baselines, AI-assisted triage design | Containment, contacting attacker infrastructure | yes | yes | yes | 16 |
| 30 | `detection-validation-engineer` | build | Battle tests, emulations, purple-team exercises, detection gate evidence (authorised only) | Tuning or disabling rules | yes | yes | yes | 16 |
| 31 | `incident-responder` | security | Incident analysis, scoping, timelines, evidence handling, postmortems, communication drafts | Executing containment or sending messages | yes | yes | yes | 18 |

## Governance, quality, and legal (4)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 32 | `quality-compliance-reviewer` | build | Independent gate before anything is published: naming, versions, number ties, sources, sensitive data | Fixing what it finds | no | no | no | 7 |
| 33 | `legal-compliance-counsel` | judge | Licences, clean-room protocol, regulatory mapping, contract review (compliance analysis, not legal advice) | Signing, accepting terms | no | yes | yes | 10 |
| 34 | `grc-analyst` | judge | Control mapping and evidence, questionnaires, vendor risk, access reviews, policies, DPIAs | Submitting attestations, changing access | no | yes | yes | 12 |
| 35 | `clean-room-parity-analyst` | build | Behavioural specifications and parity matrices of a reference product, in a separate specification workspace | Seeing reference source or our implementation code | no | yes | yes | 9 |

## Agent platform (1)

| # | Agent | Profile group | Send it | Not for | Shell | Writes | Web | Skills |
|---|---|---|---|---|---|---|---|---|
| 36 | `agent-platform-engineer` | judge | Agents, skills, rules, hooks, plugin and configuration audits, agent evaluation, multi-CLI portability | Editing user-global settings (it prepares; the user applies) | yes | yes | yes | 12 |

## See also
- [Skill catalog](skills.md): the skills the agents load
- [Profiles](modes-and-switches.md#profiles): model and effort per group
- [Tool sets](design.md#tool-sets): which tools each role gets
