#!/bin/bash
# prun.sh <label> <build> <outlog> <pytest args...> : non-root, binary driver, marked basetemp, removed after
set -u; n=$1; b=$2; o=$3; shift 3
bt=$(vernew "bt-$n"); chown ver "$bt"
asver "cd $b/t && ( APM_E2E_TESTS=1 APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH=$b/venv/bin/apm uv run --extra dev pytest $* -n 1 -q -rA -p no:cacheprovider -o tmp_path_retention_policy=failed --basetemp=$bt/t > $o 2>&1; echo $n exit \$? ) || true" 2>&1 | grep -v UV_NATIVE
tail -1 "$o"
verrm "$bt" >/dev/null
