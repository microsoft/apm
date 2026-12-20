#!/bin/bash
# cloudd-run-b2.sh <candidate sha> [CELLS] -- run B2's portable harness as the non-root user `ver`.
# MAIN_SHA defaults to live main; override with MAIN_SHA=<sha>.
set -eu
SHA=$1; CELLS=${2:-}
INSTALL=${CLOUDD_B2H:-/tmp/cloudD-b2h-install.7eYVv7}
OLD=${CLOUDD_OLD:-/tmp/cloudD-v100.c4DqAr/venv/bin/apm}
REPO=/tmp/cloudD-repo.bZwfMr/src
MAIN_SHA=${MAIN_SHA:-$(gh api repos/microsoft/apm/commits/main --jq .sha)}
df -h / | tail -1 >&2
asver "cd $REPO && for s in $SHA $MAIN_SHA; do git rev-parse -q --verify \$s^{commit} >/dev/null || git fetch -q --filter=blob:none origin \$s; done && cd $INSTALL/b2h && TAG=${TAG:-p} PY=python3.12 SAFE_RM=/usr/local/bin/cloudd-safe_rm.sh B2_OWNER=99c53f2c-e814-4ee6-b741-47510d84208c REPO=$REPO OLD=$OLD MAIN_SHA=$MAIN_SHA CLOUDD_LEDGER=${CLOUDD_LEDGER:-} bash run-portable.sh $SHA $CELLS"
