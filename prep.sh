#!/bin/bash
# prep.sh <full-sha> : export source + build venv (run as root)
set -e
S=$1; S8=${S:0:8}; R=$( [ "$(id -u)" = 0 ] && echo /root/.copilot/workspaces/microsoft/apm || echo /opt/ver/repo )  # S138: non-root uses the vscode mirror
d=/opt/ver/src-$S8
if [ ! -x /opt/ver/venv-$S8/bin/apm ]; then
  cd $R; git cat-file -e $S^{commit} 2>/dev/null || git fetch -q origin $S
  [ -e "$d" ] && { echo "src exists, not deleting (r0.3.6): $d"; exit 3; }; mkdir -p $d; git archive $S | tar -x -C $d; [ "$(id -u)" = 0 ] && chown -R vscode $d
  cd /tmp; if [ "$(id -u)" = 0 ]; then su vscode -c "/opt/ver/build.sh $S8" >/dev/null; else /opt/ver/build.sh $S8 >/dev/null; fi
  python3 -c "import sys;sys.path.insert(0,'/opt/ver');import safe_rm as s;[open(d+'/'+s.MARK,'w').write(s.OWNER_ID+'\\n') for d in sys.argv[1:]]" $d /opt/ver/venv-$S8
fi
SP=$(ls -d /opt/ver/venv-$S8/lib/python3.12/site-packages/apm_cli)
echo "$S8 built: $(/opt/ver/venv-$S8/bin/apm --version | tail -1)"
for p in _refuse_unproven_cleanup _split_link_target _singular_resolved "a FIFO is a finding, never a hang" discard_staging_leftovers; do
  printf '  %-36s %s\n' "$p" "$(grep -rl -- "$p" $SP | sed "s|$SP/||" | head -1)"; done
