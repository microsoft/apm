"""#7479 QL legs: (e) ADO SERVER host strict SSH key failure (A/D/U); (f) explicit ssh:// deps WITHOUT --ssh (bad key), plus
--allow-protocol-fallback twins. Usage: ssh7479b.py <out.json> label=bin ..."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from ssh7479 import fin
SRV = "ado.corp.test/acmeorg/proj/_git/tools"
SRVENV = {"APM_ADO_HOSTS": "ado.corp.test"}
CELLS = [("e-srv-A", ["install", "--ssh", SRV], None, SRVENV), ("e-srv-D", ["install", "--ssh"], [SRV], SRVENV),
         ("e-srv-U", ["install", "--ssh", "--update"], [SRV], SRVENV),
         ("e-srv-A-fallback", ["install", "--ssh", "--allow-protocol-fallback", SRV], None, SRVENV),
         ("f-gl-sshurl", ["install", "ssh://git@gitlab.com/acme/tools.git"], None, {}),
         ("f-gh-sshurl", ["install", "ssh://git@github.com/acme/tools.git"], None, {}),
         ("f-gl-sshurl-D", ["install"], ["ssh://git@gitlab.com/acme/tools.git"], {}),
         ("f-gl-sshurl-fallback", ["install", "--allow-protocol-fallback", "ssh://git@gitlab.com/acme/tools.git"], None, {}),
         ("f-gh-sshurl-fallback", ["install", "--allow-protocol-fallback", "ssh://git@github.com/acme/tools.git"], None, {})]
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7479b", mitm=True)
    try:
        out = []
        for name, argv, deps, extra in CELLS:
            p = w.project(name, deps); env = w.env(name, extra)
            r = fin(w, b, w.run(b, argv, p, env, name, key="bad")); r["ssh_targets"] = sorted({c.get("target") for c in r["ssh_client"] if c.get("target")})
            out.append(r)
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
B = res["builds"]
for name, *_ in CELLS:
    print(f"=== {name}")
    for lab in B:
        c = [x for x in B[lab]["cells"] if x["cell"] == name][0]
        print(f"  {lab:5} rc{c['rc']} ssh={c['ssh_targets']} kf={len(c['keyfile_lines'])} l={c['n_ssh_add_l']} bad={len(c['bad'])} https={c['dep_https']} sig={c['sig'][:8]}")
        for x in c["bad"][:4]: print("        BAD " + x[:170])
