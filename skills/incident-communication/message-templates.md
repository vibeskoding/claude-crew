# Incident message templates

Drafts only. Every template is approved by legal and the incident commander before anyone sends it. Replace every `<…>`; delete lines that do not apply rather than guessing. Times: local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`; the zone comes from the device (`date +%z`).

## Holding statement (external, on request)
> We are investigating `<a security incident / a service disruption>` affecting `<service>`, identified on `<YYYY-MM-DD>`. We have taken steps to `<contain it / protect the service>` and are working with `<internal teams / external specialists>`. We will share more information `<at the next update time / when we can confirm facts>`. `<Contact point>`.

## Internal update (responders and affected teams)
| Field | Content |
|---|---|
| Incident, severity, status | `<ID>`, `<severity>`, `<phase>` |
| As of | `<local (UTC)>`; timeline `<version>` |
| What changed since the last update | |
| Known (with evidence refs) | |
| Not yet known | |
| Actions under way (owner role) | |
| Decisions needed (by whom, by when) | |
| What staff must do or not do | |
| Next update | `<local (UTC)>` |

## Executive brief
Use the `status-reporting` template; first two lines: status and the one decision or fact executives need. Then impact in numbers, notification deadlines due, risks with options and one Recommendation, next update.

## Regulator notification skeleton
Fill only the content each applicable notice requires; the required elements per law come from the obligations register (`regulatory-mapping`). Mark facts still under investigation and state that further information follows in phases where the law allows.

| Element | Commonly required | Example references |
|---|---|---|
| Nature of the incident; categories and approximate numbers of data subjects and records | Almost always | GDPR Art. 33(3)(a) and NIS2 Art. 23(4)(b) (EU); Indonesia Law No. 27 of 2022 Art. 46(2)(a) |
| When and how it happened | Usually | NIS2 Art. 23(4)(a) early warning: suspected unlawful or malicious act, cross-border impact (EU); Indonesia Law No. 27 of 2022 Art. 46(2)(b) |
| Contact point | Usually | GDPR Art. 33(3)(b) |
| Likely consequences | Usually | GDPR Art. 33(3)(c) |
| Measures taken or proposed, including mitigation | Almost always | GDPR Art. 33(3)(d) and NIS2 Art. 23(4)(d) final report (EU); Indonesia Law No. 27 of 2022 Art. 46(2)(c) |
| Reasons for delay, if after the deadline | Where the law requires | GDPR Art. 33(1) |

## Notice to affected people
> **What happened.** On `<date>`, we `<discovered / were told>` that `<plain description>`.
> **What information was involved.** `<data categories; no values>`.
> **What we are doing.** `<containment and protection steps>`.
> **What you can do.** `<specific, practical steps>`.
> **For more information.** `<contact point, hours>`.

Write in clear and plain language (several laws require it, for example GDPR Art. 34(2)), in the recipients' language; legal confirms the content each jurisdiction requires. Required elements differ by law; examples: GDPR Art. 34(2) (EU); US HIPAA 45 CFR 164.404(c)(1)(A)–(E), what happened with the breach and discovery dates, the information involved, steps individuals should take, what the entity is doing, and contact procedures; Indonesia Law No. 27 of 2022 Art. 46(2)(a)–(c).

Sources: GDPR and NIS2 as cited in [SKILL.md](SKILL.md); accessed 2026-11-28, law.cornell.edu/cfr/text/45/164.404 (secondary source); peraturan.bpk.go.id/Details/229798/uu-no-27-tahun-2022 (Indonesia Law No. 27 of 2022, official text).

## Partner or supplier notice
| Field | Content |
|---|---|
| Contract and clause requiring notice | |
| What affects them | |
| What we need from them (logs, actions, contacts) | |
| Coordination contact and channel | |
| Confidentiality of this notice | |
