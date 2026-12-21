#!/bin/bash
# SIGINT is reset to SIG_DFL before pytest (VER harness-validity rule): an inherited SIG_IGN would make
# every interrupt test pass vacuously.
# pyt_tb.sh <tree-dir> <apm-binary> <pytest args...> : like pyt.sh, but keeps the assertion lines (E ...) of failures.
T=$1; B=$2; shift 2
cd "$T" || exit 2
# Engine pin (21 Dec #7401 artifact): instrumented/preload children use APM_TEST_VENV; default it to the venv of the
# apm under test so no child can fall back to the pytest interpreter env. A frozen binary has no venv: say so.
if [ -z "${VER_TEST_VENV:-}" ] && [ -x "$(dirname "$B")/python" ]; then VER_TEST_VENV="$(dirname "$(dirname "$B")")"; fi
[ -z "${VER_TEST_VENV:-}" ] && echo "VER-WARN frozen binary $B: engine/preload children have no matching venv (they fail closed)" >&2
[ -n "${VER_TEST_VENV:-}" ] && export APM_TEST_VENV="$VER_TEST_VENV"
APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH="$B" PYTHONPATH="$T/src:$T" UV_NO_CONFIG=1 \
  python3 /opt/ver/safe_rm.py scoped --owner 58c22465-f9ae-4757-8da3-2d7b4611904f --dir --as-home -- \
  /opt/ver/tv/bin/python -c 'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execv(sys.executable, [sys.executable, "-m", "pytest", *sys.argv[1:]])' -p no:cacheprovider -n 1 -q -rA --tb=short "$@" 2>&1 \
  | grep -E "^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) |^E  |passed|failed|error|skipped" | cut -c1-240
