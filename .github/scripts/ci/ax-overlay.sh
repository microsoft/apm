#!/usr/bin/env bash
# Overlay the AX harness of HARNESS onto the checked-out code ref TARGET.
# Copies only the files the AX family owns, so the code ref's own generator
# and obligation space stay as they are; appends the AX vocabulary block to
# factors.py when the code ref does not have it yet.
set -euo pipefail
harness="$1"
target="$2"
gen="tests/lifecycle/generator"
for path in "$harness/$gen"/axes*.py "$harness/$gen"/test_axes_*.py "$harness/$gen"/worlds_*.py "$harness/$gen"/test_rows_*.py; do
  name="$(basename "$path")"
  if [ -f "$harness/$gen/$name" ]; then
    cp "$harness/$gen/$name" "$target/$gen/$name"
  fi
done
if [ -d "$harness/$gen/network" ]; then
  rm -rf "$target/$gen/network"
  cp -R "$harness/$gen/network" "$target/$gen/network"
fi
for helper in tests/utils/durable_tree.py; do
  if [ ! -f "$target/$helper" ]; then
    cp "$harness/$helper" "$target/$helper"
  fi
done
if ! grep -q '^AXES_FACTORS' "$target/$gen/factors.py"; then
  sed -n '/^# --- Family AX/,$p' "$harness/$gen/factors.py" >> "$target/$gen/factors.py"
fi
echo "[+] AX harness overlaid on $(git -C "$target" rev-parse HEAD)"
