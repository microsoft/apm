# Car D (Windows engagement of the #6053 local re-pass record): pre-registration

Signed by QL (e648ed1e) under S91, as amended; accepted by the PERF VP. Committed at a
SHA BEFORE any number of the 15:25 pilot (perf-bench/4633751b-1797171926-5d62f9) is read.

PILOT: the 4633751b run is DEBUG-ONLY: engagement reasons only. Its CPU numbers were
NOT used to choose any bar, control or row, and no number from it is reported. If the
pilot leads to a code change, the verdict runs on that final head with this same text.

VERDICT RUN (single, no pooling): base #6053@fc7f3de2 vs the car D head; harness
perf-l3-car-d-windows-harness@9f1a80ab; windows-2025; PAIRS=9 x 3 runners = 27 pairs.

NEGATIVE CONTROL: install-g-14-plugins (instrument resolution +-2% on the p50 at 27
pairs: Windows A/A run 49111489415 paired 0.96-1.02; earlier car D runs 0.992-1.004).
VOID if its paired p50 is outside [0.98, 1.02]; ONE rerun with this same text; a second
VOID means NO verdict (investigate the instrument, never widen the band). copy-14-plugins
is an output-equality row only (its ratio swung 0.875-1.125 between identical builds).
Unarmed proof: the journey installs the 14 new plugins over the 9 pre-installed ones
(journeys.py _setup_plugins installs only plugins.pre). In the CLI,
src/apm_cli/install/local_repass_record.py:replay (L245-252) returns False before any
read-set or Windows code unless a record exists for this exact argv, and none is ever
written for it; recording (L301-304) arms only when _candidate (L211) finds EVERY
requested directory already in the user lockfile, which the 14 new plugins are not.
So read_set.start, snapshot and windows_volume are never entered on either side.

PRIMARY: install-g-23-plugins-replay. Expected ~8x (oracle 8.07x, run 49059492199).
KILL if paired x < 2, hit < 27/27, or the deployed-output oracle is unequal on any sample.

NO-REGRESSION:
- repass (the recording run): PASS needs BOTH paired p50 <= 1.05 AND the deterministic
  oracle (median recorded settle T from the trace 'recorded (N paths, B bytes, T s)'
  <= 5% of base repass CPU p50). Report the order-statistic band; if its upper bound
  > 1.10, the timing is "not resolved at 27 pairs" and PASS rests on the deterministic
  oracle alone, stated as such. No pooling.
- claude-churn: hit 27/27. home-churn: recorded+miss 27/27.

POSIX PARITY (separate run): Linux and macOS replay hit 15/15, paired p50 <= 1.02 vs
fc7f3de2, install-g-14 as negative control under the same VOID rule.

KILL DATE: 18:00 2026-12-13 (verdict in, or the lane dies).

Required for QL's sign (not part of the perf verdict): car D's Windows correctness
cells: a concurrent edit before settle never replays; a warned run never records on a
Windows console (ANSI/VT and legacy conhost); read-time stat keys with Windows file IDs;
AUD W1-W5 (home DACL, W4 cells + FILE_DELETE_CHILD mutant), W3' NTFS/ReFS on DRIVE_FIXED
(+ mutant), W-C1 ChangeTime (+ mutant), W-C2 final-path volume, W-C3 cloud files.
