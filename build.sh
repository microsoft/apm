#!/bin/bash
# build.sh <sha>  -> /opt/ver/venv-<sha8>/bin/apm  (run as vscode)
set -e
cd /opt/ver
export UV_NO_CONFIG=1
S=$1; S8=${S:0:8}; R=$( [ "$(id -u)" = 0 ] && echo /root/.copilot/workspaces/microsoft/apm || echo /opt/ver/repo )
SRC=/opt/ver/src-$S8; V=/opt/ver/venv-$S8
[ -d $SRC ] || { echo "missing $SRC"; exit 2; }
[ -e "$V" ] && { echo "venv exists, not deleting (r0.3.6): $V"; exit 0; }
uv venv -q --python 3.12 $V
VIRTUAL_ENV=$V uv pip install -q --reinstall-package apm-cli $SRC
$V/bin/apm --version
