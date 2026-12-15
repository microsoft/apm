> **STACKED on {PR8}: land after {PR8} merges.**
> Chain: #6346 -> {PR1} (PR 1) -> {PR4} (PR 4) -> {PR8} (PR 8) -> this PR (PR 10).

## Description

Non-required strict-mode cells for the #5197 real-harness lane (#5750; release-proof design, follow-up PR 10). They record what happens today when an organization sets a managed plugin policy, for Claude Code and Copilot CLI.

- **Cell family:** `<harness>-strict-<policy>-<route>-<scope>-<cache>`, 80 cells (Claude 56, Copilot 24), all in `expected.json` (`scripts/real_harness/strict.py`):
  - **policy:** a root-owned `/etc/claude-code/managed-settings.json` or `/etc/github-copilot/managed-settings.json` holding one of three policies:
    - `permissive`: `{}`
    - `remote-only`: `strictKnownMarketplaces` lists only an allowed git marketplace, not APM's local directory marketplace
    - `managed-disabled`: `enabledPlugins` sets APM's plugin key to false
  - **route:**
    - `apm`: APM's native plugin fixture.
    - `vendor`: the positive control. Under the same policy, it installs a plugin from the allowed git marketplace through the harness's own documented route: `claude plugin marketplace add` plus `plugin install --scope`, `copilot plugin marketplace add` plus `install`, or the repository `.github/copilot/settings.json` for Copilot project scope. That marketplace is served on loopback by `git http-backend` (`scripts/real_harness/git_http.py`), so no network is used.
  - **scope:** project and user.
  - **cache:** `cold` is the first session in a fresh home; `warm` is a later session after the harness cached the plugins.
- **Three separate records per cell:**
  - `apm_wrote`: the settings APM wrote, plus the lock.
  - `policy`: the managed file's path, content, uid and mode, and the harness's own `plugin list --json` under that policy, which is configured-only and never counted as a load.
  - `session_loaded`: Claude's `init` plugins and skills, plus both plugins' hook and MCP markers.
- **Verdicts:**
  - An APM cell whose vendor control did not load in the same session is ERROR, not a verdict.
  - Without a token, Copilot sessions are BLOCKED. A missing or BLOCKED cell is reported and never counted as passing; the cell-set check from #6277 PR 1 enforces this.
- **Managed-file safety** (Director requirement):
  - Each world requires the file to be absent before it starts. A leaked file fails that world and every later one; the probe does not remove a file it did not install.
  - Each world removes its own file at the end, including after a failure (`finally`).
  - The workflow requires both files absent before the probe step, and an `if: always()` step removes them again.
  - Files are written root-owned with mode 0644 through `sudo -n install`.
  - Local runs used a private mount namespace with an overlay on `/etc`, so the shared host's `/etc` was never touched.

**Today's observed verdicts.** Claude Code 2.1.323, run locally through the launcher:

| Policy | APM plugin (project, user; cold, warm) | Vendor positive control |
|---|---|---|
| permissive | LOADS (4/4) | LOADS (4/4) |
| remote-only | **DOES NOT LOAD** (4/4), KNOWN RED #6411: Claude blocks the `directory` marketplace source | LOADS (4/4) |
| managed-disabled | DOES NOT LOAD (4/4), the EXPECTED verdict: the policy is honored | LOADS (4/4) |

**Claude allowlist policies** (Claude only; Copilot's allowlist source types are unverified). Each is remote-only plus one `strictKnownMarketplaces` entry for APM's marketplace directory. APM registers it through settings: `extraKnownMarketplaces` with a directory source and `enabledPlugins`, using a relative `./.agents/plugins` at project scope and an absolute path at user scope.

| Policy | APM plugin, project (cold, warm) | APM plugin, user (cold, warm) |
|---|---|---|
| allow-dir-exact (absolute path) | LOADS 2/2 | LOADS 2/2 |
| allow-dir-pattern (matching `pathPattern`) | LOADS 2/2 | LOADS 2/2 |
| allow-as-written (the settings source verbatim) | DOES NOT LOAD 2/2, EXPECTED: Claude matches the resolved absolute path, not `./.agents/plugins` | LOADS 2/2 (absolute) |
| allow-pattern-miss (negative control) | DOES NOT LOAD 2/2 | DOES NOT LOAD 2/2 |

The vendor control loads in every world. anthropics/claude-code#82621 does not reproduce on 2.1.323: a `pathPattern` allows the settings-declared directory marketplace. Each Claude session records the running version and Claude's own block lines from `--debug-file`, such as `Marketplace 'apm-p-...' is not in the allowed marketplace list` and `marketplace-blocked-by-policy`. An allowlist cell's reason ends with `(claude <version>)`, so a later regression shows as a version-tagged flip. The full Claude strict family (7 policies, 56 cells) took **208 s** locally, and `probe.py check` reports 52 passed and 4 known-red (#6411).

**Copilot CLI is UNOBSERVED in session.** No token reaches PR or dev runs, so all 24 Copilot cells are BLOCKED here. Their expectations are the policy outcome from Copilot's own `plugin list --json` under each policy: under `remote-only` APM's plugin is not listed at all, and under `managed-disabled` it shows `enabled: false`, while the vendor plugin installs. Those rows carry `basis: plugin-list`. They are hypotheses, reported UNOBSERVED, and never credited (`probe.creditable`). A matching verdict counts as `unobserved` and a BLOCKED one as `blocked`, never as passed or known-red, in `cells.json` or any LOAD count. The first schedule or dispatch run on main records the session verdicts. A divergence fails that run, and a match is promoted by dropping `basis`.

**QL conditions:**
- **Known red:** `scripts/real_harness/known_red.json` lists every expectation with an issue: the 8 remote-only APM cells (#6411) plus the existing #5180 cell. The list only shrinks: on pull requests the `plan` job runs `probe.py known-red --base-ref <base>` and fails if a cell is added. Managed-disabled DOES NOT LOAD is asserted as the expected verdict, with no issue.
- **Host guard:** strict worlds write root-owned `/etc` files only when `GITHUB_ACTIONS=true` and `RUNNER_ENVIRONMENT=github-hosted`. Anywhere else every cell is SKIPPED with a reason (never a pass) and no process runs, so no sudo. The namespace overlay is a developer-only opt-in, `RH_STRICT_DEV_OVERLAY=1`, which requires root and an overlay `/etc` in a private namespace. The absent checks and the `if: always()` removal stay.
- **ERROR fails:** an APM cell whose vendor control did not load is ERROR, and a world of all ERRORs fails `check` (`test_a_world_of_errors_fails_the_lane_and_never_passes_vacuously`).
- **Timeout, 50 to 75 minutes:**
  - Measured: the 6 Claude strict worlds (24 cells, two sessions each) took **111 s** locally.
  - Copilot strict worlds without a token finish without sessions.
  - With a token on main, each of the 12 Copilot sessions per pin is bounded by its 180 s timeout, so up to 36 minutes added to the existing Copilot job. That bound is what the extra 25 minutes covers. This PR's own CI run reports the measured job times.

**Red-first:** the `remote-only` APM cells record today's red, and `test_the_apm_cell_counts_only_next_to_a_loading_vendor_control[control-down-proves-nothing]` shows that a dead control never yields a verdict. `test_a_leaked_managed_file_fails_every_cell_and_is_left_for_the_next_world` covers the leak guard.

## Issue and approved scope

Issue: Fixes #5750

Human scope-approval comment: https://github.com/microsoft/apm/issues/5750#issuecomment-7714735641

Does this PR complete the issue, or what remains? It completes the recorded scope, with QL to sign. The Copilot session verdicts are confirmed by the first token run on main. Out of scope per the record: changing how APM installs under strict policy, making the cells required, other harnesses, macOS and Windows.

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
- `uv run --extra dev pytest -q tests/unit/scripts/test_real_harness_*.py`: 71 passed.
- Live Claude: `python3 scripts/real_harness/probe.py run --harness claude --env strict` inside `unshare -m` with an overlay `/etc`, giving the table above. Host `/etc/claude-code` was absent afterwards.
- Live Copilot 1.0.122: the same run with `--harness copilot`. Vendor marketplace add and install exit 0 under every policy, and sessions are BLOCKED (no token).
- `ruff check` and `ruff format --check`: clean.
- `python scripts/lint_architecture_boundaries.py --root .`: exit 0.
- `python scripts/check_test_assertions.py`: clean.
- `python -m tests.quality.taxonomy --changed`: clean.
- `python scripts/check_complexity_ratchet.py --base-ref origin/main`: clean.
- `python3 scripts/check_restored_backup.py`: clean.
- Not run: Copilot sessions with a token, and the Claude 2.1.326 pin (this PR's real-harness run covers it). The job timeout grows from 50 to 75 minutes for the extra worlds.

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
