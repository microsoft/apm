#!/bin/bash
# usage (root): run_rc.sh <sha> [<base-to-merge-with>] -- fresh build + provenance; run_101 + network legs; private cell legs from $F/d9 and $F/d9q when present.
F=/root/.copilot/session-state/ce938747683c429eacbb67bfdb0cf066/files/h5; SHA=$1
FREE=$(df -BG --output=avail / | tail -1 | tr -dc 0-9); [ "$FREE" -lt 6 ] && { echo "HARD STOP: only ${FREE}G free (< 6G); skipping run, tell VER"; exit 3; }
cd /root/.copilot/workspaces/copilot-worktrees/apm/danielmeppiel-fuzzy-pancake && git fetch -q origin main "$SHA" 2>/dev/null; SHA=$(git rev-parse "$SHA") || exit 1; T=${SHA:0:8}
if [ -n "$2" ]; then git fetch -q origin "$2" 2>/dev/null; BASE=$(git rev-parse "$2") || exit 1; TREE=$(git merge-tree --write-tree "$BASE" "$SHA") || { echo "MERGE CONFLICT $BASE + $SHA"; exit 4; }; echo "### merge tree $TREE = ${BASE:0:8} + ${SHA:0:8}"; SHA=$TREE; T=m${BASE:0:7}-${T:0:7}; fi
RC=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); UVC=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); OD=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); printf "%s\n" "$RC" "$UVC" "$OD" >> ${H1C_LEDGER:-/dev/null}; chmod 755 $RC; chmod 777 $OD; chown vscode:vscode $UVC
git archive $SHA | tar -x -C $RC && chown -R vscode:vscode $RC
su vscode -s /bin/bash -c "cd $RC && UV_CACHE_DIR=$UVC uv sync -q --no-editable --reinstall-package apm-cli && .venv/bin/apm --version" || exit 1
P=$(ls -d $RC/.venv/lib/python*/site-packages/apm_cli); echo "### provenance $SHA: diff src vs site-packages:"; diff -rq $RC/src/apm_cli $P -x __pycache__ | grep -v "^Only in $P" ; echo "(end diff)"
$F/run_101.sh $RC/.venv/bin/apm $T > $OD/r101-$T.out 2>&1; cp $OD/r101-$T.out $F/r101_$T.txt  # never hand vscode children an fd on the session-files fs
cp $F/net7192.sh /tmp/h1c-net.sh; cp $F/proxy502.py /tmp/h1c-proxy502.py; chmod 755 /tmp/h1c-net.sh; chmod 644 /tmp/h1c-proxy502.py
su vscode -s /bin/bash -c "umask 022; APM=$RC/.venv/bin/apm TAG=$T /tmp/h1c-net.sh > $OD/net-$T.out 2>&1"; cp $OD/net-$T.out $F/net7192_$T.txt
cp $F/t2.sh /tmp/h1c-t2.sh; cp $F/proxysel.py /tmp/h1c-proxysel.py; chmod 755 /tmp/h1c-t2.sh; chmod 644 /tmp/h1c-proxysel.py
su vscode -s /bin/bash -c "umask 022; APM=$RC/.venv/bin/apm TAG=$T /tmp/h1c-t2.sh > $OD/t2-$T.out 2>&1"; cp $OD/t2-$T.out $F/t2_$T.txt
mkdir -p /tmp/h1c-d9 /tmp/h1c-d9q; cp -r $F/d9/. /tmp/h1c-d9/; cp -r $F/d9q/. /tmp/h1c-d9q/; chmod -R a+rX /tmp/h1c-d9q; chmod -R a+rX /tmp/h1c-d9
su vscode -s /bin/bash -c "umask 022; APM=$RC/.venv/bin/apm TAG=$T timeout 600 /tmp/h1c-d9/d9.sh > $OD/d9-$T.out 2>&1"; cp $OD/d9-$T.out $F/d9_$T.txt; su vscode -s /bin/bash -c "umask 022; APM=$RC/.venv/bin/apm TAG=$T timeout 300 /tmp/h1c-d9/d7253.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 300 /tmp/h1c-d9/d7264.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 600 /tmp/h1c-d9/dssh.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 900 /tmp/h1c-d9/dssh2.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 600 /tmp/h1c-d9/dextra.sh >> $OD/d9-$T.out 2>&1; SKIP_P1=1 APM=$RC/.venv/bin/apm TAG=$T timeout 900 /tmp/h1c-d9/dql2.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 900 /tmp/h1c-d9q/dql3.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 1200 /tmp/h1c-d9q/dql4.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 600 /tmp/h1c-d9q/dg3.sh >> $OD/d9-$T.out 2>&1; APM=$RC/.venv/bin/apm TAG=$T timeout 600 /tmp/h1c-d9q/dprobe.sh >> $OD/d9-$T.out 2>&1"; cp $OD/d9-$T.out $F/d9_$T.txt; grep VERDICT $OD/d9-$T.out
for d in "$RC" "$UVC" "$OD"; do /tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$d"; done  # r0.3.6
echo "### done $SHA"
