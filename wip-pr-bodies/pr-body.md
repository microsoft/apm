> **STACKED on #6346: land after #6346 merges.**
> Chain: #6346 (launcher) -> this PR (PR 1).

## Description

PR 1 of the release-proof design ([Lane 1 and the "Follow-up PRs" table, row 1](https://github.com/microsoft/apm/blob/main/docs/src/content/docs/contributing/release-proof-design.md#lane-1-target-acceptance)). It changes two things in the real-harness lane (`.github/workflows/real-harness.yml`, `scripts/real_harness/probe.py`):

1. **Launch through the shipped entrypoint.** `probe.py` read `APM_BIN` and fell back to `apm` on `PATH` (the two former `os.environ.get("APM_BIN", "apm")` sites). Every cell now starts APM through `apm_command()` in `tests/utils/apm_launcher.py` (#6295). The workflow names the venv built from the SHA with `APM_TEST_VENV`, and `APM_BINARY_PATH` works for a packaged binary. If no shipped `apm` resolves, `probe.py run` exits 1 before any cell runs. `APM_BIN` is ignored.
2. **Fail closed on missing cells.** `probe.py check` only looked at the `cell.json` files a run produced. A run that produced none, or skipped a harness, passed. Now `check --harness H` takes the expected cell set from the committed `expected.json` (the cells of H), never from what ran. Any expected cell with no `cell.json` fails, and so does a run where no expected cell ran. `check` writes `OUT/cells.json` (expected, executed, passed, known-red, blocked, missing) and prints the lane summary line `[i] cells: expected N, executed N, passed N, known-red N, blocked N`. A missing or `BLOCKED` cell never counts as passed. The check step now runs even when a probe step failed (`if: !cancelled()`), so the run names its missing cells. `cells.json` is uploaded with the evidence.

The token rules are unchanged (epic #5197 [record](https://github.com/microsoft/apm/issues/5197#issuecomment-7116758241); #6326):
- `permissions: contents: read`
- no `pull_request_target`
- the Copilot token (the run's `GITHUB_TOKEN`) is used only on schedule and dispatch runs on main, never on `pull_request`
- `--fail-blocked` still applies on Copilot session runs

**Red-first.** The 6 new or extended tests in `tests/unit/scripts/test_real_harness_check.py` fail against the `probe.py` before this change and pass after it:
- `test_missing_expected_cell_fails_and_never_counts_as_passed`
- `test_run_that_produced_no_cells_fails`
- `test_expected_cell_set_is_scoped_to_the_checked_harness`
- `test_matching_and_blocked_cells_pass`: a `BLOCKED` cell is counted as blocked, not passed
- `test_cells_start_apm_through_the_launcher_not_apm_bin`
- `test_run_fails_closed_before_any_cell_without_a_shipped_apm`

Before the change the suite was `6 failed, 12 passed`; after it, `18 passed`. On the CLI, `probe.py check <empty dir> --harness pi` used to exit 0 and now exits 1, listing the 4 missing pi cells.

## Issue and approved scope

Issue: Refs #6277

Human scope-approval comment: https://github.com/microsoft/apm/issues/6277#issuecomment-7698686964

Does this PR complete the issue, or what remains? No. This is follow-up PR 1 of 11 in the design. Lane 1 targets (`rh-deploy`, `targets.json` load-tested floors, Codex pin) come in PR 4, and #6277 closes with PR 11.

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Documentation
- [x] Maintenance / refactor

## Testing

- [x] Tested locally
- [ ] All existing tests pass
- [x] Added tests for new functionality (if applicable)

Evidence:
- `uv run --extra dev pytest -q tests/unit/scripts/test_real_harness_check.py`: 18 passed. With the old `probe.py` swapped in: 6 failed, 12 passed.
- `python3 scripts/real_harness/probe.py check <empty> --harness pi`: exit 1, `[i] cells: expected 4, executed 0, ...`.
- `APM_TEST_VENV=$PWD/.venv python3 scripts/real_harness/probe.py run --harness pi --env normal --scope project`: the cell's `apm install` ran `.venv/bin/apm` through the launcher (exit 0). With no venv and no binary, `run` exits 1 before any cell.
- `ruff check` and `ruff format --check` on the touched Python files: clean.
- `python scripts/lint_architecture_boundaries.py --root .`: exit 0. This includes `contracts-tests-shipped-entrypoint-launch` on `scripts/real_harness/`, with no allowlist entry.
- `python scripts/check_test_assertions.py`: clean.
- `python -m tests.quality.taxonomy --changed`: clean.
- Not run: the workflow itself, which runs on this PR through its path filter.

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
