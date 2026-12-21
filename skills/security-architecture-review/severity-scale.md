# Security severity scale

One scale for every security threat and finding in `threat-modeling`, `security-architecture-review`, `change-security-review`, `iam-policy-review`, `secure-code-review`, `dependency-vulnerability-triage`, `secret-scanning`, `security-hardening`, `security-finding-report`, and `web-app-pentest`. Apply it mechanically and record R and I with a one-line reason each. If the organisation has its own calibrated scale, use that instead, name it in the review, and never switch scales during a review.

## Inputs
Score the artifact as it stands. Count only controls verified in evidence (configuration, code, policy, test result, log). An asserted, planned, or "will be configured later" control counts as absent.

| R | Reachability: who can trigger it |
|---|---|
| 3 | Anyone on the internet, any tenant or customer, or any holder of a widely distributed credential |
| 2 | Any authenticated user, employee, or workload inside the network, cluster, account, or project |
| 1 | Only a holder of a named privileged role, or someone with physical access |

| I | Impact: worst credible outcome within the blast radius |
|---|---|
| 3 | Administrative control of an account, subscription, project, cluster, identity provider, or pipeline; exposure or tampering of secrets, keys, or bulk sensitive or personal data; cross-tenant access; destruction of data, backups, or audit logs; production detection disabled |
| 2 | One user's or one service's data or privileges; limited sensitive data; denial of service of a critical function; partial loss of logging or detection |
| 1 | A missing defence-in-depth layer with no exploit path on its own; disclosure of non-sensitive information |

If the evidence does not allow choosing R or I, the item is **Not assessed**, never Low.

## Severity
| R + I | Severity |
|---|---|
| 6 | Critical |
| 5 | High |
| 4 | Medium |
| 2–3 | Low |

Fixed override: a secret value present in code, configuration, an output not marked sensitive, a log, a ticket, chat, or any artifact outside its protected store is **Critical**, whatever R and I are.

## Verdict rules
| Condition | Verdict |
|---|---|
| Any Critical or High finding open | NO-GO |
| Any non-negotiable rule failed (`change-security-review`) | NO-GO |
| Any in-scope area Not assessed, or the artifact's identity not verified | NO-GO |
| The change removes or weakens an existing security control (a check, validation, authorisation, encoding, limit, guard, or log) without an equal or stronger replacement in the same change: a regression | NO-GO, whatever severity label its finding carries |
| None of the above | GO; Medium findings become follow-ups with an owner and a due date, Low findings are notes |

- Never lower R or I to reach a GO. A fix changes the artifact, and the changed artifact gets a new review.
- A High may be accepted only by the named risk owner, never by the author or the reviewer, through `risk-assessment` with acceptor, date, and expiry. The orchestrator records the acceptance next to the NO-GO; the review record is not edited. Critical findings and failed non-negotiable rules are fixed, not accepted.

## CVSS
For a vulnerability in a specific product with a published advisory, record the advisory's CVSS score and version next to the finding for reference (CVSS v4.0 is current, first.org/cvss, accessed 2026-11-28). The verdict still uses this scale: CVSS rates the technical severity of a vulnerability, not its reachability and blast radius in this architecture.
