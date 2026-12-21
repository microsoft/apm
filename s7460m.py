"""#7460 e32184d8 (single-file dep under SSH, #7435) vs 833d8d75 (R) vs main. Checks the docs claim (install-packages.md:150):
C1 --ssh / APM_GIT_PROTOCOL=ssh / prefer-ssh resolve the ref over SSH FIRST; C2 then HTTPS raw.githubusercontent.com, then the contents
API, AT THAT COMMIT; C3 the anonymous request first, the contents API retried WITH the GitHub token; C5 the printed route
`apm install --ssh <host>/<owner>/<repo>[#ref]` run VERBATIM installs over SSH (-g carries -g, policy-ON). S142: private = 404 (+502).
Usage: s7460m.py <out.json> label=bin ..."""
import json, re, shlex, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm
from s7479m import mask
FILE = "prompts/hello.prompt.md"; BODY = b"---\ndescription: hello prompt\n---\nSay hello.\n"
GH = f"acme/tools/{FILE}"; ADO = f"dev.azure.com/acmeorg/proj/_git/tools/{FILE}"
ROUTE = re.compile(r"(apm install (?:-g )?--ssh \S+)")

def one(w, b, name, argv, env_x=None, ov=None, status=None, cfg_ssh=False, deps=None, scope="project"):
    p = w.project(name, deps); env = w.env(name, env_x or {})
    w.run(b, ["config", "set", "prefer-ssh", "true" if cfg_ssh else "false"], p, env, name + "-pre")
    pol = None
    if scope == "user":
        w.run(b, ["config", "set", "policy-source", w.policy], p, env, name + "-pol")
        st = w.run(b, ["policy", "status", "-g"], p, env, name + "-pst")["stdout"]
        pol = [l.split("|")[2].strip() for l in st.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")]
    old_o, old_s = sshworld._Proxy.overrides, sshworld._Proxy.status_code
    sshworld._Proxy.overrides = ov or []
    if status: sshworld._Proxy.status_code = status
    try:
        av = [a.replace("{pol}", w.policy) for a in argv]
        r = w.run(b, av, p, env, name)
        hdr = [(h["host"], h["line"].split(" ")[1] if " " in h["line"] else h["line"], next((v.split()[0] for k, v in h["headers"] if k.lower() == "authorization"), "-"), h["status"]) for h in sshworld._Proxy.req_headers]
    finally:
        sshworld._Proxy.overrides, sshworld._Proxy.status_code = old_o, old_s
    out = mask(w.norm(r["stdout"], b)); err = mask(w.norm(r["stderr"], b)); t = out + "\n" + err
    t_ssh = min([x[0] for x in r["ssh_server_t"]] or [9e18]); t_https = min([x for x, h in zip(r["https_t"], r["https"]) if "releases/latest" not in h] or [9e18])
    res = {"cell": name, "argv": "apm " + " ".join(argv).replace("{pol}", "<p>"), "rc": r["rc"], "ssh": len(r["ssh_server"]), "ssh_first": t_ssh < t_https,
           "req": [h for h in hdr if "releases/latest" not in h[1]], "lines": [l.strip()[:300] for l in t.splitlines() if l.strip().startswith(("[x]", "[*]", "[+]", "[!]", "+-")) or "HTTPS file API" in l][-6:],
           "route": sorted(set(ROUTE.findall(t))), "policy_g": pol, "non_ascii": any(ord(c) > 126 for c in t),
           "sig": __import__("hashlib").sha256((str(r["rc"]) + out + err).encode()).hexdigest()[:16]}
    if res["route"]:  # C5: run the printed route VERBATIM (same project, same env, upstream unchanged)
        rv = shlex.split(res["route"][0])[1:]
        sshworld._Proxy.overrides = ov or []
        if status: sshworld._Proxy.status_code = status
        try:
            r2 = w.run(b, rv, p, env, name + "-route")
        finally:
            sshworld._Proxy.overrides, sshworld._Proxy.status_code = old_o, old_s
        lock = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
        if scope == "user":
            ul = sshworld.Path(env["HOME"]) / ".apm" / "apm.lock.yaml"; lock = ul.read_text() if ul.exists() else lock
        res["route_run"] = {"argv": res["route"][0], "rc": r2["rc"], "ssh": len(r2["ssh_server"]), "locked_commit": re.findall(r"resolved_commit: *'?([0-9a-f]{40})", lock)[:1] == [w.commit],
                            "lines": [l.strip()[:200] for l in mask(w.norm(r2["stdout"] + r2["stderr"], b)).splitlines() if l.strip().startswith(("[x]", "[*]"))][-2:]}
    return res

def cells(w, b):
    sha = w.commit; out = []
    raw_ok = [("raw.githubusercontent.com", "/acme/tools/", 200, BODY)]
    tok_ok = [("api.github.com", "/repos/acme/tools/contents/", 200, BODY, "token")]
    for sp, extra, cfg in (("flag", ["--ssh"], False), ("env", [], False), ("config", [], True)):
        env_x = {"APM_GIT_PROTOCOL": "ssh"} if sp == "env" else {}
        out.append({**one(w, b, f"pub-{sp}", ["install", *extra, "--policy", "{pol}", GH], env_x, raw_ok, cfg_ssh=cfg), "scenario": "public", "spelling": sp, "sha": sha})
        out.append({**one(w, b, f"tok-{sp}", ["install", *extra, "--policy", "{pol}", GH], {**env_x, "GITHUB_APM_PAT": "ghp_" + "a" * 36}, tok_ok, cfg_ssh=cfg), "scenario": "token", "spelling": sp, "sha": sha})
        out.append({**one(w, b, f"priv-{sp}", ["install", *extra, "--policy", "{pol}", GH], {**env_x, "GITHUB_APM_PAT": "ghp_" + "a" * 36}, None, cfg_ssh=cfg), "scenario": "private-404", "spelling": sp, "sha": sha})
    out.append({**one(w, b, "priv-flag-502", ["install", "--ssh", "--policy", "{pol}", GH], {"GITHUB_APM_PAT": "ghp_" + "a" * 36}, None, status=502), "scenario": "private-502", "spelling": "flag", "sha": sha})
    out.append({**one(w, b, "priv-ref", ["install", "--ssh", "--policy", "{pol}", GH + "#v1.0.0"]), "scenario": "private-404-ref", "spelling": "flag", "sha": sha})
    out.append({**one(w, b, "priv-g", ["install", "-g", "--ssh", GH], scope="user"), "scenario": "private-404-g", "spelling": "flag", "sha": sha})
    out.append({**one(w, b, "ado-priv", ["install", "--ssh", "--policy", "{pol}", ADO]), "scenario": "ado-private-404", "spelling": "flag", "sha": sha})
    out.append({**one(w, b, "ctl-nossh-priv", ["install", "--policy", "{pol}", GH], {"GITHUB_APM_PAT": "ghp_" + "a" * 36}), "scenario": "control-no-ssh", "spelling": "-", "sha": sha})
    return out

if __name__ == "__main__":
    res = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1); w = World(lab + "-7460m")
        try:
            res[lab] = cells(w, b)
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
