"""#7430 bdfe4400 NEW causes: ADO Services strict SSH failure caused by an UNKNOWN or CHANGED host key, or a REFUSED connection,
x {validation (CLI arg), download (manifest), update-preflight}. Expect "SSH connection for <host> failed: <cause>; no HTTPS request
was made." + git's error, NO ssh-add line, 0 ADO HTTPS. Policy ON. S142 realistic upstream (default 404). Usage: ssh7430g.py <out> l=bin .."""
import json, re, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from ssh7430 import ADO
BAD = re.compile(r"az login|ADO_APM_PAT|Personal Access Token|Git Credential Manager|To fix:|credential helper|az cli", re.I)
FORMS = {"validation": ([], ["install", "--ssh", "--policy", "{pol}", ADO]), "download": ([ADO], ["install", "--ssh", "--policy", "{pol}"]),
         "update-preflight": ([ADO], ["install", "--ssh", "--update", "--policy", "{pol}"])}
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7430g")
    try:
        out = []
        for cause in ("hostkey-unknown", "hostkey-changed", "refused"):
            for form, (deps, argv) in FORMS.items():
                name = f"{cause}-{form}"; p = w.project(name, deps); env = w.env(name, {"VER_SSH_MODE": cause})
                r = w.run(b, [a.format(pol=w.policy) for a in argv], p, env, name, key="good")
                t = w.norm(r["stdout"], b) + "\n" + w.norm(r["stderr"], b)
                out.append({"cell": name, "rc": r["rc"], "argv": "apm " + " ".join(argv).replace("{pol}", "<p>"),
                            "ssh_targets": sorted({c.get("target") for c in r["ssh_client"] if c.get("target")}),
                            "sshd_sessions": len(r["ssh_server"]), "policy_line": "enforcement=block" in r["stdout"],
                            "conn_line": [l.strip() for l in t.splitlines() if "SSH connection for" in l or "no HTTPS request was made" in l],
                            "git_err": [l.strip() for l in t.splitlines() if re.search(r"Host key verification failed|REMOTE HOST IDENTIFICATION|No .* host key is known|Connection refused|Could not read from remote", l)][:4],
                            "n_ssh_add": sum(1 for l in t.splitlines() if "ssh-add" in l), "bad": [l.strip()[:160] for l in t.splitlines() if BAD.search(l)],
                            "ado_https": [h for h in r["https"] if "dev.azure.com" in h or "visualstudio.com" in h],
                            "stderr": w.norm(r["stderr"], b)})
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, B in res["builds"].items():
    print(f"##### {lab} {B['binary']}")
    for c in B["cells"]:
        print(f"=== {c['cell']} rc={c['rc']} policy={c['policy_line']} ssh={c['ssh_targets']} sshd_sessions={c['sshd_sessions']} ssh-add_lines={c['n_ssh_add']} bad={len(c['bad'])} ado_https={c['ado_https']}")
        for l in c["conn_line"]: print("    CAUSE | " + l[:240])
        for l in c["git_err"]: print("    GIT   | " + l[:200])
        for l in c["bad"][:2]: print("    BAD   | " + l)
