#!/bin/bash
# parity7186.sh <composed-full-sha> [main-control-full-sha]  -- #7186 EXIT GATE native-vs-loose parity matrix (VER 23:46).
# Non-root (S138). Builds both (prep.sh), runs the matrix with the main control as the pre-existing reference.
set -e
S=$1; S8=${S:0:8}; M=${2:-6f0a7b476a9a04305b549735497e41c4612ef66f}; M8=${M:0:8}; E=/opt/ver/evidence; TS=$(date +%H%M)
[ "$(id -u)" != 0 ] || { echo "S138: run as the test user"; exit 2; }
OUT=$E/parity7186-$S8-vs-$M8-$TS.tsv; export VER_LEDGER=$E/worlds-parity7186-$S8-$TS.log; : > $VER_LEDGER
/opt/ver/prep.sh $M | head -1; /opt/ver/prep.sh $S | head -1
/opt/ver/hv/bin/python -c "import sys; sys.path.insert(0, '/opt/ver'); import lib; print('preflight:', lib.SIGINT_CHILD_CHECK)"
cd /tmp; T0=$(date +%s)
/opt/ver/hv/bin/python /opt/ver/parity7186.py $S8,$M8 > $OUT
echo "$(grep "^#" $OUT | tr "\n" " ")  ledger: $(grep -c ^created $VER_LEDGER)/$(grep -c ^removed $VER_LEDGER)  wall: $(( $(date +%s) - T0 ))s  tsv: $OUT"
awk -F'\t' 'NR>1 && $9 ~ /^FAIL / {print "FAIL | "$1" | "$2" | "$3" | "$4" | rc="$5" main="$10" | "substr($9,6,180)}' $OUT
# VER 16:3x gate row family: harness user-root variables outside HOME, -g, policy-ON, scored == main (rc + tree)
RV=$E/rootvars7186-$S8-vs-$M8-$TS.tsv
/opt/ver/hv/bin/python /opt/ver/rootvars7186.py $E/rootvars7186-$S8-$TS.json /opt/ver/venv-$S8/bin/apm /opt/ver/venv-$M8/bin/apm > $RV
tail -1 $RV; awk -F'\t' '$7 ~ /^FAIL/ {print "ROOTVAR FAIL | "$2" | "$3" | "$4" | "$5" "$6" | "$9}' $RV
