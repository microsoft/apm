"""#7460 docs truth (QL): ADO Services single-file dep under --ssh / APM_GIT_PROTOCOL=ssh, without and with ADO_APM_PAT.
Ordered SSH vs HTTPS timeline (TLS-MITM logs path + Authorization scheme, never the value). Usage: ssh7460e.py <out> label=bin ..."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
VF = "dev.azure.com/acmeorg/proj/_git/tools/prompts/hello.prompt.md"
PAT = "VERSECRETADO".ljust(52, "7")
MODES = [("flag", ["install", "--ssh", VF], {}), ("env", ["install", VF], {"APM_GIT_PROTOCOL": "ssh"}),
         ("flag-pat", ["install", "--ssh", VF], {"ADO_APM_PAT": PAT}), ("env-pat", ["install", VF], {"APM_GIT_PROTOCOL": "ssh", "ADO_APM_PAT": PAT})]
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7460e", mitm=True)
    try:
        out = []
        for mode, argv, extra in MODES:
            p = w.project(mode); env = w.env(mode, extra)
            r = w.run(b, argv, p, env, mode)
            ev = [(t, "HTTPS " + h) for t, h in zip(r["https_t"], r["https"]) if "releases/latest" not in h]
            ev += [(c["t"], f"SSH-CLIENT target={c.get('target')} cmd={c.get('cmd')}") for c in r["ssh_client"] if c.get("t") and c.get("target")]
            ev += [(t, f"SSHD ForceCommand: {cmd}") for t, cmd in r["ssh_server_t"]]
            ev.sort(); t0 = ev[0][0] if ev else 0
            xl = [l.strip() for l in w.norm(r["stderr"], b).splitlines() if "[x]" in l]
            out.append({"mode": mode, "argv": ["apm", *argv], "env_extra": {k: ("<fake PAT>" if k == "ADO_APM_PAT" else v) for k, v in extra.items()},
                        "rc": r["rc"], "timeline": [f"+{t - t0:6.3f}s {e}" for t, e in ev], "result": xl,
                        "pat_echoed": PAT in r["stdout"] + r["stderr"], "sshd_auth": r["sshd_auth"]})
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, B in res["builds"].items():
    print(f"##### {lab} {B['binary']}")
    for c in B["cells"]:
        print(f"=== {c['mode']} env={c['env_extra']} `{' '.join(c['argv'])}` rc={c['rc']} pat_echoed={c['pat_echoed']}")
        for l in c["timeline"]: print("    " + l[:260])
        for l in c["result"]: print("    RESULT " + l[:300])
