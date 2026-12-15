> **STACKED on {PR4}: land after {PR4} merges.**
> Chain: #6346 -> {PR1} (PR 1) -> {PR4} (PR 4) -> this PR (PR 8).

## Description

This adds the `apm list` cross-check to the real-harness lane (#5751; release-proof design, follow-up PR 8). In each Claude Code and Copilot CLI deploy world, `apm list -f json` is compared with what the harness reports, on the fields both sides can state. A real disagreement fails the lane.

**The comparable fields were defined in writing before the check was enabled.** Commit `test(real-harness): define the apm list cross-check fields (not enabled)` adds the definition and an unwired comparator in `scripts/real_harness/crosscheck.py`. The next commit, `...enable the apm list cross-check in the lane`, turns the check on.
- **path:** where an item is read from.
  - apm list: the location `path`.
  - Claude, from the session `init` event: a plugin's `path`, and an MCP server's `source` mapped to its config file.
  - Copilot, from its list commands: a skill's `path`, and an MCP server's or instruction's `sourcePath`.
- **version:** apm list's locked package version against a plugin `version`.
- **digest:** compared only once the paths agree, for a `hash` or `walk` content check. It is the lockfile's recorded sha256 of the item's files against the exact bytes at the path the harness names, after realpath. apm list saying `matches` while the bytes differ, or `modified` while they are equal, is a mismatch.

What never counts as a mismatch, and what fails instead:
- **Abstain, with the reason listed per field in `crosscheck.json`:** an apm list location that is `unverifiable`, `not-checked` or not `present: yes`; a field only one side states; items only one side reports (completeness is out of scope); runtime-only facts.
- **Never counted as a comparison:** abstentions. A world with zero compared fields fails (QL condition 1).
- **Fail, not abstain:** a harness path that resolves outside the deploy root, or passes through a symlink the lock does not record (QL condition 2).
- **Basis:** Claude rows are `loaded`, from the session. Copilot rows are `configured`, from `copilot skill|mcp|instruction|plugin list --json`. They are never credited as loaded: `loaded_items()` returns only loaded rows. Lane 1's Copilot deploy cells no longer credit LOADS from list commands; that fix is on #6277 PR 4 (QL condition 3).
- **Seeded controls on every run:** each field with a live comparison is re-run with the apm list side changed (another path, a different version, the opposite content claim). If a control stays green, the lane fails.
- **`probe.py check`:** fails when an expected Claude or Copilot deploy world has no `crosscheck.json`, when a field mismatches (naming the item and both values), when no field was compared, or when a control stayed green. The expected worlds are derived from `expected.json`.

**Live result:** real pinned CLIs through the launcher, no token.

| World | Basis | Compared | Abstained (path / version / digest) | Seeded controls | Problems |
|---|---|---|---|---|---|
| claude-deploy-project (2.1.323) | loaded | MCP path | 1 / 2 / 2 | path red | none |
| claude-deploy-user (2.1.323) | loaded | MCP path | 1 / 2 / 2 | path red | none |
| copilot-deploy-project (1.0.122) | configured | skill path and digest, MCP path, instruction path and digest | 0 / 3 / 1 | path red, digest red | none |
| copilot-deploy-user (1.0.122) | configured | skill path and digest, instruction path and digest | 1 / 3 / 1 | path red, digest red | none |

No live world compares version: apm list states no version for a harness-registered plugin, and neither harness reports a version for a deployed skill, MCP server or instruction. The version seed is unit-tested.

**Red-first:**
- `test_a_seeded_disagreement_fails_naming_the_item_and_both_values[path|version|digest]` checks that each seeded disagreement fails and names the item and both values.
- `test_check_fails_when_an_expected_world_ran_no_cross_check` and `test_check_fails_on_a_cross_check_mismatch_naming_both_values` fail against the parent's `probe.py` (`2 failed`) and pass after.

Other tests:
- `test_unknown_or_unverifiable_is_never_a_mismatch_and_proves_nothing`
- `test_a_harness_path_outside_the_deploy_root_fails_instead_of_abstaining`
- `test_a_symlink_inside_the_root_fails_instead_of_abstaining`
- `test_a_configured_only_world_is_never_credited_as_loaded`
- `test_a_seeded_control_that_stays_green_fails_the_world`

## Issue and approved scope

Issue: Fixes #5751

Human scope-approval comment: https://github.com/microsoft/apm/issues/5751#issuecomment-7714743164

Does this PR complete the issue, or what remains? It completes the recorded scope, with QL to sign. Out of scope per the record: making `apm list` call any harness, proving completeness, and harnesses other than Claude Code and Copilot CLI.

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
- `uv run --extra dev pytest -q tests/unit/scripts/test_real_harness_crosscheck.py tests/unit/scripts/test_real_harness_lane1.py tests/unit/scripts/test_real_harness_check.py`: 61 passed.
- The live table above comes from `APM_TEST_VENV=$PWD/.venv python3 scripts/real_harness/probe.py run --harness claude|copilot --env deploy`.
- `ruff check` and `ruff format --check`: clean.
- `python scripts/lint_architecture_boundaries.py --root .`: exit 0.
- `python scripts/check_test_assertions.py`: clean.
- `python -m tests.quality.taxonomy --changed`: clean.
- `python scripts/check_complexity_ratchet.py --base-ref origin/main`: clean.
- `python3 scripts/check_restored_backup.py`: clean.
- Not run: Copilot with a token. Its rows stay `configured` either way.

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
