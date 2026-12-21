"""#7563 468d8550 (removes the eager apm_modules mkdir) vs main 3b47f627. sshworld, policy-ON (project --policy; -g policy-source).
(1) empty-lock --frozen leaves HOME/project byte-unchanged; (2) materializing shapes x {project, -g}: install / --frozen / audit --ci /
uninstall == main on rc + normalized tree; dry-run creates nothing; deps update; APM_NO_CACHE=1; (3) a failing mid-fetch install.
Usage: s7563.py <out> label=bin .."""
import hashlib, json, os, re, subprocess, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm
BODY = b"---\ndescription: hello prompt\n---\nSay hello.\n"
SKIP = re.compile(r"(^|/)(\.cache|cache|tmp|git_trace\.log|strace\.log|\.local/state/gh)(/|$)|\.apm/verdicts/[^/]+\.json$|\.apm/verdict\.key$")
HEX = re.compile(r"[0-9a-f]{32,64}")
def tree(root, w):
    out = {}
    if not root.exists(): return out
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if SKIP.search(rel): continue
        if p.is_dir():
            out[HEX.sub("<H>", rel) + "/"] = "d"; continue
        data = p.read_bytes().replace(str(w.root).encode(), b"<T>")
        out[HEX.sub("<H>", rel)] = "-" if (rel.endswith(("apm.lock.yaml", "installation", "config.json", ".apm-lifecycle.lock")) or "deployment-receipts/" in rel) else hashlib.sha256(HEX.sub("<H>", data.decode("utf-8", "replace")).encode()).hexdigest()[:10]
    return out
def pkgs(w):
    lp = w.root / "src" / "localpkg"; (lp / ".apm/skills/lp-skill").mkdir(parents=True, exist_ok=True)
    (lp / "apm.yml").write_text("name: localpkg\nversion: 1.0.0\n"); (lp / ".apm/skills/lp-skill/SKILL.md").write_text("---\nname: lp-skill\ndescription: lp\n---\nlp\n")
    mp = w.root / "src" / "mcponly"; mp.mkdir(parents=True, exist_ok=True)
    (mp / "apm.yml").write_text("name: mcponly\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: m-srv\n      registry: false\n      transport: stdio\n      command: echo\n")
    return lp, mp
def bundle(w, b, lp):
    d = w.root / "dist"
    if not (d / "localpkg-1.0.0").exists():
        env = w.env("packer"); w.run(b, ["install", "--policy", w.policy], lp, env, "packer-i"); w.run(b, ["pack", "-o", str(d)], lp, env, "packer")
    return d / "localpkg-1.0.0"
def run_shape(w, b, lab, name, dep, scope, extra_env=None):
    env = w.env(name, extra_env or {}); home = sshworld.Path(env["HOME"])
    p = w.project(name, None if scope == "user" else [dep]); g = ["-g"] if scope == "user" else []
    w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
    if scope == "user":
        w.run(b, ["config", "set", "policy-source", w.policy], p, env, name + "-pol")
        (home / ".apm").mkdir(parents=True, exist_ok=True); (home / ".apm/apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - {dep}\n")
    pol = [] if scope == "user" else ["--policy", w.policy]
    steps = []
    snap = lambda: {"P": tree(p, w), "H": tree(home, w)}
    s0 = snap(); r = w.run(b, ["install", *g, "--dry-run", *pol, "--ssh"], p, env, name + "-dry"); s1 = snap()
    steps.append({"step": "install --dry-run", "rc": r["rc"], "created": sorted(set(s1["P"]) - set(s0["P"])) + sorted("~/" + k for k in set(s1["H"]) - set(s0["H"]))})
    for st, argv in (("install", ["install", *g, *pol, "--ssh"]), ("install --frozen", ["install", *g, "--frozen", *pol, "--ssh"]),
                     ("deps update", ["deps", "update", *g]) if scope == "project" else ("deps list", ["deps", "list", *g]),
                     ("audit --ci", ["audit", "--ci"]), ("uninstall", ["uninstall", *g, dep.split("#")[0] if not dep.startswith("path") else dep])):
        r = w.run(b, argv, p if scope == "project" else home, env, name + "-" + st.replace(" ", ""))
        steps.append({"step": st, "rc": r["rc"], "tree": snap(), "x": [l.strip()[:200] for l in (r["stdout"] + r["stderr"]).replace(str(w.root), "<T>").splitlines() if "[x]" in l][:2]})
    return {"label": lab, "shape": name, "scope": scope, "steps": steps}
def empty_frozen(w, b, lab, scope):
    name = f"empty-{scope}"; env = w.env(name); home = sshworld.Path(env["HOME"]); p = w.project(name, None)
    w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
    g = ["-g"] if scope == "user" else []
    if scope == "user":
        w.run(b, ["config", "set", "policy-source", w.policy], p, env, name + "-pol")
        (home / ".apm").mkdir(parents=True, exist_ok=True); (home / ".apm/apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [copilot]\n")
    pol = [] if scope == "user" else ["--policy", w.policy]
    r0 = w.run(b, ["install", *g, *pol], p, env, name + "-seed")
    mods = (home / ".apm/apm_modules") if scope == "user" else (p / "apm_modules")
    if mods.exists(): subprocess.run(["rmdir", str(mods)])
    s0 = {"P": tree(p, w), "H": tree(home, w)}
    r = w.run(b, ["install", *g, "--frozen", *pol], p, env, name)
    s1 = {"P": tree(p, w), "H": tree(home, w)}
    return {"label": lab, "shape": name, "seed_rc": r0["rc"], "rc": r["rc"], "apm_modules_after": mods.exists(),
            "created": sorted(k for k in set(s1["P"]) | set(s1["H"]) if (k in s1["P"] and k not in s0["P"]) or (k in s1["H"] and k not in s0["H"])),
            "lock_exists": ((home / ".apm/apm.lock.yaml") if scope == "user" else (p / "apm.lock.yaml")).exists()}
def midfail(w, b, lab):
    lp, _ = pkgs(w); name = "midfail"; p = w.project(name, [f"path: {lp}", "acme/missing"]); env = w.env(name)
    # rewrite as a valid list (path entry needs mapping form)
    (p / "apm.yml").write_text(f"name: midfail\nversion: 1.0.0\ntargets:\n  - copilot\ndependencies:\n  apm:\n    - path: {lp}\n    - acme/missing\n")
    w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
    r = w.run(b, ["install", "--policy", w.policy], p, env, name)
    mods = p / "apm_modules"
    return {"label": lab, "shape": name, "rc": r["rc"], "apm_modules": sorted(str(x.relative_to(p)) for x in mods.rglob("*")) if mods.exists() else None,
            "x": [l.strip()[:200] for l in (r["stdout"] + r["stderr"]).replace(str(w.root), "<T>").splitlines() if "[x]" in l][:3], "tree": tree(p, w)}
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-7563"); rows = []
    sshworld._Proxy.overrides = [("raw.githubusercontent.com", "/acme/tools/", 200, BODY)]
    try:
        lp, mp = pkgs(w); bd = bundle(w, b, lp)
        for scope in ("project", "user"):
            rows.append(empty_frozen(w, b, lab, scope))
            for nm, dep in (("git", "acme/tools"), ("localpath", str(lp)), ("vfile", "acme/tools/prompts/hello.prompt.md"),
                            ("bundle", str(bd)), ("mcponly", str(mp)), ("subdir", "acme/tools/skills/ado-ssh-skill")):
                rows.append(run_shape(w, b, lab, f"{nm}-{scope}", dep, scope))
        rows.append(run_shape(w, b, lab, "git-project-nocache", "acme/tools", "project", {"APM_NO_CACHE": "1"}))
        rows.append(midfail(w, b, lab))
        res[lab] = rows
    finally:
        sshworld._Proxy.overrides = []; w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
H, M = res[list(res)[0]], res[list(res)[1]]
for h, m in zip(H, M):
    if "steps" in h:
        for sh, sm in zip(h["steps"], m["steps"]):
            same = sh["rc"] == sm["rc"] and sh.get("tree") == sm.get("tree") and sh.get("created") == sm.get("created")
            print(f"{h['shape']:22} {sh['step']:18} head rc={sh['rc']} main rc={sm['rc']} {'==' if same else 'DIFF'}" + (f" created head={sh['created']} main={sm['created']}" if "created" in sh else "") + (f" x={sh['x'][:1]}" if sh.get('x') else ""))
    else:
        print(f"{h['shape']:22} head rc={h['rc']} main rc={m['rc']} | head: {({k: h[k] for k in ('apm_modules_after', 'created', 'apm_modules') if k in h})} | main: {({k: m[k] for k in ('apm_modules_after', 'created', 'apm_modules') if k in m})}")
