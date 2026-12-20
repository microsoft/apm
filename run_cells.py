"""run_cells.py <label> [--no-control] [--only A,B]  -> one line per cell, v1.0.0 control vs candidate."""
import json, sys, time, traceback
sys.path.insert(0, "/opt/ver")
import cells
from lib import bin_for, sig_stats, SIG_STATS

cand = sys.argv[1]
nocontrol = "--no-control" in sys.argv
only = None
if "--only" in sys.argv:
    only = set(sys.argv[sys.argv.index("--only") + 1].split(","))
ORDER = ["D9-7211", "D9-7220", "D9-7244", "D9-7223", "D9-7223w", "D9-7223g", "D9-7223gf", "D9-7223p", "D9-APMHOME", "D9-APMHOME-guard", "D9-7235", "D9-7235d", "D9-7262-res", "D9-7262-journal", "D9-7262-res-freshpack", "D9-7262-journal-freshpack", "D9-7262-own", "D9-7262-g", "D9-7270-render", "D9-7270-upgrade", "D9-7270-deny", "7249-loop", "7249-loopc", "P-plain", "P-alias", "P-int", "P-lockfail", "P-repeat", "A1", "A2", "A2c", "A3", "A4", "A5", "A6-mcp-drift", "A6-wording", "D9-repack-identical", "D9-repack-changed", "L1", "F1", "F1-hint"]
cache_p = "/opt/ver/evidence/v100-control.json"
try:
    cache = json.load(open(cache_p))
except Exception:
    cache = {}
mcache_p = f"/opt/ver/evidence/main-{cells.CTRL_MAIN}-control.json"
try:
    mcache = json.load(open(mcache_p))
except Exception:
    mcache = {}
with_main = "--main-control" in sys.argv


def run(cell, lab):
    import os
    os.environ["VER_CELL"] = cell
    SIG_STATS.pop(cell, None)
    t = time.time()
    try:
        ok, rc, fact = cells.CELLS[cell](bin_for(lab))
    except Exception as e:
        traceback.print_exc()
        ok, rc, fact = None, "-", f"HARNESS-ERROR {e!r}"
    sent, landed = sig_stats(cell)
    if sent:
        fact = f"[SIGINT landed {landed}/{sent}] " + fact
        if not landed:
            ok, fact = None, "INVALID (0 SIGINT landed) " + fact
    return {"ok": ok, "rc": str(rc), "fact": fact, "secs": round(time.time() - t)}


def tag(r, d9):
    if r["ok"] is None:
        return "INVALID" if r["fact"].startswith("INVALID") else "ERR"
    return "GREEN" if r["ok"] else "RED"


for cell in ORDER:
    if only and cell not in only:
        continue
    if nocontrol and cell in cache:
        v = cache[cell]
    else:
        v = cache[cell] = run(cell, "v100")
        json.dump(cache, open(cache_p, "w"), indent=1)
    mtxt = ""
    if with_main:
        if cell not in mcache:
            mcache[cell] = run(cell, cells.CTRL_MAIN)
            json.dump(mcache, open(mcache_p, "w"), indent=1)
        m = mcache[cell]
        mtxt = f" main={tag(m, 0)}(rc {m['rc']})"
    c = run(cell, cand)
    flag = "" if c["ok"] else ("  <<INFO" if cell in getattr(cells, "INFO_CELLS", ()) else "  <<FAIL")
    if c["ok"] is None and c["fact"].startswith("INVALID"):
        flag = "  <<FAIL(INVALID)"
    print(f"{cell:8} v1.0.0={tag(v, 0)}(rc {v['rc']}){mtxt} {cand}={tag(c, 0)}(rc {c['rc']}) [{c['secs']}s]{flag} cand: {c['fact']} || v1.0.0: {v['fact'][:200]}", flush=True)

for k, f in cells.CROSS.items():
    if only and k not in only:
        continue
    __import__("os").environ["VER_CELL"] = k
    t = time.time()
    ok, rc, fact = f(cand)
    print(f"{k:8} {cand} vs v1.0.0={'GREEN' if ok else 'RED'}(rc {rc}) [{round(time.time()-t)}s] {fact}", flush=True)

for k, f in cells.CROSS_MAIN.items():
    if only and not any(c.startswith(k) for c in only):
        continue
    __import__("os").environ["VER_CELL"] = "CROSS_MAIN-" + k
    for cell, (ok, fact) in f(cand).items():
        print(f"{cell:8} {cand} vs main {cells.CTRL_MAIN}={'GREEN' if ok else 'RED'} {fact}", flush=True)

if not only or only & {"U0", "U1", "U1b", "U2", "U3", "U4", "U5"}:
    agg = {}
    for shape in cells.SHAPES:
        __import__("os").environ["VER_CELL"] = "U-" + shape
        t = time.time()
        try:
            res = cells.upgrade(shape, cand)
        except Exception as e:
            traceback.print_exc()
            res = {k: (None, f"HARNESS-ERROR {e!r}") for k in ("U0", "U1", "U1b", "U2", "U3", "U4", "U5")}
        for k, (ok, f) in res.items():
            agg.setdefault(k, []).append((shape, ok, f))
    for k in ("U0", "U1", "U1b", "U2", "U3", "U4", "U5"):
        rows = agg.get(k, [])
        verdict = "GREEN" if all(ok for s, ok, f in rows if s != "legacy042-var") else "RED"
        print(f"{k:8} {cand} vs v1.0.0={verdict} " + " | ".join(f"{s}:{'ok' if ok else 'FAIL'} {f}" for s, ok, f in rows), flush=True)
