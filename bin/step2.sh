#!/bin/bash
# step2.sh <main_sha> <head_or_resolution_sha> [R|C|both]
# R = main src + head tests/ (red-first); C = composed main + head (git merge --no-ff).
# Runs the head's changed/added test files + consumers of changed test helpers,
# -n 1, non-root, binary driver, upgrade lane on, --basetemp inside a marked dir.
set -eu
MAIN=$1; HEAD=$2; WHICH=${3:-both}
S=/root/.copilot/session-state/735183003c1c405ebb96180ba4ad160e/files
R=/tmp/cloudD-repo.bZwfMr/src
UPG=/tmp/cloudD-upgcache.ghnpWH/c
asver "cd $R && git fetch -q --filter=blob:none origin $MAIN $HEAD"
tag=$(echo "$HEAD" | cut -c1-8)
L=$(vernew "s2-$tag"); chown ver "$L"
asver "cd $R && git diff --name-only --diff-filter=AMR $MAIN $HEAD -- tests/" > "$L/changed.txt"
grep -E '(^|/)test_[^/]*\.py$' "$L/changed.txt" > "$L/run.txt" || true
# consumers: test files on the head that import a changed non-test module under tests/
for m in $(grep -vE '(^|/)test_[^/]*\.py$' "$L/changed.txt" | grep -E '\.py$' | sed 's#/#.#g; s#\.py$##; s#\.__init__$##'); do
  pkg=${m%.*}; leaf=${m##*.}
  asver "cd $R && git grep -l -E 'from $m import|import $m\b|from $pkg import .*\b$leaf\b' $HEAD -- 'tests/**/test_*.py'" | sed "s#^$HEAD:##"
done | sort -u > "$L/consumers.txt" || true
# data consumers: test files naming a changed non-.py file's basename or its fixture dir
for f in $(grep -vE '\.py$' "$L/changed.txt"); do
  case "$f" in tests/fixtures/*) key=$(echo "$f" | cut -d/ -f3);; *) key=$(echo "$f" | awk -F/ '{print $(NF-1)"/"$NF}');; esac
  case "$f" in tests/quality/*) key=$(basename "$f");; esac
  asver "cd $R && git grep -l -F '$key' $HEAD -- 'tests/**/test_*.py'" | sed "s#^$HEAD:##"
done | sort -u >> "$L/consumers.txt" || true
# extras: per-job additions (one path per line) from $EXTRAS if set
[ -n "${EXTRAS:-}" ] && [ -f "$EXTRAS" ] && cat "$EXTRAS" >> "$L/run.txt"
sort -u "$L/run.txt" "$L/consumers.txt" > "$L/files.txt"
# VER trim rule: CI-judged heavy suites are dropped unless named (EXCLUDE regex, default below)
EXCLUDE=${EXCLUDE-'test_architecture_owner_rule_mutations\.py|^tests/lifecycle/(machines|journeys)/'}
if [ -n "$EXCLUDE" ]; then grep -vE "$EXCLUDE" "$L/files.txt" > "$L/files.kept" || true; grep -E "$EXCLUDE" "$L/files.txt" > "$L/files.dropped" || true; mv "$L/files.kept" "$L/files.txt"; fi
echo "files: $(wc -l < "$L/run.txt") changed + $(wc -l < "$L/consumers.txt") consumers -> $(wc -l < "$L/files.txt") unique (list in $L)"
[ "$WHICH" = list ] && exit 0
need() { local a; a=$(df --output=avail -B1 / | tail -1); [ "$a" -ge $((5 * 1024 * 1024 * 1024)) ] || { echo "ABORT: <5G free ($a) before $1"; exit 3; }; }
run() { # $1 label $2 build dir
  local b=$2 bt; bt=$(vernew "bt-$1-$tag"); chown ver "$bt"
  asver "cd $b/t && ( APM_E2E_TESTS=1 APM_UPGRADE_LANE=1 APM_UPGRADE_CACHE=$UPG APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH=$b/venv/bin/apm uv run --extra dev pytest $(tr '\n' ' ' < "$L/files.txt") -n 1 -q -rA -p no:cacheprovider -o tmp_path_retention_policy=failed --basetemp=$bt/t > $L/$1.log 2>&1; echo $1 exit \$? ) || true"
  tail -1 "$L/$1.log"
  grep -E '^(PASSED|FAILED|ERROR|SKIPPED)' "$L/$1.log" > "$S/r7186-$tag-$1-rA.txt" || true
  verrm "$bt"
  verrm "$b" && asver "cd $R && git worktree prune"
}
if [ "$WHICH" != C ]; then need R; Rb=$($S/build.sh "s2R-$tag" "$MAIN" "" "$HEAD"); run R "$Rb"; fi
if [ "$WHICH" != R ]; then need C; Cb=$($S/build.sh "s2C-$tag" "$MAIN" "$HEAD"); run C "$Cb"; fi
echo "logs in $L"
