#!/usr/bin/env python3
"""#7447 project-scope sibling: claude project, packed native plugin PARKED by skills ['*'] with stdio
MCP server echo-srv. install (x2), then update -y. Per step: rc, bytes of every MCP config file
(project .mcp.json, .claude/settings*.json, ~/.claude.json) before/after, full world diff.
Usage: bb7447p.py <out-dir> <label>=<apm> ..."""
import json, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); sys.path.insert(0, "/opt/vercells/bin")
import os
import linkpre as L, bb7447 as U
TGTS = os.environ.get("TGTS", "claude")  # reuse the producer recipe
from saferm import rm

def cfgs(proj, home):
    out = {}
    for p in [proj / ".mcp.json", home / ".claude.json", proj / ".claude/settings.json", proj / ".claude/settings.local.json", proj / ".vscode/mcp.json"]:
        out[str(p).replace(str(proj), "<PROJ>").replace(str(home), "<HOME>")] = p.read_text() if p.exists() else None
    return out

def cell(label, binary, od):
    L.PARENT = "/opt/vercells/work"
    w = L.W(binary, 0o022); b = w.base; home = w.home; log = []
    try:
        p = b / "work/producer"; p.mkdir(parents=True); (p / "apm.yml").write_text(U.MAN)
        for n in ("s0", "s1"):
            s = p / ".apm/skills" / n / "SKILL.md"; s.parent.mkdir(parents=True); s.write_text(f"---\nname: {n}\ndescription: d\n---\nBody\n")
        h = p / ".apm/hooks/pre.json"; h.parent.mkdir(parents=True); h.write_text(json.dumps(U.HOOKS))
        sc = p / "scripts/check.sh"; sc.parent.mkdir(parents=True); sc.write_text("#!/bin/sh\nexit 0\n"); sc.chmod(0o755)
        rc, out = w.run([binary, "pack"], p); log.append(("apm pack", rc, out))
        src = p / "build/producer-1.0.0"
        proj = b / "work/proj"; (proj / ".claude").mkdir(parents=True)
        import subprocess; subprocess.run(["git", "init", "-q"], cwd=proj, env=w.env, check=True)
        (proj / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{TGTS}]\ndependencies:\n  apm:\n    - path: {src}\n      skills: ['*']\n")
        res = {"build": label, "steps": []}
        for argv in (["install"], ["install"], ["update", "-y"]):
            c0 = cfgs(proj, home); s0 = L.snap(b, True)
            rc, out = w.run([binary, *argv], proj)
            c1 = cfgs(proj, home); s1 = L.snap(b, True)
            log.append(("apm " + " ".join(argv), rc, out))
            res["steps"].append({"argv": "apm " + " ".join(argv), "rc": rc, "parked_line": "Parked native plugin" in out,
                                 "cfg_before": c0, "cfg_after": c1,
                                 "cfg_changed": [k for k in c1 if c0[k] != c1[k]],
                                 "world_changed": [k.replace("work/proj/", "<PROJ>/").replace("home/", "<HOME>/") for k in L.delta(s0, s1)]})
        with open(od / f"bb7447p-{label}.log", "w") as f:
            for a, rc, out in log:
                f.write(f"$ (cwd <PROJ>) {a}\nrc={rc}\n{out.replace(str(b), '<W>')}\n")
            f.write(json.dumps(res, indent=1).replace(str(b), "<W>") + "\n")
        return res
    finally:
        rm(str(b))

od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True)
for a in sys.argv[2:]:
    l, bb = a.split("=", 1); r = cell(l, bb, od)
    for s in r["steps"]:
        echo = {k: ("echo-srv" in (v or "")) for k, v in s["cfg_after"].items() if v is not None}
        print(f"{l} {s['argv']}: rc={s['rc']} parked_line={s['parked_line']} cfg_changed={s['cfg_changed']} echo-srv-in={echo}")
