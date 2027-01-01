---
name: log-analysis
description: Reconstruct what happened, when, and in what order from logs, read-only — all sources, preserved originals, bounded filters, one UTC timeline, the first occurrence. Use when investigating an error, outage, or crash, or building an incident timeline.
---

# Log analysis

## Rules
- Read-only. Never rotate, vacuum, flush, truncate, erase, or edit a log: no `journalctl --vacuum-*`, `--rotate`, or `--flush`, no `log erase` (macOS; deletes the log store), no `wevtutil cl` or `Clear-EventLog`, no `logrotate -f`, no redirection over a log file.
- Preserve before analysing: export the window to `.cache/<YYYYMMDD>_<topic>/raw/`, record a SHA-256, source host, path or query, and UTC collection time per file, and analyse only the copies. If the logs may become evidence (suspected compromise, legal hold), stop and ask the orchestrator for the evidence-handling procedure (`forensic-evidence-handling`) before collecting.
- Every query has a time window and a result limit. Cloud log reads can cost money or run unbounded: CloudWatch Logs Insights is metered per GB scanned (aws.amazon.com/cloudwatch/pricing, accessed 2026-11-28); `az monitor log-analytics query` queries all available data when `--timespan` is omitted (learn.microsoft.com, accessed 2026-11-28); `gcloud logging read` has no limit by default, and `--freshness` (default `1d`) applies only to filters without a timestamp (docs.cloud.google.com, accessed 2026-11-28). Get approval for charged queries with the expected data volume.
- Correlate in UTC. Queries, preserved copies, normalisation, and the timeline's sort order use ISO 8601 UTC with its precision. The output shows each time as local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08:12.345 +7 (2026-11-27 22:08:12.345Z)`, the zone taken from the device (`date +%z`; `operating-principles` §9). Record each source's time zone and clock state (`timedatectl`, `chronyc tracking`); `dmesg -T` times can be wrong after suspend and resume (dmesg(1)), so prefer journal timestamps. Distinguish event time from ingestion time (CloudWatch returns both).
- The first occurrence leads; the loudest error is usually a downstream symptom.
- Absence is evidence only when logging was working: check for rate limiting ("Suppressed N messages"), a volatile journal lost at reboot (`/run/log/journal/`), rotation gaps, and agent drops before concluding that nothing happened.
- Quote the minimum lines needed. Mask tokens, passwords, session IDs, and personal data in every output; never use options that unmask stored data (CloudWatch `--unmask`).

## Sources
| Source | Where | Read with |
|---|---|---|
| systemd journal | `/var/log/journal/` (persistent) or `/run/log/journal/` (lost at reboot) | `journalctl --utc -o short-iso-precise --since '<YYYY-MM-DD HH:MM:SS> UTC' --until '…' --no-pager`; add `-b -1`, `-k`, `-u <UNIT>`, `-t <IDENT>`, `-p warning`, `-g '<REGEX>'`; `-o json` for fields; `--list-boots` |
| Syslog files | `/var/log/syslog` (Debian, Ubuntu), `/var/log/messages` (RHEL family), `kern.log`, `auth.log` or `secure`; rotated `.1`, `.gz` | `grep`, `zgrep` on copies |
| Kernel ring buffer | Memory, current boot only | `journalctl -k`, `dmesg --time-format iso` |
| Application | The application's configured path; stdout of a systemd service goes to the journal | Per format; JSON with `jq` |
| Containers | Runtime log driver | `docker logs --timestamps --since <T> --until <T> <C>`; `kubectl logs --timestamps --since-time=<RFC 3339> [--previous] <POD>` |
| macOS unified log | Log store | `log show --start '<YYYY-MM-DD HH:MM:SS>' --end '…' --predicate '<P>' --style ndjson`; `log collect --last 1h --output <DIR>` for an archive |
| macOS crash and panic reports | `/Library/Logs/DiagnosticReports/`, `~/Library/Logs/DiagnosticReports/` | Read copies |
| Windows event logs | System, Application, Security (`%SystemRoot%\System32\Winevt\Logs\`) | `Get-WinEvent -FilterHashtable @{LogName='System'; StartTime=<T>; EndTime=<T>; Level=1,2,3} -MaxEvents <N>` |
| AWS CloudWatch Logs | Log groups | `aws logs filter-log-events --log-group-name <G> --start-time <ms UTC> --end-time <ms UTC> --filter-pattern '<P>'` |
| Google Cloud Logging | Log buckets | `gcloud logging read '<FILTER> AND timestamp>="<RFC 3339>"' --limit <N> --format json` |
| Azure Monitor | Log Analytics workspace | `az monitor log-analytics query -w <WORKSPACE_ID> --analytics-query '<KQL>' -t PT1H` |

Reading the full system journal can need membership of `systemd-journal` or `adm`, or root; batch such reads into one request to the orchestrator with the reason.

## Procedure
1. **Frame.** The question, the symptom time with its time zone, hosts and services in scope, known identifiers (trace or request ID, PID, container, job, pseudonymous user ID), and the window: from before the last known good to after the last occurrence.
2. **Inventory sources and retention.** List every log covering the window with its oldest available entry; record gaps (rotated out, volatile journal, agent not installed) as coverage limits.
3. **Preserve** the window from each source with its checksum and collection record.
4. **Normalise time** to UTC; note each source's offset and clock-sync state; align sources by a shared event (a reboot, a deploy) when clocks differ.
5. **Filter** by window, then by correlation ID across sources, then by severity; widen the window or drop the severity filter if nothing explains the symptom.
6. **Build the timeline** in one table sorted by UTC; add change events: deploys, configuration and package changes, reboots, cron and backup runs, failovers, certificate expiries. For an incident, extend the timeline with `incident-timeline`.
7. **Find the first occurrence** of the failure signature, then read what happened just before it on every source.
8. **Quantify patterns.** Reduce messages to signatures and count them per interval in the window and in a baseline window of the same length (same hours on a normal day):
   `sed -E 's/[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}/<uuid>/g; s/0x[0-9a-f]+/<hex>/g; s/[0-9]+/<n>/g' messages.txt | sort | uniq -c | sort -rn | head -20`
   Classify each as new, increased, periodic, or steady background.
9. **Conclude** what the logs show, what they cannot show, and the hypotheses to test with `root-cause-debugging`, `host-diagnostics`, or `performance-troubleshooting`, each with confidence. A recurring signature worth alerting on goes to `detection-rule-authoring`. For entity baselines and diffs against declared state, use `anomaly-baselining`.

## Output
Timeline:

| Time (local, UTC) | Host / source | Event | Signature or ID | Note (first occurrence, change, gap) |
|---|---|---|---|---|

Patterns:

| Signature | Count in window | Count in baseline | First seen (local, UTC) | Last seen (local, UTC) | Hosts | Class |
|---|---|---|---|---|---|---|

Then: sources and retention with gaps, the checksum manifest path, clock offsets applied, and conclusions with confidence.

## Quality checklist
- [ ] Every source in scope is listed with its retention and gaps.
- [ ] Originals were preserved with checksums; analysis used copies only.
- [ ] Timestamps are normalised and sorted in UTC and shown as local time with its offset beside the UTC value; source offsets and clock state are recorded.
- [ ] Every query had a window and a limit; charged queries were approved.
- [ ] The first occurrence is identified and the preceding events on every source were read.
- [ ] Pattern counts are compared with a baseline window, and no secret or personal data appears in the output.

## Pitfalls
- Correlating on mixed local and UTC times, so cause appears after effect; local time is for display only.
- Chasing the most frequent error, which started after the first failure and only repeats it.
- Concluding "nothing happened" from a log that was rotated, rate-limited, or volatile at the time.
