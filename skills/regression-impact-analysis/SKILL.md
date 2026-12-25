---
name: regression-impact-analysis
description: Work out what a change can break and pick the minimal sufficient regression set — trace callers, contracts, config, and migrations, rate risk, state gaps. Use before merging or releasing, when the suite is too slow, or for hotfix testing.
---

# Regression impact analysis

## Rules
- Start from the diff, not the ticket. The ticket states intent; the diff states what changed.
- Trace both directions: what the changed code calls (behaviour it now relies on) and what calls it (behaviour it can break), up to the public boundaries — endpoints, screens, events, jobs.
- Indirect changes count: configuration, feature flags, lockfiles, schema, data, build and pipeline files, runtime versions.
- Select the minimal sufficient set: every affected high-risk area gets a test at the right level. Run only the tests that cover the changed code and its direct dependents: no full or regression suite unless the user's own words ask for it (CI schedules stay as they are).
- State what the selected set does not cover. An uncovered high-risk area needs a new test or a residual risk accepted by a named decider.
- Know the blind spots of tool-based selection: reflection, dynamic imports, configuration, data, and calls across services.

## Change sources
| Change | Find impact through | Typical reach |
|---|---|---|
| Function, class, module | Callers (language server references, symbol search), tests that import it | Callers up to public endpoints and screens |
| Shared library, component, or design-system part | Reverse dependencies in the build or workspace graph | Every consumer |
| API, event, or file contract | Contract diff; consumer list; contract tests (`api-contract-design`) | Every consumer, including other teams and client versions still in use |
| Schema or data migration | Migration files; queries and models on the touched tables; reports and pipelines | Readers, writers, backfills, the rollback path |
| Configuration or feature flag | Config diff per environment; flag defaults and combinations | Behaviour per environment and flag state |
| Dependency upgrade | Lockfile diff, including transitive changes; release notes of each upgraded package | Every use of the package; runtime behaviour |
| Build, pipeline, container, runtime version | Pipeline, Dockerfile, and toolchain diffs | Whole service; environment-only failures |
| Reference data or rules tables | Data diff; logic that reads it | Every decision driven by that data |

## Selection techniques
The test analyst selects regression tests by impact analysis, risk, history, coverage, requirement traceability, and operational profile, usually combined (ISTQB CTAL-TA syllabus v4.0, section 2, checked 2026-11-28).

| Technique | Selects | Blind spot |
|---|---|---|
| Impact (dependency or coverage based) | Tests that touch changed items | Configuration, data, runtime wiring, other services |
| Risk-based | Tests tracing to high risks in affected areas | Needs a current risk register |
| History-based | Tests that failed or found defects on similar changes | New areas |
| Traceability | Tests of acceptance criteria whose requirements changed | Only as good as the trace |
| Operational profile | The most used journeys | Rare but critical paths |

**Recommendation:** combine impact and risk selection with a fixed smoke set of critical journeys; add history-based tests for modules with past defects.

Tool examples, verified 2026-11-28: `jest --findRelatedTests <files>` and `jest --changedSince <ref>` (jestjs.io/docs/cli; needs a static dependency graph); `bazel query 'tests(rdeps(//..., //lib:changed))'` (bazel.build/query/language); `nx affected -t test` (selection rules differ between Nx versions; check `--explain`).

## Procedure
1. **Diff.** `git diff --stat <base>...HEAD`, then the full diff. Classify each changed file with the change-sources table.
2. **Trace.** For each changed unit, find callers and dependents up to public boundaries; for each indirect change, find what reads it. Cite `path:line`.
3. **Affected areas.** Group by behaviour and entry point. Rate risk: likelihood from change size, complexity, and defect history; impact from the product risk register (`test-strategy`).
4. **Map existing tests** to each area with name and level; mark gaps.
5. **Select** per area: the lowest-level tests that cover the changed behaviour, contract tests for affected consumers, end-to-end smoke tests for affected critical journeys. Design missing tests with `test-case-design`.
6. **Run** the selection; send intermittent failures to `flaky-test-triage`.
7. **Report** what is not covered and the residual risk.

## Output
| # | Affected area | Why affected (change, `path:line`) | Entry points and consumers | Risk | Tests selected | Level | Gap or new test | Result |
|---|---|---|---|---|---|---|---|---|

Then: **Not covered** (area, reason, residual risk, options with one **Recommendation**), and the commands run with results.

## Quality checklist
- [ ] Every changed file is classified, including configuration, lockfiles, schema, and pipeline files.
- [ ] Callers and dependents are traced to public boundaries with `path:line` evidence.
- [ ] Every affected high-risk area has a selected test or an accepted residual risk.
- [ ] Affected contracts have consumer-side and provider-side checks.
- [ ] The selection states what it does not cover.

## Pitfalls
- Selecting only tests in the changed module and missing consumers of a shared component.
- Ignoring configuration, flag, and dependency changes because no source file changed.
- Letting the selected set become the only regression run, so untouched areas drift without anyone noticing.
