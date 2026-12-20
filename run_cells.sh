#!/bin/bash
# run_cells.sh <sha> [--no-control] [--only CELL,CELL]   (run as root; apm itself runs as user vscode)
set -e
S=$1; shift
if [ "$S" != "v100" ]; then /opt/ver/prep.sh $S; fi
S8=${S:0:8}
mkdir -p /opt/ver/evidence
cd /tmp
VER_EVID=/opt/ver/evidence/7235 /opt/ver/hv/bin/python /opt/ver/run_cells.py $S8 "$@" 2>&1 | tee /opt/ver/evidence/run-$S8-$(date +%H%M).txt
