"""#7517 0d0c4e2f (Fixes #7454, #7469, #7486) vs 1f682663, sshworld, policy ON, S142 realistic upstreams.
(A) gitlab/generic/ado-server: install --ssh, then install --ssh --update: ZERO :443 and zero git-remote-https on the update (github control).
(B) github virtual file + subdir: --ssh vs APM_GIT_PROTOCOL=ssh vs prefer-ssh config: same rc, ssh targets, https log, final lines.
(#7486) CLI arg owner/repo + github.com/owner/repo, project + -g, 404 / 401 bad token / 404 token-without-access: installs over SSH,
no credential advice. Controls: no SSH preference (API probe still fails), --update without --ssh keeps HTTPS preflight.
Usage: s7517.py <out.json> label=bin ..."""
import hashlib, json, re, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm
from s7479m import mask
ADV = re.compile(r"GITHUB_APM_PAT|GITHUB_TOKEN|gh auth|credential helper|No token available|To fix", re.I)

def run(w, b, name, argv, p, env, key="good", status=None):
    old = sshworld._Proxy.status_code
    if status: sshworld._Proxy.status_code = status
    try:
        r = w.run(b, [a.format(pol=w.policy) for a in argv], p, env, name, key=key)
    finally:
        sshworld._Proxy.status_code = old
    tr = w.root / "cells" / name.split("#")[0] / "git_trace.log"
    out = mask(w.norm(r["stdout"], b)); err = mask(w.norm(r["stderr"], b)); t = out + "\n" + err
    https = [h for h in r["https"] if "releases/latest" not in h]
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    return {"cell": name, "argv": "apm " + " ".join(argv).replace("{pol}", "<p>"), "rc": r["rc"], "https": https,
            "connect_443": [h for h in https if h.startswith("CONNECT")], "ssh_server": r["ssh_server"],
            "final": [l for l in lines if l.startswith(("[+]", "[x]", "[*]", "+-"))][-4:], "advice": [l[:200] for l in lines if ADV.search(l)],
            "tail": lines[-6:], "non_ascii": any(ord(c) > 126 for c in t),
            "remote_https": tr.read_text().count("git-remote-https") if tr.exists() else 0,
            "sig": hashlib.sha256((str(r["rc"]) + out + "\0" + err + "\0" + json.dumps(https)).encode()).hexdigest()[:16]}

def fresh(w, b, name, deps=None, extra=None):
    p = w.project(name, deps); env = w.env(name, extra or {})
    w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
    return p, env

def cells(w, b):
    out = []
    for host, spec, env_x in (("gitlab", "gitlab.com/acme/tools", {}), ("generic", "gitea.example.org/acme/tools", {}),
                              ("adosrv", "ado.corp.test/acmeorg/proj/_git/tools", {"APM_ADO_HOSTS": "ado.corp.test"}),
                              ("github-control", "github.com/acme/tools", {})):
        p, env = fresh(w, b, f"A-{host}", [spec], env_x)
        r1 = run(w, b, f"A-{host}#install", ["install", "--ssh", "--policy", "{pol}"], p, env); r1["role"] = "A-install"; out.append(r1)
        r2 = run(w, b, f"A-{host}#update", ["install", "--ssh", "--update", "--policy", "{pol}"], p, env); r2["role"] = "A-update"; out.append(r2)
        if host != "github-control":
            p, env = fresh(w, b, f"Actl-{host}", [spec], env_x)
            run(w, b, f"Actl-{host}#install", ["install", "--allow-protocol-fallback", "--ssh", "--policy", "{pol}"], p, env)
            r3 = run(w, b, f"Actl-{host}#update-nossh", ["install", "--update", "--policy", "{pol}"], p, env); r3["role"] = "A-ctl-update-nossh"; out.append(r3)
    for vid, spec in (("github-file", "acme/tools/prompts/hello.prompt.md"), ("github-subdir", "acme/tools/skills/ado-ssh-skill"),
                      ("ado-file-control", "dev.azure.com/acmeorg/proj/_git/tools/prompts/hello.prompt.md")):
        for sp in ("flag", "env", "config"):
            p, env = fresh(w, b, f"B-{vid}-{sp}", None, {"APM_GIT_PROTOCOL": "ssh"} if sp == "env" else None)
            if sp == "config":
                w.run(b, ["config", "set", "prefer-ssh", "true"], p, env, f"B-{vid}-{sp}-cfg")
            argv = ["install"] + (["--ssh"] if sp == "flag" else []) + ["--policy", "{pol}", spec]
            r = run(w, b, f"B-{vid}-{sp}", argv, p, env); r["role"] = f"B-{vid}"; r["spelling"] = sp; out.append(r)
    for vid, scope, form, status, tok in (("owner-repo-404", "project", "acme/tools", 404, None), ("github-com-404", "project", "github.com/acme/tools", 404, None),
                                          ("user-owner-repo-404", "user", "acme/tools", 404, None), ("user-github-com-404", "user", "github.com/acme/tools", 404, None),
                                          ("owner-repo-401-bad-token", "project", "acme/tools", 401, "ghp_" + "b" * 36),
                                          ("owner-repo-404-token-without-access", "project", "acme/tools", 404, "ghp_" + "f" * 36)):
        p, env = fresh(w, b, f"K-{vid}", None, {"GITHUB_APM_PAT": tok} if tok else None)
        if scope == "user":  # STANDING RULE: -g policy-ON via policy-source + policy status -g
            w.run(b, ["config", "set", "policy-source", str(w.policy)], p, env, f"K-{vid}-pol")
            ps = w.run(b, ["policy", "status", "-g"], p, env, f"K-{vid}-pst")
            gst = [l for l in ps["stdout"].splitlines() if "Enforcement" in l or "Outcome" in l]
        argv = ["install"] + (["-g", "--ssh", form] if scope == "user" else ["--ssh", "--policy", "{pol}", form])
        r = run(w, b, f"K-{vid}", argv, p, env, status=status); r["role"] = "K7486"
        if scope == "user": r["policy_status_g"] = gst
        out.append(r)
    p, env = fresh(w, b, "K-keyrefused")
    r = run(w, b, "K-keyrefused", ["install", "--ssh", "--policy", "{pol}", "acme/tools"], p, env, key="bad"); r["role"] = "K-keyrefused"; out.append(r)
    p, env = fresh(w, b, "K-ctl-nossh")
    r = run(w, b, "K-ctl-nossh", ["install", "--policy", "{pol}", "acme/tools"], p, env); r["role"] = "K-ctl-nossh"; out.append(r)
    return out

if __name__ == "__main__":
    res = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1); w = World(lab + "-7517")
        try:
            res[lab] = cells(w, b)
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
