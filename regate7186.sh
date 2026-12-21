#!/bin/bash
# regate7186.sh <cand-full-sha> [main-full-sha]   (VER_REPACK_BINDING=1 on the #7375 push makes the re-pack cells bind)  -- #7186 re-gate (VER/QL 21:12): re-pack cells + re-measure set vs main.
set -e
S=$1; S8=${S:0:8}; MAIN=${2:-6f0a7b476a9a04305b549735497e41c4612ef66f}; M8=${MAIN:0:8}; E=/opt/ver/evidence; TS=$(date +%H%M)
OUT=$E/regate7186-$S8-$TS.txt; export VER_LEDGER=$E/worlds-regate-$S8-$TS.log VER_CTRL_MAIN=$M8 VER_EVID=$E/7235; : > $VER_LEDGER
/opt/ver/prep.sh $MAIN | head -1 | tee $OUT; /opt/ver/prep.sh $S | head -1 | tee -a $OUT
/opt/ver/hv/bin/python -c "import sys; sys.path.insert(0, '/opt/ver'); import lib; print('preflight:', lib.SIGINT_CHILD_CHECK)" | tee -a $OUT
cd /tmp
/opt/ver/hv/bin/python /opt/ver/one.py $M8,$S8 D9-7262-res,D9-7262-journal,D9-repack-identical,D9-repack-changed 2>&1 | grep --line-buffered -v "^  " | tee -a $OUT
VER_TRACE_TAG=-rg$S8 /opt/ver/hv/bin/python /opt/ver/remeasure7186.py $M8,$S8 2>&1 | grep --line-buffered REMEASURE | tee -a $OUT
echo "ledger: $(grep -c ^created $VER_LEDGER) created, $(grep -c ^removed $VER_LEDGER) removed" | tee -a $OUT
