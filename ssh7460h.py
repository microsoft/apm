"""#7460 docs truth ("without credentials"): full request headers per host for a GitHub single-file dep under `apm install --ssh`,
with GITHUB_APM_PAT=<seed1> + GITHUB_TOKEN=<seed2>, and with GITHUB_TOKEN=<seed2> only. Seeds redacted in the report only."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
VF = "acme/tools/prompts/hello.prompt.md"
S1 = "ghp_VERSEEDONE" + "1" * 32; S2 = "ghp_VERSEEDTWO" + "2" * 32
red = lambda s: s.replace(S1, "<seed1>").replace(S2, "<seed2>")
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7460h", mitm=True)
    try:
        out = []
        for mode, extra in (("PAT+TOKEN", {"GITHUB_APM_PAT": S1, "GITHUB_TOKEN": S2}), ("TOKEN-only", {"GITHUB_TOKEN": S2})):
            p = w.project(mode); r = w.run(b, ["install", "--ssh", VF], p, w.env(mode, extra), mode)
            reqs = [x for x in r["req_headers"] if "releases/latest" not in x["line"]]
            blob = json.dumps(reqs)
            out.append({"mode": mode, "rc": r["rc"], "requests": [{"host": x["host"], "line": x["line"], "headers": [[k, red(v)] for k, v in x["headers"]]} for x in reqs],
                        "authorization_headers": [x["host"] for x in reqs if any(k.lower() == "authorization" for k, _ in x["headers"])],
                        "seed_in_any_header": any(s in blob for s in (S1, S2)),
                        "seed_in_output": any(s in r["stdout"] + r["stderr"] for s in (S1, S2))})
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, B in res["builds"].items():
    print(f"##### {lab} {B['binary']}")
    for c in B["cells"]:
        print(f"=== env {c['mode']}  `apm install --ssh {VF}` rc={c['rc']}  Authorization on: {c['authorization_headers'] or 'NONE'}  seed in any header: {c['seed_in_any_header']}  seed in output: {c['seed_in_output']}")
        for x in c["requests"]:
            print(f"   {x['host']}: {x['line']}")
            for k, v in x["headers"]: print(f"      {k}: {v}")
