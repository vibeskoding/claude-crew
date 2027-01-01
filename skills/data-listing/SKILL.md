---
name: data-listing
description: Show or list records with a summary and a grouped detail table, no second prompt. Use on "show", "list", "tampilkan", "daftar", "which ... do we have", or any request to see data such as tickets, servers, users, or invoices.
---

# Data listing

## Rules
- Answer so that no second prompt is needed: summary first, then detail.
- Read all records, not the first page. If a source cannot be read in full, say how many were read of how many.
- Write column names, group names, and the summary in the user's language. Field names and values that are identifiers stay as they are.
- Never ask which grouping to use first. Choose one, say which, and change it when asked.
- Every count comes from the records read in this turn.
- Nothing is cut silently.
- Keep secrets and personal data out of the output unless the task explicitly allows them.

## Procedure
1. **Look at the properties.** List every field the records have, over all records, with how often each is filled and how many values it takes.
2. **Summarise:** the total, counts (and sums) per group, and what needs attention (late, failing, missing, largest).
3. **Choose the grouping,** in this order: the user's own words; what they asked for or corrected before (memory, project files); then the property that calls for action (status, owner, severity, due date, environment) with 2 to 8 groups and few empty values. Put the most urgent group first, each with its count. Add a second level only when it helps.
4. **Choose the columns:** every property that helps to decide or to find the record (id or link, name, state, owner, dates, size), not only the name. Say a constant one once above the table; leave an empty one out and name it.
5. **Long data:** give the full summary, the groups that matter in full, the rest as counts, and the complete list in a file whose path you give.
6. **Remember** a grouping or column choice the user corrects.

## Output
1. Summary: total, counts per group, what needs attention.
2. One table grouped by the chosen property. When its columns can be added up or counted, it ends with a summary row (totals and counts).
3. One line under the table: the grouping chosen and the other properties it could use.

### Example
Request: "list the tickets".

Before, which forces a second prompt:

| Ticket |
|---|
| Fix login form |
| Update invoice layout |
| Add export button |

After:

**3 tickets: 1 blocked, 2 open. Needs attention: T-2, due 2027-01-04.** All are in project Demo.

| Status | ID | Title | Owner | Due |
|---|---|---|---|---|
| Blocked (1) | T-2 | Update invoice layout | owner-b | 2027-01-04 |
| Open (2) | T-1 | Fix login form | owner-a | 2027-01-11 |
| | T-3 | Add export button | owner-a | 2027-01-18 |
| **Total** | **3** | | **2 owners** | **next 2027-01-04** |

Grouped by status; it can also be grouped by owner or due date.

## Quality checklist
- [ ] All records were read, or the shortfall is stated.
- [ ] Group counts add up to the total.
- [ ] The table has the columns needed to decide and to find each record.
- [ ] The grouping and its alternatives are named under the table.
- [ ] Anything left out is said, with where the full list is.

## Pitfalls
- A list of names only: the next prompt asks for status and owner.
- Fields taken from the first record or page: later records often have more.
- Grouping by a property with one value, or with a different value in every record.
- Asking which grouping before showing anything.
