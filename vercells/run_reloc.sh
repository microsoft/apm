#!/usr/bin/env bash
# Usage: run_reloc.sh <candidate-sha> [control-sha | v1.0.0]   (#7267/#7268 legs: D9-7267, PARITY, CONTROLS)
# Packs B2's "hooked" bundle and a hooks-only variant with the v1.0.0 control
# binary into one recorded mktemp dir, runs reloc_cells.py as a non-root user, and
# deletes only that recorded dir. Output: /opt/vercells/results/reloc-<stamp>/
set -euo pipefail
here=/opt/vercells; cand=${1:?sha}; ctl=${2:-origin/main}; RUNAS=${RUNAS:-vscode}; PY=/usr/local/python/current/bin/python3
cb=$($here/bin/build_candidate.sh "$cand"); cs=$(cat "$(dirname "$(dirname "$cb")")/../.sha")
if [ "$ctl" = v1.0.0 ]; then mb=$here/art/v1.0.0/apm-linux-x86_64/apm; ms=v1.0.0; else
  mb=$($here/bin/build_candidate.sh "$ctl"); ms=$(cat "$(dirname "$(dirname "$mb")")/../.sha"); fi
out=$here/results/reloc-$(date -u +%Y%m%dT%H%M%SZ)-$$; mkdir -p "$out"; chmod 777 "$out"
BD=$(sudo -u "$RUNAS" $here/bin/safe_rm.sh new --dir --prefix vercell-bundle-); echo "$BD" > "$out/bundle_dir.recorded"
trap 'sudo -u "$RUNAS" $here/bin/safe_rm.sh rm "$(cat "$out/bundle_dir.recorded")"' EXIT
v1=$here/art/v1.0.0/apm-linux-x86_64/apm
b2=$(sudo -u "$RUNAS" -H $here/bin/pack_hooked.sh "$v1" "$BD")
hk=$(sudo -u "$RUNAS" -H $here/bin/pack_hooked.sh "$v1" "$BD/nomcp" nomcp)
sudo -u "$RUNAS" -H $PY $here/bin/reloc_cells.py "$out" "$b2" "$hk" "pr-${cs:0:8}=$cb" "ctl-${ms:0:8}=$mb"
echo "results: $out"
