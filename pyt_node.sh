#!/bin/bash
# pyt_node.sh <tree-dir> <apm-binary> <tag> <pytest args...> : binary driver, non-root, --basetemp in an owner-marked dir
# under /opt/ver (S141), SIGINT reset to SIG_DFL; full log kept at /opt/ver/evidence/node-<tag>.log; prints a summary.
T=$1; B=$2; TAG=$3; shift 3
cd "$T" || exit 2
umask ${VER_UMASK:-022}  # S138 parity: the root driver ran with 022; the test user logs in with 002 (group-writable worlds)
BT=$(python3 -c "import sys; sys.path.insert(0, '/opt/ver'); import safe_rm, tempfile, os
d = tempfile.mkdtemp(prefix='ver-bt-', dir=os.environ.get('VER_BT_PARENT', '/tmp')); open(os.path.join(d, safe_rm.MARK), 'w').write(safe_rm.OWNER_ID + '\n'); print(d)")
LOG=/opt/ver/evidence/node-$TAG.log
# Engine pin (21 Dec #7401 artifact): instrumented/preload children use APM_TEST_VENV; default it to the venv of the
# apm under test so no child can fall back to the pytest interpreter env. A frozen binary has no venv: say so.
if [ -z "${VER_TEST_VENV:-}" ] && [ -x "$(dirname "$B")/python" ]; then VER_TEST_VENV="$(dirname "$(dirname "$B")")"; fi
[ -z "${VER_TEST_VENV:-}" ] && echo "VER-WARN frozen binary $B: engine/preload children have no matching venv (they fail closed)" >&2
# VER_TEST_VENV pins the ENGINE driver (APM_TEST_VENV). Without it, instrumented children fall back to the pytest
# interpreter env apm (/opt/ver/tv, stale apm_cli) -- the #7401 harness artifact, 21 Dec. VER_PYPLUG=1 logs every apm child.
[ -n "$VER_TEST_VENV" ] && export APM_TEST_VENV="$VER_TEST_VENV"
PLUG=(); PPX=""; [ -n "$VER_PYPLUG" ] && { PLUG=(-p childlog); PPX=":/opt/ver/pyplug"; export VER_CHILDLOG=/opt/ver/evidence/childlog-$TAG.jsonl; rm -f "$VER_CHILDLOG"; }
echo "VER-ENV APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH=$B APM_TEST_VENV=${APM_TEST_VENV:-<unset>} PYTHONPATH=$T/src:$T$PPX umask=$(umask)" > $LOG
APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH="$B" PYTHONPATH="$T/src:$T$PPX" UV_NO_CONFIG=1 \
  python3 /opt/ver/safe_rm.py scoped --owner 58c22465-f9ae-4757-8da3-2d7b4611904f --dir --as-home -- \
  /opt/ver/tv/bin/python -c 'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execv(sys.executable, [sys.executable, "-m", "pytest", *sys.argv[1:]])' \
  -p no:cacheprovider "${PLUG[@]}" -n 0 -q -rA --tb=short --basetemp="$BT/bt" "$@" >> $LOG 2>&1
RC=$?
python3 /opt/ver/safe_rm.py rm --owner 58c22465-f9ae-4757-8da3-2d7b4611904f "$BT"
echo "rc=$RC $(grep -E '^[0-9]+ (passed|failed)|passed|failed|skipped|error' $LOG | tail -1)"
grep -E "^VER-(ENV|CHILD)" $LOG | cut -c1-400
grep -m3 -E '^E  |LawC|Falsifying|exited [0-9]+, model expects' $LOG | cut -c1-240
