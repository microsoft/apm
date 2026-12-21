"""#7186 gate row family (VER 16:3x): user-scope install with each harness user-root variable (src/apm_cli/integration/user_root_paths.py)
pointed OUTSIDE HOME (a sibling dir under <T>). Policy-ON (-g: config set policy-source + policy status -g == found/block).
Steps: install -g --target <h> <pkg>; install -g --frozen; audit --ci (cwd HOME); uninstall -g <pkg>. Scored == main (rc + tree).
Tree: relative paths + sha of HOME and the relocated root, excluding the by-design verified-state record (.apm/verdicts/*.json,
.apm/verdict.key), caches, and lockfile/installation-identity bytes (their PATHS still compared).
Usage: rootvars7186.py <out.json> <cand-bin> <main-bin>"""
import hashlib, json, re, sys
sys.path.insert(0, "/opt/ver")
from lib import World
POL = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
VARS = {"claude": "CLAUDE_CONFIG_DIR", "hermes": "HERMES_HOME", "codex": "CODEX_HOME", "pi": "PI_CODING_AGENT_DIR", "opencode": "XDG_CONFIG_HOME", "copilot": "COPILOT_HOME"}
SKIPRX = re.compile(r"(^|/)(\.cache|tmp)(/|$)|^\.apm/verdicts/[^/]+\.json$|^\.apm/verdict\.key$")
NOHASH = re.compile(r"(apm\.lock\.yaml|\.apm-local/installation|\.apm-lifecycle\.lock|config\.json|update-check)$")

HEXRX = re.compile(r"[0-9a-f]{32,64}")

def tree(root, world):
    """World-normalized: the world root -> <T> in content before hashing; hex (path-hash) names/ids -> <H>."""
    out = {}
    if not root.exists(): return out
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if SKIPRX.search(rel) or not p.is_file(): continue
        key = HEXRX.sub("<H>", rel)
        if NOHASH.search(rel):
            out[key] = "-"; continue
        data = p.read_bytes().replace(str(world).encode(), b"<T>")
        out[key] = hashlib.sha256(HEXRX.sub("<H>", data.decode("utf-8", "replace")).encode()).hexdigest()[:10]
    return out

def cell(b, harness):
    var = VARS[harness]
    with World("rv7186") as w:
        home = w.root / "home"; reloc = w.root / ("xdg" if var == "XDG_CONFIG_HOME" else f"reloc-{harness}")
        pkg = w.root / "src" / "rvpkg"
        w.write("apm.yml", "name: rvpkg\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: rv-srv\n      registry: false\n      transport: stdio\n      command: echo\n", pkg)
        w.write(".apm/skills/rv-skill/SKILL.md", "---\nname: rv-skill\ndescription: rv skill\n---\nrv\n", pkg)
        w.write(".apm/prompts/rv.prompt.md", "---\ndescription: rv prompt\n---\nrv\n", pkg)
        w.write(".apm/hooks/guard.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "${PLUGIN_ROOT}/scripts/check.sh", "timeout": 5}]}]}}) + "\n", pkg)
        w.write("scripts/check.sh", "#!/bin/sh\nexit 0\n", pkg)
        reloc.mkdir(parents=True, exist_ok=True)
        w.env[var] = str(reloc); w.env["CI"] = "true"
        pol = w.root / "org-policy.yml"; pol.write_text(POL); w.own()
        w.run(b, "config", "set", "policy-source", str(pol), cwd=home)
        st = w.run(b, "policy", "status", "-g", cwd=home).out
        ps = [l.split("|")[2].strip() for l in st.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")]
        steps = []
        for name, argv in (("install", ("install", "-g", "--target", harness, str(pkg))), ("install --frozen", ("install", "-g", "--frozen")),
                           ("audit --ci", ("audit", "--ci")), ("uninstall", ("uninstall", "-g", str(pkg)))):
            r = w.run(b, *argv, cwd=home)
            out = r.out.replace(str(w.root), "<T>")
            steps.append({"step": name, "rc": r.rc, "x": [l.strip()[:220] for l in out.splitlines() if "[x]" in l][:3],
                          "tree_home": tree(home, w.root), "tree_reloc": tree(reloc, w.root)})
        return {"harness": harness, "var": var, "policy": ps, "steps": steps}

def main():
    out, cand, mainb = sys.argv[1], sys.argv[2], sys.argv[3]
    res = {h: {"cand": cell(cand, h), "main": cell(mainb, h)} for h in VARS}
    json.dump(res, open(out, "w"), indent=1)
    nfail = 0
    for h, d in res.items():
        c, m = d["cand"], d["main"]
        for sc, sm in zip(c["steps"], m["steps"]):
            same = sc["rc"] == sm["rc"] and sc["tree_home"] == sm["tree_home"] and sc["tree_reloc"] == sm["tree_reloc"]
            nfail += not same
            why = "" if same else (f" rc {sm['rc']}->{sc['rc']}" if sc["rc"] != sm["rc"] else "") + (" tree!=" if sc["tree_home"] != sm["tree_home"] or sc["tree_reloc"] != sm["tree_reloc"] else "")
            print(f"rootvar\t{h}\t{d['cand']['var']}\t{sc['step']}\trc={sc['rc']}\tmain={sm['rc']}\t{'PASS' if same else 'FAIL' + why}\tpolicy={c['policy']}/{m['policy']}\t{(sc['x'] or [''])[0][:160]}", flush=True)
    print(f"# rootvars cells={sum(len(d['cand']['steps']) for d in res.values())} FAIL={nfail}", flush=True)

if __name__ == "__main__":
    main()
