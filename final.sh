#!/bin/bash
# final.sh <sha> [main-sha]  -- complete sweep (main control default bb21d378) (run as root; apm runs as user vscode). Sequential; nothing in parallel.
#   1) build <sha> (non-editable venv, provenance grep)
#   2) every cell: v1.0.0 control + main bb21d378 control (both cached after first run) + <sha>
#   3) L2/F1c vs v1.0.0; #7230/#7234/#7270-others vs main; U0-U5 across 5 upgrade shapes
#   4) #7186 count rows: opencode + claude, g-14 + g-23, median of 3, main vs <sha>
#   5) S130: world ledger created == removed
set -e
S=$1; [ -n "$S" ] || { echo "usage: final.sh <full-sha>"; exit 2; }
S8=${S:0:8}; TS=$(date +%H%M); E=/opt/ver/evidence
MAIN=${2:-bb21d3785ac4e0938401fe2765a40b63b303c308}; M8=${MAIN:0:8}; export VER_CTRL_MAIN=$M8
OUT=$E/final-$S8-$TS.txt
export VER_LEDGER=$E/worlds-final-$S8-$TS.log; : > $VER_LEDGER
/opt/ver/prep.sh $MAIN | tee $OUT
/opt/ver/prep.sh $S | tee -a $OUT
echo "controls: v1.0.0 + main $M8; candidate $S8" | tee -a $OUT
# Harness validity (VER, B2/Cloud D): a driver started with & from a non-interactive shell inherits SIGINT ignored,
# and bash cannot reset a signal ignored on entry. lib.py restores SIG_DFL in Python and aborts unless a child
# (spawned the way World.run spawns apm) shows the SIGINT bit clear. Preflight it here and record the hex.
echo "preflight: shell SigIgn=$(awk '/SigIgn/{print $2}' /proc/$$/status)" | tee -a $OUT
/opt/ver/hv/bin/python -c "
import sys, subprocess; sys.path.insert(0, '/opt/ver'); import lib
o = subprocess.run(['grep', 'SigIgn', '/proc/self/status'], user='vscode', group='vscode', extra_groups=[], start_new_session=True, capture_output=True, text=True).stdout.split()[1]
print('preflight: apm-child SigIgn=' + o + (' SIGINT-IGNORED' if int(o, 16) & 2 else ' SIGINT-default'))
sys.exit(3 if int(o, 16) & 2 else 0)" | tee -a $OUT || { echo "ABORT: children would ignore SIGINT; timed-SIGINT cells would pass vacuously" | tee -a $OUT; exit 3; }
cd /tmp
T0=$(date +%s)
VER_EVID=$E/7235 /opt/ver/hv/bin/python /opt/ver/run_cells.py $S8 --no-control --main-control 2>&1 | grep --line-buffered -v "^  " | tee -a $OUT
for tgt in opencode claude; do
  /opt/ver/hv/bin/python /opt/ver/count7186.py $M8,$S8 3 $tgt 2>&1 | grep --line-buffered -E "^COUNT|^DELTA" | cut -c1-220 | tee -a $OUT
done
echo "S130 ledger: $(grep -c ^created $VER_LEDGER) created, $(grep -c ^removed $VER_LEDGER) removed, $(grep -c ^LEFT $VER_LEDGER) left" | tee -a $OUT
echo "wall: $(( $(date +%s) - T0 ))s  evidence: $OUT" | tee -a $OUT
python3 /opt/ver/judge.py $OUT $S 2>&1 | tee -a $OUT || true
