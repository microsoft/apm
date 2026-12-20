#!/usr/bin/env bash
# Usage: build_candidate.sh <git-ref-or-sha>  -> prints path to apm binary
set -euo pipefail
REPO=${REPO:-/root/.copilot/workspaces/microsoft/apm}
ref=$1
git -C "$REPO" fetch -q origin "$ref" 2>/dev/null || true
sha=$(git -C "$REPO" rev-parse "$ref^{commit}" 2>/dev/null || git -C "$REPO" rev-parse "FETCH_HEAD^{commit}")
out=/opt/vercells/art/$sha
if [ -x "$out/venv/bin/apm" ]; then echo "$out/venv/bin/apm"; exit 0; fi
[ -e "$out" ] && mv "$out" "$out.stale.$$"   # never delete under /opt (r0.3.6); set an incomplete build aside
mkdir -p "$out"; src=$(/opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-src-)
git -C "$REPO" archive "$sha" | tar x -C "$src"
( cd "$out" && uv venv -q -p 3.12 venv && VIRTUAL_ENV=$out/venv uv pip install -q --reinstall-package apm-cli "$src" ) >&2
/opt/vercells/bin/safe_rm.sh rm "$src"
chmod -R a+rX "$out"
echo "$sha" > "$out/.sha"; chmod a+r "$out/.sha"; echo "$out/venv/bin/apm"
