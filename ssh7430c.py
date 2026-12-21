"""#7430 S5c: strict SSH failure with ADO_APM_PAT present (cache on), so HTTPS is possible but must not be used."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
from ssh7430 import ADO, PAT, ado_https
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "c")
    try:
        p = w.project("S5c"); e = w.env("S5c-ssh-fails-strict-pat", {"ADO_APM_PAT": PAT})
        r = w.run(b, ["install", "--target", "copilot", "--policy", w.policy, "--ssh", ADO], p, e, "S5c-ssh-fails-strict-pat", key="bad")
        r["ado_https"] = ado_https(r); r["secret_leak"] = PAT in r["stdout"] + r["stderr"]
        r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
        res["commit"] = w.commit; res["builds"][lab] = {"binary": b, "world": str(w.root), "cells": [r]}
    finally:
        w.close()
json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
