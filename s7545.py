"""#7545 S140: apm uninstall -g with CODEX_HOME outside HOME. World == rootvars7186 codex cell (policy-ON). install -g --target codex <pkg>,
then uninstall -g <pkg>; full output, byte deltas (HOME + CODEX_HOME), every printed remedy run verbatim. Usage: s7545.py <out> label=bin .."""
import json, re, shlex, sys
sys.path.insert(0, "/opt/ver")
from lib import World
from rootvars7186 import POL, tree
REM = re.compile(r"(?i)\b(?:run|use|try|then)\s+'(apm [^']+)'|`(apm [^`]+)`")
def delta(a, b):
    ks = sorted(set(a) | set(b)); return [f"{k}:{'+' if k not in a else '-' if k not in b else '~'}" for k in ks if a.get(k) != b.get(k)]
def run(lab, b):
    with World("s7545") as w:
        home = w.root / "home"; reloc = w.root / "reloc-codex"; pkg = w.root / "src" / "rvpkg"
        w.write("apm.yml", "name: rvpkg\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: rv-srv\n      registry: false\n      transport: stdio\n      command: echo\n", pkg)
        w.write(".apm/skills/rv-skill/SKILL.md", "---\nname: rv-skill\ndescription: rv skill\n---\nrv\n", pkg)
        w.write(".apm/prompts/rv.prompt.md", "---\ndescription: rv prompt\n---\nrv\n", pkg)
        w.write(".apm/hooks/guard.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "${PLUGIN_ROOT}/scripts/check.sh", "timeout": 5}]}]}}) + "\n", pkg)
        w.write("scripts/check.sh", "#!/bin/sh\nexit 0\n", pkg)
        reloc.mkdir(parents=True); w.env["CODEX_HOME"] = str(reloc); w.env["CI"] = "true"
        pol = w.root / "org-policy.yml"; pol.write_text(POL); w.own()
        w.run(b, "config", "set", "policy-source", str(pol), cwd=home)
        st = w.run(b, "policy", "status", "-g", cwd=home).out
        ps = [l.split("|")[2].strip() for l in st.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")]
        snap = lambda: {**{"HOME/" + k: v for k, v in tree(home, w.root).items()}, **{"CODEX_HOME/" + k: v for k, v in tree(reloc, w.root).items()}}
        steps = []
        def step(name, argv):
            s0 = snap(); r = w.run(b, *argv, cwd=home); s1 = snap()
            out = r.out.replace(str(w.root), "<T>")
            rems = [a or c for a, c in REM.findall(out)]
            steps.append({"step": name, "argv": "apm " + " ".join(argv).replace(str(w.root), "<T>"), "rc": r.rc, "out": out.strip(), "delta": delta(s0, s1), "remedies": rems})
            return r, rems
        r, rems = step("install", ("install", "-g", "--target", "codex", str(pkg)))
        for c in rems:
            if "<" in c: continue
            step(f"remedy(install): {c}", tuple(shlex.split(c.replace("<T>", str(w.root)))[1:]))
        r, rems = step("uninstall", ("uninstall", "-g", str(pkg)))
        for c in rems:
            if "<" in c: continue
            step(f"remedy(uninstall): {c}", tuple(shlex.split(c.replace("<T>", str(w.root)))[1:]))
            step("uninstall (retry)", ("uninstall", "-g", str(pkg)))
        return {"label": lab, "policy": ps, "steps": steps, "final_codex_home": sorted(tree(reloc, w.root)), "lock_left": (home / ".apm" / "apm.lock.yaml").exists()}
res = [run(*s.split("=", 1)) for s in sys.argv[2:]]
json.dump(res, open(sys.argv[1], "w"), indent=1)
for r in res:
    print(f"########## {r['label']} policy={r['policy']} final CODEX_HOME={r['final_codex_home']} lock_left={r['lock_left']}")
    for s in r["steps"]:
        print(f"--- {s['step']} | {s['argv']} | rc={s['rc']} | delta({len(s['delta'])})={s['delta'][:8]} | remedies={s['remedies']}")
        print("\n".join("     " + l[:250] for l in s["out"].splitlines() if l.strip())[:2200])
