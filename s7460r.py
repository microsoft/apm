"""#7460 315e0048 (QL 19:41 (a)/(ii) fold) vs main 3b47f627. sshworld (roots /tmp), policy-ON, S142 404 upstream.
Pinned github #main + pinned ADO with a space in the path: probe CAUSE first, then the route sentence (SSH reached the repo),
route run VERBATIM converges. SSH-refused: cause only, no route. J39: HTTPS 503: step 1 refuses + route, step 2 verbatim installs
over SSH (lock at the origin commit, 0 HTTPS to the repo). Egress: git ls-remote count per run (GIT_TRACE). Controls == main.
Usage: s7460r.py <out.json> label=bin ..."""
import hashlib, json, re, shlex, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm
from s7479m import mask

FILE = "prompts/hello.prompt.md"; BODY = b"---\ndescription: hello prompt\n---\nSay hello.\n"
GH = f"acme/tools/{FILE}"; ADO_SP = "dev.azure.com/acmeorg/proj/_git/tools/prompts/my file.prompt.md"
ROUTE = re.compile(r"(apm install (?:-g )?--ssh \S+)")
REPO_HOSTS = ("github.com", "raw.githubusercontent.com", "api.github.com", "dev.azure.com")


def run1(w, b, name, argv, p, env, ov=None, status=None):
    old_o, old_s = sshworld._Proxy.overrides, sshworld._Proxy.status_code
    sshworld._Proxy.overrides = ov or []
    if status: sshworld._Proxy.status_code = status
    try:
        r = w.run(b, argv, p, env, name)
    finally:
        sshworld._Proxy.overrides, sshworld._Proxy.status_code = old_o, old_s
    tr = (w.root / "cells" / name / "git_trace.log")
    trace = tr.read_text() if tr.exists() else ""
    lsr = [l.split("trace: built-in: ")[-1][:200] for l in trace.splitlines() if "built-in: git ls-remote" in l]
    t = mask(w.norm(r["stdout"] + "\n" + r["stderr"], b))
    repo_https = [h for h in r["https"] if "releases/latest" not in h and any(x in h for x in REPO_HOSTS) and not h.startswith("CONNECT api.github.com")]
    return r, t, lsr, repo_https


def cell(w, b, name, spec, ssh_mode=None, ov=None, status=None, deps=None, cli=True):
    p = w.project(name, deps); env = w.env(name, {"VER_SSH_MODE": ssh_mode} if ssh_mode else {})
    w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
    argv = ["install", "--ssh", "--policy", w.policy] + ([spec] if cli and spec else [])
    r, t, lsr, rh = run1(w, b, name, argv, p, env, ov, status)
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    x = [l for l in lines if l.startswith(("[x]", "+-")) or "HTTPS file API" in l]
    joined = " ".join(lines)
    i_api = joined.find("HTTPS file API"); i_route = joined.find("apm install --ssh")
    res = {"cell": name, "argv": "apm " + " ".join(argv).replace(w.policy, "<p>"), "rc": r["rc"], "ssh_upload_pack": len(r["ssh_server"]),
           "ls_remote": len(lsr), "ls_remote_argv": lsr, "repo_https": rh, "x_lines": [l[:420] for l in x][-6:],
           "route": sorted(set(ROUTE.findall(joined))), "file_api_sentence": i_api >= 0,
           "cause_first": (i_api > 0 and joined[:i_api].count("[x]") + joined[:i_api].count("+-") > 0) if i_api >= 0 else None,
           "sig": hashlib.sha256((str(r["rc"]) + t).encode()).hexdigest()[:16]}
    if res["route"]:
        rv = shlex.split(res["route"][0])[1:] + ["--policy", w.policy]
        r2, t2, lsr2, rh2 = run1(w, b, name + "-route", rv, p, env, ov, status)
        lock = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
        res["route_run"] = {"argv": res["route"][0], "rc": r2["rc"], "ssh_upload_pack": len(r2["ssh_server"]), "ls_remote": len(lsr2),
                            "repo_https": rh2, "locked_origin_commit": re.findall(r"resolved_commit: *'?([0-9a-f]{40})", lock)[:1] == [w.commit],
                            "tail": [l.strip()[:200] for l in t2.splitlines() if l.strip().startswith(("[x]", "[*]", "[+]"))][-2:]}
    return res


def cells(w, b):
    raw_ok = [("raw.githubusercontent.com", "/acme/tools/", 200, BODY)]
    return [
        cell(w, b, "gh-pinned-main", GH + "#main"),
        cell(w, b, "ado-pinned-space", ADO_SP + "#main"),
        cell(w, b, "gh-ssh-refused", GH + "#main", ssh_mode="refused"),
        cell(w, b, "ado-ssh-refused", ADO_SP + "#main", ssh_mode="refused"),
        cell(w, b, "j39-https-503", GH, status=503),
        cell(w, b, "ctl-package-ssh", "acme/tools"),
        cell(w, b, "ctl-file-public-raw200", GH + "#main", ov=raw_ok),
        cell(w, b, "ctl-package-ado-ssh", "dev.azure.com/acmeorg/proj/_git/tools"),
    ]


if __name__ == "__main__":
    res = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1); w = World(lab + "-7460r")
        try:
            res[lab] = cells(w, b); res[lab + "_commit"] = w.commit
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1)
    labs = [k for k in res if not k.endswith("_commit")]
    for i, c in enumerate(res[labs[0]]):
        print("#####", c["cell"], c["argv"])
        for lab in labs:
            x = res[lab][i]; rr = x.get("route_run")
            print(f"  {lab:5} rc={x['rc']} ls-remote={x['ls_remote']} upload-pack={x['ssh_upload_pack']} repo-https={len(x['repo_https'])} api-sentence={x['file_api_sentence']} cause-first={x['cause_first']} route={x['route']}")
            for l in x["x_lines"][-3:]: print("        |", l[:360])
            if rr: print(f"        route-run rc={rr['rc']} upload-pack={rr['ssh_upload_pack']} ls-remote={rr['ls_remote']} repo-https={len(rr['repo_https'])} locked-origin={rr['locked_origin_commit']} tail={rr['tail']}")
