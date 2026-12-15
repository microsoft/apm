> **STACKED on {PR10}: land after {PR10} merges.**
> Chain: #6346 -> {PR1} (PR 1) -> {PR4} (PR 4) -> {PR8} (PR 8) -> {PR10} (PR 10) -> this PR (PR 9); also on #6416 and #6418.

## Description

Nightly journey **J29** for #5749 (release-proof design, follow-up PR 9, "lane 1 on lane 2 worlds"). It installs, updates and rolls back a native plugin on Claude Code and Copilot CLI, and after each step a fresh, real harness session reports which release it loaded.

Stacked on #6416 (#5510, `effective_oracles`) and on #5750, #5751, #6277 PR 4 and PR 1.

- **Disposable upstream.** A new journey twin, `acme/upgrade-plugin` (`tests/lifecycle/journeys/twins_consumer_a.py`): a native Claude-format plugin with annotated tags `v1.0.0` and `v2.0.0` on fixed dates, so the SHAs are stable (`ec1aeb03`, `2bb00cff`). Its skill and SessionStart hook carry the marker bytes `RH_J29_V1` and `RH_J29_V2`. The twin machinery of J07, J26 and J27 is reused; nothing comes from #5515's worlds (Director-approved).
- **Session helper** (`scripts/real_harness/session.py`, entry `scripts/real_harness/bin/rh-session`).
  - It starts one fresh session in the journey's project and home.
  - The harness binary comes only from `RH_HARNESS_BIN`, never from `PATH`, because the lifecycle world puts stub harness executables first on `PATH`.
  - A plugin counts as **loaded only when Claude's `init` event lists it, the session lists its skill and its SessionStart hook writes its marker**. For Copilot, the hook alone. Anything less prints `[!] rh-upgrade not loaded`.
  - The helper also prints the loaded skill's content digest and whether the plugin path is inside the current folder.
  - Without a Copilot token it prints `[!] BLOCKED` and exits 3, never 0.
- **J29 steps** (project scope):
  - install the v1 commit (no `Parked`), then a session loads 1.0.0 with V1, not V2
  - `apm update --yes` (`ref: ec1aeb03 -> 2bb00cff (v2.0.0)`), then a session loads 2.0.0 with V2, not V1
  - a local skill edit: the session's skill-content digest changes (`208697d2` -> `34731fc5`) while the skill list is unchanged
  - restore the previous `apm.yml` and lock; frozen `apm install` (CI) exits 1 with `files: []`, naming `native plugin 'rh-upgrade' ... expected sha256:` and printing the hint "Move the edited files aside"
  - the hint is followed: the edit is copied aside
  - `apm install --no-frozen` prints `[!] Restored .agents/plugins/rh-upgrade ...`; the edited copy and `NOTES.md` keep their content (`file_lines`), and O9 holds the delta to the plugin and `apm_modules/`
  - a session loads 1.0.0 with V1
  - a real second clone in the same home: `apm install --frozen` warns that `known_marketplaces.json` already lists the first checkout (#6431), and a session loads 1.0.0 **from the clone's own folder**. This is asserted as a regression guard and tagged with the Claude version in the step note.
  - in a **new home**, the clone's plugin is listed but neither its skill nor its hook loads (`listed`, `not loaded`)
  - after the teammate's own `apm install --frozen` in that new home (through the shipped launcher), a session loads 1.0.0 from the clone
- **Copilot variant.** `harness_variants: [copilot]` with Copilot key lines (hook marker only). It runs only in the main-gated Copilot job with the token. The lifecycle world strips credential variables, so `probe.py` passes the token as `RH_SESSION_COPILOT_TOKEN`, which APM never reads, and only `rh-session` hands it to the Copilot child. It is **UNPROVEN** until a token run on main.
  - **Token hand-off (for QL's security review).** Scope: the token is the run's own `GITHUB_TOKEN` with `copilot-requests: write`, present only in the main-gated `probe-copilot` job (schedule or dispatch on main, `real-harness` environment). `probe.py run_j29` copies it into `RH_SESSION_COPILOT_TOKEN` only when the harness is Copilot. The journey world's own `apm` steps inherit the world environment, so the alias variable is present there, but APM never reads that name, and APM's own credential variables stay stripped. Inside `rh-session`, only the Copilot child gets the value as `COPILOT_GITHUB_TOKEN`: `_env()` (used for every harness child) and the teammate-install environment both drop the alias, so the Claude child and the teammate's `apm install` never see it. Lifetime: the J29 pytest process tree of that step, ending with the step; it is never written to disk by APM code. Logs: rh-session prints no environment, the journey record logs hold command output only, and every evidence file (including `*/record`, `*/pytest.log` and `*/receipts.log`) passes the existing raw and base64 token scan (`probe.py scan`) before upload, otherwise nothing is uploaded. Pull requests and other branches never hold it.
- **Index admission and execution.**
  - J29 is in `index.yaml`. Its oracles come only through `effective_oracles`, and O6 and O9 are listed for its mutating steps.
  - `python -m tests.lifecycle.witnesses --write`: 1553 required, 7 known failing. No lane's baseline grew, so no ceiling bump.
  - `test_journeys._params` and `_variant_params` add a `real_harness` marker, registered in `pyproject.toml`.
  - `lifecycle-journeys.yml` deselects `real_harness` and excludes J29's node from its receipt scope.
  - The real-harness lane runs J29 per harness (`probe.py journey`), requires its receipts (`test_merged_receipts_hold_the_ratchet` scoped to J29) and writes the cell `<harness>-j29-upgrade-rollback-project` (in `expected.json`; missing or BLOCKED never passes). The record logs, pytest log and receipts log are uploaded with the evidence.
- **Named limit:** user-scope (`-g`) rollback, until #6330 keeps the previous global state.

**Red-first and evidence:**
- J29 was built red-first, step by step, against the real Claude 2.1.323.
- It caught that a tag pin (`#v1.0.0`) does not move on `apm update` (`[+] All dependencies already at their latest matching refs.`), so the journey pins the v1 commit as J07 does.
- It caught that a new home lists a plugin it never loads, which is why the load verdict requires skill and hook.
- An attempted strict known cell for #6431 failed as "now passes", so the per-checkout load is asserted instead (QL).
- Final run: `python3 scripts/real_harness/probe.py journey --harness claude` gives `claude-j29-upgrade-rollback-project: LOADS` in 56 s, with the receipts check passing.
- The Copilot variant is BLOCKED at step 3 without a token (exit 3), by design.

## Issue and approved scope

Issue: Fixes #5749

Human scope-approval comment: https://github.com/microsoft/apm/issues/5749#issuecomment-7714728471

Does this PR complete the issue, or what remains? It completes the recorded scope, with QL to sign. Copilot proof comes from the first token run on main. Named limit: user-scope rollback (#6330). Out of scope per the record: Codex and other harnesses, strict admin settings (#5750), `apm export-patch`, product changes, and making the lane required.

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
- `RH_HARNESS_BIN=<claude 2.1.323 pin> APM_TEST_VENV=.venv uv run --extra dev python -m pytest -m real_harness tests/lifecycle/journeys/test_journeys.py -k "J29 and not copilot"`: 1 passed.
- `python3 scripts/real_harness/probe.py journey --harness claude --out <tmp>`: LOADS, receipts check 1 passed.
- `uv run --extra dev pytest -q tests/unit/scripts/test_real_harness_*.py`: 102 passed.
- `uv run --extra dev pytest -q tests/quality/test_journey_index.py tests/quality/test_generated_obligations.py`: 50 passed.
- `ruff check` and `ruff format --check`: clean.
- `python scripts/lint_architecture_boundaries.py --root .`: exit 0.
- `python scripts/check_test_assertions.py`: clean.
- `python -m tests.quality.taxonomy --changed`: clean.
- `python scripts/check_complexity_ratchet.py --base-ref origin/main`: clean.
- `python3 scripts/check_restored_backup.py`: clean.
- `bash scripts/lint-auth-signals.sh`: clean.
- pylint R0801 on `scripts/real_harness/`: clean.
- Not run: the Copilot variant with a token, and the full lifecycle journeys job (CI runs it).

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
