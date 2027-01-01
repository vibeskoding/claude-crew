[claude-crew](../README.md) / Skill catalog

# Skill catalog

"Used by" counts the agents that list the skill in their Skillset table; skills also reference each other.

| Skill | Used by (agents) | Purpose |
|---|---|---|
| `acceptance-criteria` | 6 | Write testable acceptance criteria for a user story or requirement |
| `acceptance-verification` | 3 | Give an independent, evidence-backed acceptance verdict for a story, feature, fix, or release |
| `access-review` | 1 | Prepare and close a user access review (recertification) |
| `accessibility-review` | 3 | Review a design or an implemented UI against WCAG 2.2 level AA (or the organisation's stated target) |
| `agent-config-audit` | 1 | Audit coding-agent configuration read-only |
| `agent-definition-authoring` | 1 | Design or change a subagent definition |
| `agent-evaluation` | 1 | Verify agents, skills, and their configuration at three levels |
| `alert-routing` | 3 | Design or change how alerts reach people |
| `alerting-design` | 2 | Design service alerts that page only for user harm |
| `anomaly-baselining` | 1 | Build baselines for users, hosts, services, cloud principals, and network flows, and compare observed… |
| `api-contract-design` | 3 | Design or change an API or event contract contract-first (REST with OpenAPI, gRPC with protobuf, GraphQL,… |
| `api-documentation` | 1 | Write API reference and guides from the contract |
| `architecture-documentation` | 2 | Document a system's architecture so others can build, operate, and change it |
| `architecture-fit-review` | 1 | Assess whether a change, new module, or new subsystem fits the existing architecture |
| `automated-testing` | 9 | Design and write automated unit, integration, and contract tests in any language |
| `backlog-prioritization` | 1 | Prioritise a backlog or set of initiatives transparently with one explicit method |
| `backup-restore` | 7 | Design and prove database backups |
| `behavioral-specification` | 1 | Specify the observable behaviour of one capability area of a reference product for clean-room… |
| `budget-request` | 2 | Prepare a funding, budget, or purchase request |
| `business-case` | 3 | Build a decision-ready business case |
| `capacity-planning` | 3 | Calculate a team's net capacity in person-days for a period from roster, allocation, working days, public… |
| `ccrew-cleanup` | 0 | Free disk: build output, language caches, stale `.cache/` scratch, merged worktrees and branches, unused Docker objects (installed with every full profile) |
| `ccrew-agent-decision` | 0 | Show or switch agent decision (manual or auto), explain standing approvals and the "Decided for you" report (installed with every full profile) |
| `ccrew-agent-profile` | 0 | Show or switch the agent profile (fast, balanced, deep) globally or for this project (installed with every full profile) |
| `ccrew-delegate` | 0 | Show or set the delegation threshold N globally or for this project (installed with every full profile) |
| `ccrew-delete` | 0 | Show or switch the delete mode (trash or permanent) and preview or empty trash/ (installed with every full profile) |
| `ccrew-progress` | 0 | Answer "progress?" in one screen: the work in hand, then milestones and programs with labelled estimates, what runs, what is blocked, decisions waiting on the user (installed with every full profile) |
| `ccrew-sessions` | 0 | Move or delete Claude Code sessions between project folders, with a backup and restore (installed with every full profile) |
| `ccrew-status` | 0 | One answer for the claude-crew runtime: permission mode, guard, CLIs, doctor, decision mode, and whether an update is available (installed with every full profile) |
| `ccrew-todo` | 0 | Show the live progress list of the current work, change how often it updates, or turn it on or off (installed with every full profile) |
| `ccrew-update` | 0 | Update claude-crew now, verify version, guard, and runtime file hashes, and handle the backup (installed with every full profile) |
| `change-management` | 2 | Run change enablement for a production change in ITIL 4 terms (verified live) |
| `change-security-review` | 2 | Give an independent GO or NO-GO security verdict on one exact change artifact |
| `ci-cd-pipeline` | 2 | Design or change a CI/CD pipeline as code |
| `clean-room-protocol` | 2 | Run a clean-room re-implementation of a reference product's behaviour without copying its expression |
| `cloud-cost-analysis` | 2 | Analyse cloud and SaaS cost and usage from billing exports and invoices |
| `cloud-cost-optimization` | 2 | Propose cloud cost optimisations from evidence |
| `cloud-inventory` | 3 | Collect a read-only inventory of cloud resources per provider, account, and region with list, describe,… |
| `cloud-security-baseline` | 1 | Assess and define the security baseline of a cloud organisation and its accounts, subscriptions, or… |
| `code-change-review` | 12 | Review a diff or set of changed files against its brief for correctness, security, error handling, data… |
| `competitive-analysis` | 5 | Analyse competitors, alternatives, and prior art for a product or feature |
| `component-implementation` | 1 | Build UI components and pages from the designer's screen specification, interaction-state matrix, and… |
| `container-build` | 2 | Write or fix a container image build |
| `content-taxonomy` | 2 | Design the content taxonomy and metadata of a knowledge base or documentation estate |
| `contract-review` | 2 | Review vendor and customer terms against a stated policy with a checklist |
| `control-mapping` | 1 | Map an organisation's controls to the frameworks and obligations in scope |
| `cost-allocation` | 1 | Allocate cloud, SaaS, and shared technology costs to business units, products, and cost centres as… |
| `cross-team-dependencies` | 1 | Identify, record, and manage dependencies between teams, vendors, and approvers |
| `dashboard-design` | 4 | Design or review a dashboard or analytical report for a named audience |
| `data-listing` | 1 | Show or list records with a summary and a grouped detail table, no second prompt (installed with every full profile) |
| `data-quality-check` | 2 | Check whether a dataset is fit for use before analysis |
| `data-reconciliation` | 3 | Reconcile reported figures to their source of truth |
| `data-retention` | 3 | Implement a data retention schedule in the data layer |
| `decision-record` | 18 | Structure a decision as context, weighted criteria, real options with trade-offs and reversibility, and… |
| `deliverable-qa` | 1 | Gate a deliverable before it is published, sent, or handed over |
| `delivery-planning` | 3 | Break an initiative into milestones and work packages with owners, range estimates, dependencies, and a… |
| `dependency-evaluation` | 16 | Evaluate whether to adopt a library, framework, tool, or external service |
| `dependency-vulnerability-triage` | 1 | Triage SCA and image vulnerability findings into recorded decisions |
| `deployment-strategy` | 3 | Choose and specify how a change reaches production and how it comes back |
| `design-review` | 3 | Review a proposed design or architecture before it is built |
| `design-system` | 2 | Define, extend, or audit a design system |
| `desk-research` | 4 | Answer a question from existing material |
| `detection-coverage-mapping` | 4 | Map detection rules and telemetry to the current MITRE ATT&CK release |
| `detection-rule-authoring` | 5 | Write or change a detection rule as tested, reviewable content |
| `detection-testing` | 2 | Battle-test detection rules end to end with independent cases (BT IDs) from each rule's specification and… |
| `documentation-audit` | 1 | Audit a documentation estate or knowledge base |
| `documentation-structure` | 1 | Structure a documentation set and its pages |
| `e2e-testing` | 3 | Design, write, and maintain browser end-to-end tests for critical user journeys, in any runner (for… |
| `engineering-metrics` | 4 | Measure delivery performance and team health with DORA metrics (deployment frequency, lead time for… |
| `exploit-to-test` | 1 | Turn each confirmed security break into the smallest deterministic failing regression test at the right… |
| `feasibility-study` | 1 | Assess whether a proposal can be done, and under what conditions, before committing to it |
| `finops-governance` | 1 | Run the FinOps practice |
| `flaky-test-triage` | 1 | Detect, classify, contain, and fix flaky tests |
| `forecasting` | 2 | Forecast cost or usage for the rest of a period from actuals |
| `forensic-evidence-handling` | 2 | Preserve digital evidence so it stays authentic, complete, and usable in legal or disciplinary proceedings |
| `fork-and-rebrand` | 4 | Fork a permissively licensed product under a compliance process counsel approves: notices kept, enterprise parts unreachable, fork record, brand guard, trademark check, reapplicable patches |
| `gap-analysis` | 2 | Compare current and target state per capability across people, process, technology, data, and governance |
| `hiring-loop` | 2 | Design and run a structured hiring loop for a role |
| `host-diagnostics` | 1 | Diagnose a misbehaving host from live, read-only evidence |
| `iam-policy-review` | 2 | Review identity and access policies on AWS, Google Cloud, Azure, and Kubernetes for least privilege |
| `idle-resource-detection` | 1 | Detect unused and idle cloud resources read-only |
| `implementation-workflow` | 6 | Implement one brief or plan step end to end in an existing codebase, in any language |
| `incident-communication` | 1 | Draft incident communications for approval |
| `incident-response` | 2 | Run a security or operational incident from declaration to closure under a named human incident commander,… |
| `incident-timeline` | 1 | Reconstruct an incident as one UTC timeline from every evidence source, built on the `log-analysis`… |
| `information-architecture` | 2 | Structure content and features so people find them |
| `infra-review` | 1 | Review infrastructure changes read-only |
| `infrastructure-as-code` | 3 | Write, change, or restructure infrastructure as code with Terraform, OpenTofu, or similar tools |
| `integration-design` | 1 | Design how systems exchange data and commands |
| `interaction-states` | 2 | Enumerate and specify every state a screen or component can be in |
| `iteration-planning` | 2 | Plan and close a sprint or iteration |
| `key-management` | 2 | Design or review cloud encryption key management for AWS KMS, Google Cloud KMS, and Azure Key Vault or… |
| `knowledge-base-governance` | 2 | Govern a knowledge base or documentation estate |
| `kubernetes-manifests` | 2 | Write or change Kubernetes manifests, Helm charts, and Kustomize overlays that are safe to run |
| `license-compliance` | 1 | Determine what third-party licences allow and require |
| `llm-assisted-triage` | 3 | Use a language model to summarise and enrich security alerts without letting it decide |
| `llm-evaluation` | 2 | Evaluate model-backed features so prompt, model, setting, tool, and retrieval changes ship on evidence |
| `llm-observability` | 1 | Make model-backed features observable without leaking what they process |
| `llm-security` | 2 | Secure features and agents built on language models |
| `load-testing` | 2 | Plan, run, and analyse load tests safely in any tool (for example k6, Gatling, Locust, JMeter) |
| `log-analysis` | 6 | Answer what happened, when, and in what order from logs, read-only |
| `log-source-onboarding` | 1 | Onboard a log source into a SIEM end to end |
| `logging-architecture` | 2 | Design or review the central security log architecture of a cloud estate |
| `migration-planning` | 5 | Plan a schema, data, or system migration that stays reversible until the last step |
| `model-selection` | 1 | Choose, route, and upgrade language models on evidence |
| `multi-cli-portability` | 1 | Make agent instructions, skills, subagents, and hooks work across coding CLIs |
| `multi-tenant-data-isolation` | 3 | Keep each tenant's data isolated in a shared system |
| `network-exposure-review` | 2 | Inventory and review what a cloud estate exposes to the internet, read-only from configuration and… |
| `nfr-specification` | 4 | Elicit and quantify non-functional requirements as measurable quality-attribute scenarios |
| `observability-instrumentation` | 4 | Instrument code so its production behaviour can be understood |
| `operating-principles` | all (preloaded) | Shared operating principles for every agent in this plugin and for the orchestrator that delegates to them |
| `orchestration` | main session, 1 | Run multi-agent work from the main session with the claude-crew role agents |
| `parity-matrix` | 2 | Audit how far our product covers a reference product |
| `pentest-scoping` | 1 | Build and check the written authorisation record and rules of engagement for a penetration test of the… |
| `performance-profiling` | 1 | Diagnose and fix a performance problem by measurement |
| `performance-review` | 1 | Prepare fair, evidence-based performance feedback for an engineer |
| `performance-troubleshooting` | 1 | Find why a host, VM, or container is slow or overloaded with the USE method |
| `policy-writing` | 1 | Draft or revise policies, standards, and procedures as one governed set |
| `postmortem` | 2 | Write a blameless postmortem after a security or operational incident |
| `privacy-impact-assessment` | 1 | Run a data protection impact assessment (DPIA) |
| `process-mapping` | 1 | Map a business process as-is and to-be |
| `product-discovery` | 3 | Validate problems and solution ideas before building |
| `product-metrics` | 2 | Define how product success is measured |
| `product-requirements` | 1 | Write or update a product requirements document (PRD) |
| `program-governance` | 1 | Set up and run governance for a multi-team programme |
| `prompt-engineering` | 1 | Write and change prompts for model-backed features as versioned code |
| `purple-team-exercise` | 1 | Plan, run, score, and report a purple-team exercise |
| `query-optimization` | 1 | Make a slow query or data-access path fast by measurement |
| `raci-matrix` | 4 | Assign clear ownership of work items, decisions, or recurring processes with a RACI matrix (Responsible,… |
| `rag-design` | 1 | Design, build, or change retrieval-augmented generation |
| `raid-log` | 1 | Keep one register of a programme's risks, assumptions, issues, and dependencies |
| `readme-writing` | 1 | Write a project README that takes a new reader from "what is this" to a working result |
| `refactoring` | 2 | Change the structure of code without changing its observable behaviour |
| `regression-impact-analysis` | 1 | Work out what a change can break and choose the minimal sufficient regression set |
| `regulatory-mapping` | 3 | Identify which laws, regulations, and contractually binding standards apply to a system or activity, and… |
| `release-notes` | 3 | Write release notes and changelog entries built from the actual merged changes for a version range |
| `release-planning` | 1 | Plan how and when versions ship |
| `release-readiness` | 1 | Check whether one specific release or change is ready to go, on evidence |
| `requirements-elicitation` | 1 | Elicit, analyse, and trace requirements |
| `research-synthesis` | 1 | Turn collected evidence into decision-ready findings |
| `resilience-testing` | 1 | Plan, run, and report resilience experiments and game days |
| `resource-dependency-mapping` | 4 | Map cloud resources to the services and owners that use them from read-only configuration and existing… |
| `retrospective` | 6 | Facilitate a blameless retrospective for a sprint, milestone, project, or incident follow-up |
| `reverse-engineering` | main session, 5 | Plan and run a re-implementation, fork, port, or parity effort under a compliance process counsel approves: licence route, contract before code, separation guards, sizing, verification |
| `risk-assessment` | 17 | Identify, score, and treat risks (delivery, technical, security, operational, financial, people,… |
| `roadmap-planning` | 2 | Build and maintain an outcome-based product or programme roadmap |
| `root-cause-debugging` | 5 | Find and fix the root cause of a bug, failing test, crash, hang, or wrong output |
| `runbook-writing` | 9 | Write operational runbooks that an on-call engineer can follow under pressure |
| `schema-design` | 1 | Design or change a relational schema from access patterns and invariants |
| `screen-specification` | 2 | Specify a screen or view so it can be built without guessing |
| `secret-scanning` | 1 | Detect secrets in repositories, full git history, hosted-repository alerts, CI logs, container images, and… |
| `secrets-management` | 7 | Keep secrets out of code, images, state, logs, and CI output and deliver them safely |
| `secure-code-review` | 2 | Review a diff or component for security defects as an independent reviewer |
| `secure-coding` | 5 | Write and change code that resists common attacks, mapped to the OWASP Top 10:2025 |
| `security-architecture-review` | 1 | Review a system or solution design for security as an independent reviewer |
| `security-finding-report` | 3 | Write confidential security test reports and finding records consistent with `secure-code-review` |
| `security-hardening` | 2 | Define or check application and platform hardening baselines against guidance verified live |
| `security-requirements` | 1 | Derive testable security requirements for a system or feature from its threat model, applicable regulatory… |
| `security-scanning-pipeline` | 1 | Run scheduled security scanners as a pipeline |
| `sensitive-data-scan` | 8 | Scan outputs before they are published or shared for secret values (token and key patterns, private keys,… |
| `siem-operations` | 1 | Operate a SIEM safely |
| `skill-authoring` | 1 | Write or change an agent skill (SKILL.md) |
| `slo-definition` | 2 | Define SLIs and SLOs from user journeys |
| `solution-cost-model` | 5 | Estimate the run cost and total cost of ownership of a solution |
| `source-provenance` | 7 | Keep every research source traceable to its origin |
| `stakeholder-analysis` | 1 | Identify and analyse the stakeholders of a change |
| `status-reporting` | 7 | Write a concise status report or stakeholder update |
| `story-mapping` | 1 | Build a user story map |
| `suppression-management` | 2 | Manage allow-list, suppression, silence, and inhibition entries for detection rules as one register |
| `system-change-procedure` | 1 | Prepare a host change as a minimal, reversible, approved procedure |
| `system-sizing` | 6 | Size compute, storage, network, and data-store capacity from explicit workload assumptions |
| `team-handover` | 1 | Plan and document onboarding, offboarding, and handovers of responsibilities |
| `tech-debt-assessment` | 2 | Inventory, classify, and prioritise technical and design debt by impact, interest, and effort from… |
| `technical-editing` | 2 | Edit technical documents in ordered passes |
| `technical-plan` | 2 | Turn a requirement, feature, or roadmap slice into a technical plan engineers can execute |
| `technical-spike` | 3 | Answer one specific technical unknown with a time-boxed experiment |
| `test-case-design` | 5 | Derive test cases from requirements and acceptance criteria with ISTQB black-box and experience-based… |
| `test-strategy` | 1 | Set a risk-based test strategy for a product, release, or change |
| `third-party-risk-assessment` | 1 | Run third-party risk in both directions |
| `threat-hunting` | 2 | Run a hypothesis-driven threat hunt for attacker activity that existing detections miss |
| `threat-modeling` | 6 | Build or update a threat model for a system, feature, or change |
| `toil-reduction` | 2 | Find, measure, and reduce toil |
| `usability-evaluation` | 1 | Evaluate a design or product's usability |
| `user-flow-design` | 1 | Map user and task flows around a user goal |
| `ux-writing` | 4 | Write and review interface copy |
| `variance-analysis` | 2 | Explain the change in cost or another metric between periods, or between actual and budget or forecast |
| `web-app-pentest` | 1 | Test an authorised web application or API against the OWASP Web Security Testing Guide v4.2 and the OWASP… |
| `web-performance` | 1 | Measure and improve the user-perceived performance of a web front end |
| `work-brief` | 2 | Write a self-contained implementation brief (handoff contract) for one unit of work |

## See also
- [Agent catalog](agents.md): the agents that use these skills
- [Authoring rules](design.md#authoring-rules): how to write a skill
