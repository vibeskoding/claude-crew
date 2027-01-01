---
name: incident-communication
description: Draft incident communications — notices per audience (staff, customers, regulators, media), factual wording, and a notification deadline tracker. Nothing is sent until legal and the incident commander approve. Use during and after an incident.
---

# Incident communication

## Rules
- Draft only. Legal and the incident commander (IC) approve every external message and every notice to a regulator, customer, data subject, partner, or the public; the communications lead or the owner sends it. The responder never sends, posts, or contacts anyone.
- Whether, whom, when, and in which legal terms to notify or disclose is decided by legal and the owners. The responder supplies facts, deadlines, and drafts. Compliance analysis, not legal advice.
- Deadlines come from the `regulatory-mapping` obligations register for every jurisdiction in scope, quoted and verified live, plus contracts (customer agreements, data processing agreements, insurance policies, card-scheme rules), which can be shorter.
- Legal decides when each clock starts; laws differ (discovery, awareness, a determination of materiality or notifiability), and some state no start point. For example, under the GDPR a controller is aware when it "has a reasonable degree of certainty that a security incident has occurred that has led to personal data being compromised" (EDPB Guidelines 9/2022, version 2.0, adopted 2023-03-28, edpb.europa.eu, accessed 2026-11-28). Until counsel decides, compute every clock from the earliest candidate time.
- Do not wait for complete facts where the law allows phasing (for example GDPR Art. 33(4): "the information may be provided in phases without undue further delay").
- Every statement traces to the timeline or evidence (`incident-timeline`); numbers carry a source and an "as of" time; unknowns are stated as unknown with the next update time.
- Times in drafts, the log, and the tracker are local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`, the zone taken from the device (`date +%z`; `operating-principles` §9). Compute deadlines on the UTC values, which avoids daylight-saving errors.
- Use channels the attacker cannot read: out of band when email, chat, or the identity provider may be compromised. No indicators or open weaknesses to broad audiences.
- Minimum personal data: counts and categories, not names; no secret values. Scan every draft with `sensitive-data-scan` before approval.

## Deadline examples
Examples across regions, not defaults and not exhaustive; verified 2026-11-28. Confirm which apply with `regulatory-mapping` and counsel, and add every other law, regulator, and contract in scope.

| Instrument | Recipient | Deadline (quoted) | Content |
|---|---|---|---|
| GDPR Art. 33(1), Regulation (EU) 2016/679 | Supervisory authority | "without undue delay and, where feasible, not later than 72 hours after having become aware of it"; later notices need "reasons for the delay" | Art. 33(3)(a)–(d) |
| GDPR Art. 33(2) | Controller (from a processor) | "without undue delay after becoming aware" | Facts known |
| GDPR Art. 34(1) | Data subjects, when "likely to result in a high risk" | "without undue delay" | "clear and plain language", Art. 34(2); exceptions Art. 34(3) |
| NIS2 Art. 23(4), Directive (EU) 2022/2555, through national law | CSIRT or competent authority | Early warning "within 24 hours", incident notification "within 72 hours" of becoming aware; final report "not later than one month after" the notification | Art. 23(4)(a)–(d) |
| US HIPAA Breach Notification Rule, 45 CFR 164.404(b) | Affected individuals (covered entities) | "without unreasonable delay and in no case later than 60 calendar days after discovery of a breach" | 45 CFR 164.404(c) |
| US SEC Form 8-K Item 1.05 (registrants) | Investors, by public filing | Materiality determined "without unreasonable delay following discovery"; the filing "generally within four business days" of determining the incident is material | Material aspects of nature, scope, and timing, and the material or reasonably likely material impact |
| Indonesia Law No. 27 of 2022, Art. 46(1) | Data subjects and the authority | In writing, no later than 3 x 24 hours (paraphrased from the official text) | Art. 46(2): data exposed, when and how, handling and recovery; public notice in certain cases, Art. 46(3) |

Sources, accessed 2026-11-28: GDPR and NIS2 official text on eur-lex.europa.eu, read through secondary mirrors such as gdpr-info.eu because EUR-Lex blocks automated reading; law.cornell.edu (45 CFR 164.404, secondary source; the official eCFR blocked automated reading); sec.gov fact sheet for Release 33-11216, "Public Company Cybersecurity Disclosures; Final Rules"; peraturan.bpk.go.id (Indonesia Law No. 27 of 2022).

## Audiences
| Audience | Needs | Channel | Cadence | Approver | Sender |
|---|---|---|---|---|---|
| Executives | Impact, risk, decisions needed, next update | Brief in the `status-reporting` format | Each update interval for the severity, and on major change | IC | IC |
| Affected staff | What to do and not do, where to report, what not to discuss | Internal channel, out of band if compromised | At declaration when action is needed, and at closure | IC; legal if sensitive | Communications lead |
| Customers and data subjects | What happened, what data, what we are doing, what they should do, contact | Approved notice, status page | As legal decides; updates on material change | Legal and IC | Communications lead |
| Regulators and authorities | Statutory content | The authority's channel | By the deadline; phased where allowed | Legal | Legal or the data protection officer |
| Partners, suppliers, processors | Contractual notice, coordination | Per contract | Per contract | Legal and IC | Owner |
| Law enforcement | As legal decides | As legal decides | As legal decides | Legal | Legal |
| Insurer | Policy notice requirements | Per policy | Per policy | Legal | Legal or finance |
| Media | Approved holding statement only | Communications team | On request | Legal, IC, executive sponsor | Communications lead |

Update intervals per severity come from policy; no standard sets them. Every message states the next update time.

## What not to say
| Avoid | Instead |
|---|---|
| Cause, attacker identity, or attribution not shown by evidence | What the evidence shows, and what is still being investigated |
| "No data was accessed" before scoping proves it with coverage | "We have not found evidence of …; the investigation continues; next update at `<local (UTC)>`" |
| Legal conclusions ("breach", "negligence", "compliant", "notifiable") without legal's approval | "Incident" or "security incident" |
| Numbers without a source or time | "As of `<local (UTC)>`, `<count>` (`<source>`)", ranges where uncertain |
| Names, blame of people, teams, or vendors | Roles and facts |
| Indicators, open vulnerabilities, or control details to broad audiences | Restricted channel for responders |
| Promises ("will never happen again", unapproved dates) | Approved actions with approved dates |
| "Minor" or "highly sophisticated" | Impact in numbers |
| Personal data or secret values | Counts and categories |

## Procedure
1. **At declaration**, pull the obligations from the `regulatory-mapping` register (if none exists, ask the orchestrator for one) and add contractual notices; open the deadline tracker.
2. **Clocks:** list candidate awareness times from the timeline for legal; once legal decides, compute each due time in UTC and show it as local time with the UTC value beside it; flag any due within 24 hours.
3. **Holding statement and first internal update**; agree the cadence with the IC.
4. **Each update:** what changed, what is known, what is not, what we are doing, what we need, next update time, timeline version cited.
5. **Statutory drafts** against the content each article requires; phase them where allowed.
6. **Notices to people:** clear and plain language, what happened to their data, what they should do, a contact point.
7. **Approval:** run `sensitive-data-scan`; record approver role, time (local and UTC), and the SHA-256 of the approved text.
8. **Hand over** to the sender through the orchestrator; record the sent time and the reference the sender reports.
9. **Keep the log** for the postmortem and as breach documentation (GDPR Art. 33(5)).

## Output
Drafts from [message-templates.md](message-templates.md), the communications log, and the deadline tracker:

| ID | Obligation (register ID) | Instrument and article | Recipient | Applies (legal decision, date) | Clock start (local, UTC; as decided) | Deadline (quoted) | Due (local, UTC) | Content required | Draft version | Approved (role, time, SHA-256) | Sent (time, by role, reference) | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|

## Quality checklist
- [ ] Every deadline is quoted from a verified register row or contract, with its clock start decided by legal.
- [ ] Due times are computed in UTC and shown as local time with the UTC value beside it; those within 24 hours are flagged to the IC and legal.
- [ ] Every statement traces to a timeline version or evidence; unknowns are stated as unknown.
- [ ] No message contains speculation, blame, unapproved legal terms, indicators, personal data beyond counts, or secret values.
- [ ] Every external message has a recorded approval by legal and the IC before sending; the responder sent nothing.
- [ ] The communications log is complete for the postmortem.

## Pitfalls
- Waiting for the full picture and missing a 24- or 72-hour deadline that allowed phased notice.
- A reassuring "no customer data affected" that later evidence contradicts.
- Sending updates through the compromised mail or chat system the attacker is reading.
