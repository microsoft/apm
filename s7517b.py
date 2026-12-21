"""#7517 dd0b6b9a new cells (VER 15:xx), each red at 0d0c4e2f and green at the head:
G2 env spelling (APM_GIT_PROTOCOL=ssh) --update x {gitlab, generic, ado-server}: no HTTPS preflight; + --allow-protocol-fallback and ADO
Services controls. G4 tags-only origin (branches deleted, tag v1.0.0 kept): install --ssh acme/tools#v1.0.0 (CLI arg + declared).
G5 SSH that never answers (probe timeout) on a private GitHub CLI arg under --ssh: no REST (api.github.com) rows; + no-preference
control. #7469: resolved_commit equal to the origin commit across --ssh / env / config. Also captures git-trace HTTPS lines.
Usage: s7517b.py <out.json> label=bin ..."""
import json, re, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7517 import run, fresh

def trace_https(w, name):
    tr = w.root / "cells" / name.split("#")[0] / "git_trace.log"
    if not tr.exists(): return []
    return sorted({re.sub(r"^.*?(git|run_command)", r"\1", l)[:200] for l in tr.read_text().splitlines() if "https://" in l and ("ls-remote" in l or "remote-https" in l or "fetch" in l or "clone" in l)})[:6]

def lock_sha(p):
    f = p / "apm.lock.yaml"
    return re.findall(r"resolved_commit: *'?([0-9a-f]{40})", f.read_text()) if f.exists() else None

def cells(w, b):
    out = []
    for host, spec, ex in (("gitlab", "gitlab.com/acme/tools", {}), ("generic", "gitea.example.org/acme/tools", {}),
                           ("adosrv", "ado.corp.test/acmeorg/proj/_git/tools", {"APM_ADO_HOSTS": "ado.corp.test"}),
                           ("ado-services-control", "dev.azure.com/acmeorg/proj/_git/tools", {})):
        p, env = fresh(w, b, f"G2-{host}", [spec], {**ex, "APM_GIT_PROTOCOL": "ssh"})
        r1 = run(w, b, f"G2-{host}#install", ["install", "--policy", "{pol}"], p, env); r1["role"] = "G2-install"; r1["trace_https"] = trace_https(w, f"G2-{host}"); out.append(r1)
        r2 = run(w, b, f"G2-{host}#update", ["install", "--update", "--policy", "{pol}"], p, env); r2["role"] = "G2-update"; r2["trace_https"] = trace_https(w, f"G2-{host}"); out.append(r2)
        if host == "gitlab":
            p, env = fresh(w, b, "G2-fallback-gitlab", [spec])
            run(w, b, "G2-fallback-gitlab#install", ["install", "--ssh", "--allow-protocol-fallback", "--policy", "{pol}"], p, env)
            r3 = run(w, b, "G2-fallback-gitlab#update", ["install", "--ssh", "--allow-protocol-fallback", "--update", "--policy", "{pol}"], p, env); r3["role"] = "G2-fallback-update"; out.append(r3)
    # #7469 sha assertion across spellings (subdir virtual dep)
    for sp in ("flag", "env", "config"):
        p, env = fresh(w, b, f"S-{sp}", None, {"APM_GIT_PROTOCOL": "ssh"} if sp == "env" else None)
        if sp == "config": w.run(b, ["config", "set", "prefer-ssh", "true"], p, env, f"S-{sp}-cfg")
        r = run(w, b, f"S-{sp}", ["install"] + (["--ssh"] if sp == "flag" else []) + ["--policy", "{pol}", "acme/tools/skills/ado-ssh-skill"], p, env)
        r["role"] = "S7469"; r["spelling"] = sp; r["lock_sha"] = lock_sha(p); r["origin"] = w.commit; out.append(r)
    # G5 timeout (private GitHub CLI arg under --ssh, 404 upstream) + no-preference control
    p, env = fresh(w, b, "G5-timeout", None, {"VER_SSH_MODE": "hang"})
    r = run(w, b, "G5-timeout", ["install", "--ssh", "--policy", "{pol}", "acme/tools"], p, env); r["role"] = "G5"
    r["api_rows"] = [h for h in r["https"] if "api.github.com" in h]; out.append(r)
    p, env = fresh(w, b, "G5-ctl-nopref", None, {"VER_SSH_MODE": "hang"})
    r = run(w, b, "G5-ctl-nopref", ["install", "--policy", "{pol}", "acme/tools"], p, env); r["role"] = "G5-ctl"
    r["api_rows"] = [h for h in r["https"] if "api.github.com" in h]; out.append(r)
    # no-preference HTTPS timeout control (5d04b865): a git shim hangs HTTPS ls-remote; generic host CLI arg; must equal main
    shim = w.root / "git-shim"
    if not shim.exists():
        shim.mkdir(); (shim / "git").write_text("#!/usr/bin/python3\nimport os, sys, time\nargs = sys.argv[1:]\n"
            "if 'ls-remote' in args and any(a.startswith('https://') for a in args):\n    time.sleep(40); sys.exit(128)\n"
            "os.execv('/usr/local/bin/git', ['/usr/local/bin/git', *args])\n"); (shim / "git").chmod(0o755)
    p, env = fresh(w, b, "G5-ctl-https-timeout")
    env["PATH"] = str(shim) + ":" + env["PATH"]
    r = run(w, b, "G5-ctl-https-timeout", ["install", "--policy", "{pol}", "gitea.example.org/acme/tools"], p, env); r["role"] = "G5-ctl-https"; out.append(r)
    return out

def tags_only(w, b):
    bare = w.root / "origin" / "tools.git"
    subprocess.run(["git", "--git-dir", str(bare), "update-ref", "-d", "refs/heads/main"], check=True)
    out = []
    p, env = fresh(w, b, "G4-cliarg")
    r = run(w, b, "G4-cliarg", ["install", "--ssh", "--policy", "{pol}", "acme/tools#v1.0.0"], p, env); r["role"] = "G4"; r["lock_sha"] = lock_sha(p); out.append(r)
    p, env = fresh(w, b, "G4-declared", ["acme/tools#v1.0.0"])
    r = run(w, b, "G4-declared", ["install", "--ssh", "--policy", "{pol}"], p, env); r["role"] = "G4"; r["lock_sha"] = lock_sha(p); out.append(r)
    refs = subprocess.run(["git", "--git-dir", str(bare), "for-each-ref", "--format=%(refname)"], capture_output=True, text=True).stdout.split()
    for x in out: x["origin_refs"] = refs; x["origin"] = w.commit
    return out

if __name__ == "__main__":
    res = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1)
        w = World(lab + "-7517b")
        try:
            res[lab] = cells(w, b)
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
        w = World(lab + "-7517t")
        try:
            res[lab] += tags_only(w, b)
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
