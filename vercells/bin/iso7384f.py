#!/usr/bin/env python3
"""Head F-shape: follow the refusal's printed remedy literally (remove the named copy, then the printed command)."""
import json, sys, re, shlex, os
sys.argv, OUT, ARGS = sys.argv[:1], sys.argv[1], sys.argv[2:]
exec(open("/opt/vercells/bin/bb7384c.py").read().split("def leg_named")[0])
exec(open("/opt/vercells/bin/iso7384.py").read().split("def v(")[0].split("exec(open")[1].split("\n", 1)[1])
from saferm import rm as srm
def p(binary):
    W = World(binary); rec = {}
    try:
        f = W.b / "src/flat-pkg"; w_(f / ".apm/skills/flat-skill/SKILL.md", skill("flat-skill")); w_(f / "apm.yml", yaml.safe_dump({"name": "flat-pkg", "version": "1.0.0"}))
        s = W.commit(f); W.map("flat-pkg", f); W.manifest([f"{ORG}/flat-pkg#{s}"]); W.run("install", "--no-policy"); third(W, False)
        W.run("install", "--no-policy", f"{ORG}/third-catalog")
        rc, raw = W.w.run([W.bin, "install", "--no-policy"], W.cons); rec["refusal_rc"] = rc
        rec["refusal"] = " ".join(raw.replace(str(W.b), "<W>").split())[-1100:]
        mc = re.search(r"run '(apm cache clean[^']*)'", raw); rec["printed"] = mc.group(1) if mc else None
        if mc:
            rc, o = W.run(*shlex.split(mc.group(1))[1:]); rec["cache_clean"] = (rc, o[-200:])
            for i in (1, 2):
                rc, o = W.run("install", "--no-policy"); rec[f"retry{i}"] = (rc, o[-260:])
            rc, o = W.run("audit", "--ci", "--no-policy"); rec["audit_after"] = (rc, sorted(set(re.findall(r"(?:Content hash mismatch for \S+|package manifest not found at \S+)", o))))
            rc, o = W.run("install", "--frozen", "--no-policy"); rec["frozen_after"] = rc
        m = None; rec["remove_target"] = m.group(1).replace(str(W.b), "<W>") if m else None
        if m and m.group(1).startswith(str(W.b)):
            srm(m.group(1).rstrip(".,"))
            for i in (1, 2):
                rc, o = W.run("install", "--no-policy"); rec[f"after_remove_install{i}"] = (rc, o[-260:])
            rc, o = W.run("audit", "--ci", "--no-policy"); rec["audit"] = (rc, sorted(set(re.findall(r"(?:Content hash mismatch for \S+|package manifest not found at \S+)", o))))
            rc, o = W.run("install", "--frozen", "--no-policy"); rec["frozen"] = rc
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:300]}"; return rec
    finally: rm(str(W.b))
res = {}
for a in ARGS:
    lab, b = a.split("=", 1); res[lab] = p(b); print(lab, json.dumps(res[lab], indent=1))
json.dump(res, open(OUT, "w"), indent=1)
