"""#7483 S140: GitHub + GitLab FULL-package deps installed SUCCESSFULLY with `apm install --ssh` (a real ssh-agent holding an authorised key).
Every HTTPS request (MITM: host, path, status = the proxy's 502 refusal) and every socket (strace). Forms: CLI arg (A) and declared (D)."""
import json, os, re, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
DEPS = {"github": "acme/tools", "gitlab": "gitlab.com/acme/tools"}
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7483", mitm=True)
    try:
        sock = str(w.root / "agent.sock")
        ag = subprocess.run(["ssh-agent", "-a", sock], capture_output=True, text=True, check=True).stdout
        pid = re.search(r"SSH_AGENT_PID=(\d+)", ag).group(1)
        subprocess.run(["ssh-add", str(w.sshd_dir / "good_key")], env={**os.environ, "SSH_AUTH_SOCK": sock}, capture_output=True, check=True)
        out = []
        try:
            for host, dep in DEPS.items():
                for form, argv, deps in (("A", ["install", "--ssh", dep], None), ("D", ["install", "--ssh"], [dep])):
                    name = f"{host}-{form}"; p = w.project(name, deps); env = w.env(name, {"SSH_AUTH_SOCK": sock})
                    r = w.run(b, argv, p, env, name, key="agent")
                    lock = p / "apm.lock.yaml"
                    out.append({"cell": name, "argv": ["apm", *argv], "rc": r["rc"],
                                "ssh": sorted({c.get("target") for c in r["ssh_client"] if c.get("target")}), "sshd": sorted(set(r["ssh_server"])),
                                "https": [f"{x['host']} {x['line']} -> {x['status']} (proxy refusal)" for x in r["req_headers"] if "releases/latest" not in x["line"]],
                                "connects": sorted({c for c in r["connects"]}), "git_remote_https": r["git_remote_https"],
                                "locked": re.findall(r"resolved_commit: *'?([0-9a-f]{40})", lock.read_text()) if lock.exists() else None,
                                "last": [l.strip() for l in r["stdout"].splitlines() if "Installed" in l][-1:]})
        finally:
            subprocess.run(["kill", pid])
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, B in res["builds"].items():
    print(f"##### {lab} {B['binary']}")
    for c in B["cells"]:
        print(f"=== {c['cell']} `{' '.join(c['argv'])}` rc={c['rc']} ssh={c['ssh']} sshd={c['sshd']} locked={bool(c['locked'])} {c['last']}")
        for h in c["https"]: print("    HTTPS " + h[:200])
        print(f"    git-remote-https execs: {c['git_remote_https']}  sockets: {c['connects']}")
