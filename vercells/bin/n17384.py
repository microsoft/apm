#!/usr/bin/env python3
"""#7384 N1 black-box. A NEW nested-subfolder package (third-catalog -> plugins/y, plugin.json-only; YML=1 adds apm.yml) named-added
into a NON-EMPTY project (existing dep: F = flat package, N = nested A). Policy ON (APM_POLICY_SOURCE block, `apm policy status`).
Oracle: the named add's third-catalog lock rows (content_hash) and the normalized apm_modules/.../third-catalog tree == a FRESH install
of the same manifest in a clean project; then audit --ci, --frozen, and 3 plain installs (rc, lock bytes stable, no flapping).
Usage: n17384.py <out.json> <label>=<apm> ..."""
import hashlib, json, os, re, sys
OUT, ARGS = sys.argv[1], sys.argv[2:]; sys.argv = sys.argv[:1]
exec(open("/opt/vercells/bin/bb7384c.py").read().split("def leg_named")[0])
YMLV = os.environ.get("YML") == "1"
def third(W):
    c = W.b / "src/third-catalog"
    w_(c / "plugins/y/.claude-plugin/plugin.json", json.dumps({"name": "y", "version": "1.0.0", "description": "Y"}))
    w_(c / "plugins/y/skills/y-skill/SKILL.md", skill("y-skill"))
    if YMLV: w_(c / "plugins/y/apm.yml", yaml.safe_dump({"name": "y", "version": "1.0.0"}))
    w_(c / "apm.yml", yaml.safe_dump({"name": "third-catalog", "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/y"}]}}))
    s = W.commit(c); W.map("third-catalog", c); return s
def tree_of(root):
    out = {}
    if not root.exists(): return out
    for dp, dn, fn in os.walk(root):
        for n in fn: p = os.path.join(dp, n); out[os.path.relpath(p, root)] = hashlib.sha256(open(p, "rb").read()).hexdigest()[:16]
    return out
def rows3(W):
    d = yaml.safe_load(W.lock() or b"{}") or {}
    return sorted((x.get("virtual_path") or "", (x.get("resolved_commit") or "")[:10], x.get("content_hash")) for x in d.get("dependencies", []) if "third" in (x.get("repo_url") or ""))
def setpol(W):
    pol = W.b / "org-policy.yml"; pol.write_text("name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: ['acme/never-installed']\n"); W.w.env["APM_POLICY_SOURCE"] = str(pol)
    rc, o = W.run("policy", "status"); t = " ".join(o.split()); return (re.search(r"Enforcement \| (\w+)", t) or [None, None])[1]
def fresh(binary):
    W = World(binary)
    try:
        pol = setpol(W); s = third(W); W.manifest([f"{ORG}/third-catalog"]); rc, o = W.run("install")
        return {"policy": pol, "rc": rc, "rows": rows3(W), "tree": tree_of(W.cons / "apm_modules" / ORG / "third-catalog")}
    finally: rm(str(W.b))
def named(binary, mode):
    W = World(binary); rec = {"mode": mode}
    try:
        rec["policy"] = setpol(W)
        if mode == "F":
            f = W.b / "src/flat-pkg"; w_(f / ".apm/skills/flat-skill/SKILL.md", skill("flat-skill")); w_(f / "apm.yml", yaml.safe_dump({"name": "flat-pkg", "version": "1.0.0"}))
            s = W.commit(f); W.map("flat-pkg", f); W.manifest([f"{ORG}/flat-pkg#{s}"])
        else:
            a = W.commit(W.outer_a()); W.map("demo-catalog", W.b / "src/demo-catalog"); W.manifest([f"{ORG}/demo-catalog#{a}"])
        rec["full_rc"] = W.run("install")[0]; third(W)
        rc, o = W.run("install", f"{ORG}/third-catalog"); rec["add_rc"] = rc; rec["add_policy_block"] = "enforcement=block" in o
        rec["rows"] = rows3(W); rec["tree"] = tree_of(W.cons / "apm_modules" / ORG / "third-catalog"); L1 = W.lock()
        rc, o = W.run("audit", "--ci"); rec["audit"] = (rc, sorted(set(re.findall(r"(?:Content hash mismatch for \S+|package manifest not found at \S+)", o)))[:3])
        rc, o = W.run("install", "--frozen"); rec["frozen"] = rc
        reruns = []
        for i in range(3):
            rc, o = W.run("install"); reruns.append((rc, W.lock() == L1, sorted(set(re.findall(r"Content hash mismatch for \S+", o)))[:2]))
        rec["reruns"] = reruns
        rc, o = W.run("audit", "--ci"); rec["audit_end"] = rc
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:400]}"; return rec
    finally: rm(str(W.b))
res = {}
for a in ARGS:
    lab, b = a.split("=", 1); fr = fresh(b); res[lab] = {"fresh": fr, "named": [named(b, m) for m in ("F", "N")]}
    print(f"== {lab} fresh: policy={fr['policy']} rc={fr['rc']} rows={[(r[0], r[2][:19] if r[2] else None) for r in fr['rows']]}")
    for r in res[lab]["named"]:
        if "harness_error" in r: print("  ", r["mode"], "HARNESS", r["harness_error"]); continue
        print(f"   {r['mode']}: policy={r['policy']} add_rc={r['add_rc']} rows_eq_fresh={[(x[0], x[2]) for x in r['rows']] == [(x[0], x[2]) for x in fr['rows']]} tree_eq_fresh={r['tree'] == fr['tree']} audit={r['audit']} frozen={r['frozen']} reruns={r['reruns']} audit_end={r['audit_end']}")
json.dump(res, open(OUT, "w"), indent=1, default=str)
