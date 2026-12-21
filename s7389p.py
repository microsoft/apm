"""QL 17:31 precise shape: plant a v1 record LISTING run.sh (no modes) with an OLD binary (B: install, chmod B's run.sh 0644, reinstall),
then A with HEAD: install, delete {run.sh | SKILL.md | both}, reinstall -> run.sh mode. Usage: s7389p.py <out> head=bin label:bin .."""
import json, os, sys
sys.path.insert(0, "/opt/ver")
from lib import World
from s7389 import POL, pkg, mode, records, clean
def cell(head, lab, old, shape):
    with World("s7389p") as w:
        pol = w.root / "org-policy.yml"; pol.write_text(POL); w.env["APM_POLICY_SOURCE"] = str(pol)
        p = pkg(w); A = w.root / "A"; B = w.root / "B"
        for d, n in ((A, "a"), (B, "b")):
            w.write("apm.yml", f"name: {n}\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - path: {p}\n", d)
        w.own(); steps = []
        rec = lambda: [(x["v"], x["modes"], len(x["files"]), any(f.endswith("run.sh") for f in x["files"])) for x in records(w)]
        bs = B / ".claude/skills/exec-skill/scripts/run.sh"; ra = A / ".claude/skills/exec-skill/scripts/run.sh"; sa = A / ".claude/skills/exec-skill/SKILL.md"
        r = w.run(head, "install", cwd=A); steps.append(("A head install", r.rc, mode(ra), rec()))
        r = w.run(old, "install", cwd=B); steps.append(("B old install", r.rc, mode(bs), rec()))
        os.chmod(bs, 0o644); r = w.run(old, "install", cwd=B); steps.append(("B old reinstall after chmod 0644", r.rc, mode(bs), rec()))
        if shape in ("run.sh", "both"): ra.unlink()
        if shape in ("skill", "both"): sa.unlink()
        r = w.run(head, "install", cwd=A); steps.append((f"A head reinstall after deleting {shape}", r.rc, mode(ra), rec(), clean(r.out, w)[-2:]))
        return {"old": lab, "shape": shape, "steps": steps}
head = sys.argv[2].split("=", 1)[1]; out = []
for s in sys.argv[3:]:
    lab, b = s.split(":", 1)
    for shape in ("run.sh", "skill", "both"): out.append(cell(head, lab, b, shape))
json.dump(out, open(sys.argv[1], "w"), indent=1)
for r in out:
    print(f"##### B={r['old']} delete={r['shape']}")
    for s in r["steps"]: print("   ", s[0].ljust(44), "rc", s[1], "mode", s[2], "records", s[3], s[4] if len(s) > 4 else "")
