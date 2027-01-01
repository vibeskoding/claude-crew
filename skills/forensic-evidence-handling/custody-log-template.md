# Custody log — `EV-<incident>-<n>`

One log per evidence item, append-only. The item's register row lives in `sources.md` (`source-provenance`); this log records only custody. Times are recorded in UTC (ISO 8601), the custody record of authority, and shown with the local time and its offset first, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`; the zone comes from the device (`date +%z`). People as roles unless legal requires names for proceedings; then names live only in the sealed copy of this log.

## Item
| Field | Value |
|---|---|
| Evidence ID | `EV-<incident>-<n>` |
| Description | `<what it is, e.g. memory image of host H-07>` |
| Source | `<host, account, resource, or system; pseudonymous where personal>` |
| Formal handling | Yes / no — decision ref `<legal reference, YYYY-MM-DD>` |
| Collected at | `<local (UTC)>`; source clock offset `<±s>` and sync state |
| Collected by | `<role>`; witness `<role>` if required |
| Method and tool | `<method; tool name and version; run from protected media: yes/no>` |
| Approval | IC, `<local (UTC)>`, decision ref |
| Original hash (SHA-256) | `<hash of the original or of the acquisition stream>` |
| Copy hash (SHA-256) | `<hash>` — match: yes / no |
| Other hashes reported by the tool | `<algorithm: value>` (comparison only) |
| Size | `<bytes>` |
| Storage | `<sealed store location>`; seal or encryption ID `<ID>` (never key material); write-once: yes / no |
| Access list | `<roles>` |
| Retention | `<period and source, from legal>`; review on `<YYYY-MM-DD>` |
| Legal hold | `<hold reference, set local (UTC)>` / none |

## Custody and access entries
Every transfer, access, copy, and seal change, in order. The receiver verifies the hash on every transfer.

| # | Time (local, UTC) | Action (collect, seal, transfer, access, copy, return, unseal, dispose) | From (role) | To (role) | Purpose | Location after | Hash verified (yes / no, value if changed) | Ref |
|---|---|---|---|---|---|---|---|---|

## Derived files
| Derived ID | Parent | Created (local, UTC) | By (role) | Method | SHA-256 | Personal data minimised |
|---|---|---|---|---|---|---|

## Disposition
| Field | Value |
|---|---|
| Holds released | `<reference, local (UTC)>` |
| Owner's documented decision | `<reference, date, decider role>` |
| Method | `<deletion, return, or archive>` |
| Final hash check before disposal | `<match: yes / no>` |
| Done | `<local (UTC), by role>`; register row status updated |
