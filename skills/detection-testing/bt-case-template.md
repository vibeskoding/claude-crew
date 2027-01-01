# Battle-test case template

Keep the case set next to the validation plan (for example `validation/<rule-id>/bt-cases.yml`), freeze it with SHA-256 before any rule logic is read, and replace every `<…>`. The YAML records are machine data: times stay ISO 8601 UTC (`<UTC>` means `YYYY-MM-DDTHH:MM:SSZ`). Plans and reports built from them show each time as local time with its UTC offset and the UTC value beside it, `2026-11-28 05:08 +7 (2026-11-27 22:08Z)`.

## Authorisation (one per run window)

```yaml
authorisation:
  id: AUTH-<YYYYMMDD>-<n>
  approver: <role of the environment owner>      # written approval, never verbal
  orchestrator_go: <YYYY-MM-DD>
  environment: <name; production only with the owner's written authorisation>
  targets: [<test-inventory ID>]                 # hosts, accounts, cloud resources
  window_utc: {start: <YYYY-MM-DDTHH:MMZ>, end: <YYYY-MM-DDTHH:MMZ>}
  cases: [<BT ID>]
  case_set_sha256: <hash of the frozen case file>
  stop_conditions:
    - Any impact on availability or data outside the test entities
    - Any action outside the listed targets
    - An alert or activity not explained by the plan (possible real intrusion)
    - Loss of contact with the deconfliction contact
    - The owner's request, or the window ends
  deconfliction_contact: <role and channel>
  data_rules: No production customer data; test identities only; no secrets in evidence
```

## Case

```yaml
- id: BT-<rule-short-id>-<NN>
  rule: {id: <UUID>, version: <x.y.z>, status: <experimental | test | stable>}
  spec_sha256: <hash of the specification read>
  attack: {version: "<release>", technique: <T####.###>}
  type: positive | variant | negative | severity | route | dedup | restore
  source: <spec section, threat-model abuse case, or ATT&CK procedure example>
  trigger:
    method: emulation | canary | replay
    procedure: <e.g. Atomic GUID, Caldera ability ID, micro emulation plan, replay file>
    procedure_version: <repository commit or release>
    target: <test-inventory ID>
    review: <-ShowDetails reviewed YYYY-MM-DD; prerequisites staged from hashed copy>
  expected:
    fires: true | false
    rule_id: <UUID>
    severity: <base, plus modifier if the case sets one>
    entity_fields: {<field>: <test entity>}
    dedup_key: <value>
    route: {receiver: <name>, channel: <name>, paging: yes | no}
    latency_target: <value and owner source, or "open item">
    expected_bound: <max_ingestion_delay + S + runtime + group wait>
  cleanup: <command or steps, and how reversion is verified>
```

## Run record

```yaml
- case: BT-<rule-short-id>-<NN>
  run: <n>
  operator: <role>
  t0_trigger: <UTC>        # from the execution log
  t1_event: <UTC>
  t2_ingested: <UTC>
  t3_alert: <UTC>          # alert ID: <id>
  t4_delivered: <UTC>      # message ID: <id>
  clock_offset: <host: ms>
  observed: {fired: <>, severity: <>, entity_fields: <>, dedup_key: <>, route: <>}
  evidence:
    - {artifact: <path>, sha256: <hash>}   # execution log, event query and count, alert payload (redacted), delivery record
  cleanup: {run: <UTC>, verified: <check and result>, residuals: <none or list>, owner_sign_off: <role, date>}
  verdict: PASS | FAIL | BLOCKED | NOT RUN
  failure_category: <Visibility | Logic | Suppression | Severity or fields | Delivery | Timeliness>
  owner: <role>
```
