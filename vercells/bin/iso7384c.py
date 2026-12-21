#!/usr/bin/env python3
"""Partial-leg isolation: A,B installed; then named add of C. P1 = C available first try; P2 = C absent (fail), then created, then named add;
P3 = P2 but C path only absent with nothing else; P0 = only C, fail then fix. Usage: iso7384b.py <out.json> <label>=<apm> ..."""
import json, sys, re
sys.argv, OUT, ARGS = sys.argv[:1], sys.argv[1], sys.argv[2:]
exec(open("/opt/vercells/bin/bb7384c.py").read().split("def leg_named")[0])
exec(open("/opt/vercells/bin/iso7384.py").read().split("def v(")[0].split("exec(open")[1].split("\n", 1)[1])
def p(binary, mode):
    W = World(binary); rec = {"mode": mode}
    try:
        deps = []
        if mode in ("P1", "P2"):
            a = W.commit(W.outer_a()); bb = W.commit(W.outer_b()); W.map("demo-catalog", W.b / "src/demo-catalog"); W.map("other-catalog", W.b / "src/other-catalog")
            deps = [f"{ORG}/demo-catalog#{a}", f"{ORG}/other-catalog#{bb}"]
        W.manifest(deps)
        if deps: rec["full"] = W.run("install", "--no-policy")[0]
        if mode in ("P2", "P0"):
            W.map("third-catalog", W.b / "src/third-catalog")
            rec["fail"] = W.run("install", "--no-policy", f"{ORG}/third-catalog")[0]
            gc = W.b / "gitconfig"; gc.write_text("".join(l for l in gc.read_text().splitlines(True)))  # mapping stays; third() re-adds (duplicate is harmless)
        third(W, YML)
        rc, o = W.run("install", "--no-policy", f"{ORG}/third-catalog"); rec["add"] = rc; L1 = W.lock()
        rc, o = W.run("audit", "--ci", "--no-policy"); rec["audit"] = rc; rec["audit_x"] = sorted(set(re.findall(r"(?:Content hash mismatch for \S+|package manifest not found at \S+)", o)))[:4]
        rc, o = W.run("install", "--frozen", "--no-policy"); rec["frozen"] = rc
        rc, o = W.run("install", "--no-policy"); rec["rerun"] = rc; rec["rerun_x"] = sorted(set(re.findall(r"Content hash mismatch for \S+", o)))[:3]
        lk = yaml.safe_load(L1); rec["third_rows"] = [(x.get("virtual_path"), (x.get("resolved_commit") or "")[:8], (x.get("content_hash") or "")[7:19]) for x in lk["dependencies"] if "third" in x.get("repo_url", "")]
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:300]}"; return rec
    finally: rm(str(W.b))
import os; YML = os.environ.get("YML") == "1"
res = {}
for a in ARGS:
    lab, b = a.split("=", 1); res[lab] = [p(b, m) for m in ("P1",)]
    for r in res[lab]: print(lab, r)
json.dump(res, open(OUT, "w"), indent=1)
