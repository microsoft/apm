#!/usr/bin/env python3
"""#7527 d7af6a7d black-box: target exclusion skips an Agent Plugin (ap-kit) while the sibling `plain` deploys.
install, then install --frozen (rc, skip-line count, tree + lock unchanged), then audit --ci.
Controls: plugin-ONLY (#2796 must still fail), no-plugin (== main). Isolated HOME + host snapshot.
Usage: bb7527.py <out.json> <label>=<apm> ..."""
import hashlib, json, os, re, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
SKIP = "No selected target received this package"
def w_(p, t): p.parent.mkdir(parents=True, exist_ok=True); p.write_text(t)
def skill(n): return f"---\nname: {n}\ndescription: Skill {n}.\n---\n# {n}\n"
def tree(root):
    out = {}
    for dp, dn, fn in os.walk(root):
        for n in dn + fn:
            p = os.path.join(dp, n); r = os.path.relpath(p, root)
            out[r] = ("L:" + os.readlink(p)) if os.path.islink(p) else (hashlib.sha256(open(p, "rb").read()).hexdigest()[:16] if os.path.isfile(p) else "D")
    return out
def host_snap():
    h = Path(os.path.expanduser("~")); out = {}
    for d in (".claude", ".codex", ".agents", ".apm"):
        for p in sorted((h / d).rglob("*")) if (h / d).exists() else []:
            try: out[str(p)] = "L" if p.is_symlink() else (hashlib.sha256(p.read_bytes()).hexdigest()[:12] if p.is_file() else "D")
            except OSError: out[str(p)] = "ERR"
    return out
def cell(binary, target, mode):
    w = L.W(binary, 0o022); b = w.base; rec = {"target": target, "mode": mode}
    try:
        proj = b / "work/repro"; kit = proj / "vendor/ap-kit"; plain = proj / "vendor/plain"
        w_(kit / "skills/kit-skill/SKILL.md", skill("kit-skill")); w_(kit / "plugin.json", json.dumps({"$schema": SCHEMA, "name": "ap-kit", "version": "1.0.0"}, sort_keys=True))
        w_(plain / "apm.yml", "name: plain\nversion: 1.0.0\n"); w_(plain / ".apm/skills/plain-skill/SKILL.md", skill("plain-skill"))
        (proj / f".{target}").mkdir(parents=True, exist_ok=True)
        if os.environ.get("POLICY") == "1":
            pol = b / "org-policy.yml"; pol.write_text("name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: ['acme/never-installed']\n"); w.env["APM_POLICY_SOURCE"] = str(pol)
        deps = {"whole-plugin": "    - ./vendor/ap-kit\n    - ./vendor/plain\n", "skills-selected": "    - path: ./vendor/ap-kit\n      skills: [kit-skill]\n    - ./vendor/plain\n",
                "plugin-only": "    - ./vendor/ap-kit\n", "no-plugin": "    - ./vendor/plain\n",
                "plain-own-targets-skip": "    - ./vendor/ap-kit\n    - path: ./vendor/plain\n      targets: [" + ("codex" if target == "claude" else "claude") + "]\n"}[mode]
        w_(proj / "apm.yml", f"name: repro\nversion: 0.1.0\ntargets:\n  - {target}\ndependencies:\n  apm:\n{deps}")
        def go(*a):
            rc, o = w.run([binary, *a], proj); t = " ".join(o.replace(str(b), "<W>").split())
            return {"rc": rc, "skip_lines": sum(SKIP in ln for ln in o.splitlines()), "failed_line": "Installation failed" in o, "ascii": o.isascii(), "tail": t[-260:]}
        t_pre = tree(proj)
        rec["install"] = go("install")
        t_post = tree(proj); rec["install"]["tree_changed"] = sorted(k for k in set(t_pre) | set(t_post) if t_pre.get(k) != t_post.get(k))
        if os.environ.get("POLICY") == "1":
            rcp, op = w.run([binary, "install", "--dry-run"], proj); rec["policy_block_seen"] = "enforcement=block" in op or "enforcement=block" in rec["install"]["tail"]
            rcs, os_ = w.run([binary, "policy", "status"], proj); ts = " ".join(os_.split()); rec["policy_status"] = (re.search(r"Enforcement \| (\w+)", ts) or [None, None])[1]
        lock = (proj / "apm.lock.yaml").read_bytes() if (proj / "apm.lock.yaml").exists() else None
        t0 = tree(proj)
        rec["frozen"] = go("install", "--frozen")
        t1 = tree(proj); rec["frozen"]["tree_changed"] = sorted(k for k in set(t0) | set(t1) if t0.get(k) != t1.get(k))
        rec["frozen"]["lock_equal"] = ((proj / "apm.lock.yaml").read_bytes() if (proj / "apm.lock.yaml").exists() else None) == lock
        a = go("audit", "--ci"); rec["audit"] = {"rc": a["rc"], "subset_missing": "recorded skill subset path(s) not found" in a["tail"] or "skill subset" in a["tail"], "tail": a["tail"]}
        rec["deployed"] = sorted(k for k in tree(proj) if "SKILL.md" in k and "vendor" not in k and "apm_modules" not in k)
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally: rm(str(b))
OUT, ARGS = sys.argv[1], sys.argv[2:]; res = {}
for a in ARGS:
    lab, binary = a.split("=", 1); h0 = host_snap(); res[lab] = []
    for target in ("claude", "codex"):
        for mode in ("whole-plugin", "skills-selected", "plugin-only", "no-plugin", "plain-own-targets-skip"):
            r = cell(binary, target, mode); res[lab].append(r)
            i, f, au = r.get("install", {}), r.get("frozen", {}), r.get("audit", {})
            print(f"{lab} {target:6} {mode:16} policy={r.get('policy_status')} install rc={i.get('rc')} skip={i.get('skip_lines')} failed_line={i.get('failed_line')} install_writes={i.get('tree_changed')} | frozen rc={f.get('rc')} skip={f.get('skip_lines')} failed_line={f.get('failed_line')} tree_changed={f.get('tree_changed')} lock_equal={f.get('lock_equal')} | audit rc={au.get('rc')} subset_missing={au.get('subset_missing')} deployed={r.get('deployed')}" + (f" ERR {r['harness_error']}" if 'harness_error' in r else ""), flush=True)
    h1 = host_snap(); res[lab].append({"host_guard_changed": sorted(k for k in set(h0) | set(h1) if h0.get(k) != h1.get(k))}); print(lab, "host_guard_changed", res[lab][-1]["host_guard_changed"])
json.dump(res, open(OUT, "w"), indent=1)
