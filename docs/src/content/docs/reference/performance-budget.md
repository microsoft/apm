---
title: Performance budget
description: The per-release budget for a fresh and a no-op apm install, the benchmark set it is measured on, and the rule that judges each release against the previous one.
sidebar:
  order: 9
---

Each APM release is measured against the previous release tag. A fresh
`apm install` and a no-op `apm install` must not get slower beyond a
threshold that is justified by measured noise. This page states the budget,
the benchmark set and the judging rule.

**Status:** the method, the judge and the release-pipeline check are fixed.
The check runs from APM 1.0. Only two cells are gated today: Linux binary
`install-cold` and `install-noop-replay`. Linux pip, macOS pip and macOS
binary are not calibrated yet; macOS binary's 1.0.0 run had a VOID
instrument. Until a population's T values are published below, its gated
cells are INCONCLUSIVE and it has no budget verdict. `install-noop` and
`install-cold-auth` stay reported, never gated.

## What is measured

The check installs the artifacts users install, not a checkout build:

- **pip:** the published `apm-cli` wheel, installed into a clean virtual
  environment.
- **binary:** the GitHub release bundle `apm-<os>-<arch>`.

Each artifact is checked against the sha256 its publisher posts: the PyPI
digest for that wheel, or the release's `.sha256` asset. A missing digest or
a mismatch stops the run before anything is timed. Every download and every
redirect stays on https.

| Journey | What it does | Budget |
|---|---|---|
| `install-cold` | Fresh install: empty cache, no lockfile | Gated |
| `install-noop-replay` | A later unchanged re-install, served by replay | Gated |
| `install-cold-auth` | Fresh install with a token | Reported |
| `install-noop` | The first unchanged re-install (install #2) | Reported |

- **Project:** the `tree-10` fixture from `tests/benchmarks`, served by an
  offline mirror of github.com with 30 ms of injected round-trip time.
- **Gated OS:** Linux and macOS.
- **Windows:** reported for information until it has its own same-version
  (A/A) baseline.
- **Negative control:** `copy-14-plugins` runs beside every measurement. It
  is a plain file copy, which a release cannot change. Its declared window is
  0.98 to 1.02 for the paired p50. Outside it, the instrument is broken and
  every cell is VOID.

## Proof that the shipped `apm` ran

Each timed run starts the installed `apm` command (`apm_cli.entrypoint:main`).
Only that entry point prints the verdict-record trace line
`[i] verdict record: <outcome>`. Every timed sample must end with the outcome
its journey produces:

| Journey | Required outcome |
|---|---|
| `install-cold` | `attested` |
| `install-cold-auth` | `attested`, or `no attestation (printed: [!] github-auth-first is enabled...)` |
| `install-noop` | `recorded` |
| `install-noop-replay` | `hit` |

The token install prints a `github-auth-first` warning, which keeps the run
from attesting. That trace line still proves the entry point ran, so it is the
only other outcome accepted, and only for `install-cold-auth`. Any other
`no attestation` reason is VOID.

A cell is **VOID** when any of these is true:

- A sample has no trace line or has another outcome. This catches a run
  through `python -m apm_cli.cli` or a binary frozen from `cli.py`.
- Either side has fewer samples, or fewer matched pairs, than runners x pairs.
- Either side has no samples at all.
- For pip, the file-system counter log is missing or empty for either side on
  any runner. A frozen binary never loads the counter hook, so binary counts
  are N/A.

A requested `apm` that does not exist fails the run. The harness never falls
back to another `apm`.

## How a release is judged

The statistic is the paired CPU ratio: CPU time (user + system, including
child processes) of the new release over the previous one. Runs alternate
base and new (ABAB) on the same runner, three runners with five pairs each
(15 pairs). The verdict uses the median (p50) of the per-pair ratios and its
95% order-statistic band. Each cell has its own threshold T.

| Verdict | Rule |
|---|---|
| FAIL | p50 > 1 + T. Final. |
| PASS | p50 <= 1 + T and the band's upper end <= 1 + T + 1%. |
| INCONCLUSIVE | Anything else. It triggers exactly one rerun. |
| VOID | The entry-point proof or the negative control failed, or a gated cell was not measured. Never PASS. |
| REPORTED | A cell that is not gated (see the journey table, or T above 15%). |

A cell with no published T is INCONCLUSIVE and never PASS.

**One rerun, never rerun-until-pass.** An INCONCLUSIVE run gets one rerun of
the whole matrix at 30 pairs with the same T values. The rerun's p50 alone is
final: FAIL above 1 + T, PASS otherwise. Cells settled in the first attempt
keep their verdict and their first-attempt numbers. Both attempts are published, and no later run replaces
them.

A release counts toward APM 1.0 only with a PASS on every gated cell and a
report that exited 0 for every population.

## Thresholds

T comes from each cell's own noise, measured by three independent
same-version (A/A) runs of 15 pairs:

- T = the largest A/A band upper end minus 1, rounded up to the next 1%.
- The floor is 2%.
- A cell whose T would be above 15% is reported, not gated.

T values and the run ids they came from are published here before the first
release is judged against them.

| Journey | Budget | Required outcome | Linux pip | Linux binary | macOS pip | macOS binary |
|---|---|---|---|---|---|---|
| `install-cold` | Gated | `attested` | pending calibration | 2% | pending calibration | pending calibration |
| `install-noop-replay` | Gated | `hit` | pending calibration | 3% | pending calibration | pending calibration |
| `install-cold-auth` | Reported | `attested` or the `github-auth-first` no-attestation trace | - | - | - | - |
| `install-noop` | Reported | `recorded` | - | - | - | - |

Linux binary T comes from A/A runs 50376468799, 50376482501 and 50376495472
(1.0.0 vs 1.0.0). The largest band upper ends were 1.020 for `install-cold`
and 1.021 for `install-noop-replay`.

**Re-calibration.** If a release run's control is VALID but a gated cell is
INCONCLUSIVE in two release runs in a row, re-run the three A/A runs for that
population and derive T again by the rule above. Nobody edits a T value by
hand.

The negative control's window, 0.98 to 1.02, is declared before the first
judged release. All six Linux A/A control medians fell between 1.000 and
1.010.

## Where the numbers go

The release pipeline calls `.github/workflows/perf-release-budget.yml` after
the GitHub release exists and the wheel is on PyPI. That workflow is read-only:
it benches every OS and install pair and judges each cell against
`scripts/perf/budget/<os>-<install>.json`. Separate jobs then do the writing,
each with one write scope: one attaches `perf-budget-v<version>.md` and
`perf-budget-v<version>.json` to the release, and one updates the release's row,
with the ratios, T, verdicts and run id, in one criterion 8 comment on the 1.0
scorecard, [#6272](https://github.com/microsoft/apm/issues/6272). The check is
non-gating: a red check is a budget gap, not a failed release, and a release is
never re-tagged for it. The files hold the paired p50, band, T, verdict,
traced-sample counts and run ids. Every run reports all four OS and install
pairs: one without a judged result is VOID in the files and the row, and is
also reported on #6272.

The one rerun of an INCONCLUSIVE run is a manual dispatch, from `main`, of
`.github/workflows/perf-release-budget-recovery.yml` with `prior_run_id` set to
the first run. It uses 30 pairs, judges against the first attempt's attached
JSON, and is attached as `perf-budget-v<version>-rerun.{md,json}` next to the
first attempt.

A published attempt is final: its assets are never replaced. A second rerun,
or a rerun that names another run or another baseline, is refused before any
benchmark runs. A population with no INCONCLUSIVE cell is carried into the
rerun unchanged; only the others are measured again. An omitted baseline on the
rerun is attempt 1's. If an upload stops after one file, re-run the failed
upload job of the same run: it attaches only the missing file, and fails if a
published file differs. Only a run that attached its own files updates the
#6272 row.

For v0.40.3 against v0.40.2, the binary cells are VOID by design: the v0.40.2
binary was frozen from `cli.py`, so it cannot prove the shipped entry point
ran. Binary judging starts with the next release.

## Count companion

A system-call budget (file-system and spawn counts) for the same two gated
journeys moves to the shipped entry point once
[#6295](https://github.com/microsoft/apm/issues/6295) lands. It covers Linux
pip only, because a frozen binary ignores the counter hook. The rule is new
<= previous + a declared slack. A missing counter log leaves the row
unmeasured, never passed.

## Run it yourself

The judge is part of the benchmark harness:

```bash
python -m tests.benchmarks.ci_bench report ROOT --release --population pypi \
  --shards 3 --pairs 5 --control copy-14-plugins --budget T.json --json out.json
```

The T file maps each cell (`fixture/journey/rtt`) to T as a fraction:

```json
{
  "population": "pypi",
  "gated": {"tree-10/install-cold/30": 0.04, "tree-10/install-noop-replay/30": 0.03},
  "reported": ["tree-10/install-cold-auth/30", "tree-10/install-noop/30"]
}
```

The command exits with one of these codes:

| Exit | Meaning |
|---|---|
| 0 | Every cell is PASS or REPORTED. |
| 3 | The one rerun is due. Rerun the matrix and pass the first report with `--prior out.json`. |
| 1 | Any other result: FAIL, VOID or INCONCLUSIVE. |
| 2 | The T file or the rerun was refused. |

Not covered: making install faster, other journeys, other count-budget rows,
and Windows as a gating OS.
