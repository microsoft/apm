#!/bin/bash
# usage (root): pyt2.sh <src-sha> <tests-sha> <label> <test-path> [pytest args...]; overlays tests/ from <tests-sha> (same sha = no overlay effect);
#   ENGINE=1 -> no APM_BINARY_PATH/APM_E2E_TESTS (engine driver). One build; watchdog 6.3G; r0.3.6: dirs via safe_rm new/rm only.
SRC=$1; TF=$2; L=$3; TEST=$4; shift 4; EXTRA="$(printf "%q " "$@")"
SRM=/tmp/h1c-safe_rm.sh; ID=${H1C_ID:-ce938747683c429eacbb67bfdb0cf066}
freeM() { df -BM --output=avail / | tail -1 | tr -dc 0-9; }
[ "$(freeM)" -lt 6758 ] && { echo "START REFUSED $(freeM)M"; exit 3; }
cd /root/.copilot/workspaces/copilot-worktrees/apm/danielmeppiel-fuzzy-pancake && git fetch -q origin $SRC $TF 2>/dev/null
P=$($SRM new --owner $ID --dir); UVC=$($SRM new --owner $ID --dir); OD=$($SRM new --owner $ID --dir); chmod 755 $P; chmod 777 $OD; chown vscode:vscode $UVC
git archive $SRC | tar -x -C $P && if [ "$TF" != "$SRC" ]; then mv $P/tests $OD/tests.src-$L && git archive $TF tests | tar -x -C $P; fi
for o in $OVERLAY; do git show "$o" > "$P/${o#*:}" || { echo "OVERLAY FAILED $o"; exit 4; }; done  # OVERLAY="sha:path ..." single-file overlays
chown -R vscode:vscode $P
( while [ -d $P ]; do [ "$(freeM)" -lt 6451 ] && { echo "WATCHDOG $(freeM)M" > $OD/wd; for p in $(pgrep -u vscode -f "$P"); do kill $p; done; break; }; sleep 5; done ) >/dev/null 2>&1 &
if [ -n "$ENGINE" ]; then RUNENV="unset APM_BINARY_PATH APM_E2E_TESTS"; else RUNENV="export APM_E2E_TESTS=1 APM_BINARY_PATH=$P/.venv/bin/apm"; fi
su vscode -s /bin/bash -c "cd $P && export UV_CACHE_DIR=$UVC && $RUNENV && uv sync -q --extra dev --no-editable --reinstall-package apm-cli && echo 'build ok' && uv run -q --extra dev --no-sync pytest $TEST $EXTRA -p no:cacheprovider -q -rA" > $OD/out 2>&1
echo "free during: $(freeM)M" >> $OD/out; cat $OD/wd 2>/dev/null >> $OD/out
cp $OD/out "${OUTF:?OUTF=<session files path> required}"
for d in "$P" "$UVC" "$OD"; do $SRM rm --owner $ID "$d"; done
