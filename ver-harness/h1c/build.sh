#!/bin/bash
# usage (root): build.sh <sha|tree> -> prints "<dir> <uvcache>" ; both safe_rm-owned (r0.3.6); caller deletes via safe_rm rm
SRM=/tmp/h1c-safe_rm.sh; ID=${H1C_ID:-ce938747683c429eacbb67bfdb0cf066}
freeM() { df -BM --output=avail / | tail -1 | tr -dc 0-9; }; [ "$(freeM)" -lt 6758 ] && { echo "START REFUSED $(freeM)M" >&2; exit 3; }
cd /root/.copilot/workspaces/copilot-worktrees/apm/danielmeppiel-fuzzy-pancake && git fetch -q origin $1 2>/dev/null
P=$($SRM new --owner $ID --dir); U=$($SRM new --owner $ID --dir); echo "$P" >> ${H1C_LEDGER:-/tmp/h1c-ledger}; echo "$U" >> ${H1C_LEDGER:-/tmp/h1c-ledger}; chmod 755 $P; chown vscode:vscode $U
git archive $1 | tar -x -C $P && chown -R vscode:vscode $P && su vscode -s /bin/bash -c "cd $P && UV_CACHE_DIR=$U uv sync -q --no-editable --reinstall-package apm-cli" >&2 || { echo "BUILD FAILED" >&2; for d in "$P" "$U"; do $SRM rm --owner $ID "$d"; done; exit 1; }
echo "$P $U"
