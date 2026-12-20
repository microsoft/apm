#!/bin/bash
# drop.sh <sha8> : delete /opt/ver/src-<sha8> and /opt/ver/venv-<sha8> through the safe_rm mirror (owner marker required).
set -e
S8=${1:0:8}; [ ${#S8} -eq 8 ] || { echo "usage: drop.sh <sha8>"; exit 2; }
case "$S8" in *[!0-9a-f]*) echo "bad sha8: $S8"; exit 2 ;; esac
for d in /opt/ver/src-$S8 /opt/ver/venv-$S8; do
  [ -e "$d" ] || continue
  python3 /opt/ver/safe_rm.py rm --owner "$(python3 -c 'import sys;sys.path.insert(0,"/opt/ver");import safe_rm;print(safe_rm.OWNER_ID)')" "$d" && echo "dropped $d"
done
