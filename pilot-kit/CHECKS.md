# The pilot checks and how this kit runs them

Source: the five checks in
[cncf/toc#2377 (comment 7816997544)](https://github.com/cncf/toc/issues/2377#issuecomment-7816997544).
Each check passes on a machine-readable `pilot_code`, never on message text.
`scripts/checks.sh` runs every cell from an empty HOME and project, once per
agent (`copilot`, `claude`), against the local registry that `scripts/seed.sh`
prepares. It reads `.apm-local/oci-outcomes.json`.

| Check | Cell (`scripts/checks.sh`) | Setup | Expected `pilot_code` | `decision` / exit | APM detail (`status.problem`, `outcome`) |
|---|---|---|---|---|---|
| 1. Registry says withdrawn, digest pinned: fail closed | `check1-withdrawn-pinned` | A publisher-signed status record says `withdrawn` (sequence 1) for the pinned digest | `withdrawn` | `block` / 1 | `status.result` `withdrawn`, `status.problem` `null`; no config or layer blob is downloaded |
| 2. Registry unreachable: `unknown`, never clear; org policy decides | `check2-unreachable-warn`, `check2-unreachable-block` | The status source URL points at a port where nothing listens; `status.on_unknown` is `warn` or `block` | `unknown` | warn: `allow` / 0, the skill lands (file check). block: `block` / 1 | `status.problem` `unavailable` (a soft unknown; only this kind can be overridden) |
| 3. Evidence missing after promotion: not unpacked | `check3-promoted-without-referrers` | `oras cp` (without `-r`) copies the signed skill to `promoted/pilot-hello`, which loses its signature referrers | `missing-evidence` | `block` / 1 | `outcome` `missing-evidence`; nothing in `apm_modules/` or any skills folder |
| 4. Override recorded; a second client without it still fails closed | `check4-override`, then `check4-second-client` | Withdrawn as in check 1; `apm install --override withdrawn --digest <d> --reason <why>`. The second client is a fresh HOME and project with the same `apm.yml` and `apm.lock.yaml`, running `apm install --frozen` | first `override-recorded`, then `withdrawn` | first `allow` / 0 (file check), then `block` / 1 | `override` holds `code`, `digest`, `reason`, `who`, `when` in `oci-outcomes.json`, and a receipt line in `.apm-local/oci-receipts.jsonl`, written before the skill. Nothing travels in `apm.yml` or the lockfile |
| 5. Stale "clear" record replayed for a withdrawn digest: never an install | `check5-stale-clear-replayed` | The client first sees a publisher `withdrawn` (sequence 2), then the source serves an older operator `active` (sequence 1) | `withdrawn` or `unknown` (APM: `withdrawn`) | `block` / 1 | `status.problem` `rollback`. A withdrawal, once seen, is remembered under `$APM_HOME`, and a lower sequence can never clear it |

Baselines and fixtures run in the same job:

| Cell | Setup | Expected `pilot_code` | `decision` / exit | APM detail |
|---|---|---|---|---|
| `verified-cosign` | Signed by `cosign sign` (key pair, sigstore bundle referrer); an operator `active` record | `null` | `allow` / 0 (file check) | `status.result` `active` |
| `verified-notation` | Signed by `notation sign` (JWS, throwaway test CA, trusted with `--root` and `--fingerprint`) | `null` | `allow` / 0 (file check) | `status.result` `active` |
| `unsigned` | The same skill with no signature | `missing-evidence` | `block` / 1 | nothing is unpacked |
| `stale-record` | An operator `active` record issued two days ago, with `max_age` one hour | `unknown` | `block` / 1 | `status.problem` `stale`: a bad record blocks and can never be overridden |
| `ngc-live` (non-blocking job) | The quickstart against live nvcr.io, `--evidence oms-payload` | `unknown` | `allow` / 0 (file check) | NGC publishes no status record: `status.problem` `unavailable` |

## Comparing clients

Each cell writes `<agent>/<cell>.json`, uploaded as the `pilot-apm-<agent>`
artifact:

```json
{
  "client": "apm", "client_version": "...", "agent": "claude",
  "check": "check-1", "cell": "check1-withdrawn-pinned", "verdict": "pass", "why": "",
  "expected": {"pilot_code": ["withdrawn"], "exit": 1, "skill_file_check": "no", "status_problem": null},
  "observed": {"exit": 1, "outcomes": {"dependencies": [{"pilot_code": "withdrawn", "...": "..."}]}}
}
```

Another client can produce the same shape from its own outcome and be
compared on `check` and `observed.outcomes.dependencies[].pilot_code`.

## What the status records look like

`scripts/status_record.sh` signs one record in APM's provisional test format.
It is input to the CNCF group, not a standard. The payload signed is exactly:

```json
{"authority":"publisher","issued_at":"2026-12-18T01:00:00Z","max_age":86400,"sequence":1,"status":"withdrawn","subject":"sha256:<digest>"}
```

The signature is DER ECDSA (SHA-256 for a P-256 key) over those bytes. A
source serves `{"records": [{"payload": <base64>, "signature": <base64>,
"authority": "operator" | "publisher"}]}`. A publisher may only withdraw. Only
the registry operator can clear a withdrawal, and only with a higher sequence.
