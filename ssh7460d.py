"""#7460 docs truth: CLI-named GitHub virtual-file dep under --ssh / APM_GIT_PROTOCOL=ssh / prefer-ssh; ordered timeline of
SSH (client target + sshd ForceCommand log) vs HTTPS (CONNECT + MITM REQ) events. Usage: ssh7460d.py <out> label=bin ..."""
import json, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
VF = "acme/tools/prompts/hello.prompt.md"
MODES = [("flag", ["install", "--ssh", VF], {}, None), ("env", ["install", VF], {"APM_GIT_PROTOCOL": "ssh"}, None),
         ("prefer-ssh", ["install", VF], {}, ["config", "set", "prefer-ssh", "true"])]
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7460d", mitm=True)
    try:
        out = []
        for mode, argv, extra, pre in MODES:
            p = w.project(mode); env = w.env(mode, extra)
            pr = w.run(b, pre, p, env, mode + "-pre") if pre else None
            r = w.run(b, argv, p, env, mode)
            ev = [(t, "HTTPS " + h) for t, h in zip(r["https_t"], r["https"])]
            ev += [(c["t"], f"SSH-CLIENT target={c.get('target')} cmd={c.get('cmd')}") for c in r["ssh_client"] if c.get("t") and c.get("target")]
            ev += [(t, f"SSHD ForceCommand: {cmd}") for t, cmd in r["ssh_server_t"]]
            ev.sort()
            t0 = ev[0][0] if ev else 0
            out.append({"mode": mode, "argv": ["apm", *argv], "pre": pre and {"argv": ["apm", *pre], "rc": pr["rc"]}, "rc": r["rc"],
                        "timeline": [f"+{t - t0:7.3f}s {e}" for t, e in ev], "sshd_auth": r["sshd_auth"],
                        "n_req_api_github": sum(1 for h in r["https"] if h.startswith("REQ") and "api.github.com" in h),
                        "n_req_api_github_dep": sum(1 for h in r["https"] if h.startswith("REQ") and "api.github.com" in h and "releases/latest" not in h),
                        "n_connect_api_github": sum(1 for h in r["https"] if h == "CONNECT api.github.com:443"),
                        "stderr": w.norm(r["stderr"], b)[-600:]})
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, B in res["builds"].items():
    print(f"##### {lab} {B['binary']}")
    for c in B["cells"]:
        print(f"=== mode={c['mode']} pre={c['pre']} `{' '.join(c['argv'])}` rc={c['rc']}  REQ api.github.com={c['n_req_api_github']} (dep-related={c['n_req_api_github_dep']}, +1 version check)  CONNECT api.github.com:443={c['n_connect_api_github']}")
        for l in c["timeline"]: print("    " + l[:230])
        print(f"    sshd auth: {c['sshd_auth']}")
