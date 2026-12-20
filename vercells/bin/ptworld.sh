#!/usr/bin/env bash
# Usage: ptworld.sh <src-sha> <tests-sha> -> prints path of a non-editable dev world (as vscode)
set -euo pipefail
REPO=/root/.copilot/workspaces/microsoft/apm
W=$(sudo -u vscode /opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-pt-)
git -C $REPO archive "$1" | sudo -u vscode tar x -C "$W"
if [ "$1" != "$2" ]; then sudo -u vscode rm -rf "$W/tests"; git -C $REPO archive "$2" tests | sudo -u vscode tar x -C "$W"; fi
sudo -u vscode -H env UV_SYSTEM_CERTS=1 bash -c "cd $W && git init -q && uv sync -q --extra dev --no-editable --reinstall-package apm-cli" >&2
echo "$W"
