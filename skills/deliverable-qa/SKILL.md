---
name: deliverable-qa
description: Gate a deliverable before it is published or sent — sourced numbers, recomputed totals, consistency, links, placeholders, and sensitive data — with a PASS, PASS WITH NOTES, or FAIL verdict. Use before any report, document, or dataset leaves the team.
---

# Deliverable QA

## Rules
- Independent and read-only: report each finding with a proposed fix; the producer fixes it. Never edit the deliverable.
- Check against the rules the orchestrator supplies: naming, versioning, template, language and audience, data rules. Where a rule is missing, infer it from the repository's existing pattern, label it **Inferred**, and grade findings against it Minor until the orchestrator confirms it.
- No PASS without evidence. Every check in scope records what was checked, where, and the result. A check that cannot run is NOT RUN with what unblocks it; it is never folded into PASS.
- Quote findings by `path:line`. Never quote a secret, personal, or compensation value; mask it as `sensitive-data-scan` describes.
- Recompute; never trust a stated total. Compute at full precision, apply the deliverable's rounding rule, and show the arithmetic in the evidence. For large tables, request computed output (query or script result) from the orchestrator instead of summing by hand.
- Review the exact revision that will be published and record it (commit, file version, or export time). A verdict does not carry over to a later revision.

## Checks
| # | Check | How | Fails when |
|---|---|---|---|
| 1 | Naming | File names, titles, IDs, and labels against the supplied naming rule | Any name breaks the rule |
| 2 | Versioning | Version label, status (draft, final), date, and change log agree across file name, title block, and history | Disagreement, or no version where the rule requires one |
| 3 | Number ties | Each figure traces to a source: a reconciliation statement (`data-reconciliation`), a cited extract, or a query output, within the stated tolerance | Untraced figure, or a difference beyond tolerance |
| 4 | Recomputation | Totals, subtotals, cross-foot, percentages (numerator, denominator, and base stated), averages, growth rates, currency and unit conversions | Mismatch after the rounding rule |
| 5 | Internal consistency | The same figure, name, date, period, unit, scope, and conclusion in summary, body, tables, charts, appendices, and companion files (CSV, slides, JSON) | Any contradiction |
| 6 | Dates and units | Absolute dates `YYYY-MM-DD`; 24-hour times, with the time zone when more than one is involved; period boundaries; explicit units and currency | Relative date ("last week", "Q3" without a year), missing unit, or a time zone missing where several are involved |
| 7 | Links | Relative links resolve (Glob); anchors match a heading (Grep); external URLs from link-check output the orchestrator supplies | Broken link or anchor |
| 8 | Sources | Every citation has a row in the sources register with origin, retrieval time in UTC, and mode (`source-provenance`); every web claim has a URL and access date | Citation without a row, or a row without origin |
| 9 | Template completeness | Every section and metadata field the template requires is present and filled | Missing or empty |
| 10 | Placeholders | Pattern below; open-item markers (`[TO CONFIRM]`, `[UNVERIFIED]`, `Assumption:`) only with an owner and listed under open items | Any placeholder left |
| 11 | Claims and decisions | Unverified statements labelled; every risk or decision has options and exactly one **Recommendation** | Unlabelled guess, or a decision without options |
| 12 | Language and audience | Language the orchestrator set; register, jargon, and acronyms fit the stated audience; no filler or emoji (`technical-editing` passes 2–4, as review only) | Wrong language, or wording the audience cannot act on |
| 13 | Acceptance | When acceptance criteria are given, a verdict per criterion (`acceptance-verification`) | Any criterion FAIL |
| 14 | Sensitive data | `sensitive-data-scan` on every file to publish | Any finding outside an allowed location |

Pick the rows the deliverable needs; record skipped rows with a reason.

Placeholder pattern (Grep, case-insensitive):

```text
\b(TODO|TBD|TBC|FIXME|XXX)\b|lorem ipsum|\{\{[^}]*\}\}|<(insert|add|your|placeholder)[^>]*>|\?\?\?|\[(citation needed|link|ref)\]
```

Known false positives: `TODO` inside a quoted code sample, `{{ }}` in Helm or Jinja examples, command syntax such as `<path>`. Confirm each hit by reading the line.

## Severity and verdict
| Severity | Meaning | Examples | Effect |
|---|---|---|---|
| Critical | Publication would expose protected data | Secret, personal, or compensation data outside an allowed location | Blocks; flag the owner and security through the orchestrator |
| Major | Publication would mislead, cannot be verified, or breaks a supplied rule | Wrong total; untraced figure; contradiction; missing section; placeholder; broken link; citation without a register row; naming or versioning rule broken; wrong language | Blocks |
| Minor | Meaning and verifiability are unaffected | Inconsistent capitalisation; acronym not expanded; finding against an **Inferred** rule | Note |

| Verdict | When |
|---|---|
| PASS | Every check in scope ran with evidence and found nothing |
| PASS WITH NOTES | Every required check ran; only Minor findings; any NOT RUN check was accepted by the orchestrator, and the acceptance is recorded |
| FAIL | Any Critical or Major finding, or a required check NOT RUN without that acceptance; each is listed as a blocking item |

## Procedure
1. **Basis.** Files to publish and their revision; audience and channel (internal, client, regulator, public); the rule sets supplied; acceptance criteria; the sources register; reconciliation statements and query outputs behind the figures; link-check output. Ask for missing rules in one batch, each with a recommended answer.
2. **Inventory** every file in scope with its path and line count; state what is out of scope.
3. **Sensitive data first.** Run `sensitive-data-scan`, so a Critical finding leads the report.
4. **Mechanical checks:** naming, versioning, dates and units, placeholders, links, template completeness.
5. **Figures.** List every figure with its location and claimed source. Tie it (row 3), recompute it (row 4), and compare each repeated figure across sections and files (row 5).
6. **Sources.** Map every citation to its register row, and every register row the deliverable relies on to a citation.
7. **Read-through** for claims, decisions, conclusions that the figures do not support, and audience fit.
8. **Classify** findings by severity; decide the verdict; list every blocking item with its proposed fix and owner role.
9. **Re-review** after fixes: each earlier finding marked fixed, not fixed, or new, plus anything the fix touched and a fresh sensitive-data scan, against the new revision.

## Output
**Verdict:** PASS | PASS WITH NOTES | FAIL — <one-line reason> · Deliverable: <paths and revision> · Rules: <each rule set and its source, supplied or Inferred> · Date: <YYYY-MM-DD>

Blocking items:

| # | Location (`path:line`) | Check | Severity | Finding (masked) | Rule or source | Proposed fix | Owner (role) |
|---|---|---|---|---|---|---|---|

Figure ledger:

| Figure | Location | Claimed source | Recomputed (arithmetic) | Tie | Result |
|---|---|---|---|---|---|

Check log:

| # | Check | Scope | Evidence | Result (pass, fail, not run, not applicable) |
|---|---|---|---|---|

Then Minor findings, checks NOT RUN with what unblocks each, and open items with options and one **Recommendation**.

## Quality checklist
- [ ] The revision reviewed is the one to be published, and it is recorded.
- [ ] Every rule set is named with its source; inferred rules are labelled and graded Minor.
- [ ] Every check in scope has evidence, or is NOT RUN with what unblocks it, or is skipped with a reason.
- [ ] Every figure in the deliverable appears in the figure ledger with its source and recomputation.
- [ ] Every blocking item has a location, severity, rule, proposed fix, and owner role.
- [ ] No secret, personal, or compensation value appears in the report.
- [ ] The verdict follows the verdict table; no NOT RUN check is folded into PASS.

## Pitfalls
- Checking only the grand total: offsetting errors cancel out and reappear in a breakdown or a companion file.
- Passing a deliverable on the producer's self-check or a summary, without opening the source extract behind the figures.
- Reviewing a draft and letting the verdict stand for the revision that is actually published.
