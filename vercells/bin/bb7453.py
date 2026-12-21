#!/usr/bin/env python3
"""#7453 black-box. Usage: bb7453.py <out-dir> <label>=<apm> ...
(1) block policy with mcp.deny [srv]: `apm install ... --dry-run --verbose` then the real install;
    routes: bundle-project, bundle-user (-g, policy-source config), apmyml-project. Windsurf target
    (user-wide ~/.codeium/windsurf/mcp_config.json seeded with the user's own server).
(2) consumer -> mid -> pkg-srv (local paths), block + mcp.trust_transitive: false: dry-run vs real.
Records rc, would-lines, the refusal lines, and the whole-world write set (bookkeeping excluded)."""
import json, re, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
import yaml
POL = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
SRV = {"name": "srv", "registry": False, "transport": "stdio", "command": "node", "args": ["--stdio"]}
WOULD = re.compile(r"would (deploy|configure|install|write)|Would (deploy|configure|install|write)", re.I)

def manifest(root, name, targets, mcp, apm=()):
    d = {"name": name, "version": "1.0.0", "license": "MIT", "description": "d", "targets": targets, "dependencies": {"apm": list(apm), "mcp": mcp}}
    (root / "apm.yml").write_text(yaml.safe_dump(d))

def world(binary):
    w = L.W(binary, 0o022); b = w.base
    cfg = w.home / ".codeium/windsurf/mcp_config.json"; cfg.parent.mkdir(parents=True); cfg.write_text(json.dumps({"mcpServers": {"mine": {"command": "mine"}}}, indent=2) + "\n")
    cons = b / "work/consumer"; cons.mkdir(parents=True)
    return w, b, cons, cfg

def judge(w, b, argv, cwd, rec, key):
    s0 = L.snap(b); rc, out = w.run(argv, cwd); s1 = L.snap(b); t = " ".join(out.replace(str(b), "<W>").split())
    rec[key] = {"argv": "apm " + " ".join(a.replace(str(b), "<W>") for a in argv[1:]), "rc": rc,
                "would_lines": WOULD.findall(t) and [m.group(0) for m in WOULD.finditer(t)],
                "refused_summary": t.count("policy would refuse this install"),
                "blocked_lines": re.findall(r"(?:Would be blocked by policy|Blocked by|Policy violation|trust_transitive is false)[^\[]{0,160}", t),
                "writes": L.delta(s0, s1), "out": t[-900:]}

def cell1(binary, route):
    w, b, cons, cfg = world(binary); rec = {"cell": f"1-{route}"}
    try:
        pol = b / "org-policy.yml"; pol.write_text(POL + "mcp:\n  deny:\n    - srv\n")
        if route.startswith("bundle"):
            src = b / "work/nb-srv"; (src / ".apm/skills/s").mkdir(parents=True); (src / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: s\n---\n# s\n")
            manifest(src, "nb-srv", ["claude"], [SRV])
            for a in (["install", "--no-policy"], ["pack", "--format", "claude-plugin", "-o", "dist"]):
                rc, out = w.run([binary, *a], src); assert rc == 0, out[-400:]
            bundle = src / "dist/nb-srv-1.0.0"; manifest(cons, "consumer", ["windsurf"], [])
            if route == "bundle-user":
                w.run([binary, "config", "set", "policy-source", str(pol)], cons)
                argv = [binary, "install", "-g", str(bundle), "--target", "windsurf"]
            else:
                argv = [binary, "install", str(bundle), "--target", "windsurf", "--policy", str(pol)]
        else:
            manifest(cons, "consumer", ["windsurf"], [SRV]); argv = [binary, "install", "--target", "windsurf", "--policy", str(pol)]
        cfg0 = cfg.read_bytes()
        judge(w, b, argv + ["--dry-run", "--verbose"], cons, rec, "dry")
        judge(w, b, argv, cons, rec, "real")
        rec["user_cfg_unchanged"] = cfg.read_bytes() == cfg0
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally:
        rm(str(b))

def cell2(binary):
    w, b, cons, cfg = world(binary); rec = {"cell": "2-transitive"}
    try:
        pkg = b / "work/pkg-srv"; pkg.mkdir(); manifest(pkg, "pkg-srv", ["windsurf"], [SRV])
        mid = b / "work/mid"; (mid / ".apm/skills/m").mkdir(parents=True); (mid / ".apm/skills/m/SKILL.md").write_text("---\nname: m\ndescription: m\n---\n# m\n")
        (mid / "apm.yml").write_text(yaml.safe_dump({"name": "mid", "version": "1.0.0", "dependencies": {"apm": ["../pkg-srv"]}}))
        (cons / "apm.yml").write_text(yaml.safe_dump({"name": "consumer", "version": "1.0.0", "targets": ["windsurf"], "dependencies": {"apm": ["../mid"]}}))
        pol = b / "org-policy.yml"; pol.write_text(POL + "mcp:\n  trust_transitive: false\n")
        argv = [binary, "install", "--target", "windsurf", "--policy", str(pol)]
        cfg0 = cfg.read_bytes()
        judge(w, b, argv + ["--dry-run"], cons, rec, "dry")
        judge(w, b, argv, cons, rec, "real")
        rec["user_cfg_unchanged"] = cfg.read_bytes() == cfg0
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally:
        rm(str(b))

if __name__ == "__main__":
    od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True)
    for a in sys.argv[2:]:
        lab, bb = a.split("=", 1); res = [cell1(bb, r) for r in ("bundle-project", "bundle-user", "apmyml-project")] + [cell2(bb)]
        (od / f"bb7453-{lab}.json").write_text(json.dumps(res, indent=1))
        for r in res:
            if "harness_error" in r:
                print(lab, r["cell"], "HARNESS", r["harness_error"]); continue
            d, q = r["dry"], r["real"]
            print(f"{lab} {r['cell']}: DRY rc={d['rc']} would={d['would_lines']} refused_summary={d['refused_summary']} blocked={d['blocked_lines'][:2]} writes={d['writes']} | REAL rc={q['rc']} blocked={q['blocked_lines'][:2]} writes={q['writes']} | user_cfg_unchanged={r['user_cfg_unchanged']}")
