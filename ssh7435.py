"""#7435 classification (S140): virtual-file deps under an SSH preference; every HTTPS request logged by path (TLS MITM).
Usage: ssh7435.py <out.json> <label>=<apm-binary> ..."""
import json, re, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World

GH_VF = "acme/tools/prompts/hello.prompt.md"
ADO_VF = "dev.azure.com/acmeorg/proj/_git/tools/prompts/hello.prompt.md"
FAKE_GH = "ghp_" + "0" * 36
FAKE_ADO = "LifecycleAdoSshFallbackValue".ljust(52, "0")
FILE_API = re.compile(r"/contents/|raw\.githubusercontent\.com|/_apis/git/repositories/[^/]+/items|/raw/|/archive/|codeload")

CELLS = [
    ("a-github-vf-flag", ["install", "--target", "copilot", "--ssh", GH_VF], {}),
    ("b-ado-vf-flag", ["install", "--target", "copilot", "--ssh", ADO_VF], {}),
    ("c-github-vf-env", ["install", "--target", "copilot", GH_VF], {"APM_GIT_PROTOCOL": "ssh"}),
    ("c-ado-vf-env", ["install", "--target", "copilot", ADO_VF], {"APM_GIT_PROTOCOL": "ssh"}),
    ("x-github-vf-flag-token", ["install", "--target", "copilot", "--ssh", GH_VF], {"GITHUB_TOKEN": FAKE_GH}),
    ("x-ado-vf-flag-pat", ["install", "--target", "copilot", "--ssh", ADO_VF], {"ADO_APM_PAT": FAKE_ADO}),
    ("ctl-github-pkg-flag", ["install", "--target", "copilot", "--ssh", "acme/tools"], {}),
    ("ctl-ado-pkg-flag", ["install", "--target", "copilot", "--ssh", "dev.azure.com/acmeorg/proj/_git/tools"], {}),
]


def run(w, b):
    out = []
    for cell, argv, extra in CELLS:
        p = w.project(cell)
        r = w.run(b, argv, p, w.env(cell, extra), cell)
        r["file_api"] = [h for h in r["https"] if h.startswith("REQ") and FILE_API.search(h)]
        r["deployed"] = sorted(str(x.relative_to(p)) for x in p.rglob("hello.prompt.md") if "apm_modules" not in x.parts)
        r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
        r["leak"] = any(t in r["stdout"] + r["stderr"] for t in (FAKE_GH, FAKE_ADO))
        out.append(r)
    return out


if __name__ == "__main__":
    res = {"builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7435", mitm=True)
        try:
            res["commit"] = w.commit; res["builds"][lab] = {"binary": b, "world": str(w.root), "cells": run(w, b)}
        finally:
            w.close()
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
