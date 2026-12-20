#!/bin/bash
# B2 FINAL VER sweep (CEO D10=B): ONE command, parameterised only by <sha>.   bash final.sh <sha>
# Builds <sha> + main bb21d378 once (git archive, provenance-checked); 4 parallel streams with controls main bb21d378
# and v1.0.0; prints every VERDICT and every RC FAIL row LABELLED from final-expected.tsv (never silenced); copies all
# evidence to nb-evidence/; deletes ONLY the exact paths this run created (S130).
set -u
F=$(cd "$(dirname "$0")" && pwd); SHA=${1:?usage: final.sh <sha>}
export GIT_ALTERNATE_OBJECT_DIRECTORIES=/Users/danielmeppiel/Repos/awd-cli/.git/objects
[ -f $F/runner-conf.sh ] && . $F/runner-conf.sh
SHA=$(git -C $F/wt-lawc rev-parse "$SHA^{commit}") || exit 2; S8=${SHA:0:8}; T=$(cat $F/nb-world.txt)
MAIN=bb21d3785ac4e0938401fe2765a40b63b303c308; STAMP=$(date +%H%M); LOG=$F/final-$S8-$STAMP; mkdir -p $LOG
S3="N14,N13,N11,N3G,N3GG,N3,N3B,N5,N3C${CONF_S3:+,$CONF_S3}"
S1="P7151,P7151R,N4S"
S2="CUTS,ISMOKE,N1,N2,N4${CONF_S2:+,$CONF_S2}"
S4="D9_7243,D9_7261,D9_7229,D9_7204,D9_7224,D9_7230,D9_7234,OVL,UPG,INSTR,RELOC,N4B${CONF_S4:+,$CONF_S4}"
T0=$(date +%s); echo "FINAL $SHA start $(date +%H:%M:%S) main $MAIN | s1: $S1 | s2: $S2 | s3: $S3 | s4: $S4" | tee $LOG/summary.txt
run() { local t0=$(date +%s); DISK_GATE=20 MAIN_SHA=$MAIN TAG=$1 KEEP=1 nice -n 10 ${HOST_GUARD:-$HOME/.agents/skills/regent/scripts/host_guard.sh} bash $F/nb-run.sh $SHA $2 > $LOG/$1.log 2>&1; echo "$1 exit $? wall $(( ($(date +%s)-t0)/60 )) min" >> $LOG/summary.txt; }
run s3 "$S3" & P3=$!
for i in $(seq 1 180); do grep -q "main control build\|provenance DIFFERS\|DISK" $LOG/s3.log 2>/dev/null && break; sleep 10; done
run s1 "$S1" & P1=$!; run s2 "$S2" & P2=$!; run s4 "$S4" & P4=$!
( while kill -0 $P1 2>/dev/null || kill -0 $P2 2>/dev/null || kill -0 $P3 2>/dev/null || kill -0 $P4 2>/dev/null; do echo "$(date +%H:%M) load $(sysctl -n vm.loadavg) $(df -g / | tail -1 | awk '{print $4}')GiB" >> $LOG/load.txt; sleep 60; done ) &
wait $P1 $P2 $P3 $P4
O=$F/nb-out-$S8; NO7186=$(grep -l "#7186: ABSENT" $LOG/s3.log 2>/dev/null)
for t in s1 s2 s3 s4; do for f in $O/*-$t.txt; do [ -f $f ] && cp $f $F/nb-evidence/FINAL-$S8-$(basename $f .txt)-$STAMP.txt; done; done
cat $O/*-s[1-4].txt 2>/dev/null > $LOG/all.txt
python3 - "$LOG/all.txt" "$F/final-expected.tsv" "${NO7186:+1}" "${CONF_NATIVE:-}" "$F/final-expected-conf.tsv" >> $LOG/summary.txt <<'PY'
import re, sys
rows = [l.rstrip("\n") for l in open(sys.argv[1], errors="replace") if "VERDICT" in l]
import os
exp = [l.rstrip("\n").split("\t") for f in (sys.argv[2], sys.argv[5]) if os.path.isfile(f) for l in open(f) if l.strip() and not l.startswith("#")]
no7186 = len(sys.argv) > 3 and sys.argv[3] == "1"
NATIVE = re.compile(r"^:?(N3|N3B|N3b|N5|N3C|N3c|N7c|N11|N11nn|N13|N13-upgrade|N14|N3G|OVL|UPG|INSTR|CUTS" + ("|" + sys.argv[4] if sys.argv[4] else "") + r")[-A-Za-z0-9() ]*VERDICT")
print("== VERDICTS (%d)" % len(rows))
for r in rows: print(r[:230])
print("== RC FAIL rows (label | row); [control] rows excluded" + (" | build has NO #7186: native rows EXPECTED-LIMITED" if no7186 else ""))
n_un = 0
for r in rows:
    if "FAIL" not in r or "[control" in r: continue
    lab = next((f"{e[1]} ({e[2]})" for e in exp if re.search(e[0], r.lstrip(":"))), None)
    if lab is None and no7186 and NATIVE.search(r): lab = "EXPECTED-LIMITED (no #7186 in this build)"
    if lab is None: lab = "UNTRIAGED"; n_un += 1
    print(f"{lab} | {r[:200]}")
print(f"== UNTRIAGED RC FAIL rows: {n_un}")
PY
echo "end $(date +%H:%M:%S) wall $(( ($(date +%s)-T0)/60 )) min" >> $LOG/summary.txt
bash $F/nb-run.sh --drop $SHA; [ "${KEEP_MAIN:-0}" = 1 ] || bash $F/nb-run.sh --drop $MAIN   # r0.3.6: safe_rm only
echo "cleaned (safe_rm); registered builds: $(cut -f1 $F/builds.tsv | cut -c1-8 | paste -sd, -)" >> $LOG/summary.txt; df -g / | tail -1 >> $LOG/summary.txt; cat $LOG/summary.txt
