---
name: dashboard-design
description: Design or review a dashboard or report for a named audience — decisions first, KPI tiles with comparison and target, the right chart per relationship, honest axes, and accessible colour. Use when building or reviewing any dashboard or report pack.
---

# Dashboard design

## Rules
- Start from the audience, the decisions they make, and at most five questions. Every tile and chart answers one of them; anything else is cut.
- Every metric has a definition, formula, source, refresh cadence, and owner (`product-metrics`, `engineering-metrics`, `cloud-cost-analysis`). Every figure shown ties to its source (`data-reconciliation`).
- Honest scales: bars and areas start at zero; a line may use a non-zero baseline only when labelled; no truncated or broken bars, no 3D, no dual y-axes. Small multiples share one scale unless each panel says otherwise.
- Colour: one neutral for context and one accent for the focus; sequential palettes for magnitude, diverging palettes around a meaningful midpoint (zero variance, target), at most about eight categorical hues (guidance). Avoid red–green as the only distinction.
- Never convey meaning by colour alone (WCAG 1.4.1): status tiles carry text or an icon, series carry direct labels. Text contrast at least 4.5:1, chart marks and status indicators at least 3:1 against their background (WCAG 1.4.3, 1.4.11); `design-system` has the contrast formula, `accessibility-review` the full audit.
- Numbers: currency with its ISO 4217 code; two decimals in tables; tiles may abbreviate (`65.8k USD`) when the exact value is one click away; a comma thousands separator and a period decimal mark (`12,345.67 USD`); percentages to one decimal; differences between percentages in percentage points; numbers right-aligned in tables; the same unit across a row or axis.
- Show freshness and provenance on the page: "Data to YYYY-MM-DD HH:MM ±h[:mm] (UTC value), source, cost basis", in the local time of the device that shows it, with its UTC offset (`operating-principles` §9). Mark provisional periods.

## Chart choice
| Question | Use | Avoid |
|---|---|---|
| How did it change over time? | Line (continuous); columns (few discrete periods) | Pie; more than about five lines (use small multiples) |
| Which is biggest? | Horizontal bar, sorted | Unsorted bars; pie with many slices |
| What is it made of? | Stacked or 100% bar; pie or donut only for two or three parts | 3D pie; stacked areas with many series |
| Why did it move? | Waterfall from baseline to current (`variance-analysis`) | Two side-by-side totals with no bridge |
| Are we on target or budget? | Bullet chart; line with target line or forecast band (`forecasting`) | Gauges and speedometers |
| How is it distributed? | Histogram; box plot; median and p85 lines | A single average |
| Are two measures related? | Scatter, with the unit cost as an annotated slope if useful | Dual axes |
| What is the exact value? | Table with sparing conditional formatting | A chart that forces reading values off an axis |

## KPI tile
Example values are illustrative.

| Element | Example |
|---|---|
| Label with period and basis | EOM forecast, 2026-11, effective cost |
| Value and unit | 65,820.00 USD (tile may show 65.8k USD) |
| Comparison | +4.2% versus 2026-10 |
| Target or budget | Budget 70,000.00 USD |
| Status in text, colour secondary | On track |
| Context | 13-month sparkline; range 64,120.00–67,420.00 USD |
| Freshness | Data to 2026-11-21 06:59 +7 (2026-11-20 23:59Z) |

## Procedure
1. **Brief.** Audience, decisions, up to five questions, refresh cadence, delivery tool, viewing device.
2. **Metrics.** Define each; confirm sources pass `data-quality-check` and tie to their totals.
3. **Layout.** Top: key message and three to five KPI tiles. Middle: trends and drivers. Bottom: detail tables. Global filters at the top with their applied state visible; one time range per page unless labelled.
4. **Charts.** Choose per question from the table; set scales, sort order, labels, and annotations for known events (launches, incidents, price changes).
5. **Colour and accessibility.** Apply the palette; check contrast; add direct labels and a data-table alternative.
6. **States.** No data, partial period, stale data, and error states each have a defined display.
7. **Test** with a member of the audience: can they state the key message and answer each question without help? Fix what they miss.

## Output
1. Brief: audience, decisions, questions, cadence.
2. Specification:

   | # | Question | Element (tile, chart, table) | Metric and definition | Source and basis | Filters | Refresh |
   |---|---|---|---|---|---|---|

3. Layout sketch (ordered list or simple grid), palette with contrast results, number formats, and state handling.

## Quality checklist
- [ ] Every element answers a stated question; nothing else remains.
- [ ] Every metric is defined, sourced, and reconciled.
- [ ] Bars start at zero; no dual axes, 3D, or unlabelled truncated scales.
- [ ] Meaning never relies on colour alone; contrast meets 4.5:1 for text and 3:1 for graphics.
- [ ] Number formats, currency codes, and units are consistent.
- [ ] Freshness, source, and provisional periods are visible.

## Pitfalls
- Building from the data available instead of the decisions needed, producing a wall of charts nobody acts on.
- Mixing cost bases or time ranges across tiles on one page.
- Red and green status dots as the only signal, unreadable for many colour-blind readers and in greyscale print.
