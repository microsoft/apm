#!/bin/bash
# usage (root): run_101.sh <apm-binary> <tag>  -- full 1.0.1 chaos delta set for one binary; prints to stdout.
F=/root/.copilot/session-state/ce938747683c429eacbb67bfdb0cf066/files/h5; BIN=$1; TAG=$2
cd /tmp; RD=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); chmod 755 $RD; echo "$RD" >> ${H1C_LEDGER:-/dev/null}; for s in chaos chaos2 canary excl bypass bypass2 own dedup; do cp $F/$s.sh $RD/r-$TAG-$s.sh; chmod 755 $RD/r-$TAG-$s.sh; done
R=$RD/r-$TAG; chmod 777 $RD; S="umask 022; export APM=$BIN TAG=$TAG;"
echo "### [$TAG] version: $(su vscode -s /bin/bash -c "$BIN --version" 2>&1 | tail -1) / $(uname -sm)"
su vscode -s /bin/bash -c "$S $R-chaos.sh > $R-h1.out 2>&1; $R-chaos2.sh > $R-h2.out 2>&1"
for n in 1 2; do echo "### [$TAG] H5 set $n"; bash $F/norm.sh $R-h$n.out; done
echo "### [$TAG] token canary"; su vscode -s /bin/bash -c "$S $R-canary.sh"
echo "### [$TAG] #7084 tighten-only"; su vscode -s /bin/bash -c "$S $R-excl.sh"
echo "### [$TAG] #7084 bypass (deny)"; su vscode -s /bin/bash -c "$S $R-bypass.sh"
echo "### [$TAG] #7084 bypass (warn) + org-exclude"; su vscode -s /bin/bash -c "$S $R-bypass2.sh"
echo "### [$TAG] over-block: org only"; su vscode -s /bin/bash -c "$S $R-own.sh"
for m in env flag; do echo "### [$TAG] over-block: child no-exclusions $m"; su vscode -s /bin/bash -c "$S SRC=child MODE=$m VARIANTS=none $R-own.sh"; done
echo "### [$TAG] #7099 strictest-wins D cells"; su vscode -s /bin/bash -c "$S $R-dedup.sh" | grep -v "A parent policy still checks"
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$RD"  # r0.3.6
