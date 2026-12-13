# D0a' pre-registration (lane: named home probes; #5838 L3 hit rate)

The authority is this file's commit time: no D0a' bench data is requested or
read before that commit. D0a's KILL stays recorded. Kill date 18:30 CET,
regent-ruled (16:17; it was 17:30). If D0a'
dies, the finding goes to #5838 as a phase with a named reason. There is no
D0a''.

KEEP is a perf verdict only. Shipping D0a' requires its own gate pack: the
correctness cells below and AUD's D0a-1..3 GO at the shipping head.

## Heads
- BASE f6c99b867d1119db77260a694852eab79fda4794: #6053@110464aa (its fold,
  which contains #6050@301b67ab) with #6055@9d150066 merged onto it, on main 54df1ed6.
  If #6053 or #6055 moves before the request, BASE is recomposed and this file
  is re-committed BEFORE the run; a run against a stale BASE is VOID.
- NEW c9226d4f78780b6f88acd8e31d5b8d986132f742: BASE plus the D0a' series, the shippable source with the AUD
  D0a-1/2 and QL catalog-root folds in. It is fixed in the request row and
  benched once.
- Population: pip installs (binary once #6069 lands); -g re-runs after a new
  top-level HOME entry.

## Instrument
- Timing: the CI paired bench (scripts/perf/bench_ci.sh, perf-bench.yml),
  3 runners x 5 interleaved pairs = 15 pairs per OS, RTT 0, fixture tree-10.
- Harness danielmeppiel-perf-bench-fscounts @ 926cff91. Its only diff vs
  perf-l3-car-b-replay-journey (f46c1799) is the post-timing counts pass:
      tests/benchmarks/ci_bench.py | 30 ++++++++++++++++++++++++++++++
      1 file changed, 30 insertions(+)
  After the timed pairs, it runs one run per side (--runs 1 --counts
  --count-fs) into runs/counts-<side>, which the timing report never reads.
- Work counts: the spawn_counter fs counters (APM_PERF_COUNT_FS=1):
  files_written, open_reads, lockfile_reads, realpath_calls, stat_calls,
  lstat_calls, scandir_calls, hashed_bytes, hash_objects. Every key is reported
  per row on both sides, one counts run per side per shard (3 shards).
  Amendment B', regent-ruled (16:29/16:31). The counts are judged by their
  MEDIAN DELTA: for each row, key and OS, the median over the 3 shards of
  (new - base), each shard comparing new and base counted on that same shard.
  A shard disagreement within the margins T below does not VOID. A/A runs cited
  (v0.40.2 61c047f8 vs itself, completed before this commit, sharing no sample
  with the verdict run): Linux 49122724995, macOS 49122745745.
- Statistic: the paired new/base CPU ratio per pair. Report p50 and the 95%
  distribution-free band of the median (order statistics k+1..n-k,
  k = floor(n/2 - 1.96 sqrt(n)/2)). One request per OS.

## Journeys (one request per OS)
install-g-23-plugins-replay-home-churn, install-g-14-plugins,
install-g-23-plugins-repass, install-g-23-plugins-replay, install-noop,
install-warm, copy-14-plugins

## NEGATIVE CONTROL (S91): install-warm
install-g-14-plugins cannot be the control. It is a full -g install, so it runs
the named-probe code: path_security.pin_user_links_before_changes ->
_named_link at NEW src/apm_cli/utils/path_security.py:736. install-warm is a
project-scope install (tree-10), and in NEW the named-probe code is unreachable
there:
- `_named_link` (path_security.py:935) has exactly two callers.
  - `pin_user_links_before_changes` (path_security.py:736) returns at
    path_security.py:709-710 when no user-link roots are set.
  - `_names_link` (path_security.py:910) is reached only from
    `user_link_logical_path` (path_security.py:889), which returns at
    path_security.py:863-864 when no roots are set. `_within_a_root` is called
    only at path_security.py:725 and :909, behind the same returns.
- The roots are set only by `following_user_links` (path_security.py:52-64).
  Its only caller is `enter_user_scope_link_policy`
  (integration/user_scope_links.py:55), which returns `nullcontext()` at
  project scope (user_scope_links.py:34-35). Guard
  install-deployment-user-link-roots-from-catalog pins that.
- The only D0a' code a project-scope run executes is `forget_named`'s
  early return on an empty memo (path_security.py:969), from
  write_seam.py:161 and realpath_win.py:519: one memo lookup per seam write
  or release, and no filesystem call.
install-noop is project scope by the same proof. copy-14-plugins stays a
reported row (output equality only, runs no APM code).
VOID (instrument), neither a pass nor a kill, if any of:
- LINUX: the control's paired CPU p50 lies outside [0.98, 1.02];
- MACOS: the control's paired CPU p50 lies outside [0.80, 1.25],
  regent-ruled (16:29) (A/A observed on run 49122745745: copy-14-plugins p50
  1.008, band [0.856, 1.205]). On macOS the control validates the PRIMARY
  only.

## PRIMARY (unchanged from D0a), on install-g-23-plugins-replay-home-churn, on EACH OS
KILL if any of:
- ratio p50 > 0.50;
- band upper > 0.50;
- new hits < 15/15 (engagement table);
- the deployed-output oracle is unequal on any sample.
ONE run on NEW, one shot.

## NO-REGRESSION (the 5 rows: g-14, repass, replay, noop, warm)
KILL if any of:
1. WORK COUNTS, both OSes, per row, by MEDIAN DELTA (defined above) against
   the margin T. T is regent-ruled (16:31), with the A/A observed max positive
   deviation over the APM rows (g-14, repass, replay) beside it:
   - LINUX: T = +5 for stat_calls (A/A 5), open_reads (A/A 3), lstat_calls
     (A/A 3) and scandir_calls (A/A 3); T = 0 for every other key, as signed
     at 1e67f69c;
   - MACOS: T = +75 for lstat_calls (A/A 33); T = +15 for every other key
     (A/A: open_reads 1, realpath_calls 2, stat_calls 3, scandir_calls 5;
     others 0 or below).
   KILL if any of:
   (a) the median delta of files_written, open_reads, lockfile_reads,
       realpath_calls, stat_calls, hashed_bytes or hash_objects is > T;
   (b) the median delta of scandir_calls is > T;
   (c) the median delta of (lstat_calls + scandir_calls) is > T(lstat_calls);
   (d) median delta lstat_calls > C x (-median delta scandir_calls) +
       T(lstat_calls), with C = 15. C is the most named components one
       eliminated listing can be replaced by: the catalog's user-link roots
       (enter_user_scope_link_policy over KNOWN_TARGETS) have 15 distinct
       components directly under HOME, and 1 under every other directory
       above the roots (~/.config: opencode; ~/.codeium: windsurf; ~/.pi:
       agent);
   (e) noop and warm, where D0a' is unreachable (above): within the margins
       T, i.e. (a)-(d).
2. LINUX CPU per row: p50 > 1.01 or band upper > 1.03.
3. MACOS CPU: reported per row, not judged; the sign check is dropped,
   regent-ruled (16:29).

## Shipping gate (not part of the perf verdict)
Correctness cells:
- a newly created named component (a new ~/.claude, ~/.config/<tool>, or a
  user-link root of the run) misses and re-records;
- a non-named top-level HOME entry hits, with output and state byte-equal to
  the full path;
- a symlink swap at a named component misses.
Plus AUD's D0a-1..3 GO at the shipping head.

## Verdict
KEEP only if the run is not VOID, PRIMARY passes on both OSes, AND no
NO-REGRESSION kill fires. Any kill means KILL, with no rerun, no pooling and no
new pre-registration.
