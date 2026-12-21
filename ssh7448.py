"""#7448 / #7430(d): GitHub and GitLab shorthand deps, SSH key REFUSED by the server, `apm install --ssh`, no fallback,
no token env. Forms: A (CLI arg), D (declared in apm.yml), U (--update). TLS-MITM world: HTTPS logged by path.
Usage: ssh7448.py <out.json> label=binary ..."""
import hashlib, json, re, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
HIT = re.compile(r"To fix|export [A-Z_]*TOKEN|export [A-Z_]*PAT|GITHUB_TOKEN|GITHUB_APM_PAT|GITLAB|GH_TOKEN|Personal Access Token|"
                 r"credential helper|Credential Manager|gh auth|az login|Sign in", re.I)
HOSTS = {"github": "acme/tools", "gitlab": "gitlab.com/acme/tools"}

def cells(w, b):
    out = []
    for host, spec in HOSTS.items():
        for form, deps, argv in (("A", None, ["install", "--ssh", spec]), ("D", [spec], ["install", "--ssh"]),
                                 ("U", [spec], ["install", "--ssh", "--update"])):
            name = f"{host}-{form}"
            p = w.project(name, deps)
            r = w.run(b, argv, p, w.env(name), name, key="bad")
            r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
            r["hits"] = [f"{s}:{i}: {l}" for s in ("stdout", "stderr") for i, l in enumerate(r["norm_" + s].splitlines(), 1) if HIT.search(l)]
            r["stderr_sha"] = hashlib.sha256(r["norm_stderr"].encode()).hexdigest()[:16]
            r["stdout_sha"] = hashlib.sha256(r["norm_stdout"].encode()).hexdigest()[:16]
            r["dep_https"] = [h for h in r["https"] if h.startswith("REQ") and "releases/latest" not in h]
            out.append(r)
    return out

if __name__ == "__main__":
    res = {"builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7448", mitm=True)
        try:
            res["commit"] = w.commit; res["builds"][lab] = {"binary": b, "world": str(w.root), "cells": cells(w, b)}
        finally:
            w.close()
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
