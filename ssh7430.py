"""#7430 black-box cells (S140): ADO Services SSH transport, red-first by run, plus main-parity controls.
Usage: ssh7430.py <out.json> <label>=<apm-binary> ...   (one fresh World per binary)."""
import json, re, shlex, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World

ORG, PROJ, REPO = "acmeorg", "proj", "tools"
ADO = f"dev.azure.com/{ORG}/{PROJ}/_git/{REPO}"
VS = f"{ORG}.visualstudio.com/{PROJ}/_git/{REPO}"
PAT = "LifecycleAdoSshFallbackValue".ljust(52, "0")
ADO_HOSTS = {"dev.azure.com", f"{ORG}.visualstudio.com"}
PRINTED = re.compile(r"'(apm [^']+)'|`(apm [^`]+)`")


def ado_https(r):
    return [h for h in r["https"] if h.split()[0] == "CONNECT" and h.split()[1].rsplit(":", 1)[0] in ADO_HOSTS]


def cells(w, b):
    out = []
    pol = ["--policy", w.policy]
    def inst(cell, argv, extra=None, key="good", deps=None, pre=None):
        p = w.project(cell, deps)
        env = w.env(cell, extra)
        if pre:
            out.append({**w.run(b, pre, p, env, cell + "-pre"), "role": "pre"})
        r = w.run(b, argv, p, env, cell, key=key)
        lock = (p / "apm.lock.yaml")
        r["lock_commit"] = re.findall(r"resolved_commit: *'?([0-9a-f]{40})", lock.read_text()) if lock.exists() else None
        r["lock_repo"] = re.findall(r"repo_url: *'?([^'\n]+)", lock.read_text()) if lock.exists() else None
        r["project"] = str(p)
        out.append(r)
        return r, p, env
    inst("S1-flag", ["install", "--target", "copilot", *pol, "--ssh", ADO])
    inst("S2-env", ["install", "--target", "copilot", *pol, ADO], {"APM_GIT_PROTOCOL": "ssh"})
    inst("S3-prefer-ssh", ["install", "--target", "copilot", *pol, ADO], pre=["config", "set", "prefer-ssh", "true"])
    inst("S4-visualstudio", ["install", "--target", "copilot", *pol, "--ssh", VS])
    inst("S5-ssh-fails-strict", ["install", "--target", "copilot", *pol, "--ssh", ADO], {"APM_NO_CACHE": "1"}, key="bad")
    inst("S6-ssh-fails-fallback", ["install", "--target", "copilot", *pol, "--ssh", "--allow-protocol-fallback", ADO],
         {"APM_NO_CACHE": "1", "ADO_APM_PAT": PAT}, key="bad")
    v3 = f"git@ssh.dev.azure.com:v3/{ORG}/{PROJ}/{REPO}"
    r, p, env = inst("S7-hint-7291", ["install", *pol, "--ssh", v3], {"APM_NO_CACHE": "1"})
    printed = [a or c for a, c in PRINTED.findall(r["stdout"] + r["stderr"])]
    r["printed"] = printed
    r["documented"] = f"apm install --policy {w.policy} --ssh {ADO}"
    for i, h in enumerate([*printed, r["documented"]]):
        hr = w.run(b, shlex.split(h)[1:], p, env, f"S7-hint-7291-run{i}")
        hr["role"] = "hint-run"; hr["hint"] = h
        lock = p / "apm.lock.yaml"
        hr["lock_repo"] = re.findall(r"repo_url: *'?([^'\n]+)", lock.read_text()) if lock.exists() else None
        out.append(hr)
    inst("S8-ado-https-port-ssh", ["install", "--target", "copilot", *pol, "--ssh", f"dev.azure.com:8443/{ORG}/{PROJ}/_git/{REPO}"])
    inst("S8b-ado-https-port-ssh-fails-fallback", ["install", "--target", "copilot", *pol, "--ssh", "--allow-protocol-fallback",
         f"dev.azure.com:8443/{ORG}/{PROJ}/_git/{REPO}"], {"APM_NO_CACHE": "1", "ADO_APM_PAT": PAT}, key="bad")
    inst("C1-github-ssh", ["install", "--target", "copilot", *pol, "--ssh", "github.com/acme/tools"])
    inst("C2-gitlab-ssh", ["install", "--target", "copilot", *pol, "--ssh", "gitlab.com/acme/tools"])
    inst("C3-ado-server-ssh", ["install", "--target", "copilot", *pol, "--ssh", f"ado.corp.test/{ORG}/{PROJ}/_git/{REPO}"],
         {"APM_ADO_HOSTS": "ado.corp.test", "ADO_APM_PAT": PAT})
    r, p, env = inst("C4-ssh-url-cache-env", ["install", "--target", "copilot", *pol, "--ssh", "ssh://git@gitlab.com/acme/tools.git"])
    if (p / "apm_modules").exists():
        import shutil; shutil.rmtree(p / "apm_modules")
    r2 = w.run(b, ["install", "--target", "copilot", *pol, "--ssh"], p, env, "C4-ssh-url-cache-env-rerun")
    r2["role"] = "cache-rerun"; out.append(r2)
    inst("C5-ado-no-ssh-pref", ["install", "--target", "copilot", *pol, ADO], {"APM_NO_CACHE": "1", "ADO_APM_PAT": PAT})
    for r in out:
        r["ado_https"] = ado_https(r)
        r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
        r["secret_leak"] = PAT in r["stdout"] + r["stderr"]
    return out


if __name__ == "__main__":
    res = {"commit": None, "builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1)
        w = World(lab)
        try:
            res["commit"] = w.commit
            res["builds"][lab] = {"binary": b, "world": str(w.root), "cells": cells(w, b)}
        finally:
            w.close()
    json.dump(res, open(sys.argv[1], "w"), indent=1)
    print("wrote", sys.argv[1])
