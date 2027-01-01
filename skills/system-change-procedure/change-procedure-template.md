# <CHANGE_ID>: <Verb phrase, for example "Lower vm.swappiness on <HOST>">

| Field | Value |
|---|---|
| Host | `<HOSTNAME>`, OS and kernel `<…>`, disk serial `<SERIAL>` (disk changes only) |
| Requester / owner / approver | `<role>` / `<role>` / `<role>` |
| Prepared | `<YYYY-MM-DD>` by systems engineer |
| Window | `<YYYY-MM-DD HH:MM>`–`<HH:MM> ±hh:mm` local (`<YYYY-MM-DD HH:MM>`–`<HH:MM>Z`) |
| Reboot needed | yes / no |
| Expected duration | `<minutes>` |
| Point of no return | `<step, or "none: fully reversible">` |

Times: local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`; the zone comes from the device (`date +%z`). Commands keep the UTC form they parse.

## 1. Diagnosis
Cause in one sentence, evidence (command, key output, time (local, UTC)) or link to the diagnostic report, confidence.

## 2. Outcome and acceptance (confirmed with the requester on `<YYYY-MM-DD>`)
- Outcome: `<…>`
- Acceptance: `<metric>` at or below `<value>`, measured with `<command>` over `<window>`; soak `<duration>`.
- Off-switch acceptable: yes / no, reason `<…>`.

## 3. Options
| Option | What | Trade-off | Effort | Reversible |
|---|---|---|---|---|
| A. Off-switch | Disable `<feature>` | | | |
| B. Native setting | | | | |
| C. Vendor update | | | | |

**Recommendation:** `<option>`, because `<one sentence>`.

## 4. Pre-checks (read-only)
- [ ] `hostnamectl` shows `<HOSTNAME>`.
- [ ] Disk changes: `lsblk -o NAME,SERIAL,WWN` shows `<SERIAL>` at `/dev/disk/by-id/<ID>`; abort on mismatch.
- [ ] Boot, network, firewall, or SSH changes: console or out-of-band access confirmed; automatic rollback scheduled.
- [ ] Backup or snapshot: `<what, where>`, verified by `<check>`; or "none needed: rollback is step 8".
- [ ] Baseline: `<command>` = `<value>` at `<local (UTC)>`.
- [ ] `./change.sh dry-run` output attached.

## 5. Privileged batch (for approval)
| # | Command | Reason | Expected effect | Rollback |
|---|---|---|---|---|
| 1 | `sudo ./change.sh apply` | Apply the recommended option | `<KEY>` becomes `<VALUE>` now and after reboot | `sudo ./change.sh rollback` |
| 2 | `./change.sh verify` | Prove the state | Prints `PASS` | — |

## 6. Script
Idempotent, dry-run by default, one owned setting, rollback data in one directory removed at close. Example for a sysctl value; keep the same modes for other changes.

```bash
#!/usr/bin/env bash
# <CHANGE_ID>: <purpose>. Usage: change.sh [dry-run|apply|verify|rollback|close]
set -euo pipefail
CHANGE_ID='<CHANGE_ID>'
[[ $CHANGE_ID =~ ^[A-Za-z0-9._-]+$ ]] || { echo "set CHANGE_ID" >&2; exit 2; }
KEY='vm.swappiness'; WANT='10'
DROPIN="/etc/sysctl.d/60-${CHANGE_ID}.conf"     # file owned by this change
STATE_DIR="/var/lib/${CHANGE_ID}"               # everything rollback needs, nothing else

current() { sysctl -n "$KEY"; }

case "${1:-dry-run}" in
  dry-run)
    echo "now: $KEY=$(current); drop-in: $([[ -f $DROPIN ]] && echo present || echo absent)"
    echo "would write '$KEY = $WANT' to $DROPIN and load it" ;;
  apply)
    if [[ -f $DROPIN && $(current) == "$WANT" ]]; then echo "already applied"; exit 0; fi
    install -d -m 0700 "$STATE_DIR"
    [[ -f $STATE_DIR/previous ]] || current > "$STATE_DIR/previous"   # first original only
    printf '%s = %s\n' "$KEY" "$WANT" > "$DROPIN"
    sysctl -q -p "$DROPIN" ;;
  verify)
    if [[ -f $DROPIN && $(current) == "$WANT" ]]; then echo PASS; else echo FAIL; exit 1; fi ;;
  rollback)
    rm -f -- "$DROPIN"
    if [[ -f $STATE_DIR/previous ]]; then sysctl -q -w "$KEY=$(cat "$STATE_DIR/previous")"; fi
    echo "now: $KEY=$(current)" ;;
  close)
    if [[ -d $STATE_DIR ]]; then rm -r -- "$STATE_DIR"; fi
    echo "closed: rollback data removed" ;;
  *) echo "usage: $0 [dry-run|apply|verify|rollback|close]" >&2; exit 2 ;;
esac
```

## 7. Verify
- `./change.sh verify` prints `PASS`.
- Acceptance metric: `<command>` = `<value>` against baseline `<value>`, same window and load.
- No new errors: `journalctl --utc -p warning --since '<APPLY_TIME> UTC'`.
- Persistence: `systemd-analyze cat-config sysctl.d | grep '<KEY>'` shows this drop-in last; after the next reboot, `verify` again.

## 8. Rollback
`sudo ./change.sh rollback`, then confirm `<KEY>` equals the baseline value and the acceptance metric is back to baseline. Trigger: verification fails, a new error appears, or the requester asks.

## 9. Close
After the soak and the requester's acceptance: `sudo ./change.sh close`; delete snapshots taken for this change; update the host runbook with the setting and its reason.

## Record
| Step | Run by (role) | Start (local, UTC) | End (local, UTC) | Result |
|---|---|---|---|---|
