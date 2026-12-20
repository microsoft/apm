#!/bin/bash
# build.sh <label> <base_sha> [merge_sha] [tests_sha] -> prints dir; builds venv (non-editable) + uv sync
set -e
L=$1; BASE=$2; MERGE=${3:-}; TESTS=${4:-}
R=$(cat /root/.copilot/session-state/e4110086a1b5409cb20ed38feef9530a/files/repo.txt)
df -h / | tail -1 >&2
AV=$(df -Pk / | awk 'NR==2{print int($4/1048576)}')
[ "$AV" -ge 6 ] || { echo "DISK GUARD: ${AV}G free < 6G, refusing build" >&2; exit 3; }
d=$(vernew "$L")
echo "$L=$d" >> /root/.copilot/session-state/e4110086a1b5409cb20ed38feef9530a/files/builds.txt
asver "cd $R && need=; for x in $BASE $MERGE $TESTS; do git cat-file -e \$x^{commit} 2>/dev/null || need=\"\$need \$x\"; done; if [ -n \"\$need\" ]; then git fetch -q --filter=blob:none origin \$need; fi && git worktree add -q --detach $d/t $BASE
cd $d/t
if [ -n '$MERGE' ]; then git -c user.name=ver-cloud-f -c user.email=ver-cloud-f@local merge -q --no-ff --no-edit $MERGE; fi
if [ -n '$TESTS' ]; then git checkout -q $TESTS -- tests/; fi
echo TREE \$(git rev-parse HEAD^{tree}) HEAD \$(git rev-parse HEAD) dirty-tests \$(git status --porcelain tests | wc -l)
cd $d && uv venv -q venv && uv pip install -q --python venv/bin/python ./t && cd t && uv sync -q --extra dev && ../venv/bin/apm --version | tail -1" >&2
echo "$d"
