#!/usr/bin/env python3
"""#7529 (Fixes #7492) installed-CLI black-box. apm.yml declares an MCP server (or not); per target x scope.
Policy ON: project = APM_POLICY_SOURCE (block); -g = `apm config set policy-source` + `apm policy status -g`.
(1) `apm install --dry-run`: rc, whole-world lstat snapshot (empty dirs included) before == after; (2) ASCII;
(3) a real install afterwards: normalized tree (world path -> <W>) for cross-build comparison.
Usage: bb7529.py <out.json> <label>=<apm> ..."""
import hashlib, json, os, re, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
import yaml
SRV = {"name": "srv", "registry": False, "transport": "stdio", "command": "node", "args": ["--stdio"]}
def snap(b):
    out = {}
    for dp, dn, fn in os.walk(b):
        rel = os.path.relpath(dp, b)
        if rel.split(os.sep)[0] in ("tmp", "apmcache", "xdgcache"): continue
        for n in dn + fn:
            p = os.path.join(dp, n); r = os.path.relpath(p, b)
            if "lifecycle.lock" in r: continue
            out[r] = ("L:" + os.readlink(p)) if os.path.islink(p) else ("F:" + hashlib.sha256(open(p, "rb").read().replace(str(b).encode(), b"<W>")).hexdigest()[:16] if os.path.isfile(p) else "D")
    return out
def cell(binary, target, scope, mcp):
    w = L.W(binary, 0o022); b = w.base; rec = {"target": target, "scope": scope, "mcp": mcp}
    try:
        pol = b / "org-policy.yml"; pol.write_text("name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: ['acme/never-installed']\n")
        man = {"name": "proj", "version": "1.0.0", "targets": [target], "dependencies": {"apm": [], **({"mcp": [SRV]} if mcp else {})}}
        if scope == "project":
            cwd = b / "work/proj"; cwd.mkdir(parents=True); flags = []; w.env["APM_POLICY_SOURCE"] = str(pol)
            (cwd / "apm.yml").write_text(yaml.safe_dump(man))
            rc, o = w.run([binary, "policy", "status"], cwd)
        else:
            cwd = w.home / ".apm"; cwd.mkdir(exist_ok=True); flags = ["-g"]
            (cwd / "apm.yml").write_text(yaml.safe_dump(man))
            w.run([binary, "config", "set", "policy-source", str(pol)], cwd)
            rc, o = w.run([binary, "policy", "status", "-g"], cwd)
        t = " ".join(o.split()); rec["policy"] = (re.search(r"Enforcement \| (\w+)", t) or [None, None])[1]
        s0 = snap(b)
        rc, out = w.run([binary, "install", *flags, "--dry-run"], cwd)
        s1 = snap(b)
        rec["dry"] = {"rc": rc, "ascii": out.isascii(), "created": sorted(k for k in s1 if k not in s0), "modified": sorted(k for k in s1 if k in s0 and s0[k] != s1[k]),
                      "removed": sorted(k for k in s0 if k not in s1), "tail": " ".join(out.replace(str(b), "<W>").split())[-300:]}
        rec["dry"]["created_dirs"] = [k for k in rec["dry"]["created"] if s1[k] == "D"]
        rc, out = w.run([binary, "install", *flags], cwd); s2 = snap(b)
        rec["real"] = {"rc": rc, "ascii": out.isascii(), "created": {k: s2[k] for k in s2 if k not in s1}, "modified": {k: s2[k] for k in s2 if k in s1 and s1[k] != s2[k]}}
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally: rm(str(b))
OUT, ARGS = sys.argv[1], sys.argv[2:]; res = {}
for a in ARGS:
    lab, binary = a.split("=", 1); res[lab] = []
    for scope in ("project", "user"):
        for mcp in (True, False):
            for target in (("windsurf", "cursor", "codex", "claude") if mcp else ("windsurf", "claude")):
                r = cell(binary, target, scope, mcp); res[lab].append(r); d = r.get("dry", {})
                print(f"{lab} {scope:7} {target:8} mcp={mcp!s:5} policy={r.get('policy')} dry rc={d.get('rc')} ascii={d.get('ascii')} created={d.get('created')} modified={d.get('modified')} removed={d.get('removed')} | real rc={r.get('real', {}).get('rc')} created={sorted(r.get('real', {}).get('created', {}))[:6]}" + (f" ERR {r['harness_error']}" if 'harness_error' in r else ""), flush=True)
json.dump(res, open(OUT, "w"), indent=1)
labs = list(res)
if len(labs) == 2:
    A, B = res[labs[0]], res[labs[1]]
    for x, y in zip(A, B):
        def norm(d): return {k: v for k, v in d.items() if not re.search(r"apm\.lock\.yaml|deployment-receipts|install-snapshots|\.gitignore$", k)}
        same = norm(x.get("real", {}).get("created", {})) == norm(y.get("real", {}).get("created", {})) and norm(x.get("real", {}).get("modified", {})) == norm(y.get("real", {}).get("modified", {}))
        diff = sorted(set(norm(x.get("real", {}).get("created", {})).items()) ^ set(norm(y.get("real", {}).get("created", {})).items()))
        print(f"REAL-EQUAL {x['scope']:7} {x['target']:8} mcp={x['mcp']!s:5} {labs[0]}=={labs[1]}: {same} {diff[:4]}")
