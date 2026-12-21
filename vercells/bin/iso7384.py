#!/usr/bin/env python3
"""Isolate: named add of a nested-subfolder package (plugin.json-only nested dir) records a hash its re-download contradicts?
V1 named add unpinned; V2 named add #sha; V3 manifest-listed plain install; V4 = V1 but nested dir has apm.yml. Usage: iso7384.py <out.json> <label>=<apm> ..."""
import json, sys
sys.argv, OUT, ARGS = sys.argv[:1], sys.argv[1], sys.argv[2:]
exec(open("/opt/vercells/bin/bb7384c.py").read().split("def leg_named")[0])
def third(W, with_yml):
    c = W.b / "src/third-catalog"
    w_(c / "plugins/y/.claude-plugin/plugin.json", json.dumps({"name": "y", "version": "1.0.0", "description": "Y"}))
    w_(c / "plugins/y/skills/y-skill/SKILL.md", skill("y-skill"))
    if with_yml: w_(c / "plugins/y/apm.yml", yaml.safe_dump({"name": "y", "version": "1.0.0"}))
    w_(c / "apm.yml", yaml.safe_dump({"name": "third-catalog", "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/y"}]}}))
    s = W.commit(c); W.map("third-catalog", c); return s
def v(binary, mode):
    W = World(binary); rec = {"variant": mode}
    try:
        s = third(W, mode == "V4"); W.manifest([] if mode != "V3" else [f"{ORG}/third-catalog"])
        args = {"V1": [f"{ORG}/third-catalog"], "V2": [f"{ORG}/third-catalog#{s}"], "V3": [], "V4": [f"{ORG}/third-catalog"]}[mode]
        rc, o = W.run("install", "--no-policy", *args); rec["install"] = rc; L1 = W.lock()
        rc, o = W.run("audit", "--ci", "--no-policy"); rec["audit"] = rc; rec["audit_x"] = re.findall(r"(?:Content hash mismatch for \S+|package manifest not found)", o)[:3]
        rc, o = W.run("install", "--frozen", "--no-policy"); rec["frozen"] = rc
        rc, o = W.run("install", "--no-policy"); rec["rerun"] = rc; rec["rerun_x"] = re.findall(r"Content hash mismatch for \S+", o)[:2]; rec["rerun_lock_equal"] = W.lock() == L1
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:300]}"; return rec
    finally: rm(str(W.b))
import re
res = {}
for a in ARGS:
    lab, b = a.split("=", 1); res[lab] = [v(b, m) for m in ("V1", "V2", "V3", "V4")]
    for r in res[lab]: print(lab, r)
json.dump(res, open(OUT, "w"), indent=1)
