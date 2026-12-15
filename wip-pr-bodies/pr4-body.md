> **STACKED on {PR1}: land after {PR1} merges.**
> Chain: #6346 -> {PR1} (PR 1) -> this PR (PR 4).

## Description

Lane 1 of the release-proof design ([Lane 1: target acceptance](https://github.com/microsoft/apm/blob/main/docs/src/content/docs/contributing/release-proof-design.md#lane-1-target-acceptance); follow-up PR 4). The real-harness lane checks native plugin loading. With this PR it also checks that each pinned harness **loads** what an ordinary `apm install` deploys, not just that the files exist.

- **`rh-deploy` deploy cells** (`scripts/real_harness/deploy.py`). The fixture package has one skill, one hook, one stdio MCP server and one instruction, each with a per-run nonce. For each (target, scope), the lane installs it through the shipped launcher, runs a scope-matched `apm compile` (install never writes `CLAUDE.md` or `AGENTS.md`), and starts the real CLI. Each primitive gets its own cell, `<target>-deploy-<primitive>-<scope>`: 28 cells across claude, copilot, codex and pi, all in `expected.json`. The load signal for each primitive:
  - **Skill:** Claude's `init` event, the nonce description in the model request (Codex, Pi), or the model echoing that nonce (Copilot, with a token).
  - **Hook:** the APM hook marker fires next to a vendor-format control hook that fires too. If the control does not fire, the session ran no hooks: the cell is ERROR, or BLOCKED for Copilot without a token. If the control fires and the APM hook does not, the cell is DOES NOT LOAD. That is #6061.
  - **MCP:** `initialize` and `tools/list` from the harness. Pi adds `pi mcp list --json`.
  - **Instructions:** the nonce in the model request captured by a local stub: Claude `ANTHROPIC_BASE_URL`, a Codex provider `base_url`, a Pi `models.json` provider, compiled `AGENTS.md` for Codex and Pi. For Copilot: the model's echo of the nonce.
  - **Copilot list commands never credit a load** (QL ruling for #5751). `copilot skill list` and `copilot instruction list` report what is configured, so they are kept as evidence only. Without a token, every Copilot deploy cell is BLOCKED. `test_copilot_configured_listings_alone_never_credit_a_load` covers this.
  - **No model is ever reached:** every stub answers 400.
- **`scripts/real_harness/targets.json`** owns every pin, its load-tested floor and every limit. The new `plan` job turns it into the workflow matrix (`probe.py matrix`), so the hardcoded matrices are gone. The floor is "tested at": the lane's oldest pin, re-proven on each run, not a minimum supported version. Floors: claude 2.1.323, copilot 1.0.106, pi 1.6.0. **Codex** is newly pinned at its code-declared `MINIMUM_CODEX_VERSION` 0.163.0, with a lockfile written by npm 10.9.9 like the other pins. Every stable target that is not load-tested is named as a limit, with its reason. Gemini and OpenCode are "pin pending (#6277 PR 11)", per the design.
- **Required, not skipped.** A missing pinned CLI fails every cell (ERROR). With PR 1's missing-cell check, a cell the run did not produce also fails.
- **`candidate` dispatch input** (`scripts/real_harness/candidate.py`). It accepts only `main` or a microsoft/apm release tag `vX.Y.Z`, matched against a strict pattern before any network call. A release candidate runs only on a dispatch of main. Its Linux binary comes from that release on github.com/microsoft/apm and is checked against the release's own `.sha256` asset before extraction, so before it ever runs. There is no URL or artifact input. The input reaches the script through `env`. The token rules are unchanged:
  - top-level `contents: read`
  - `copilot-requests: write` only on the main-gated `probe-copilot` job
  - no `pull_request_target`
- **Docs:** a "Load-tested versions" section on the targets matrix (tested at, newest pin, and every target not load-tested). The contributor integration-testing page and `cicd.instructions.md` are updated too.

**Red-first** (QL landing sign):
- **(a) #6061, unit level.** `test_hook_cell_needs_the_apm_hook_next_to_a_firing_vendor_control[6061-apm-hook-skipped]`: when the vendor control fires and the APM hook does not, the cell reports DOES NOT LOAD. The test also covers both hooks firing (LOADS) and no session hooks (ERROR, never a pass). `test_a_stale_nonce_from_another_run_does_not_load` and `test_a_missing_pinned_cli_fails_every_cell` go red if the nonce or the required-CLI gate is removed.
- **(b) Live LOAD matrix.** Run locally against the real pinned CLIs through the launcher, at both scopes:

| Target | Pin | Skill | Hook | MCP | Instructions |
|---|---|---|---|---|---|
| claude | 2.1.323 (floor) | LOADS x2 | LOADS x2 | LOADS x2 | LOADS x2 |
| codex | 0.163.0 (floor) | LOADS x2 | LOADS x2 | LOADS x2 | LOADS (project) |
| pi | 1.6.0 (floor) | LOADS x2 | n/a | LOADS x2 | LOADS (project, compiled `AGENTS.md`) |
| copilot | 1.0.106 (floor), 1.0.122 | BLOCKED (no token) | BLOCKED (no token) | BLOCKED (no token) | BLOCKED (no token) |

  **Copilot is UNPROVEN, not passing.** Every Copilot deploy cell is BLOCKED without a token. Copilot load proof exists only after the post-merge dispatches on main have run with the token: `candidate=v0.40.1` must give DOES NOT LOAD and `candidate=main` must give LOADS.

  End to end, `probe.py check --harness codex` reports `expected 7, executed 7, passed 7`. `probe.py check --harness pi` (plugin and deploy cells) reports `expected 9, executed 9, passed 9`.
- **(c) Candidate input.** `test_candidate_refuses_anything_but_main_or_a_release_tag_before_download` covers 12 refused inputs (URL, fork, SHA, partial or prerelease versions, a trailing space or newline) and asserts that no fetch happens and nothing is written. `test_candidate_tag_fetches_only_this_repository_and_refuses_a_bad_digest` checks that only microsoft/apm release URLs are fetched and that a digest mismatch extracts nothing. I checked by hand that `candidate.py v0.40.1` returns a binary reporting `0.40.1 (74cc2be)` with its `.sha256` verified.

**After merge** (QL owns it, I run it): within 60 minutes, two dispatches on main, linked in this thread. `candidate=v0.40.1` must show `copilot-deploy-hook-project` DOES NOT LOAD while the vendor control fires, and `candidate=main` must show LOADS.

## Issue and approved scope

Issue: Refs #6277

Human scope-approval comment: https://github.com/microsoft/apm/issues/6277#issuecomment-7698686964 (lane 1)

Does this PR complete the issue, or what remains? No. This is design follow-up PR 4. Still to come: release-proof attachment (PR 7), `apm list` cross-check (PR 8), upgrade and strict-mode cells (PRs 9 and 10), and the gemini and opencode pins plus the scorecard link (PR 11).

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
- `uv run --extra dev pytest -q tests/unit/scripts/test_real_harness_lane1.py tests/unit/scripts/test_real_harness_check.py`: all passed.
- The live LOAD matrix above was produced with `APM_TEST_VENV=$PWD/.venv python3 scripts/real_harness/probe.py run --harness <h> --env deploy`, with each pin installed by `npm ci` from `scripts/real_harness/npm/<pin>/`.
- `ruff check` and `ruff format --check` on the touched Python files: clean.
- `python scripts/lint_architecture_boundaries.py --root .`: exit 0.
- `python scripts/check_test_assertions.py`: clean.
- `python -m tests.quality.taxonomy --changed`: clean.
- `python scripts/check_complexity_ratchet.py --base-ref origin/main`: clean.
- `python3 scripts/check_restored_backup.py`: clean.
- Not run locally:
  - Copilot session cells: no usable token on the dev host. They run on main after merge.
  - Claude 2.1.326 and the Copilot 1.0.113 and 1.0.114-0 pins: this PR's real-harness run covers them.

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
