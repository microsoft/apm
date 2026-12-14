import os, sys, time, subprocess
from pathlib import Path
sys.path.insert(0, os.getcwd())
from tests.benchmarks import journeys as j
apm = [sys.argv[1]]
work = Path(sys.argv[2]); work.mkdir(parents=True, exist_ok=True)
fixture = j.prepare_fixture("tree-50", work / "fixtures")
with j.open_world(fixture, work / "worlds" / "tree-50") as world:
    ctx = j.Context(fixture, world, apm, work / "runs" / "tree-50")
    ctx.installed()
    root = ctx.roots()[0]
    env = dict(ctx.child_env(), APM_INSTALL_FAST_PATH="verdict")
    for i in range(int(sys.argv[3]) if len(sys.argv) > 3 else 5):
        t = time.perf_counter()
        r = subprocess.run([*apm, "install"], cwd=root, env=env, capture_output=True, text=True)
        print(f"run {i}: {time.perf_counter()-t:.3f}s rc={r.returncode}", [l for l in r.stderr.splitlines() if "verdict" in l or "fast path" in l][:5])
    if os.environ.get("HOLD"):
        import json; print(json.dumps({k: v for k, v in env.items()}), file=open(work/"env.json","w"))
