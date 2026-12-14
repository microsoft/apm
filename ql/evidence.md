# audit --ci: warn policy, fail-fast vs dependency-content-hashes

Base: microsoft/apm 743c2170736225e626225f2b04869e7342b3a547 (src unchanged).
Binary: `.venv/bin/apm` from `uv sync --extra dev` on this checkout.

Test: `tests/integration/test_audit_warn_fail_closed_lifecycle.py::test_audit_ci_warn_policy_keeps_content_hash_check_fail_closed_under_fail_fast`

Run: `APM_BINARY_PATH=$PWD/.venv/bin/apm .venv/bin/python -m pytest tests/integration/test_audit_warn_fail_closed_lifecycle.py -s -q`

## Scenario

Hermetic local git world (PolicyScopeWorld + local HTTPS fixture). Consumer
declares `contoso/pkg-a#v1.0.0` and `contoso/pkg-b#v1.0.0`; `apm install
--no-policy`; `content_hash` removed from the `contoso/pkg-a` lock row.
Local policy files passed via `--policy <file>`:

- `warn-clean.yml`: `enforcement: warn`, `security.integrity.require_hashes: true`
- `warn-deny.yml`: same plus `dependencies.deny: [contoso/pkg-b]`

## Results

| Run | Command | Expected | Observed | Verdict |
|---|---|---|---|---|
| Control A | `audit --ci --policy warn-clean.yml` | 1, names dependency-content-hashes | 1, named | GREEN |
| Control B | `audit --ci --no-fail-fast --policy warn-deny.yml` | 1, names dependency-content-hashes | 1, named | GREEN |
| Default | `audit --ci --policy warn-deny.yml` | 1, names dependency-content-hashes | **0**, check absent | **RED** |

Default-run report: 17 checks pass, `dependency-denylist` shown `[!]`
"(enforcement: warn)", no `dependency-content-hashes` row, exit 0.

## Cause

`run_policy_checks(fail_fast=True)` returns right after the dependency checks
fail (policy_checks.py ~2005), before `_check_dependency_content_hashes`
(~2012). Audit then downgrades the denylist failure to a warning (audit.py
~979); the only fail-closed check under warn (`FAIL_CLOSED_POLICY_CHECKS`,
policy_checks.py:44) never ran.

Sanity: a local, uncommitted patch that also appends the hash check before
that early return turns the test GREEN (1 passed); patch reverted.

## Cost

`dependency-content-hashes` alone (lockfile read + check, in-process): ~3.5 ms.
Full `apm audit --ci --no-fail-fast`: ~2.4-2.8 s. Running the check
unconditionally costs about 0.1-0.2% of one audit.
