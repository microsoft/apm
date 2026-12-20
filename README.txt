B2 portable lifecycle harness (VER seat). Real CLI only, hermetic HOME/APM_HOME per world, no network in cells.
Run: REPO=<apm clone> OLD=<apm v1.0.0 binary> MAIN_SHA=<main control sha> bash run-portable.sh <sha> [CELLS]
Controls: v1.0.0 binary (OLD) and main (MAIN_SHA). Default CELLS = the PORTABLE set (see run-portable.sh).
MACOS-ONLY (not in this set): P7151 (immutable-lock FAULT/UNRESTORED legs use BSD `chflags uchg`; SIGINT timing points
calibrated on the macOS host), P7151R and N4S (v1.0.0 SIGINT timing points calibrated on the macOS host).
macOS runners: nb-run.sh <sha> [CELLS] (one build + cells), final.sh <sha> (4-stream sweep, labelled FAIL rows),
bisect_fm.sh. Every dir they create comes from the Regent safe_rm.sh helper and is removed only by it.
Env knobs: NB_SKIP_V1=1, NB_BASE_APM=<base apm> (CUTS byte-compare vs a base build), CUTS_TARGETS, N4B_DS,
N4B_SCOPES, ISMOKE_DS.
Verdict rows: "<CELL>-VERDICT <build>: PASS|FAIL ..."; rows marked [control] are red-first controls. Seam (seam/) is a
sitecustomize loaded only via PYTHONPATH; it patches no APM code (real file writes/OS faults).
Local-only overlay (never on this branch): nb_cells_conf.py, runner-conf.sh, final-expected-conf.tsv and two probes.
When present they are loaded automatically; without them the public cells run unchanged.
