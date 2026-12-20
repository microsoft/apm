#!/usr/bin/env bash
# Usage: run_ugone.sh <candidate-sha> [more refs or v1.0.0 ...]   (U-GONE, #7279)
set -euo pipefail
here=/opt/vercells; RUNAS=${RUNAS:-vscode}; PY=/usr/local/python/current/bin/python3
args=()
for r in "$@"; do
  if [ "$r" = v1.0.0 ]; then args+=("v1.0.0=$here/art/v1.0.0/apm-linux-x86_64/apm"); continue; fi
  b=$($here/bin/build_candidate.sh "$r"); s=$(cat "$(dirname "$(dirname "$b")")/../.sha"); args+=("${s:0:8}=$b")
done
out=$here/results/ugone-$(date -u +%Y%m%dT%H%M%SZ)-$$; mkdir -p "$out"; chmod 777 "$out"
BD=$(sudo -u "$RUNAS" $here/bin/safe_rm.sh new --dir --prefix vercell-bundle-); echo "$BD" > "$out/bundle_dir.recorded"
trap 'sudo -u "$RUNAS" $here/bin/safe_rm.sh rm "$(cat "$out/bundle_dir.recorded")"' EXIT
hk=$(sudo -u "$RUNAS" -H $here/bin/pack_hooked.sh $here/art/v1.0.0/apm-linux-x86_64/apm "$BD/nomcp" nomcp)
sudo -u "$RUNAS" -H $PY $here/bin/second_uninstall.py "$hk" "${args[@]}" | tee "$out/ugone.txt"
echo "results: $out"
