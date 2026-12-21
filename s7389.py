"""#7389 d3103ad6 S140 (QL 17:28) vs main 3b47f627. Installed binaries, policy-ON (APM_POLICY_SOURCE), target claude.
T1 (diff_apply.py:222): exec skill script 0755 -> install -> chmod deployed 0644 -> install (replay enabled) -> install (verdict warm).
T2 (lockfile_deploy_records.py:115): checkouts A and B share ONE APM_HOME; A installs (v2 record); B selects ONLY the plain skill;
delete A's deployed script; install in A (replay): restored mode? Records dumped (v/files/modes). Usage: s7389.py <out> label=bin .."""
import json, os, stat, sys
sys.path.insert(0, "/opt/ver")
from lib import World
POL = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
def pkg(w):
    p = w.root / "src" / "execpkg"
    w.write("apm.yml", "name: execpkg\nversion: 1.0.0\n", p)
    w.write(".apm/skills/exec-skill/SKILL.md", "---\nname: exec-skill\ndescription: runs a script\n---\nRun scripts/run.sh\n", p)
    w.write(".apm/skills/exec-skill/scripts/run.sh", "#!/bin/sh\necho run\n", p); os.chmod(p / ".apm/skills/exec-skill/scripts/run.sh", 0o755)
    w.write(".apm/skills/plain-skill/SKILL.md", "---\nname: plain-skill\ndescription: plain\n---\nplain\n", p)
    return p
def mode(path):
    try: return oct(stat.S_IMODE(os.lstat(path).st_mode))
    except OSError: return "ABSENT"
def records(w):
    out = []
    for f in sorted(w.root.rglob("*.json")):
        if "verdicts" in f.parts or "src" in f.parts: continue
        try: d = json.loads(f.read_text())
        except Exception: continue
        if isinstance(d, dict) and "files" in d and ("v" in d or "modes" in d):
            out.append({"file": str(f.relative_to(w.root)), "v": d.get("v"), "files": sorted(d.get("files") or {}), "modes": d.get("modes")})
    return out
def clean(o, w): return [l.rstrip()[:240] for l in o.replace(str(w.root), "<T>").splitlines() if l.strip()]
def t1(lab, b):
    with World("s7389t1") as w:
        pol = w.root / "org-policy.yml"; pol.write_text(POL); w.env["APM_POLICY_SOURCE"] = str(pol)
        p = pkg(w); w.write("apm.yml", f"name: a\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - path: {p}\n"); w.own()
        dep = w.proj / ".claude/skills/exec-skill/scripts/run.sh"; res = {"label": lab, "steps": []}
        r = w.run(b, "install", cwd=w.proj); res["steps"].append({"step": "install#1", "rc": r.rc, "mode": mode(dep), "out": clean(r.out, w)[-4:]})
        os.chmod(dep, 0o644); res["steps"].append({"step": "chmod 0644 deployed", "mode": mode(dep)})
        r = w.run(b, "install", cwd=w.proj); res["steps"].append({"step": "install#2 (after chmod)", "rc": r.rc, "mode": mode(dep), "out": clean(r.out, w)})
        r = w.run(b, "install", cwd=w.proj); res["steps"].append({"step": "install#3 (verdict warm)", "rc": r.rc, "mode": mode(dep), "out": clean(r.out, w)})
        res["records"] = records(w); res["verdicts"] = sorted(str(f.relative_to(w.root)) for f in w.root.rglob("*") if "verdict" in f.name or "verdicts" in f.parts)
        return res
def t2(lab, b):
    with World("s7389t2") as w:
        pol = w.root / "org-policy.yml"; pol.write_text(POL); w.env["APM_POLICY_SOURCE"] = str(pol)
        p = pkg(w); A = w.root / "A"; B = w.root / "B"
        w.write("apm.yml", f"name: a\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - path: {p}\n", A)
        w.write("apm.yml", f"name: b\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - path: {p}\n      skills: [plain-skill]\n", B); w.own()
        dep = A / ".claude/skills/exec-skill/scripts/run.sh"; res = {"label": lab, "steps": []}
        r = w.run(b, "install", cwd=A); res["steps"].append({"step": "A install", "rc": r.rc, "mode": mode(dep), "out": clean(r.out, w)[-3:], "records": records(w)})
        r = w.run(b, "install", cwd=B); res["steps"].append({"step": "B install (plain-skill only)", "rc": r.rc, "B_files": sorted(str(x.relative_to(B)) for x in (B / ".claude").rglob("*") if x.is_file()) if (B / ".claude").exists() else [], "out": clean(r.out, w)[-3:], "records": records(w)})
        dep.unlink(); res["steps"].append({"step": "delete A's deployed run.sh", "mode": mode(dep)})
        r = w.run(b, "install", cwd=A); res["steps"].append({"step": "A install (replay)", "rc": r.rc, "mode": mode(dep), "out": clean(r.out, w), "records": records(w)})
        return res
if __name__ == "__main__":
    out = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1); out[lab] = {"T1": t1(lab, b), "T2": t2(lab, b)}
    json.dump(out, open(sys.argv[1], "w"), indent=1)
    for lab, d in out.items():
        for t in ("T1", "T2"):
            print(f"########## {lab} {t}")
            for s in d[t]["steps"]:
                print(f"  {s['step']:32} rc={s.get('rc','-')} mode={s.get('mode','-')}" + (f" B_files={s['B_files']}" if "B_files" in s else ""))
                if "records" in s: print("     records:", [(r["v"], r["modes"], len(r["files"])) for r in s["records"]])
            if t == "T1": print("     T1 records:", [(r["v"], r["modes"]) for r in d[t]["records"]], "verdicts:", len(d[t]["verdicts"]))
