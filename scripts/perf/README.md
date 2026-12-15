# Perf bench on CI runners

`bench_ci.sh request BASE NEW [JOURNEYS] [FIXTURES] [PAIRS] [RTT] [OS] [PROFILE]`
pushes a bench request; the Perf bench workflow runs base and new builds in an
offline world (`tests/benchmarks/journeys.py`, `tests/fixtures/perf`) and
reports CPU (user + sys, including waited children), wall at a modeled RTT,
and request, round-trip, connect and spawn counts. `bench_ci.sh fetch BRANCH`
prints the summary.

Every paired new/base ratio (CPU and wall) prints as its p50 with the 95% band
of step 5; fewer than 6 pairs print `no CI`. Wall is `perf_counter_ns` read right
before each `apm` spawn and right after its blocking reap, and the summary names
the clock and its measured step. The earlier `WNOHANG` poll slept up to 100 ms
between checks, so its wall samples moved in 100 ms steps.

## Plugin journeys (#5838)

`install-g-14-plugins`, `install-g-23-plugins-repass` and `copy-14-plugins`
run the local-plugin world of `tests/fixtures/perf/plugins.py` once per run,
whatever the fixture: `apm install -g --target opencode` of the 14 new plugins
over the 9 pre-installed ones, a reinstall of all 23, and the raw comparator
(`shutil.copytree` of the 14 in a Python child) on the same runner. Every
sample starts from a fresh setup. The summary adds a deployed-output oracle
(digest of `~/.config/opencode/skills` and the user lockfile, skill and file
counts) that must be equal on base and new, or the run fails, and the
install/copy CPU ratio. `install-g-23-plugins-replay` times the user's third
identical re-pass: its setup runs one untimed re-pass under the timed
environment first, and the `-claude-churn` and `-home-churn` variants change
the home between that re-pass and the timed one. Traced journeys count each
sample's fast-path outcome (`hit`, `miss (...)`, `recorded`, or `untraced`
when the record did not engage) per side in the summary's engagement table.
On main today no verified-state record serves local plugins (a record never
proves a local package, W3d R3), so these journeys read `untraced` on every
sample and their timing is a plain re-pass. They are expected to engage once a
later change (#6053) makes local packages provable. A replay journey also
tallies its untimed recording run (`recording run: recorded (...)` or
`recording run: no record (<reason>)`), so a miss names its cause. On Windows
the plugin journeys give the isolated HOME the runner profile's DACL (the user,
SYSTEM and Administrators), as a real user's home has, and reset it afterwards.

## Instrument resolution and work counts (S91)

A pre-registration names its negative control before its bar is used: a journey
the change cannot affect (`copy-14-plugins`, a plain Python copy, is the usual
one). Pass it as `CONTROL`, the 9th argument of `bench_ci.sh request` (`WINDOW`,
the 10th, defaults to `0.98,1.02`). The summary opens with the control's paired
new/base p50 and its 95% band (the method below): that band is the instrument's
resolution. A control p50 outside the window prints `Verdict: VOID (instrument)`
and fails the report; a run without a control prints `UNCONTROLLED`, and cannot
carry a pre-registered bar.

Every run also counts each side's work once per runner, untimed, with the
file-system counters on (`stat`, `lstat`, `scandir`, `realpath`, file opens for
reading and writing, lockfile reads, spawns). The work-counts table reads
`counts new <= base` per journey with the deltas, and `same on every runner`
flags counts that are not deterministic. The timed pairs never load these
counters.

## Verdict method for an overhead bar

Use this method whenever a PR claims a performance bar (for example "full-path
overhead <= 1%").

1. **Pre-declare one run per head.** Before it starts, name the run that is the
   verdict for the PR's final head. No rerun until a pass. If a run fails for a
   runner error, report both runs and the reason in the PR body.
2. **15 interleaved pairs.** `PAIRS=5` on 3 runners: 15 base/new pairs,
   interleaved. At 9 pairs the run-to-run noise of the paired ratio is about
   +-2%, larger than a 1% bar.
3. **One statistic, every cell, one run.** Per cell (journey x fixture x OS),
   the paired new/base CPU ratio p50 with its 95% band. Report base and new CPU
   p50 in seconds beside it. No dropped pairs or outliers; every cell of the bar
   comes from the same run.
4. **Pass, fail or inconclusive.** A cell passes at paired p50 <= 1.010; p50 above
   1.010 on any cell is a FAIL. If any
   cell's 95% upper bound is above 1.020 the run is INCONCLUSIVE, not a pass:
   rerun once with 30 pairs, and that result is final, judged on p50.
   `perf-bench.yml` accepts `PAIRS` 1-9 per runner on 3 runners, so request 30
   pairs as two simultaneous `PAIRS=5` requests (3 runners each) and pool their
   pairs into one statistic per cell.
5. **The band.** Pair key: (workflow run, runner shard, pair index); a pair is the base and
   new CPU of the same journey and fixture on the same runner, and every pair
   is pooled across runners (and across the two requests of a 30-pair rerun)
   with no grouping term. The ratio is new/base per pair. The 95% band is the
   exact distribution-free order-statistic interval for the median of those n
   ratios: sorted ratios at ranks k and n-k+1 (1-based) for the largest k with
   2 * P(Binomial(n, 1/2) < k) <= 0.05; no bootstrap. Fewer than 6 ratios have
   no such interval, and the report prints `no CI`. To reproduce it, run `gh run download <run> --pattern
   'perf-bench-shard-*'`, read `runs/<side>-<i>/*.json` in each shard (the
   first sample with returncode 0 gives `cpu_s`), pair base and new by
   (run, shard, i), and apply the ranks above. Download each run of a
   30-pair rerun into its own directory: both runs reuse the same shard names
   and pair indices.
6. **Pre-register.** This method is merged (or at the merge desk) before a PR
   claims a pass with it.
