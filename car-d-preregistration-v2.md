# Car D re-open (Windows engagement of the #6053 local re-pass record): pre-registration v2

Status: submitted for QL's sign; unsigned. To be committed at a SHA and signed by QL BEFORE any data.
Supersedes v1 (39ca5a4e), which was KILLED on its macOS parity bar (run 49132042204).

BASE: the signed #6053 head (fold-inclusive; currently 250d8662, or its main-synced successor).
NEW: car D rebased/merged onto BASE (parked at 976d5322 today).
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
  VOID if its paired p50 is outside [0.98, 1.02]; one rerun; a second VOID = no verdict.
- macOS CPU cannot resolve +-2% even A/A: same-SHA control p50 0.977 VOID (run 49134859535).
  So macOS CPU is REPORTED ONLY, never judged.

PRIMARY (Windows, default PARALLEL resolve; S88): install-g-23-plugins-replay, windows-2025,
PAIRS=9 x 3 runners = 27 pairs. KILL if paired x < 2, hit < 27/27, or the deployed/lockfile
oracle is unequal on any sample. Expected ~8x (oracle 8.07x, run 49059492199).

NO-REGRESSION (Windows):
- repass: paired p50 <= 1.05 AND median recorded settle T <= 5% of base repass CPU p50; band
  upper > 1.10 -> "not resolved", PASS on the deterministic oracle alone.
- claude-churn hit 27/27; home-churn recorded+miss 27/27; copy-14 output equality only.

POSIX PARITY:
- Linux: replay hit 15/15, paired CPU p50 <= 1.02, install-g-14 control under the same VOID rule.
- macOS: replay hit 15/15; hit-path COUNTS (serial counts pass) new <= base on every judged key
  (exact, zero margin); CPU reported only.
- Serial-resolve counts are a count oracle only, never speed evidence (regent, S88).

NO WINDOWS CLAIM before QL signs this text. Kill date: set at signing (hour steps end in SHAs).

Required for QL's sign (correctness, not perf): the Windows cells on car D (concurrent edit
before settle, ChangeTime W-C1 + mutant, volume W-C2, cloud W-C3, DACL W1-W5 + FILE_DELETE_CHILD
and DRIVE_FIXED mutants, WL1/WL2 tick-lag cells, warned-run-never-records on a Windows console,
read-time file-ID keys) green in the Windows CI lane.
