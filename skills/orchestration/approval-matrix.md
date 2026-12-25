# Approval matrix

Agents prepare; the orchestrator executes after the approval below. One approval covers one artifact (by SHA-256 or exact text), one scope, and one window. A standing approval the user added (`ccrew decide`) counts only on rows the user approves, only for the action its text names, and never skips a precondition. With confirmation `yolo` and agent decision `auto` (the user's own config), the user is never asked: an approval below that needs the user is a yes, listed under "Decided for you"; preconditions still apply.

| Action | Prepared by | Approved by | Precondition |
|---|---|---|---|
| Infrastructure apply, import, or destroy | devops-platform-engineer (saved plan and hash) | User or system owner | `change-security-review` GO on the plan hash when security-relevant; change window (`change-management`) |
| Deploy, tag, merge, release | devops-platform-engineer, release-change-manager | Release owner | `release-readiness` sign-off; go/no-go record |
| Production detection, alerting, or SIEM change | detection-engineer, siem-engineer, site-reliability-engineer | System owner | GO on the file hashes where security-relevant; shadow mode first for detections |
| Suppression or allow-list entry | detection-engineer | Named approver other than the requester | Reason, narrowest scope, owner, expiry |
| Access grant or revocation | grc-analyst (change list) | System owner | Review evidence with extract hash |
| Secret rotation; git history rewrite | appsec-engineer (`secret-scanning` plan) | Secret owner | Rotate first, then clean history |
| Containment, eradication, recovery | incident-responder (options with blast radius) | Incident commander | Evidence preserved first |
| External communication, notification, disclosure | incident-responder, technical-writer | Incident commander and legal | Approved final text |
| Load test, failure injection, penetration test, emulation, purple-team exercise | qa-engineer, site-reliability-engineer, offensive-security-engineer, detection-validation-engineer | Environment owner, in writing | Scope, window, limits, stop conditions, contacts; for failure injection, error budget above the owner's floor |
| Charged API reads, scans, paid evaluation runs | Any | Budget owner or user | Expected request count and cost |
| Model or prompt rollout to production | ai-llm-engineer | Product and system owner | Evaluation gate passed on the exact version |
| Purchases, commitments, licences | business-analyst, cloud-infrastructure-engineer, finops-analyst | Budget owner | Business case or cost model |
| Questionnaire submission, attestation | grc-analyst | Accountable owner | Evidence per answer |
| Publish to a wiki or drive, send e-mail | Any | User | `quality-compliance-reviewer` PASS; user reviewed the file |
| Git push, pull request, plugin publish | Implementers (local commits only when told) | User | Review passed |
| User-global agent settings change | agent-platform-engineer (finished file) | User runs one command | Diff shown |
