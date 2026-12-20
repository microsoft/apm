#!/bin/bash
# ONE-COMMAND final sweep (root): [MERGEBASE=<base>] [CTLDIR=..] [CTLONLY=1] run_final.sh <sha> [main-control-sha] -> h5/final_<sha8>/
# 1) run_rc.sh: fresh build + provenance, then the public policy/network legs and the private cell legs (if present).
# 2) red-first controls on main and the v1.0.0 release binary. 3) SUMMARY with expected-red labels (private file).
# Private cell payloads (d9/, d9q/, expected_red.txt) are NOT in this branch; they live in the seat session files/.
F=/root/.copilot/session-state/ce938747683c429eacbb67bfdb0cf066/files/h5; SHA=${1:?sha}; MAIN=${2:-bb21d378}
freeM() { df -BM --output=avail / | tail -1 | tr -dc 0-9; }
# start guard (VER): no run below 6.6G free (VER 16:50Z). Watchdog: abort + S130 cleanup below 6.3G.
[ "$(freeM)" -lt 6758 ] && { echo "START REFUSED: $(freeM)M free (< 6.6G)"; exit 3; }
export H1C_LEDGER=/tmp/h1c-ledger; : > $H1C_LEDGER; chmod 666 $H1C_LEDGER
s130() { while read -r d; do [ -e "$d" ] && /tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$d"; done < $H1C_LEDGER; : > $H1C_LEDGER; }  # r0.3.6: ledger paths only, each via safe_rm
if [ -z "$H1C_INNER" ]; then
  H1C_INNER=1 setsid "$0" "$@" & inner=$!
  while kill -0 $inner 2>/dev/null; do
    if [ "$(freeM)" -lt 6451 ]; then echo "WATCHDOG ABORT: $(freeM)M free (< 6.3G) at $(date -u +%H:%MZ)" | tee -a /tmp/h1c-watchdog.log
      kill -TERM -- -$inner 2>/dev/null; for p in $(pgrep -u vscode -f "/tmp/h1c-"); do kill -TERM $p 2>/dev/null; done; sleep 3; s130; exit 5; fi
    sleep 5; done; wait $inner; rc=$?; s130; exit $rc
fi
cd /root/.copilot/workspaces/copilot-worktrees/apm/danielmeppiel-fuzzy-pancake && git fetch -q origin main "$SHA" "$MAIN" 2>/dev/null; SHA=$(git rev-parse "$SHA") || exit 1; MAIN=$(git rev-parse "$MAIN") || exit 1
T=${SHA:0:8}; M=${MAIN:0:8}; O=$F/final_$T; mkdir -p $O; t0=$(date +%s)
echo "### final sweep $SHA (control main $M, v1.0.0) start $(date -u +%H:%MZ)${CTLONLY:+ [controls re-run only]}" | tee $O/SUMMARY.txt
# MERGEBASE=<sha>: gate the merge tree <MERGEBASE> + <sha> (run_rc merge mode); outputs are tagged m<base7>-<sha7>
RT=$T; [ -n "$MERGEBASE" ] && RT=m$(git rev-parse "$MERGEBASE" | cut -c1-7)-${SHA:0:7}
[ -z "$CTLONLY" ] && $F/run_rc.sh $SHA $MERGEBASE > $O/run_rc.log 2>&1; for x in r101 net7192 t2 d9; do cp $F/${x}_$RT.txt $O/${x}_$T.txt 2>/dev/null; done
# controls (recorded paths only)
# reuse a recorded main build when CTLDIR is given (e.g. CTLDIR=/tmp/h1c-m for bb21d378); else build /tmp/h1c-fctl
OD=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); chmod 777 $OD; echo "$OD" >> $H1C_LEDGER
CTL=$CTLDIR
if [ -z "$CTLDIR" ]; then CTL=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); UVC=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); printf "%s\n" "$CTL" "$UVC" >> $H1C_LEDGER; chmod 755 $CTL; chown vscode:vscode $UVC; git archive $MAIN | tar -x -C $CTL && chown -R vscode:vscode $CTL
su vscode -s /bin/bash -c "cd $CTL && UV_CACHE_DIR=$UVC uv sync -q --no-editable --reinstall-package apm-cli" >/dev/null 2>&1; fi
mkdir -p /tmp/h1c-d9 /tmp/h1c-d9q; cp -r $F/d9/. /tmp/h1c-d9/; cp -r $F/d9q/. /tmp/h1c-d9q/; chmod -R a+rX /tmp/h1c-d9q; chmod -R a+rX /tmp/h1c-d9
# outputs go to /tmp first: the session-files fs rejects writes from the vscode-owned children (EPERM), which broke repo setup
for b in "$CTL/.venv/bin/apm:main-$M" "/tmp/h1c-rel/apm-linux-x86_64/apm:v1.0.0"; do : > $OD/ctl-${b#*:}.out; chmod 666 $OD/ctl-${b#*:}.out
  for s in d9 d7253 d7264 dssh dssh2 dextra dql2; do su vscode -s /bin/bash -c "umask 022; SKIP_P1=1 APM=${b%%:*} TAG=${b#*:} timeout 900 /tmp/h1c-d9/$s.sh >> $OD/ctl-${b#*:}.out 2>&1"; done
  for s in dql3 dql4 dg3 dprobe dcase; do su vscode -s /bin/bash -c "umask 022; APM=${b%%:*} TAG=${b#*:} timeout 1200 /tmp/h1c-d9q/$s.sh >> $OD/ctl-${b#*:}.out 2>&1"; done
  cp $OD/ctl-${b#*:}.out $O/ctl_${b#*:}.txt; done
# summary
v() { grep -oE "VERDICT [^:]+: (PASS|FAIL|INFO[a-z-]*)" $1 | sed 's/VERDICT //' | awk -F': ' '{c[$1]++; print $1"#"c[$1]"|"$2}' | sort; }
echo "cell | $T | main-$M | v1.0.0" >> $O/SUMMARY.txt
label() { while IFS= read -r line; do c=${line%% | *}; l=""; while IFS='|' read -r pat txt; do [[ "$c" =~ $pat ]] && { l=" [$txt]"; break; }; done < $F/expected_red.txt
  cand=$(echo "$line" | awk -F' [|] ' '{print $2}'); [ "$cand" = FAIL ] && echo "$line$l" || echo "$line"; done; }
join -t'|' -a1 -e - -o 0,1.2,2.2 <(v $O/d9_$T.txt) <(v $O/ctl_main-$M.txt) | join -t'|' -a1 -e - -o 0,1.2,1.3,2.2 - <(v $O/ctl_v1.0.0.txt) | sed 's/#1|/|/; s/|/ | /g' | label >> $O/SUMMARY.txt
# capitalized-host legs (binding, VER 19:50Z): candidate transcript must be byte-equal to the main control's
ex() { awk -v c="$1" 'index($0," "c" :: transcript"){p=1;next} /^== |VERDICT/{p=0} p' "$2"; }
for c in CASE-ghes-dep CASE-generic-8443 CASE-ado-server-9443 CASE-ghes-policy-ref CASE-ipv6-policy-ref; do
  a=$(ex $c $O/d9_$T.txt | sha256sum | cut -c1-16); b=$(ex $c $O/ctl_main-$M.txt | sha256sum | cut -c1-16)
  a2=$(ex $c $O/d9_$T.txt | grep -v policy_v1/ | sha256sum | cut -c1-16); b2=$(ex $c $O/ctl_main-$M.txt | grep -v policy_v1/ | sha256sum | cut -c1-16)
  r=FAIL; [ "$a" = "$b" ] && r=PASS; [ $r = FAIL ] && [ "$a2" = "$b2" ] && r="FAIL-policy-cache-key-only"
  echo "$c (vs main-$M) | $r | cand=$a main=$b" >> $O/SUMMARY.txt; done
echo "UNEXPECTED FAILs on candidate: $(grep -E '^[^|]+ \| FAIL \|' $O/SUMMARY.txt | grep -vc 'expected-red')" >> $O/SUMMARY.txt
n() { sed -E "s/\[$2\]/[T]/g; s/(in|after) [0-9.]+s/\1 Xs/g; s/wall=[0-9.]+s( OVER-BUDGET-25s)?/wall=Xs\1/; s#/tmp/h1c-[A-Za-z0-9_-]+#T#g; s/canary length [0-9]+/canary length N/; s/files=[0-9]+/files=N/; s/h1c-noorg-[a-z0-9]+/ORG/g; s/fetched [0-9]+s ago/fetched Ns ago/" $1; }
echo "canary non-zero lines: $(grep 'hits=' $O/r101_$T.txt | grep -vc 'hits=0 prefix20-hits=0')" >> $O/SUMMARY.txt
echo "provenance: $(grep -A2 '### provenance' $O/run_rc.log | tr '\n' ' ')" >> $O/SUMMARY.txt
s130; echo "### done $(date -u +%H:%MZ), wall $(( ($(date +%s)-t0)/60 )) min, disk $(df -h --output=avail / | tail -1)" >> $O/SUMMARY.txt; cat $O/SUMMARY.txt
