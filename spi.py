"""Localize the Real Harness pi 1.6.0 red (pi-normal-user / pi-worktree-user): `apm install -g --target pi <local package>` with
HOME=<root>/home and PI_CODING_AGENT_DIR=<root>/pi-agent (outside HOME). Harness-exact (--no-policy) + policy-ON (policy-source).
APM_DEBUG=1 for the traceback. Usage: spi.py <out.json> label=bin ..."""
import json, re, subprocess, sys
sys.path.insert(0, "/opt/ver")
from lib import World
POL = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
def world_run(lab, b, env_kind, policy):
    with World("spi") as w:
        home = w.root / "home"; agent = w.root / "pi-agent"; src = w.root / "src" / "rh-plugin"
        w.write("apm.yml", 'name: rh-plugin\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: rh-probe\n      registry: false\n      transport: stdio\n      command: node\n      args: ["probe.js"]\n', src)
        w.write(".apm/skills/rh-skill/SKILL.md", "---\nname: rh-skill\ndescription: RH_PROBE_SKILL marker skill\n---\n\nReply RH_PROBE.\n", src)
        w.write(".apm/prompts/rh-prompt.prompt.md", "---\ndescription: RH_PROBE_PROMPT marker prompt\n---\n\nReply RH_PROBE_PROMPT.\n", src)
        cons = w.root / "work" / "consumer"; cons.mkdir(parents=True)
        g = lambda *a, cwd=cons: subprocess.run(["git", *a], cwd=cwd, env={**w.env, "GIT_AUTHOR_NAME": "rh", "GIT_AUTHOR_EMAIL": "rh@x", "GIT_COMMITTER_NAME": "rh", "GIT_COMMITTER_EMAIL": "rh@x"}, capture_output=True, text=True)
        g("init", "-q", "-b", "main"); (cons / "README").write_text("x\n"); g("add", "-A"); g("commit", "-q", "-m", "seed")
        root = cons
        if env_kind == "worktree":
            wt = w.root / "work" / "consumer-wt"; g("worktree", "add", "-q", "-b", "wt", str(wt)); root = wt
        w.env["PI_CODING_AGENT_DIR"] = str(agent); w.env["APM_DEBUG"] = "1"; w.env["CI"] = "true"
        w.own()
        pol = None
        if policy:
            p = w.root / "org-policy.yml"; p.write_text(POL); w.own()
            w.run(b, "config", "set", "policy-source", str(p), cwd=root)
            st = w.run(b, "policy", "status", "-g", cwd=root).out
            pol = [l.split("|")[2].strip() for l in st.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")]
        argv = ["install", "-g"] + ([] if policy else ["--no-policy"]) + ["--target", "pi", str(src)]
        r = w.run(b, *argv, cwd=root)
        out = r.out.replace(str(w.root), "<T>")
        tb = [l for l in out.splitlines() if "Traceback" in l or 'File "' in l or "Error" in l][-12:]
        return {"label": lab, "env": env_kind, "policy": policy, "policy_status": pol, "argv": "apm " + " ".join(argv).replace(str(w.root), "<T>"), "rc": r.rc,
                "x_lines": [l.strip() for l in out.splitlines() if "[x]" in l][:4], "tb": tb, "tail": out.strip().splitlines()[-8:],
                "agent_dir_files": sorted(str(p.relative_to(agent)) for p in agent.rglob("*") if p.is_file())[:12] if agent.exists() else None}
res = []
for s in sys.argv[2:]:
    lab, b = s.split("=", 1)
    for env_kind in ("normal", "worktree"):
        for policy in (False, True):
            res.append(world_run(lab, b, env_kind, policy))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for r in res:
    print(f"##### {r['label']} {r['env']}-user policy={'ON '+str(r['policy_status']) if r['policy'] else 'off(harness --no-policy)'} rc={r['rc']}")
    print("   x:", r["x_lines"][:2]); print("   agent files:", r["agent_dir_files"])
    if r["rc"] != 0: print("   tb:", r["tb"][-6:])
