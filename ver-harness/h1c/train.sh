#!/bin/bash
# usage (root): train.sh <sha> <label> -- one build (dev extra): #7298 file at -n 1 records default + APM_AUDIT_RECORDS=1, then run_101 + canary. r0.3.6 dirs.
F=/root/.copilot/session-state/ce938747683c429eacbb67bfdb0cf066/files/h5; SRM=/tmp/h1c-safe_rm.sh; ID=${H1C_ID:-ce938747683c429eacbb67bfdb0cf066}; SHA=$1; L=$2
freeM() { df -BM --output=avail / | tail -1 | tr -dc 0-9; }; [ "$(freeM)" -lt 7066 ] && { echo "START REFUSED $(freeM)M"; exit 3; }
cd /root/.copilot/workspaces/copilot-worktrees/apm/danielmeppiel-fuzzy-pancake && git fetch -q origin $SHA 2>/dev/null
P=$($SRM new --owner $ID --dir); U=$($SRM new --owner $ID --dir); OD=$($SRM new --owner $ID --dir); for d in "$P" "$U" "$OD"; do [ -n "$d" ] && [ -d "$d" ] || exit 2; done
echo "### $SHA tree $(git rev-parse $SHA^{tree})"; chmod 755 $P; chmod 777 $OD; chown vscode:vscode $U
git archive $SHA | tar -x -C $P && chown -R vscode:vscode $P
T=tests/integration/test_audit_bin_posture_replay_lifecycle.py
su vscode -s /bin/bash -c "cd $P && export UV_CACHE_DIR=$U && uv sync -q --extra dev --no-editable --reinstall-package apm-cli && echo 'build ok' && for r in default 1; do echo \"### records=\$r\"; if [ \$r = 1 ]; then export APM_AUDIT_RECORDS=1; fi; APM_E2E_TESTS=1 APM_BINARY_PATH=$P/.venv/bin/apm uv run -q --extra dev --no-sync pytest $T -n 1 -p no:cacheprovider -q -rA; done" > $OD/py 2>&1
cp $OD/py $F/train_${L}_7298.txt
$F/run_101.sh $P/.venv/bin/apm $L > $OD/r 2>&1; cp $OD/r $F/r101_$L.txt
echo "free: $(freeM)M"; for d in "$P" "$U" "$OD"; do $SRM rm --owner $ID "$d"; done
