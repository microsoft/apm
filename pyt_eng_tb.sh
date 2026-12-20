#!/bin/bash
# pyt_eng_tb.sh <tree-dir> <venv> <pytest args...> : ENGINE driver (APM_TEST_VENV=<venv>, sitecustomize seams load),
# SIGINT reset to SIG_DFL before pytest (VER harness-validity rule), keeps failure assertion lines.
T=$1; V=$2; shift 2
cd "$T" || exit 2
APM_TEST_VENV="$V" APM_BINARY_PATH="$V/bin/apm" APM_E2E_TESTS=1 PYTHONPATH="$T/src:$T" UV_NO_CONFIG=1 \
  python3 /opt/ver/safe_rm.py scoped --owner 58c22465-f9ae-4757-8da3-2d7b4611904f --dir --as-home -- \
  /opt/ver/tv/bin/python -c 'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execv(sys.executable, [sys.executable, "-m", "pytest", *sys.argv[1:]])' \
  -p no:cacheprovider -n 1 -q -rA --tb=short "$@" 2>&1 \
  | grep -E "^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) |^E  |passed|failed|error|skipped" | cut -c1-240
