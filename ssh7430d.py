"""#7430 S5 family on other paths: (D) dep declared in apm.yml, `apm install --ssh`; (U) `apm install --ssh --update`. Bad key."""
import json, re, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
from ssh7430 import ADO, ado_https
PAT = re.compile(r"az login|az |ADO_APM_PAT|personal access token|\bPAT\b|credential|To fix|Sign in", re.I)
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "d")
    try:
        out = []
        for cell, extra_argv in (("D", []), ("U", ["--update"])):
            for cache in ("nocache", "cache"):
                name = f"{cell}-{cache}"
                p = w.project(name, [ADO])
                env = w.env(name, {"APM_NO_CACHE": "1"} if cache == "nocache" else {})
                r = w.run(b, ["install", "--ssh", *extra_argv, "--policy", w.policy], p, env, name, key="bad")
                r["ado_https"] = ado_https(r)
                r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
                r["hits"] = [f"{s}:{i}: {l}" for s in ("stdout", "stderr") for i, l in enumerate(r["norm_" + s].splitlines(), 1) if PAT.search(l)]
                out.append(r)
        res["commit"] = w.commit; res["builds"][lab] = {"binary": b, "world": str(w.root), "cells": out}
    finally:
        w.close()
json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
