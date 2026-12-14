# Release performance budget for fresh and no-op install (#6279)

**Decision needed:** approve this method for the #6279 per-release budget. Calibrate first; gate only cells whose measured A/A noise supports a bar.

## Recommendation

Gate each release against the previous tag on two existing journeys: fresh = `install-cold` and no-op = `install-noop-replay`, at tree-10 with 30 ms RTT, on Linux and macOS, for the published pip wheel and the release binary. Report `install-cold-auth` and `install-noop` alongside, as information.

Each cell's bar (OS x population x journey) comes from repeated same-tag A/A runs. A cell is VOID unless every timed sample proves the shipped entrypoint ran from the verified artifact.

For the first pair, v0.40.3 vs v0.40.2, the binary cells are published as VOID: the v0.40.2 binary did not freeze the entrypoint. Binary gating starts with the next release.

## Why

1. It reuses the bench's paired statistic, control and engagement tally; only calibration, artifact installs and wiring are new.
2. Atlas S91 drops any bar finer than its measured A/A resolution, so T must come from each cell's own A/A runs.
3. The verdict-record lines come only from `apm_cli.entrypoint`, so a run that bypasses it (`python -m apm_cli.cli`, v0.40.2's binary) cannot pass.

## Context

1.0 criterion 8 (#6272): releases must not get slower without notice. Today's bench compares two checkout builds; nothing runs the shipped wheel or binary against the previous release.

Example: for v0.40.3 the check installs `apm-cli==0.40.2` and `==0.40.3` from PyPI into clean venvs, runs `apm install` on tree-10 with an empty cache and as a third unchanged install, 15 interleaved pairs, and attaches `perf-budget-v0.40.3.{md,json}` (p50, interval, T, verdict, traced samples, run ids).

## Options

| Option | What it means | Gain | Cost |
|---|---|---|---|
| A (recommended) | Gate `install-cold` + `install-noop-replay`; report auth and install #2; T per cell from A/A | Covers CI and new-machine installs plus daily re-installs; fewer gating cells, so fewer reruns | Auth and install #2 regressions are reported, not gated |
| B | Gate all four fresh/no-op journeys | Auth population and install #2 are gated too | Twice the cells and reruns; more VOIDs on macOS |
| C | One fixed bar (for example 5%) on every OS | Simple to state | Unjustified against A/A; false FAILs or rerun-until-pass |

## Method

See the companion spec (`scripts/perf/release-budget-6279-spec.md`): set, calibration, judging rule, count companion, publication and the VOID cell.

## Prior decisions

- Atlas `lessons/2026-11-23-perf-wave1-lessons.md` row 20 (QL-confirmed, regent ruling): one pre-registered statistic, 15 pairs, one final 30-pair rerun. Row 5: noise floors are about 1% on Linux and 5-10% on macOS. Row 34: `install-noop` is install #2, not the replay.
- `lessons/2026-12-12-v0-40-2-release-surprises.md` S91: every bar needs a same-SHA A/A margin; macOS paired-CPU resolution is about +-20%.

## Evidence

- Verified: v0.40.2 freezes `src/apm_cli/cli.py` (build/apm.spec:87 at 2308c4dd); v0.40.3 freezes `entrypoint.py` (build/apm.spec:124 at 83e9aff8). Both pyproject files map `apm` to `apm_cli.entrypoint:main`.
- Verified: `resolve_apm` falls back to another `apm` when the requested path is missing (tests/benchmarks/journeys.py:1535-1544 at 83e9aff8).
- Verified: no same-SHA A/A exists yet on these journeys (perf-bench runs 2026-12-12 to 12-14).

## If you choose A

Done when:
- Calibration runs set T for each cell.
- v0.40.3 vs v0.40.2 is published, with pip cells judged and binary cells VOID with their reason.
- The docs page, the release assets and the #6272 row exist.

Not included: speedups, new journeys, other budget rows, Windows gating, src changes, filing issues on a FAIL.

Hands off to: PERF (this session) for the harness and workflow PR. The count companion follows QL's #6295.
