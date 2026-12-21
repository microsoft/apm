#!/usr/bin/env python3
"""P1 variants on the head: the existing dependency is FLAT (F), or the NESTED A alone (N); then a named add of C (plugin-only nested)."""
import json, sys, re
sys.argv, OUT, ARGS = sys.argv[:1], sys.argv[1], sys.argv[2:]
exec(open("/opt/vercells/bin/bb7384c.py").read().split("def leg_named")[0])
exec(open("/opt/vercells/bin/iso7384.py").read().split("def v(")[0].split("exec(open")[1].split("\n", 1)[1])
def p(binary, mode):
    W = World(binary); rec = {"mode": mode}
    try:
        if mode == "F":
            f = W.b / "src/flat-pkg"; w_(f / ".apm/skills/flat-skill/SKILL.md", skill("flat-skill")); w_(f / "apm.yml", yaml.safe_dump({"name": "flat-pkg", "version": "1.0.0"}))
            s = W.commit(f); W.map("flat-pkg", f); W.manifest([f"{ORG}/flat-pkg#{s}"])
        else:
            a = W.commit(W.outer_a()); W.map("demo-catalog", W.b / "src/demo-catalog"); W.manifest([f"{ORG}/demo-catalog#{a}"])
        rec["full"] = W.run("install", "--no-policy")[0]; third(W, False)
        rc, o = W.run("install", "--no-policy", f"{ORG}/third-catalog"); rec["add"] = rc
        rc, o = W.run("audit", "--ci", "--no-policy"); rec["audit"] = rc; rec["audit_x"] = sorted(set(re.findall(r"(?:Content hash mismatch for \S+|package manifest not found at \S+)", o)))[:4]
        rc, o = W.run("install", "--frozen", "--no-policy"); rec["frozen"] = rc
        rc, o = W.run("install", "--no-policy"); rec["rerun"] = rc; rec["rerun_x"] = sorted(set(re.findall(r"Content hash mismatch for \S+", o)))[:3]; rec["rerun_tail"] = o[-300:]
        for i in (2, 3):
            rc, o = W.run("install", "--no-policy"); rec[f"rerun{i}"] = rc
        rc, o = W.run("audit", "--ci", "--no-policy"); rec["audit_end"] = rc; rec["audit_end_x"] = sorted(set(re.findall(r"(?:Content hash mismatch for \S+|package manifest not found at \S+)", o)))[:4]
        rc, o = W.run("install", "--frozen", "--no-policy"); rec["frozen_end"] = rc
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:300]}"; return rec
    finally: rm(str(W.b))
res = {}
for a in ARGS:
    lab, b = a.split("=", 1); res[lab] = [p(b, m) for m in ("F",)]
    for r in res[lab]: print(lab, r)
json.dump(res, open(OUT, "w"), indent=1)
