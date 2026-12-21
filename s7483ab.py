"""A/B: is the residual HTTPS CONNECT after a successful SSH install (#7483) caused by the harness pre-seed `apm config set prefer-ssh false`?
gitlab declared dep: install --ssh, then install --ssh --update; variant pre=none vs pre=prefer-ssh-false. Usage: s7483ab.py <out> label=bin"""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7517 import run
from s7517b import trace_https
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-7483ab"); out = []
    try:
        for pre in ("none", "prefer-ssh-false"):
            for host, spec in (("gitlab", "gitlab.com/acme/tools"), ("github", "acme/tools")):
                name = f"{host}-{pre}"; p = w.project(name, [spec]); env = w.env(name)
                if pre != "none": w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
                for step, argv in (("install", ["install", "--ssh", "--policy", "{pol}"]), ("update", ["install", "--ssh", "--update", "--policy", "{pol}"])):
                    r = run(w, b, f"{name}#{step}", argv, p, env); r["trace_https"] = trace_https(w, name)
                    out.append({"cell": f"{name}#{step}", "rc": r["rc"], "connect_443": r["connect_443"], "https": r["https"], "trace": r["trace_https"][:3]})
        res[lab] = out
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, rows in res.items():
    for r in rows: print(lab, f"{r['cell']:32} rc={r['rc']} 443={r['connect_443']} https={[h[:90] for h in r['https'] if h.startswith('REQ')][:2]}")
