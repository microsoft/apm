"""#7460 'without credentials' under realistic answers: the MITM answers 404 (private/missing) or 401; GitHub single file;
--ssh with PAT+TOKEN, --ssh TOKEN-only, and the no-preference control with TOKEN. Logs every request + Authorization (seed redacted)."""
import json, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm
VF = "acme/tools/prompts/hello.prompt.md"
S1 = "ghp_VERSEEDONE" + "1" * 32; S2 = "ghp_VERSEEDTWO" + "2" * 32
red = lambda s: s.replace(S1, "<seed1>").replace(S2, "<seed2>")
CELLS = [("ssh PAT+TOKEN", ["install", "--ssh", VF], {"GITHUB_APM_PAT": S1, "GITHUB_TOKEN": S2}),
         ("ssh TOKEN-only", ["install", "--ssh", VF], {"GITHUB_TOKEN": S2}),
         ("no-pref TOKEN (control)", ["install", VF], {"GITHUB_TOKEN": S2})]
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7460i", mitm=True)
    try:
        out = []
        for code in (404, 401):
            sshworld._Proxy.status_code = code
            for name, argv, extra in CELLS:
                cn = f"{code}-{name}".replace(" ", "_").replace("(", "").replace(")", "").replace("+", "")
                p = w.project(cn); r = w.run(b, argv, p, w.env(cn, extra), cn)
                reqs = [x for x in r["req_headers"] if "releases/latest" not in x["line"]]
                out.append({"status": code, "cell": name, "rc": r["rc"], "seed_out": any(s in r["stdout"] + r["stderr"] for s in (S1, S2)),
                            "reqs": [(x["host"], x["line"], [red(f"{k}: {v}") for k, v in x["headers"] if k.lower() == "authorization"]) for x in reqs],
                            "result": [red(l.strip())[:220] for l in r["stderr"].splitlines() if "[x]" in l][:1]})
        sshworld._Proxy.status_code = 502
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, B in res["builds"].items():
    print(f"##### {lab}")
    for c in B["cells"]:
        print(f"=== proxy answers {c['status']} | {c['cell']} | rc={c['rc']} seed_in_output={c['seed_out']}")
        for h, l, a in c["reqs"]: print(f"    {h} {l.split(' HTTP')[0]} -> Authorization: {a or 'NONE'}")
        for l in c["result"]: print("    RESULT " + l)
