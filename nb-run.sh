#!/bin/bash
# usage: nb-run.sh <HEAD_SHA> [CELLS]      |  nb-run.sh --drop <SHA>  (delete that registered build via safe_rm)
# Regent r0.3.6: every dir this runner creates comes from `safe_rm.sh new` (owner marker) and is deleted only by
# `safe_rm.sh rm`. Builds are registered in $F/builds.tsv (key <TAB> path) for reuse.
set -e; F=/Users/danielmeppiel/.copilot/session-state/e88d9fd2-a93b-46d3-8e17-48b2d1912551/files
SR=$HOME/.agents/skills/regent/scripts/safe_rm.sh; ME=e88d9fd2-a93b-46d3-8e17-48b2d1912551; REG=$F/builds.tsv; touch $REG
[ -f $F/runner-conf.sh ] && . $F/runner-conf.sh
export GIT_ALTERNATE_OBJECT_DIRECTORIES=/Users/danielmeppiel/Repos/awd-cli/.git/objects
T=$(cat $F/nb-world.txt); [ -x $T/rel/apm-darwin-arm64/apm ] || { echo "no v1.0.0 binary; rebuild world"; exit 2; }
bpath() { awk -F'\t' -v k="$1" '$1==k{p=$2} END{print p}' $REG; }
unreg() { awk -F'\t' -v k="$1" '$1!=k' $REG > $REG.tmp && mv $REG.tmp $REG; }
drop() { local d; d=$(bpath "$1"); if [ -n "$d" ] && [ -e "$d" ]; then $SR rm --owner $ME "$d" && echo "dropped build $1 $d"; fi; unreg "$1"; }
build() {  # $1 = full sha; prints the build dir (src/ + v/), reusing a registered one whose install == its archive
  local sha=$1 d; d=$(bpath "$sha")
  if [ -n "$d" ] && [ -x "$d/v/bin/apm" ] && diff -r -x __pycache__ "$d/src/src/apm_cli" "$d/v/lib/python3.12/site-packages/apm_cli" >/dev/null 2>&1; then echo "$d"; return 0; fi
  [ -n "$d" ] && drop "$sha" >&2
  d=$($SR new --owner $ME --dir) && [ -n "$d" ] || { echo "safe_rm new failed" >&2; return 5; }; printf '%s\t%s\n' "$sha" "$d" >> $REG
  mkdir "$d/src"; git -C $F/wt-lawc archive $sha | tar -x -C "$d/src"
  UV_NO_CONFIG=1 uv venv -q -p 3.12 "$d/v" >&2; VIRTUAL_ENV="$d/v" UV_NO_CONFIG=1 nice -n 10 uv pip install --offline --no-deps -q "$d/src" >&2
  cp $F/venv/lib/python3.12/site-packages/zz_shared.pth "$d/v/lib/python3.12/site-packages/"
  diff -r -x __pycache__ "$d/src/src/apm_cli" "$d/v/lib/python3.12/site-packages/apm_cli" >/dev/null || { echo "provenance DIFFERS $sha" >&2; return 3; }
  echo "$d"; }
if [ "${1:-}" = "--drop" ]; then drop "$(git -C $F/wt-lawc rev-parse "$2^{commit}")"; exit 0; fi
if [ "${1:-}" = "--build" ]; then build "$(git -C $F/wt-lawc rev-parse "$2^{commit}")"; exit $?; fi
SHA=$1; CELLS=${2:-N14,D9_7243,D9_7229,N11,N13,N3G,N3,N3B,N5,N3C,N1,N2,N4,N4B,D9_7204,D9_7224,D9_7230,D9_7234,P7151${CONF_CELLS_MAC:+,$CONF_CELLS_MAC}}
FREE=$(df -g / | awk 'NR==2{print $4}'); G=${DISK_GATE:-25}; [ "$FREE" -ge $G ] || { echo "DISK GATE: ${FREE} GiB free < $G; not starting"; exit 4; }
git -C $F/wt-lawc cat-file -e "$SHA^{commit}" 2>/dev/null || git -C $F/wt-lawc fetch -q https://github.com/microsoft/apm.git "$SHA" 2>/dev/null || git -C $F/wt-lawc fetch -q https://github.com/microsoft/apm.git main
SHA=$(git -C $F/wt-lawc rev-parse "$SHA^{commit}"); S8=${SHA:0:8}; O=$F/nb-out-$S8; mkdir -p $O; TAG=${TAG:-all}
echo "HEAD $SHA"; uname -sm; uptime; df -h / | tail -1
B=$(build $SHA) || exit 3; V=$B/v; SP=$V/lib/python3.12/site-packages/apm_cli
echo "provenance: installed apm_cli IDENTICAL to git archive $SHA (build $B)"
if grep -n "def declared_route_targets\|def admit_declared_bundle" $SP/install/bundle_route.py $SP/install/bundle_admission.py 2>/dev/null && [ -f $SP/install/bundle_supersede.py ]; then echo "#7186: PRESENT"; else echo "#7186: ABSENT -> baseline-only cells (N3/N6/N7 as 1.0.0 behaviour); N8 waits for #7186's land head"; [ -z "${2:-}" ] && CELLS=N3,N3B,N3C,N9,N10; fi
env -u PYTHONPATH $V/bin/apm --version
MB=""
if echo ",$CELLS," | grep -qE ",(N(1[1234]|3G)|D9_[0-9]+|P7151|P7151R|N4S|RELOC|ISMOKE|OVL|CUTS|INSTR|UPG|N3GG|CODEXH|APALL|B5H${CONF_MAIN_RE:+|$CONF_MAIN_RE}),"; then MS=${MAIN_SHA:-e670c195}; MS=$(git -C $F/wt-lawc rev-parse "$MS^{commit}")
  MB=$(build $MS) || exit 3; echo "main control build $MS (provenance IDENTICAL, build $MB)"; export NB_MAIN_APM=$MB/v/bin/apm; fi
RUNW=$($SR new --owner $ME --dir); [ -n "$RUNW" ] || exit 5; cd "$RUNW"; OC=$O/cells-$TAG.txt
PPID_=""; type conf_probe_start >/dev/null 2>&1 && conf_probe_start
NBC=$(echo $CELLS | tr , "\n" | grep -v -E "${CONF_PROBE_RE:-^$}" | paste -sd, - || true)
if [ -n "$NBC" ]; then nice -n 10 python3 $F/nb_cells.py "$RUNW" $T/rel/apm-darwin-arm64/apm $V/bin/apm $NBC > $OC 2>&1 || echo "driver rc=$?"; else : > $OC; fi
echo "cells done $(date +%H:%M:%S)"
if [ -n "$PPID_" ]; then type conf_probe_finish >/dev/null 2>&1 && conf_probe_finish; fi
echo "cells=$CELLS out=$OC"; (grep -c . $OC || true); grep -n "BAD:\|PARTIAL\|converged=False\|UNAPPROVED BYTES LIVE=True\|HUNG\|FAIL" $OC | head -20 || true
cp $OC $F/nb-evidence/cells-$S8-$TAG-$(date +%H%M).txt || true
cd $F; find "$RUNW" -flags +uchg -exec chflags nouchg {} + 2>/dev/null || true; $SR rm --owner $ME "$RUNW"
[ "${KEEP:-0}" = 1 ] || { drop $SHA; [ -n "${MS:-}" ] && drop $MS; }
echo "cleaned; registered builds: $(cut -f1 $REG | cut -c1-8 | paste -sd, -)"; df -g / | tail -1
