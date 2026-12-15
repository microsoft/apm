> **STACKED on {PR4} + #6418 + #6417: land after {PR4}, #6418 and #6417 merge.**
> Chain: #6346 -> {PR1} (PR 1) -> {PR4} (PR 4) -> {PR8} (PR 8) -> {PR10} (PR 10) -> {PR9} (PR 9) -> this PR (PR 7); also on #6416, #6418 and #6417.

## Description

> **Timing: 0.42 or later.** This must not ride any 0.41 train or the v0.41.0 release PR. It lands in a post-tag train (OPS).

This PR adds a durable evidence record for every real-harness run, `release-proof.json`, and attaches it to each release (#5752; release-proof design, follow-up PR 7). Stacked on #5749 (PR 9), #5750, #5751, #6277 PR 4 and PR 1, and on #6416.

- **The record** (`scripts/real_harness/proof.py`, schema `apm-release-proof/1`). It contains:
  - **Candidate:** the APM artifact under test. That is either `main` (built from the SHA) or a microsoft/apm release tag `vX.Y.Z`, whose asset `apm-linux-x86_64.tar.gz` is verified against its published `.sha256` (`candidate.py`, same strict rules as lane 1). Each job writes `candidate.json`; `proof.py` refuses jobs that tested different candidates.
  - **Run:** id, attempt, SHA, ref, event and URL.
  - **Per cell:** the harness version, format (claude-plugin, agent-plugin, apm-package, rh-deploy), scope, conditions (trust, the strict policy and its managed-settings content, cold or warm cache), the verdict and expectation, what the harness reported (reason and signals), and `packed_plugins`. That last field is the digest of every native plugin root APM deployed, so a load names the exact bytes it proves.
  - **Evidence state:** `full-load` only for a session-backed LOADS. Copilot list-command loads are `listing-only`. The others are `partial`, `not-loaded`, `refused`, `blocked`, `unobserved` (an `expected.json` hypothesis), `skipped` (the strict host guard), `error`, and `missing` (expected but no cell). None of these ever count as a load.
  - **Logs:** the 14-day evidence-log expiry. `proof.py status RECORD` reports the logs as `expired` once they are, while the record and its verdicts stay as recorded.
  - **Lanes 2 and 3:** their committed output formats (#6418, #6417) are read-only inputs (`--lane2`, `--lane3`), recorded as `missing` until those land.
- **Kept beyond 14 days.** real-harness.yml's new `proof` job (contents: read; downloads the job evidence and runs no harness) uploads `release-proof` with 90-day retention on every run, including maintainer dispatches with `candidate`.
- **Attached to each release (B).** build-release.yml gets three new jobs:
  - `release-proof` (`needs: [create-release]`, `if: !cancelled() && create-release succeeded`) calls real-harness.yml with `candidate: ${{ github.ref_name }}`. The lane accepts a release candidate only on a dispatch of main or from that tag's own run (`GITHUB_REF == refs/tags/<candidate>`).
  - `release-proof-attach` downloads `release-proof` by exact name. It refuses the record unless `proof.py verify` passes: the schema with unknown keys rejected, a 2 MB cap, printable ASCII only, any raw or base64 hit of the job's token fails (never redacted), the candidate equals the tag, and the run ref is `refs/tags/<tag>`. Then it runs `gh release upload <tag> release-proof.json --clobber`.
  - `release-proof-report` comments on #5197 when either job is red.

**Security conditions (QL), pinned by `tests/unit/scripts/test_release_proof_workflow.py`:**
1. **Permissions.** Both workflows keep top-level `contents: read`, and every job declares its own.
   - Every real-harness.yml job holds exactly `contents: read`, except `probe-copilot` (#6326) with `{contents: read, copilot-requests: write}`. Its `if:` is now `github.ref == 'refs/heads/main' && github.ref_type == 'branch' && github.event_name != 'pull_request'`, so a tag-triggered call can never run it. `probe-copilot-list` is its exact negation.
   - The `release-proof` caller's permissions are exactly `{contents: read, copilot-requests: write}`. A `uses:` job must cover the called workflow's highest job permission even for a job that never runs. There is never `contents: write`, `id-token` or `packages`.
   - `release-proof-attach` is outside the call, with `contents: write` only. `release-proof-report` has `issues: write` only.
2. **Secrets.** There is no `secrets: inherit` anywhere and no secret is passed. Under a tag call no Copilot token exists, so Copilot session cells are BLOCKED. Publishing credentials (PyPI OIDC and others) stay in their own jobs.
3. **Data flow.** The attach job runs no harness and no candidate. It checks out only `scripts/real_harness` at the tag's own SHA (sparse, `persist-credentials: false`), never PR code.
4. **Cache.** Harness jobs save no cache (`setup-uv enable-cache: false`, `setup-node package-manager-cache: false`, no `actions/cache`).
5. **Visibility.** Non-gating with bounded time; a failure shows in the job summary and the #5197 comment.
6. **Pins.** All actions are pinned by SHA (tested).

**Release-path conditions (OPS):**
- No job needs `release-proof` except attach and report. `publish-pypi`, `deploy-docs`, `recover-tag`, `gh-aw-compat` and `build-pypi-distributions` are byte-unchanged; the new jobs are appended.
- A `uses:` job cannot take `timeout-minutes`. A red proof turns the run red after publishing, and that is a proof gap, not a failed release. The cut-release skill's post-merge step now says so: "never re-tag for it".
- The probe matrix keeps `fail-fast: false` and per-leg timeouts. The attach job has `timeout-minutes: 5`.
- Concurrency: under workflow_call the real-harness group is the tag ref, so a recover-tag re-push may cancel an in-flight proof.

Also in this PR: `apm audit` drift fixed. The deployed `.github/instructions/cicd.instructions.md` is now synced to its `.apm` source and locked hash; the same fix is on each stacked branch.

## Issue and approved scope

Issue: Fixes #5752

Human scope-approval comment: https://github.com/microsoft/apm/issues/5752#issuecomment-7714752697

Does this PR complete the issue, or what remains? It completes the recorded scope, with QL to sign. Lane 2 and lane 3 inputs are consumed once #6418 and #6417 land. Out of scope per the record: product behavior, lockfile or manifest fields, user-facing labels or badges, and changing the default plugin format.

## Type of change

- [ ] Bug fix
- [x] New feature
- [ ] Documentation
- [ ] Maintenance / refactor

## Testing

- [x] Tested locally
- [ ] All existing tests pass
- [x] Added tests for new functionality (if applicable)

Evidence:
- `uv run --extra dev pytest -q tests/unit/scripts/test_release_proof.py tests/unit/scripts/test_release_proof_workflow.py tests/unit/scripts/test_real_harness_*.py`: 125 passed.
  - `test_attach_refuses_an_unsound_record` covers 9 refusals: unknown key, unknown cell key, unknown state, other tag, not the tag run, non-ASCII, raw token, base64 token, size cap.
- `uv run --extra dev pytest -q -n 4 tests/quality/test_ci_topology.py`: 821 passed. One parallel-only flake, `test_lifecycle_smoke_is_required_and_hermetic`, passes alone.
- End to end on Claude 2.1.323: `probe.py run --env headless --scope project`, then `check`, then `proof.py build`. The record has `claude-headless-project` as `full-load` with harness version, format, scope, conditions and two packed-plugin digests; unrun cells are `missing`; `proof.py status` reads it back.
- `.venv/bin/apm audit`: no drift.
- Lint mirror on the touched files, all clean: ruff check and format, `lint_architecture_boundaries.py`, `check_test_assertions.py`, `tests.quality.taxonomy --changed`, complexity ratchet, restored-backup, `lint-auth-signals.sh`, pylint R0801.
- Not run: the release workflow itself; it runs on the next tag.

## Changelog

- [ ] One fragment per section, `changelog.d/<pr>.<section>.md`, holding
      one line: user-visible effect first, 25 words or fewer, ending with
      `(#PR)`; `**BREAKING:**` lines only in `breaking-changes`, other
      must-act lines in `upgrade-notes`, fixes in `fixed`; no Highlights; no
      new lines under `## [Unreleased]`. See `changelog.d/README.md` and
      `.github/instructions/changelog.instructions.md`.
- [x] N/A -- internal-only change (CI, tests, refactor).

## Spec conformance (OpenAPM v0.1)

- [ ] Spec edit
- [ ] Manifest edit
- [ ] Test edit
- [ ] `CONFORMANCE.{md,json}` regenerated
- [x] N/A -- this PR does not change OpenAPM-observable behaviour.
