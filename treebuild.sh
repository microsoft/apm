#!/bin/bash
# treebuild.sh <name> <commit> [bash-edit-cmd]  -> /opt/ver/tt-<name> (tree, owner-marked) + /opt/ver/tt-<name>/.vv (non-editable venv)
# Run as root; the edit command runs with cwd = the tree. Delete with: python3 /opt/ver/safe_rm.py rm --owner <id> /opt/ver/tt-<name>
set -e
N=$1; S=$2; EDIT=${3:-}; R=$( [ "$(id -u)" = 0 ] && echo /root/.copilot/workspaces/microsoft/apm || echo /opt/ver/repo ); D=/opt/ver/tt-$N
case "$N" in *[!A-Za-z0-9_-]*|"") echo "bad name"; exit 2 ;; esac
[ -e "$D" ] && { echo "exists, not deleting (r0.3.6): $D"; exit 3; }
mkdir -p $D; git -C $R archive $S | tar -x -C $D
python3 -c "import sys;sys.path.insert(0,'/opt/ver');import safe_rm as s;open('$D/'+s.MARK,'w').write(s.OWNER_ID+'\n')"
[ -n "$EDIT" ] && (cd $D && bash -c "$EDIT")
[ "$(id -u)" = 0 ] && chown -R vscode:vscode $D
cd /tmp; B="UV_NO_CONFIG=1 uv venv -q --python 3.12 $D/.vv && VIRTUAL_ENV=$D/.vv UV_NO_CONFIG=1 uv pip install -q $D"
if [ "$(id -u)" = 0 ]; then su vscode -c "$B" >/dev/null; else bash -c "$B" >/dev/null; fi
echo "$N built from ${S:0:8}${EDIT:+ (+edit)}: $($D/.vv/bin/apm --version | tail -1)"
