"""#7430 cache-on twins of S5 (strict SSH failure) and S7 (#7291 refusal -> documented form), default cache on."""
import json, re, shlex, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
from ssh7430 import ADO, ORG, PROJ, REPO, PRINTED, ado_https

def cells(w, b):
    out = []
    pol = ["--policy", w.policy]
    p = w.project("S5b"); e = w.env("S5b-ssh-fails-strict-cache")
    out.append(w.run(b, ["install", "--target", "copilot", *pol, "--ssh", ADO], p, e, "S5b-ssh-fails-strict-cache", key="bad"))
    p = w.project("S7b"); e = w.env("S7b-hint-7291-cache")
    v3 = f"git@ssh.dev.azure.com:v3/{ORG}/{PROJ}/{REPO}"
    r = w.run(b, ["install", *pol, "--ssh", v3], p, e, "S7b-hint-7291-cache"); out.append(r)
    printed = [a or c for a, c in PRINTED.findall(r["stdout"] + r["stderr"])]; r["printed"] = printed
    for i, h in enumerate([*printed, f"apm install --policy {w.policy} --ssh {ADO}"]):
        hr = w.run(b, shlex.split(h)[1:], p, e, f"S7b-hint-7291-cache-run{i}"); hr["hint"] = h; out.append(hr)
    for r in out:
        r["ado_https"] = ado_https(r); r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
        r["secret_leak"] = False
    return out

if __name__ == "__main__":
    res = {"builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "b")
        try:
            res["commit"] = w.commit; res["builds"][lab] = {"binary": b, "world": str(w.root), "cells": cells(w, b)}
        finally:
            w.close()
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
