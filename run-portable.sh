#!/bin/bash
# B2 PORTABLE harness runner (Linux/macOS). No network access needed beyond what your own seat already has.
# usage: REPO=<local microsoft/apm clone> OLD=<apm v1.0.0 binary for this OS> MAIN_SHA=<control sha> \
#        bash run-portable.sh <sha> [CELLS]
# Builds <sha> and MAIN_SHA from `git archive` into a mktemp dir (provenance-checked: installed apm_cli == archive),
# runs the cells (local-only probes in parallel, if runner-conf.sh is present), writes out-<sha8>-<tag>.txt next to this script, then deletes
# ONLY the mktemp dir it created (S130). Needs python3.12 + pip (deps from your index), git.
# Regent r0.3.6: the run dir comes from `safe_rm.sh new` and is removed only by `safe_rm.sh rm` (SAFE_RM, B2_OWNER).
set -u
SR=${SAFE_RM:-$HOME/.agents/skills/regent/scripts/safe_rm.sh}; OWNER=${B2_OWNER:-e88d9fd2-a93b-46d3-8e17-48b2d1912551}
H=$(cd "$(dirname "$0")" && pwd); [ -f "$H/runner-conf.sh" ] && . "$H/runner-conf.sh"; SHA=$(git -C "$REPO" rev-parse "$1^{commit}") || exit 2; MS=$(git -C "$REPO" rev-parse "$MAIN_SHA^{commit}") || exit 2
PORTABLE="N14,D9_7243,D9_7261,D9_7229,N11,N13,N3G,N3,N3B,N5,N3C,OVL,UPG,INSTR,RELOC,N4B,ISMOKE,N1,N2,N4,D9_7204,D9_7224,D9_7230,D9_7234,CUTS,N3GG${CONF_PORTABLE:+,$CONF_PORTABLE}"
CELLS=${2:-$PORTABLE}; TAG=${TAG:-p}; W=$("$SR" new --owner "$OWNER" --dir) || exit 2
build() { local s=$1 d=$W/b-${1:0:8}; mkdir -p $d/src; git -C "$REPO" archive $s | tar -x -C $d/src
  ${PY:-python3.12} -m venv $d/v && $d/v/bin/pip install -q $d/src || { echo "build failed $s"; exit 3; }
  diff -r -x __pycache__ $d/src/src/apm_cli $(ls -d $d/v/lib/python3*/site-packages/apm_cli) >/dev/null && echo "provenance IDENTICAL $s" || { echo "provenance DIFFERS $s"; exit 3; }; }
build $SHA; build $MS; RC=$W/b-${SHA:0:8}/v/bin/apm; export NB_MAIN_APM=$W/b-${MS:0:8}/v/bin/apm
OUT=$H/out-${SHA:0:8}-$TAG; mkdir -p $OUT; echo "HEAD $SHA main $MS cells $CELLS start $(date +%H:%M:%S)" | tee $OUT/run.log
( type conf_probes_portable >/dev/null 2>&1 && conf_probes_portable ) & PP=$!
NBC=$(echo $CELLS | tr , "\n" | grep -v -E "${CONF_PROBE_RE:-^$}" | paste -sd, - || true)
mkdir $W/run; (cd $W/run && nice -n 10 python3 $H/nb_cells.py $W/run "$OLD" $RC $NBC) > $OUT/cells.txt 2>&1 || echo "driver rc=$?" >> $OUT/run.log
wait $PP; echo "end $(date +%H:%M:%S)" >> $OUT/run.log
grep -h VERDICT $OUT/cells.txt $OUT/conf-*.txt 2>/dev/null | cut -c1-220 > $OUT/verdicts.txt; grep -c . $OUT/verdicts.txt
find "$W" -flags +uchg -exec chflags nouchg {} + 2>/dev/null || true; "$SR" rm --owner "$OWNER" "$W" && echo "cleaned $W"
