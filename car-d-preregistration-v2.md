# Car D re-open (Windows engagement of the #6053 local re-pass record): pre-registration v2

Status: submitted for QL's sign; unsigned. To be committed at a SHA and signed by QL BEFORE any data.
Supersedes v1 (39ca5a4e), which was KILLED on its macOS parity bar (run 49132042204).

AUTHORITY (re-opening a killed lane):
- PERF VP ruling, 2026-12-13 ~17:30 CET, in the KILL message: "For next train: re-open car D
  with a FRESH pre-registration on a fold-inclusive base (the signed #6053 head)."
- REGENT condition (relayed by the VP, ~17:35 CET): "The macOS 'deterministic hit-path syscall
  count' bar must first be PROVEN deterministic by a same-SHA A/A on that exact row (replay,
  macOS, counts pass). If the A/A shows any jitter, the bar becomes the A/A margin. QL signs
  the pre-registration before any data, and no Windows claim is made until then."
- PERF VP ruling, ~18:20 CET: "RULING: (a). It's an instrument fix" (the replay setup waits
  past RACY_GRAIN before the recording run), with "a fresh serial A/A, both OSes, to show all
  10 keys exact."

v1's KILL CAUSE AND WHY IT WAS THE INSTRUMENT:
- The bar that fired: v1 POSIX parity, macOS, row install-g-23-plugins-replay, paired CPU p50
  <= 1.02. Observed 1.147, band [1.026, 1.421] (n=15), with the install-g-14 control valid at
  0.994 (run 49132042204). Both sides hit 15/15; the hit-path code is unchanged on POSIX.
- Instrument evidence, same SHA on both sides:
  (1) The macOS replay row moved 8-15% between byte-identical hit paths: 1.084 (110464aa vs
      fc7f3de2, run 49130850974).
  (2) Pre-(a), the hit path's WORK was not fixed. Serial-count A/A at 110464aa: replay
      hash_objects 8..137, open_reads 12..270, scandir 2..64 across runners; 4/10 keys exact.
      The cause is the racy rule: files written within RACY_GRAIN before the record's issue
      are re-hashed or re-listed on every hit, and how many fall in that window depends on the
      setup-to-recording gap per runner. Measured worst case: about 36 ms of a 0.18 s hit.
      That is the variable work behind the CPU row that failed.
  (3) The macOS same-SHA control VOIDed at 0.977 (run 49134859535): macOS CPU cannot resolve
      +-2%.
- The harness changes since v1 are INSTRUMENT REPAIRS ONLY, each proven on a same-SHA A/A
  (below), and none changes a bar's direction, a journey, or the product code under test.

BASE: #6053@250d866206de2b4d7ef62e253affebd8b4f308fb (the signed head, composed in Train 2).
NEW: car D merged onto that BASE: fba4fdb00ad70c89f6bd0b1e46e5a086ee396ad5 (benched once).
If either head moves before the request: recompose NEW onto the new BASE, report the delta
(own-src patch-id), and take a DELTA SIGN from QL before running (A6).
HARNESS: perf-bench-s91-oracles@6adb07df (65d95622): (a) the replay journeys (replay,
-claude-churn, -home-churn) wait 2.5 s untimed after the setup's last write before the recording
run, in the counts pass AND the timed pairs (no-wait mutant RED); serial resolve on the untimed
counts pass only (--serial-resolve); both sides count at one absolute work path.

INSTRUMENT PROOF (instrument data, not lane data; done before this text):
- Same-SHA serial A/A at #6053@110464aa on harness 6adb07df: Linux run 49138713960, macOS run
  49138786874. Replay row: every count key EXACT within and across all 3 runners on both OSes
  (stat, lstat, scandir, realpath, open_reads, files_written, hash_objects, spawns); counted
  replay hit 6/6 per OS. hashed_bytes is excluded: it measures path lengths (base and new are
  separate checkouts; replay splits by a constant 1330 bytes), not work.
- JUDGED COUNT KEYS: stat_calls, lstat_calls, scandir_calls, realpath_calls, open_reads,
  files_written, hash_objects, spawns, and lockfile_reads where present. Bar: new <= base on
  every judged key, EXACT (zero margin, from the A/A). hashed_bytes reported only.
- Context (pre-(a), run set of 2026-12-13): serial replay counts were 4/10 exact (macOS
  hash_objects 8..137); install-g-14 9/10 exact (hashed_bytes split of 6475 bytes).

NEGATIVE CONTROL / RESOLUTION (S91):
- Windows: install-g-14-plugins (unarmed: local_repass_record.replay returns False without a
  record for the argv; recording arms only when _candidate finds every requested dir locked).
  VOID if its paired p50 is outside [0.98, 1.02]; ONE rerun with this text; a second VOID =
  KILL by schedule; no third run.
- macOS CPU cannot resolve +-2% even A/A: same-SHA control p50 0.977 VOID (run 49134859535).
  So macOS CPU is REPORTED ONLY, never judged.

PRIMARY (Windows, default PARALLEL resolve; S88): install-g-23-plugins-replay, windows-2025,
PAIRS=9 x 3 runners = 27 pairs. KILL if paired x < 2, hit < 27/27, or the deployed/lockfile
oracle is unequal on any sample. Expected ~8x (oracle 8.07x, run 49059492199).

NO-REGRESSION (Windows):
- repass: PASS requires ALL of: paired p50 <= 1.05, AND median recorded settle T <= 5% of base
  repass CPU p50. A band upper bound > 1.10 is a LABEL ("not resolved at 27 pairs") only; it
  never turns a p50 > 1.05 into a PASS.
- claude-churn hit 27/27; home-churn recorded+miss 27/27; copy-14 output equality only.

POSIX PARITY:
- Linux: replay hit 15/15, paired CPU p50 <= 1.02, install-g-14 control under the same VOID rule.
- macOS: replay hit 15/15; hit-path COUNTS (serial counts pass) new <= base on every judged key
  (exact, zero margin); CPU reported only.
- Serial-resolve counts are a count oracle only, never speed evidence (regent, S88).

NO WINDOWS CLAIM before QL signs this text.
KILL DATE: 20:30 CET 2026-12-13. Hour steps, each ending in a SHA or a run id:
- 19:30: Windows CI cells evidence (item below) GREEN, plus QL's sign. Without the sign by then:
  KILL by schedule.
- 20:30: verdict in (Windows primary plus POSIX parity). No verdict by then: KILL by schedule.

Required for QL's sign (correctness, not perf), with Windows CI run ids and node ids: the Windows cells on car D (concurrent edit
before settle, ChangeTime W-C1 + mutant, volume W-C2, cloud W-C3, DACL W1-W5 + FILE_DELETE_CHILD
and DRIVE_FIXED mutants, WL1/WL2 tick-lag cells, warned-run-never-records on a Windows console,
read-time file-ID keys) green in the Windows CI lane.
