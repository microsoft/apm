#!/bin/bash
# pyt_engine.sh <tree-dir> <venv> <pytest args...>  (runs as vscode; ENGINE driver = that venv's apm console script)
T=$1; V=$2; shift 2
cd "$T" || exit 2
APM_E2E_TESTS=1 UV_NO_CONFIG=1 PATH="$V/bin:$PATH" \
  python3 /opt/ver/safe_rm.py scoped --owner 58c22465-f9ae-4757-8da3-2d7b4611904f --dir --as-home -- \
  "$V/bin/python" -m pytest -n 0 -p no:cacheprovider -q -rA "$@" 2>&1 \
  | grep -E "^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) |passed|failed|error|AssertionError|I9|Traceback" | head -60
