"""#7430 1f682663: host-key (unknown/changed) + refused x {validation, download, update-preflight}; TF401019 x {validation, download};
T2 strict (SSH-only plan, refused) vs fallback (--allow-protocol-fallback, refused SSH + HTTPS 404). Policy ON. S142 default upstream (404).
Version check pre-seeded per cell (apm config set) so egress shows only the dependency. Usage: ssh7430h.py <out> label=bin ..."""
import json, os, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from ssh7430 import ADO
BAD = re.compile(r"az login|ADO_APM_PAT|Personal Access Token|Git Credential Manager|To fix:|credential helper|az cli", re.I)
FORMS = {"validation": ([], ["install", "--ssh", "--policy", "{pol}", ADO]), "download": ([ADO], ["install", "--ssh", "--policy", "{pol}"]),
         "update-preflight": ([ADO], ["install", "--ssh", "--update", "--policy", "{pol}"])}

def cell(w, b, name, form, mode=None, tf=False, extra_argv=(), key="good"):
    deps, argv = FORMS[form]
    p = w.project(name, deps); env = w.env(name, {"VER_SSH_MODE": mode} if mode else {})
    w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")  # seeds the daily version check
    tfflag = w.sshd_dir / "mode_tf401019"
    if tf: tfflag.write_text("1")
    try:
        av = [a.format(pol=w.policy) for a in argv]; av = av[:1] + list(extra_argv) + av[1:]
        r = w.run(b, av, p, env, name, key=key)
    finally:
        tfflag.unlink(missing_ok=True)
    out = w.norm(r["stdout"], b); err = w.norm(r["stderr"], b); t = out + "\n" + err
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    return {"cell": name, "argv": "apm " + " ".join(av).replace(w.policy, "<p>"), "rc": r["rc"], "stdout": out, "stderr": err,
            "headline": [l for l in lines if "SSH connection for" in l or "SSH authentication failed" in l or l.startswith("SSH failed")],
            "no_https_sentence": [l for l in lines if re.search(r"no HTTPS request was made", l, re.I)],
            "keyscan": [l for l in lines if "ssh-keyscan" in l], "n_ssh_add": sum(1 for l in lines if "ssh-add" in l),
            "bad": [l[:160] for l in lines if BAD.search(l)], "notfound": [l[:220] for l in lines if re.search(r"not accessible|does not exist|TF401019|not found", l, re.I)],
            "git_err": [l[:160] for l in lines if re.search(r"Host key verification failed|REMOTE HOST IDENTIFICATION|Connection refused|TF401019", l)][:3],
            "egress_443": [h for h in r["https"] if h.startswith("CONNECT")], "ado_https": [h for h in r["https"] if "dev.azure.com" in h],
            "non_ascii": any(ord(c) > 126 for c in t), "dup_lines": sorted({l for l in lines if lines.count(l) > 1 and len(l) > 20})}

def keyscan_converge(w, b, mode):
    """Printed remedy: `ssh-keyscan ssh.dev.azure.com`. (i) run it LITERALLY (real network); (ii) the world mapping: the same scan
    against the world sshd (-p PORT 127.0.0.1), appended to the known_hosts the client uses; then the SAME apm command."""
    p = w.project(f"conv-{mode}"); env = w.env(f"conv-{mode}", {"VER_SSH_MODE": mode})
    av = ["install", "--ssh", "--policy", w.policy, ADO]
    lit = subprocess.run(["ssh-keyscan", "-T", "8", "ssh.dev.azure.com"], capture_output=True, text=True)
    kh = w.sshd_dir / f"kh_{mode.split('-', 1)[1]}"; before = kh.read_text()
    scan = subprocess.run(["ssh-keyscan", "-T", "5", "-p", str(w.port), "127.0.0.1"], capture_output=True, text=True).stdout
    with open(kh, "a") as f: f.write(scan)
    r = w.run(b, av, p, env, f"conv-{mode}", key="good")
    kh.write_text(before)
    return {"mode": mode, "literal_rc": lit.returncode, "literal_keys": [l.split()[1] for l in lit.stdout.splitlines() if l and not l.startswith("#")],
            "world_scan_lines": len([l for l in scan.splitlines() if l and not l.startswith("#")]),
            "rerun_rc": r["rc"], "rerun_ssh": sorted(set(r["ssh_server"])), "rerun_ado_https": [h for h in r["https"] if "dev.azure.com" in h],
            "rerun_err": [l.strip()[:160] for l in (r["stdout"] + r["stderr"]).splitlines() if "[x]" in l or "verification" in l][:2]}

if __name__ == "__main__":
    res = {"builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7430h")
        try:
            out = []
            for mode in ("hostkey-unknown", "hostkey-changed", "refused"):
                for form in FORMS: out.append(cell(w, b, f"{mode}-{form}", form, mode=mode))
            for form in ("validation", "download"): out.append(cell(w, b, f"tf401019-{form}", form, tf=True))
            out.append(cell(w, b, "t2-strict-refused", "validation", mode="refused"))
            out.append(cell(w, b, "t2-fallback-refused", "validation", mode="refused", extra_argv=("--allow-protocol-fallback",)))
            conv = [keyscan_converge(w, b, m) for m in ("hostkey-unknown", "hostkey-changed")]
            res["builds"][lab] = {"binary": b, "cells": out, "keyscan": conv}
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
