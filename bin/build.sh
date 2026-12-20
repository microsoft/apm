#!/bin/bash
# build.sh <label> <base_sha> [merge_sha] [tests_sha] -> prints dir; builds venv (non-editable) + uv sync
set -e
L=$1; BASE=$2; MERGE=${3:-}; TESTS=${4:-}
R=/tmp/cloudD-repo.bZwfMr/src
df -h / | tail -1 >&2
d=$(vernew "$L")
echo "$L=$d" >> /root/.copilot/session-state/735183003c1c405ebb96180ba4ad160e/files/builds.txt
asver "cd $R && git fetch -q --filter=blob:none origin $BASE $MERGE $TESTS && git worktree add -q --detach $d/t $BASE
cd $d/t
if [ -n '$MERGE' ]; then git -c user.name=ver-cloud-d -c user.email=ver-cloud-d@local merge -q --no-ff --no-edit $MERGE; fi
if [ -n '$TESTS' ]; then git checkout -q $TESTS -- tests/; fi
echo TREE \$(git rev-parse HEAD^{tree}) HEAD \$(git rev-parse HEAD) dirty-tests \$(git status --porcelain tests | wc -l)
cd $d && uv venv -q venv && uv pip install -q --python venv/bin/python ./t && cd t && uv sync -q --extra dev && ../venv/bin/apm --version | tail -1" >&2
echo "$d"
