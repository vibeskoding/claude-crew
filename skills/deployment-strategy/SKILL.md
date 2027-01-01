---
name: deployment-strategy
description: Choose how a change reaches production and rolls back — rolling, blue-green, canary, or feature-flag release, health gates, automatic rollback, and expand-and-contract migrations. Use when planning a risky deploy, progressive delivery, or rollback.
---

# Deployment strategy

## Rules
- Rollback means redeploying the previous immutable artifact (digest) with its configuration version. Never rebuild, patch in place, or edit live objects in production.
- Define the health gate and the rollback trigger before the deploy starts, with thresholds from the service's SLOs or a measured baseline. With no SLO, raise an open item to the service owner or site reliability engineer with options; do not invent thresholds.
- Old and new versions run side by side in every strategy except recreate. Schema, API, event, and configuration changes must work with both versions for that window (`migration-planning`: expand, migrate, contract; contract only after the old version is gone and the new one has soaked).
- Data and external side effects do not roll back with code: migrations, sent messages, and third-party calls need their own reversal or a forward fix. State which.
- Agents prepare the plan and the runbook; the orchestrator and the change approver execute it in an announced window.

## Strategies
| Strategy | How | Use when | Rollback | Cost or caveat |
|---|---|---|---|---|
| Recreate | Stop old, start new | Downtime is accepted; versions cannot coexist | Redeploy previous, with downtime again | Downtime |
| Rolling | Replace instances in batches | Default for stateless services with compatible versions | Roll back to the previous revision; takes as long as a rollout | Mixed versions throughout; slow rollback at scale |
| Blue-green | Full new environment, traffic switched at once | Rollback must take seconds; capacity for two environments | Switch traffic back | Double capacity during the switch; a shared database must suit both |
| Canary | A small traffic share to the new version, raised in steps while gates pass | High-risk change with enough traffic for a signal per step | Shift all traffic to stable | Needs traffic splitting (mesh, ingress, or a progressive delivery controller such as Argo Rollouts or Flagger) and metrics per version |
| Feature flag | Deploy dark, enable per cohort | Separating deploy from release; business-controlled rollout | Turn the flag off | Both paths tested; each flag has an owner and a removal date |

Canary steps such as 1%, 5%, 25%, 50%, 100% with a fixed bake time per step are guidance; size steps so each yields enough requests to compare error rates.

## Health gates
Derive error-ratio and latency thresholds and burn-rate rollback triggers from the service SLOs (`slo-definition`) and burn-rate alerts (`alerting-design`); an exhausted error budget blocks non-exempt releases per the error budget policy.
| Signal | Compare | Source of the threshold |
|---|---|---|
| Error ratio | New version against stable over the same window | SLO and error budget |
| Latency p95 and p99 | New against stable | SLO or baseline |
| Saturation | CPU, memory, restarts, OOM kills, queue depth | Capacity plan |
| Business check | Key transaction success (for example checkout) | Product owner |
| Rollout progress | Pods ready within the deadline | Platform; Kubernetes reports `ProgressDeadlineExceeded` but does not roll back on its own |

A trigger names the signal, the margin, the window, and the number of consecutive failing intervals, and the action: pause, roll back, or page.

## Migration ordering
| Change | Order |
|---|---|
| Add a table or nullable column (expand) | Migrate, then deploy code that uses it |
| Remove a column (contract) | Deploy code that no longer uses it, soak, then migrate |
| Rename | Add new, write both, backfill, read new, stop writing old, remove old |
| Breaking API or event change | Run the new version alongside the old; consumers move; retire the old |

Run migrations as a separate, gated step, never on application start across replicas racing each other.

## Procedure
1. **Classify** the change: reversibility, data impact, blast radius, traffic, and the compatibility window.
2. **Choose** the strategy from the table; record a `decision-record` when it sets a precedent.
3. **Gates and triggers** from SLOs or baseline, with their owners.
4. **Order** migrations, configuration, and feature flags.
5. **Write** the deploy plan and its runbook (`runbook-writing`), with the point of no return named.
6. **Window and announcement:** date and time (time zone when more than one is involved), duration, freeze-calendar check, approver, owner on call, channel; announce before with impact and rollback trigger, and after with the result. Classify the change, route its approval, and draft the announcements with `change-management`.

## Output
| # | Step | Artifact or version | Gate (signal, threshold, bake time) | Rollback trigger | Rollback action | Reversible | Owner |
|---|---|---|---|---|---|---|---|

Then: strategy and reason, migration order, change window and announcement, irreversible parts, open items with options.

## Quality checklist
- [ ] The strategy is justified by risk, reversibility, and capacity.
- [ ] Every step has a gate and a rollback trigger with a sourced threshold.
- [ ] Rollback redeploys a named previous digest and configuration version.
- [ ] Old and new versions are compatible for the whole overlap; contract steps come after the soak.
- [ ] Irreversible effects (data, messages, external calls) are listed with their remedy.
- [ ] Window, approver, owner on call, and announcements are set.

## Pitfalls
- A migration that drops or renames a column in the same deploy as the code change.
- Canary gates on aggregate metrics that hide the new version's errors among the stable version's traffic.
- Treating a deploy without a tested rollback as reversible.
