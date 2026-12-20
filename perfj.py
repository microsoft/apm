"""Count-budget journey sequence (tests/integration/test_perf_count_budgets.py::_run_journeys) with the call-site tracer.
Run as vscode with a venv python, cwd = a src tree:  perfj.py LAB[,LAB] [rep-tag]
Dumps /opt/ver/evidence/trace/<lab>-pj-<journey><tag>.<pid> for analyze.py."""
import glob, os, shutil, sys
sys.path.insert(0, os.getcwd())
sys.path.insert(1, "/opt/ver")
from lib import World, bin_for
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline
import safe_rm
from pathlib import Path

_AUTH = {"GITHUB_APM_PAT": "ghp_" + "0" * 36, "APM_GITHUB_AUTH_FIRST": "1", "APM_PERF_COUNT_MASKS": "1"}  # lane's dummy token


def sequence(lab, tag):
    srv = safe_rm.new(safe_rm.OWNER_ID, True, prefix="ver-pjsrv-")
    try:
        with World("pj") as w:
            tree = build_tree(TREE_RECIPES["tree-10"], Path(srv) / "tree")
            with serve_offline(tree, w.root / "world") as world:
                project = w.root / "project"

                def checkout():
                    if project.exists():
                        w.rm_in(project)
                    shutil.copytree(tree.project, project)

                def run(journey, *args, env=None):
                    out = w.root / f"t-{journey}.json"
                    e = {**world.env, "APM_GITHUB_AUTH_FIRST": "0", **(env or {}),
                         "PYTHONPATH": "/opt/ver/lstat_trace", "VER_LSTAT_OUT": str(out)}
                    r = w.run(bin_for(lab), *args, cwd=project, timeout=900, env=e)
                    dest = f"/opt/ver/evidence/trace/{lab}-pj-{journey}{tag}"
                    for old in glob.glob(dest + ".*"):
                        os.unlink(old)
                    for f in glob.glob(str(out) + ".*"):
                        shutil.copy(f, dest + "." + f.rsplit(".", 1)[1])
                    print(f"{lab} {journey}{tag} rc={r.rc}", flush=True)

                world.clear_cache(); checkout()
                run("install-cold", "install")
                run("install-noop", "install")
                run("install-noop-replay", "install")
                checkout()
                run("install-warm", "install")
                run("outdated", "outdated")
                run("update", "update", "-y")
                world.clear_cache(); checkout()
                run("install-cold-auth", "install", env=_AUTH)
                checkout()
                run("install-warm-auth", "install", env=_AUTH)
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, srv)


if __name__ == "__main__":
    tag = sys.argv[2] if len(sys.argv) > 2 else ""
    for lab in sys.argv[1].split(","):
        sequence(lab, tag)
