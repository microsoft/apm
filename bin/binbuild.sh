#!/bin/bash
# binbuild.sh <build dir from build.sh>: PyInstaller release binary inside <dir>/t, as the
# nightly binary driver builds it; prints the binary path, version and build seconds.
set -e
D=$1; [ -d "$D/t" ] || { echo "no worktree $D/t" >&2; exit 2; }
AV=$(df -Pk / | awk 'NR==2{print int($4/1048576)}'); [ "$AV" -ge 4 ] || { echo "DISK GUARD: ${AV}G (binbuild grows ~0.5G; floor = the 4G hard stop)" >&2; exit 3; }
asver "umask 022 && cd $D/t && s=\$(date +%s) && uv sync -q --frozen --extra dev --extra build && uv run -q ./scripts/build-binary.sh > $D/binbuild.log 2>&1; rc=\$?; e=\$(date +%s); echo binbuild rc=\$rc secs=\$((e-s)); B=$D/t/dist/apm-linux-x86_64/apm; [ -x \$B ] && echo BIN=\$B && \$B --version | tail -1 && sha256sum \$B | cut -c1-64"
