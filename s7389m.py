"""QL 17:31 #7389 T2 mixed-version shared APM_HOME: A installs with HEAD; B installs the WHOLE package with an OLD binary (writes a v1
record listing run.sh, no modes); then in A with HEAD: delete {run.sh | exec SKILL.md (run.sh intact) | both}; `apm install`.
run.sh restored 0755 or 0644? Does head's replay ever write run.sh without the exec bit? Usage: s7389m.py <out> head=bin old=label:bin .."""
import json, os, sys
sys.path.insert(0, "/opt/ver")
from lib import World
from s7389 import POL, pkg, mode, records, clean
def cell(head, oldlab, old, shape, old_first=False):
    with World("s7389m") as w:
        pol = w.root / "org-policy.yml"; pol.write_text(POL); w.env["APM_POLICY_SOURCE"] = str(pol)
        p = pkg(w); A = w.root / "A"; B = w.root / "B"
        for d, n in ((A, "a"), (B, "b")):
            w.write("apm.yml", f"name: {n}\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - path: {p}\n", d)
        w.own()
        run_sh = A / ".claude/skills/exec-skill/scripts/run.sh"; skill = A / ".claude/skills/exec-skill/SKILL.md"
        res = {"old": oldlab, "shape": shape, "steps": []}
        res["old_first"] = old_first
        order = [("B", old, B), ("B", old, B), ("B", old, B), ("A", head, A)] if old_first else [("A", head, A), ("B", old, B)]
        for who, bin_, d in order:
            r = w.run(bin_, "install", cwd=d)
            res["steps"].append({"step": f"{who} {'head' if bin_ == head else oldlab} install (whole pkg)", "rc": r.rc, "mode": mode(run_sh), "records": [(x["v"], x["modes"], len(x["files"]), "run.sh" in " ".join(x["files"])) for x in records(w)]})
        if shape in ("run.sh", "both"): run_sh.unlink()
        if shape in ("skill", "both"): skill.unlink()
        r = w.run(head, "install", cwd=A)
        res["steps"].append({"step": f"A head install after deleting {shape}", "rc": r.rc, "run_sh": mode(run_sh), "skill": mode(skill), "out": clean(r.out, w)[-5:],
                             "records": [(x["v"], x["modes"], len(x["files"])) for x in records(w)]})
        return res
head = sys.argv[2].split("=", 1)[1]; out = []
for s in sys.argv[3:]:
    lab, b = s.split("=", 1)[1].split(":", 1)
    for shape in ("run.sh", "skill", "both"):
        out.append(cell(head, lab, b, shape, old_first=True))
json.dump(out, open(sys.argv[1], "w"), indent=1)
for r in out:
    print(f"##### B={r['old']} delete={r['shape']} old_first={r.get('old_first')}")
    for s in r["steps"]:
        print(f"   {s['step']:42} rc={s['rc']} " + " ".join(f"{k}={s[k]}" for k in ("mode", "run_sh", "skill") if k in s) + f" records={s['records']}")
    print("     out:", r["steps"][-1]["out"][-3:])
