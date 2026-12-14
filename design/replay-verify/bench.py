import json, os, subprocess, sys, time, statistics
W = "/tmp/rv/w2"
env = json.load(open(f"{W}/env.json"))
env["APM_INSTALL_FAST_PATH"] = "verdict"
sides = {"base": (f"{W}/runs/tree-50/project", "/tmp/rv/venv-base/bin/apm"),
         "proto": (f"{W}/runs/tree-50/project-proto", "/tmp/rv/venv-proto/bin/apm")}
homes = {"base": env["APM_HOME"], "proto": env["APM_HOME"] + "-proto"}
def run(side):
    cwd, apm = sides[side]
    env["APM_HOME"] = homes[side]
    t = time.perf_counter()
    r = subprocess.run([apm, "install"], cwd=cwd, env=env, capture_output=True, text=True)
    return time.perf_counter() - t, [l[len("[i] verdict record: "):] for l in r.stderr.splitlines() if l.startswith("[i] verdict record")]
for side in sides:
    for i in range(6):
        dt, tr = run(side)
        print("converge", side, f"{dt:.3f}", tr, flush=True)
        if "hit" in tr and (side == "base" or any("hashed=0" in x for x in tr)):
            break
N = int(sys.argv[1]) if len(sys.argv) > 1 else 15
res = {s: [] for s in sides}
for i in range(N):
    for side in sides:
        dt, tr = run(side)
        assert "hit" in tr and (side == "base" or "stat trusted=1951 hashed=0" in tr), (side, tr)
        res[side].append(dt)
for s, v in res.items():
    v.sort()
    print(s, "n", len(v), "p50", f"{statistics.median(v):.3f}", "p10", f"{v[len(v)//10]:.3f}", "p90", f"{v[int(len(v)*0.9)]:.3f}", "min", f"{v[0]:.3f}")
json.dump(res, open("/tmp/rv/bench.json", "w"))
