#!/usr/bin/env bash
# Perf bench on CI runners: agents only do I/O (seconds), runners do the work.
#
#   scripts/perf/bench_ci.sh request BASE NEW [JOURNEYS] [FIXTURES] [PAIRS] [RTT] [OS] [PROFILE] [CONTROL] [WINDOW] [INSTALL] [RELEASE]
#       -> pushes perf-bench/<new8>-<epoch>-<rand6> with bench-request.env; prints the branch.
#   scripts/perf/bench_ci.sh fetch BRANCH
#       -> waits for that branch's Perf bench run and prints its summary table.
#
# Defaults: the 4 North Star journeys on tree-10, 3 pairs per runner, RTT 30 ms,
# 3 runners (9 interleaved pairs per side), OS linux (or macos, windows), PROFILE 0
# (1 adds cProfile top lists from the new side). RTT may be a list (0,30,100).
# CONTROL names the negative-control journey (S91): its paired p50 and band are the
# instrument's resolution, and a p50 outside WINDOW (default 0.98,1.02) makes the
# run VOID. Every run also counts each side's file-system work once, untimed.
# Wall is modeled-RTT wall only.
# INSTALL is sha (BASE/NEW are commits, built from source; the default), or pypi or
# binary (BASE/NEW are release versions such as 0.40.2: the published wheel or
# release bundle, checked against the publisher's sha256). RELEASE 1 judges the
# release cells' entrypoint proof and traces the fresh journeys (#6279).
# The harness (workflow + tests/benchmarks) comes from HARNESS_REF.
# Cloud agents: use `gh workflow run perf-bench.yml --ref <harness branch> -f ...`;
# a push request from a trailer-signed commit stops at action_required.
set -euo pipefail

REPO="${PERF_BENCH_REPO:-microsoft/apm}"
HARNESS_REF="${PERF_BENCH_HARNESS_REF:-main}"
URL="https://github.com/${REPO}.git"

die() { echo "[x] $*" >&2; exit 1; }

request() {
  local base="${1:?BASE_SHA}" new="${2:?NEW_SHA}"
  local journeys="${3:-install-noop,install-locked-warm,install-warm,install-frozen-warm}"
  local fixtures="${4:-tree-10}" pairs="${5:-3}" rtt="${6:-30}" os="${7:-linux}" profile="${8:-0}"
  local control="${9:-}" window="${10:-0.98,1.02}" install="${11:-sha}" release="${12:-0}"
  if [ "$install" = sha ]; then
    [[ "$base" =~ ^[0-9a-f]{7,40}$ && "$new" =~ ^[0-9a-f]{7,40}$ ]] || die "SHAs must be hex"
  else
    [[ "$install" =~ ^(pypi|binary)$ ]] || die "INSTALL must be sha, pypi or binary"
    [[ "$base" =~ ^[0-9]+\.[0-9]+\.[0-9]+ && "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+ ]] || die "versions must be X.Y.Z"
  fi
  # A random suffix: two sessions benching one SHA in the same second must not collide.
  local rand; rand="$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
  local branch="perf-bench/${new:0:8}-$(date +%s)-${rand}"
  local tmp; tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  git -C "$tmp" init --quiet
  git -C "$tmp" fetch --quiet --depth 1 "$URL" "$HARNESS_REF"
  git -C "$tmp" checkout --quiet FETCH_HEAD
  printf 'BASE=%s\nNEW=%s\nFIXTURES=%s\nJOURNEYS=%s\nRTT=%s\nPAIRS=%s\nOS=%s\nPROFILE=%s\nCONTROL=%s\nWINDOW=%s\nINSTALL=%s\nRELEASE=%s\n' \
    "$base" "$new" "$fixtures" "$journeys" "$rtt" "$pairs" "$os" "$profile" "$control" "$window" "$install" "$release" \
    > "$tmp/bench-request.env"
  git -C "$tmp" add bench-request.env
  git -C "$tmp" -c user.name="perf-bench" -c user.email="perf-bench@users.noreply.github.com" \
    commit --quiet -m "perf-bench: ${base:0:8} -> ${new:0:8}"
  git -C "$tmp" push --quiet "$URL" "HEAD:refs/heads/$branch" 2>/dev/null || die "push failed"
  echo "$branch"
}

fetch() {
  local branch="${1:?BRANCH}" run_id="" tries=0
  while [ -z "$run_id" ]; do
    run_id="$(gh run list --repo "$REPO" --workflow perf-bench.yml --branch "$branch" \
      --limit 1 --json databaseId --jq '.[0].databaseId // empty')"
    [ -n "$run_id" ] && break
    tries=$((tries + 1)); [ "$tries" -gt 30 ] && die "no Perf bench run for $branch"
    sleep 10
  done
  echo "[i] run https://github.com/$REPO/actions/runs/$run_id" >&2
  local status=0
  gh run watch "$run_id" --repo "$REPO" --interval 30 --exit-status >/dev/null 2>&1 || status=$?
  local out; out="$(mktemp -d)"
  gh run download "$run_id" --repo "$REPO" --name perf-bench-result --dir "$out" \
    || die "no result artifact (see the run log)"
  cat "$out/summary.md"
  echo "[i] json: $out/perf-bench-result.json" >&2
  git push --quiet "$URL" --delete "$branch" 2>/dev/null || true
  if [ "$status" -ne 0 ]; then
    echo "[x] the run failed: the table above is incomplete evidence" >&2
    return "$status"
  fi
}

case "${1:-}" in
  request) shift; request "$@" ;;
  fetch) shift; fetch "$@" ;;
  *) sed -n '2,14p' "$0"; exit 2 ;;
esac
