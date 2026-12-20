#!/bin/bash
# usage: bisect_fm.sh <sha>  -> prints "<sha8> native=<..> audit=<rc>"; builds into a mktemp venv recorded and removed.
set -u; F=$(cd "$(dirname "$0")" && pwd); export GIT_ALTERNATE_OBJECT_DIRECTORIES=/Users/danielmeppiel/Repos/awd-cli/.git/objects
SHA=$(git -C $F/wt-lawc rev-parse "$1^{commit}"); T=$(cat $F/nb-world.txt); SR=$HOME/.agents/skills/regent/scripts/safe_rm.sh; ME=e88d9fd2-a93b-46d3-8e17-48b2d1912551; B=$($SR new --owner $ME --dir)
mkdir $B/src; git -C $F/wt-lawc archive $SHA | tar -x -C $B/src; UV_NO_CONFIG=1 uv venv -q -p 3.12 $B/v; VIRTUAL_ENV=$B/v UV_NO_CONFIG=1 nice -n 10 uv pip install --offline --no-deps -q $B/src; cp $F/venv/lib/python3.12/site-packages/zz_shared.pth $B/v/lib/python3.12/site-packages/
python3 - "$B" "$T" "$B/v/bin/apm" "${SHA:0:8}" <<'PY'
import sys, os, re
from pathlib import Path
sys.path.insert(0, os.environ.get("F", "."))
D, T, RC, s8 = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
from nb_lib import World, source, pack, run, enabled
OLD = T / "rel/apm-darwin-arm64/apm"
ww0 = World(D / "prod"); b = pack(OLD, source(ww0.root, "fm"), ww0.env, False)
ww = World(D / "w"); E = ww.env; p = ww.project("proj", gate=True); typed = os.path.relpath(b, p)
run(OLD, p, E, "install", typed)
k = re.findall(r"apm approve '?([^'\s]+)", run(OLD, p, E, "approve", "--pending")[1])
for x in k: run(RC, p, E, "approve", x)
ri, oi = run(RC, p, E, "install", typed); ra, oa = run(RC, p, E, "audit", "--ci")
en = [x for x, v in enabled(p / ".claude/settings.json").items() if v]
print(f"{s8} install rc={ri} native={bool(en)} audit rc={ra} {[l.strip()[:90] for l in oa.splitlines() if 'drift detected:' in l][:1]}")
PY
$SR rm --owner $ME "$B"
