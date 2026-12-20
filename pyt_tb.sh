#!/bin/bash
# SIGINT is reset to SIG_DFL before pytest (VER harness-validity rule): an inherited SIG_IGN would make
# every interrupt test pass vacuously.
# pyt_tb.sh <tree-dir> <apm-binary> <pytest args...> : like pyt.sh, but keeps the assertion lines (E ...) of failures.
T=$1; B=$2; shift 2
cd "$T" || exit 2
APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH="$B" PYTHONPATH="$T/src:$T" UV_NO_CONFIG=1 \
  python3 /opt/ver/safe_rm.py scoped --owner 58c22465-f9ae-4757-8da3-2d7b4611904f --dir --as-home -- \
  /opt/ver/tv/bin/python -c 'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execv(sys.executable, [sys.executable, "-m", "pytest", *sys.argv[1:]])' -p no:cacheprovider -n 1 -q -rA --tb=short "$@" 2>&1 \
  | grep -E "^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) |^E  |passed|failed|error|skipped" | cut -c1-240
