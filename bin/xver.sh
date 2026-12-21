#!/bin/bash
# xver.sh <build dir (worktree t/ + venv)> <old apm> <new apm> [steps.json]: cross-version legs
# as `ver`, umask 022, binary driver; log in <build>/xver.jsonl, pytest log in <build>/xver.log.
set -e
D=$1; OLD=$2; NEW=$3; STEPS=${4:-}
H=/tmp/cloudF-harness.POhFTD/xver/test_xver_cloudf.py
install -o ver -g ver -m 644 $H $D/t/tests/lifecycle/scenarios/test_xver_cloudf.py
if [ -n "$STEPS" ]; then install -o ver -g ver -m 644 "$STEPS" $D/xver-steps.json; fi
: > $D/xver.jsonl; chown ver:ver $D/xver.jsonl
asver "umask 022 && cd $D/t && APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH=$NEW XVER_OLD=$OLD XVER_NEW=$NEW XVER_LOG=$D/xver.jsonl ${STEPS:+XVER_STEPS=$D/xver-steps.json} APM_E2E_TESTS=1 uv run -q --extra dev pytest tests/lifecycle/scenarios/test_xver_cloudf.py -n 0 -q -rA -p no:cacheprovider > $D/xver.log 2>&1; echo rc=\$?" || true
grep -E '^(PASSED|FAILED|ERROR|SKIPPED)' $D/xver.log | cut -c1-200; tail -1 $D/xver.log
