"""#7552 (Fixes #7511): s7045 shapes + policy-ON (APM_POLICY_SOURCE, block) + I2 repeat-install full-world byte no-op
(excluding only ~/.apm/verdicts/<hash>.json + ~/.apm/verdict.key) + normalized full tree per step for the main compare.
S140 #7045 comment 7913424491 (yogeek): audit --ci "recorded skill subset path(s) not found in package tree" for an Agent
Plugin dependency with a skills: selection, while install and install --frozen pass (I3). Hermetic: local path dep, every
HTTP(S) request goes to a logging dead proxy. Usage: s7045.py <out.json> label=bin ..."""
import hashlib, json, re, socket, sys, threading
sys.path.insert(0, "/opt/ver")
from lib import World
import safe_rm
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
SHAPES = [  # name, targets, skills (None = no skills: key)
    ("a-skip-claude", ["claude"], ["two"]), ("a-ctl-claude", ["claude"], None),
    ("b-deploy-copilot", ["copilot"], ["two"]), ("b-ctl-copilot", ["copilot"], None),
    ("c-both", ["claude", "copilot"], ["two"]), ("c-ctl-both", ["claude", "copilot"], None),
    ("a2-skip-mixed", ["claude"], ["two"]), ("a2-ctl-mixed", ["claude"], None)]
EGRESS = []
def proxy():
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", 0)); s.listen(50)
    def loop():
        while True:
            c, _ = s.accept()
            try:
                EGRESS.append(c.recv(300).split(b"\r\n")[0].decode("ascii", "replace"))
            except Exception:
                pass
            c.close()
    threading.Thread(target=loop, daemon=True).start()
    return s.getsockname()[1]
PORT = proxy()
POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
SKIP = re.compile(r"(^|/)(\.cache|cache|tmp|xdg-cache|\.local/state/gh)(/|$)|home/\.apm/verdicts/[^/]+\.json$|home/\.apm/verdict\.key$")
def full(base, w):
    out = {}
    for p in sorted(list(base.rglob("*")) + list((w.root / "home").rglob("*"))):
        rel = str(p.relative_to(w.root))
        if SKIP.search(rel) or not p.is_file():
            continue
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return out
def norm(base, w):
    out = {}
    for rel, h in full(base, w).items():
        if rel.endswith((".lock", "apm.lock.yaml", "installation")) or "/installs/" in rel or "receipt" in rel:
            h = "-"
        out[re.sub(r"[0-9a-f]{16,}", "<H>", rel)] = h
    return out
def snap(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()[:12] for p in root.rglob("*") if p.is_file() and "apm_modules" not in p.parts and p.name != "apm.yml"}

def cell(w, b, name, targets, skills):
    base = w.root / name; plug = base / "plug"; proj = base / "proj"
    w.write("plugin.json", json.dumps({"$schema": SCHEMA, "name": "ap", "description": "d"}), plug)
    for n in ("one", "two"):
        w.write(f"skills/{n}/SKILL.md", f"---\nname: {n}\ndescription: {n} skill.\n---\n{n}\n", plug)
    dep = "    - path: ../plug\n" + (f"      skills: [{', '.join(skills)}]\n" if skills else "")
    if "mixed" in name:  # the PR shape: a second, deployable APM dependency beside the target-skipped Agent Plugin
        lib = base / "lib"
        w.write("apm.yml", "name: lib\nversion: 1.0.0\ndescription: lib\n", lib)
        w.write(".apm/skills/build/SKILL.md", "---\nname: build\ndescription: build skill.\n---\nbuild\n", lib)
        dep = "    - path: ../lib\n" + dep
    w.write("apm.yml", f"name: consumer\nversion: 1.0.0\ndescription: Consumer.\nlicense: MIT\ntargets: [{', '.join(targets)}]\ndependencies:\n  apm:\n{dep}", proj)
    (w.root / "org-policy.yml").write_text(POLICY)
    w.own()
    env = {"APM_POLICY_SOURCE": str(w.root / "org-policy.yml"), "HTTPS_PROXY": f"http://127.0.0.1:{PORT}", "HTTP_PROXY": f"http://127.0.0.1:{PORT}", "https_proxy": f"http://127.0.0.1:{PORT}", "http_proxy": f"http://127.0.0.1:{PORT}", "NO_PROXY": "", "no_proxy": ""}
    res = {"label": None, "shape": name, "targets": targets, "skills": skills, "steps": []}
    res["trees"] = {}
    for i, argv in enumerate((("install",), ("install",), ("install", "--frozen"), ("audit", "--ci"))):
        e0 = len(EGRESS); r = w.run(b, *argv, cwd=proj, env=env)
        res["trees"][str(i)] = norm(base, w); f = full(base, w)
        if i == 0: f0 = f
        if i == 1:
            res["I2"] = sorted(k for k in set(f) | set(f0) if f.get(k) != f0.get(k))
        out = r.out.replace(str(w.root), "<W>")
        res["steps"].append({"cmd": "apm " + " ".join(argv), "rc": r.rc, "out": [l.rstrip()[:260] for l in out.splitlines() if l.strip()], "egress": EGRESS[e0:]})
        if argv == ("install",):
            res["deployed_after_install"] = sorted(snap(proj))
    lockp = proj / "apm.lock.yaml"
    res["lock"] = lockp.read_text()[:3000] if lockp.exists() else None
    mods = proj / "apm_modules"
    res["apm_modules_skill_md"] = sorted(str(p.relative_to(proj)) for p in mods.rglob("SKILL.md")) if mods.exists() else []
    res["apm_modules_plugin_json"] = sorted(str(p.relative_to(proj)) for p in mods.rglob("plugin.json")) if mods.exists() else []
    return res

def one(lab, b):
    w = World("s7045-" + lab); out = []
    try:
        for name, t, s in SHAPES:
            r = cell(w, b, name, t, s); r["label"] = lab; out.append(r)
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    return out

allr = [x for s in sys.argv[2:] for x in one(*s.split("=", 1))]
json.dump(allr, open(sys.argv[1], "w"), indent=1)
for r in allr:
    print(f"=== {r['label']} {r['shape']} targets={r['targets']} skills={r['skills']} :: " + " | ".join(f"{st['cmd']} rc={st['rc']}" for st in r["steps"]) + f" | egress={sum(len(st['egress']) for st in r['steps'])} | I2={r['I2'] or 'noop'}")
