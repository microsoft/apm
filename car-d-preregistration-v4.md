# Car D v4 (Windows engagement of the #6053/#6092 local re-pass record): pre-registration

Status: PROTOCOL for QL's paper sign (paper only, no data). QL signs this text's sha256.
The <AT-COMMIT> placeholders are NAMED and are the only things filled later, in ONE
values-only commit, before any lane data: BASE, NEW and harness SHAs, then (after the A/A)
car_d_compute_r.py's output and the A/A run ids.
QL checks that commit's diff touches placeholders only. Supersedes v3 (dc1e0e6d, KILLED by schedule on 2026-12-14: T4 composed ~04:00, so its 04:30 values deadline could not be met).

AUTHORITY
- QL 19:18 CET 2026-12-13, on v2's kill: "Any re-open is a new lane: a fresh pre-registration,
  the fix with AUD review (is OWNER RIGHTS acceptable only when the owner is the current user?),
  and the [user-only] cell green FIRST."
- AUD 19:2x: RULE (a), owner-equivalence O1-O4; DACL repair of existing homes REJECTED.
  AUD SECURITY GO on #6086@8ed4f182 (condition met: run 49148090694).
- PERF VP 00:23 CET 2026-12-14: "car D v3 pre-registration (#6086), local and paper only. Use
  the owner-equivalence O1-O4 ... Name the S91 instrument resolution on the negative-control
  row ... No CI bench before the T4 landing, unless it finishes by 02:30."

v2's KILL CAUSE (product, now fixed; no bar was ever measured under v2)
- Item 8 (correctness cells) was not met by 19:30: the W1/W4 privacy-POSITIVE DACL cells were
  RED (run 49143978920, job 151175215255). Cause: Python >= 3.12.4 gives mkdir(mode=0o700)
  (core/scope.py ensure_apm_home) an OWNER RIGHTS (S-1-3-4) full-control ACE, which
  verdict_key_windows read as a foreign writer, so an APM-created home was never private.
- Fix (src, AUD-ruled (a)): one helper _trusted_sid accepts S-1-3-4 only for an owner that
  already passed W2, only on an ACE that applies to the object itself (not INHERIT_ONLY),
  matched by SID (O1-O4). All 15 DACL cells GREEN on Windows (run 49148090694, job
  151188385684), incl. the 6 AUD cells and the owner_ok-input mutant cell.
- Shipped W3d (main) was checked and is NOT affected (it judges only the key file it re-ACLs).

BASE: 00aef224faf689b8da2a34a99bc0d43bc734b666 (contains #6053, #6092 and #6181).
NEW: 61e5b4fc18d335d23e9bce182af96d3693a15adc (tree 9e452dd7). The merge resolution is
shown as commuting diffs (QL C7, the #6092 T4 method) and gate-signed by Gate B before the
values commit. Car D's own src delta is the one
at #6086@8ed4f182 (own-src patch-id dfde27749f753a4e77f5e45cb7c04af8761acdf7), plus only the merge resolution, shown as
commuting diffs (S of the #6092 T4 method). Either head moving after commit: recompose, report
the delta, DELTA SIGN from QL before running.
OUT OF SCOPE: the chmod-exemption thread (T-current) keeps main's posture at NEW; its fix is its own car, https://github.com/microsoft/apm/issues/5384#issuecomment-7693895780.
HARNESS: compose/t5-bench-oracle @ bb366150b70f6f4f1ab8101270c0f52067e47fa5, = main's S91 harness (pin 6adb07df + QL Gate A folds 69e6d2cb + XDG fix 0513bc21) plus 65d95622's skills-path oracle fix (fail-closed build probe). The XDG fix is needed since Train 2 (runs 49153161875 / 49153262200). Any other harness change voids this text.

INSTRUMENT RESOLUTION (S91 as amended: every bar uses a margin measured by a same-SHA A/A;
a bar finer than the measured resolution is dropped, never loosened). Run ONCE each, BASE vs
BASE, after the protocol sign and before any lane data:
- A/A-1 Linux + macOS, PAIRS=5 (15 pairs), journeys replay, install-g-14, copy-14; serial
  counts pass.
- A/A-2 Windows, PAIRS=9 (27 pairs), journeys replay, repass, install-g-14, copy-14.
- Statistic (QL C2, every row): the POOLED median of all per-pair new/base CPU ratios of the
  row (pairs keyed by runner shard and pair index, as ci_bench._ratios), with the
  ci_bench.band 95% order-statistic band. The PRIMARY "paired x" is the pooled median of the
  per-pair base/new ratios. Per-runner medians are report-only.
- R (QL C3) is computed ONLY by car_d_compute_r.py, committed beside this text (its sha256 is
  in the sign line): R(row) = max(|p50-1|, |band_lo-1|, |band_hi-1|); R(key) = max - min of
  that count key over every runner and side of the A/A (0 = exact); a key absent from a row
  is not judged on it; a missing observation makes R undefined (= the key is dropped).
- Order (QL C5): both the A/A and the verdict run use ci_bench.abab's fixed interleave
  (pair-parity alternation: even pairs base then new, odd pairs new then base).
- Judged count keys (fixed now): stat_calls, lstat_calls, scandir_calls, realpath_calls,
  open_reads, files_written, hash_objects, spawns, lockfile_reads. hashed_bytes is reported
  only (path-length artifact). A key the A/A shows unbounded is dropped, never widened.
- Prior data (NOT used to set any bar): pre-fix serial A/A at 110464aa exact on 8 replay keys
  (runs 49138713960 / 49138786874); macOS same-SHA control 0.977 VOID (run 49134859535);
  Windows A/A paired 0.96-1.02 (run 49111489415).
- A/A failure (QL C4): an A/A that does not deploy the full oracle (66 skills, 260 files) on
  every sample, or has a missing counter, gets at most ONE harness repair, for exactly that
  failure; the repair diff may not touch timing, statistics, ordering or normalization code;
  QL signs that delta before the re-run. A second A/A failure = KILL. Missing counters are
  never zeros.

NEGATIVE CONTROL (verdict run): copy-14-plugins, a raw copy of the same 14 plugins that runs
no apm code on either side, so it is independent of BASE vs NEW. VOID if its paired p50 lies
outside 1 +- R(copy-14) from the same-OS A/A; ONE rerun with this text; a second VOID = KILL.
Its expected output is its own copied tree (equal on both sides), not the install oracle.
install-g-14-plugins is NOT a control on Windows (NEW parses the argv and reads the lockfile
in _candidate there, BASE does not): it is a product-overhead row, judged below.

ENGAGEMENT FIRST (amends 911d8621, order only): before any timing field is read, every NEW install-g-23-plugins-replay sample is checked for replay=hit, spawns=0 and requests=0 (missing = fail), and every NEW replay sample's recording-run field for 'recorded (...)'. Any failing sample = KILL under the PRIMARY block (unchanged; no rerun), and that run's timing fields are neither computed nor reported.
PRIMARY (Windows, default PARALLEL resolve; S88): install-g-23-plugins-replay, windows-2025,
PAIRS=9 x 3 runners = 27 pairs. KILL if paired x < 2, hit < 27/27, or the deployed/lockfile
oracle is unequal on any sample. Also KILL if any NEW replay sample shows spawns > 0 or
requests > 0, or a missing spawn/request observation (lesson 27). Expected ~8x (oracle 8.07x,
run 49059492199). If R(replay, Windows) >= 0.5 the run is VOID (instrument).

NO-REGRESSION (Windows, same run):
- repass (the recording run): PASS requires ALL of: paired p50 <= 1.05 (ALWAYS required, per
  v2's QL condition), AND median settle T <= 5% of base repass CPU p50, where T is read from
  each replay sample's "recording run: recorded (N paths, B bytes, T s)" field (27 values; a
  missing T is a failure, not a zero). If R(repass, Windows) > 0.05 the row is "not resolved"
  and cannot PASS: the lane verdict is KILL, not a waiver.
- install-g-14 (first install, overhead of the new parse/_candidate): paired p50 <= 1.02 if
  R(install-g-14, Windows) <= 0.02; otherwise "not resolved" = KILL.
- claude-churn hit 27/27; home-churn recorded+miss 27/27.

POSIX PARITY (car D's POSIX hit-path change is expected to be nil):
- Linux: replay hit 15/15; CPU p50 <= 1.02 if R(replay, Linux) <= 0.02, else CPU is reported
  only and the claim is hit and count parity, not CPU parity; counts new <= base + R(key) on
  every judged key the A/A bounds.
- macOS: replay hit 15/15; counts new <= base + R(key); CPU reported only.
- Serial counts are a count oracle only, never speed evidence (S88).

POPULATION CLAIM (if PASS): MEASURED = pip-installed (venv console script) apm on
windows-2025, NTFS fixed volume, the tree-10 plugin fixture, target opencode, APM home and
sources under the runner profile. ELIGIBLE BY DESIGN, NOT MEASURED: the standalone binary,
ReFS, other fixed local volumes, APM-created 0o700 homes carrying OWNER RIGHTS. Everything
else (UNC/remote/removable, cloud/offline files, non-private home) falls through to the full
path (fail-closed).

CORRECTNESS GATE (required for QL's sign, at NEW, Windows CI run ids + node ids): the car D
cells green as at 8ed4f182 (W-C1..W-C3, W1-W5 incl. the 6 OWNER RIGHTS cells, WL1/WL2, file
IDs, warned run), the DRIVE_FIXED and owner_ok mutants RED, FILE_DELETE_CHILD by construction;
plus #6092's C1 cells and #6094's dir_fd cells passing on Windows where they run.

VERDICT CUSTODY (QL C6): the raw shard artifacts of every A/A and verdict run go to QL, who
recomputes every row with car_d_compute_r.py before any PASS or FAIL counts.

KILL DATE (absolute, CET 2026-12-14; v4.2 times, PERF VP re-time, cause: PGM runner window):
- Earliest start: QL's sign of this text. Nothing runs before it (no lane data, no A/A).
- 15:00: NEW pushed and Gate B-signed (C7), correctness gate green (incl. the O1-O4 OWNER
  RIGHTS cells re-run at NEW, AUD cc'd), A/A runs done, values-only commit made and
  QL-checked. Missed = KILL by schedule.
- 17:00: verdict in, QL-recomputed. Missed = KILL by schedule.
- If QL has not signed this text by 14:00, nothing starts and this text lapses (re-sign needed).
- Queue delay, harness repair or a VOID never moves these times. No third run of anything.
- This is the final re-time: any further miss is KILL by schedule, whatever the cause.
- Runner window (verbatim): "PGM Lead (session 5fb9f9cf), 2026-12-14 11:46 CET: CI runner window CONFIRMED for car D: A/A 14:00-14:30 CET; values run starting by 14:45 CET (~30 min)."

COUPLING HOLD (QL/AUD/VP, 2026-12-14): car D's Windows records must not ship without #6181
(b') signed in the same or an earlier train: every Windows listed row is unproven, so D3 is
live there. MET: #6181 landed in T4 (main 00aef224); BASE contains it. A BASE without #6181
voids this text.
