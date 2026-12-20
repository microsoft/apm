"""install-cold call-site trace: the count-budget leg (tree-10 behind serve_offline, empty cache, fresh checkout,
`apm install`, APM_GITHUB_AUTH_FIRST=0) with the os.stat/os.lstat tracer. Run with a venv python, cwd = a src tree:
  cd /opt/ver/src-<cand> && /opt/ver/venv-<cand>/bin/python /opt/ver/cold7186.py CTRL,CAND"""
import glob, os, shutil, subprocess, sys
sys.path.insert(0, os.getcwd())
sys.path.insert(1, "/opt/ver")
from lib import World, bin_for
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline


def traced(lab):
    import safe_rm
    from pathlib import Path
    # The served repos live OUTSIDE the world: World.run chowns the world to vscode, and the
    # root-run git-http-backend then refuses them (dubious ownership) with HTTP 500.
    srv = safe_rm.new(safe_rm.OWNER_ID, True, prefix="ver-coldsrv-")
    try:
        return _traced(lab, Path(srv))
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, srv)


def _traced(lab, srv):
    with World("cold") as w:
        tree = build_tree(TREE_RECIPES["tree-10"], srv / "tree")
        with serve_offline(tree, w.root / "world") as world:
            world.clear_cache()
            project = w.root / "project"
            shutil.copytree(tree.project, project)
            out = w.root / "trace.json"
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0", "PYTHONPATH": "/opt/ver/lstat_trace", "VER_LSTAT_OUT": str(out)}
            r = w.run(bin_for(lab), "install", cwd=project, timeout=900, env=env)
            assert r.rc == 0, r.out[-800:]
            files = glob.glob(str(out) + ".*")
            assert files, "tracer wrote nothing"
            dest = f"/opt/ver/evidence/trace/{lab}-cold{os.environ.get('VER_TRACE_TAG', '')}"
            for old in glob.glob(dest + ".*"):
                os.unlink(old)
            for f in files:
                shutil.copy(f, dest + "." + f.rsplit(".", 1)[1])
            return dest


if __name__ == "__main__":
    labs = sys.argv[1].split(",")
    d = [traced(lab) for lab in labs]
    print("######## install-cold (tree-10, offline mirror)", flush=True)
    subprocess.run([sys.executable, "/opt/ver/lstat_trace/analyze.py", d[0] + ".*", d[1] + ".*", labs[0], labs[1]])
