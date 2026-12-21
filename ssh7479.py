"""#7479 (#7448): strict SSH key failure on GitHub / GitLab (+ ADO) x {A CLI arg, D manifest, U --update}.
fail-badkey (server refuses the offered key) + agent flow with a PASSPHRASE key (empty agent -> fail -> printed `ssh-add <key-file>`
run literally via PTY (askpass twin on A) -> same command). Controls: --allow-protocol-fallback (bad key), no SSH pref, SSH success.
TLS-MITM world (paths + auth scheme), no token env. Usage: ssh7479.py <out.json> label=bin ..."""
import hashlib, json, os, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from ssh7430f import ssh_add_pty, ssh_add_askpass, PASS
HOSTS = {"github": "acme/tools", "gitlab": "gitlab.com/acme/tools", "ado": "dev.azure.com/acmeorg/proj/_git/tools"}
FORMS = {"A": (False, []), "D": (True, []), "U": (True, ["--update"])}
BAD = re.compile(r"To fix|export [A-Z_]*(TOKEN|PAT)|GITHUB_TOKEN|GITHUB_APM_PAT|GH_TOKEN|GITLAB_APM_PAT|GITLAB_TOKEN|ADO_APM_PAT|"
                 r"Personal Access Token|credential helper|Credential Manager|gh auth|az login|No token available|az cli", re.I)
SSHADD = re.compile(r"""(ssh-add(?: [^\s`'")]+)*)""")
mask = lambda s: re.sub(r"/tmp/tmp[a-z0-9_]{8}", "/tmp/<TMP>", s)

def fin(w, b, r):
    r["norm_stdout"] = mask(w.norm(r["stdout"], b)); r["norm_stderr"] = mask(w.norm(r["stderr"], b))
    t = r["stdout"] + r["stderr"]
    r["keyfile_lines"] = [l.strip() for l in t.splitlines() if "ssh-add <key-file>" in l]
    r["n_ssh_add_l"] = sum(1 for l in t.splitlines() if "ssh-add -l" in l)
    r["bad"] = [l.strip()[:200] for l in t.splitlines() if BAD.search(l)]
    r["dep_https"] = [h for h in r["https"] if h.startswith("REQ") and "releases/latest" not in h]
    r["sig"] = hashlib.sha256((str(r["rc"]) + r["norm_stdout"] + "\x00" + r["norm_stderr"] + "\x00" + json.dumps(r["dep_https"])).encode()).hexdigest()[:16]
    for k in ("stdout", "stderr", "connects", "https_t"): r.pop(k, None)
    return r

def cells(w, b):
    key = w.sshd_dir / "pp_key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", PASS, "-f", str(key)], check=True)
    with open(w.sshd_dir / "authorized_keys", "a") as f: f.write((w.sshd_dir / "pp_key.pub").read_text())
    out = []
    def run(name, argv, deps, key_mode, extra=None):
        p = w.project(name, deps); env = w.env(name, extra or {})
        return p, env, fin(w, b, w.run(b, argv, p, env, name, key=key_mode))
    for host, spec in HOSTS.items():
        for form, (declared, extra_argv) in FORMS.items():
            deps = [spec] if declared else None
            argv = ["install", "--ssh", *extra_argv] + ([] if declared else [spec])
            _, _, r = run(f"{host}-{form}-badkey", argv, deps, "bad"); r["role"] = "fail-badkey"; out.append(r)
            for mode in (["pty", "askpass"] if form == "A" and host != "ado" else ["pty"]):
                name = f"{host}-{form}-agent-{mode}"; sock = str(w.root / f"ag-{name}.sock")
                ag = subprocess.run(["ssh-agent", "-a", sock], capture_output=True, text=True, check=True).stdout
                pid = re.search(r"SSH_AGENT_PID=(\d+)", ag).group(1)
                try:
                    p, env, r1 = run(name, argv, deps, "agent", {"SSH_AUTH_SOCK": sock}); r1["role"] = "fail-empty-agent"
                    printed = [m.strip() for m in SSHADD.findall("\n".join([r1["norm_stdout"], r1["norm_stderr"]]))]
                    r1["printed_ssh_add"] = printed; out.append(r1)
                    runs = []
                    for cmd in sorted(set(printed)):
                        lit = [str(key) if re.fullmatch(r"<[^>]+>", t) else t for t in shlex.split(cmd)]
                        aenv = {**os.environ, "SSH_AUTH_SOCK": sock}
                        rc, o = ssh_add_pty(lit, aenv) if mode == "pty" else ssh_add_askpass(lit, aenv, w)
                        runs.append({"printed": cmd, "mode": mode, "rc": rc, "out": o.replace(str(w.root), "<W>")[:200]})
                    r2 = fin(w, b, w.run(b, argv, p, env, name + "-rerun", key="agent")); r2["role"] = "rerun"; r2["ssh_add_runs"] = runs
                    lock = p / "apm.lock.yaml"
                    r2["lock_commit"] = re.findall(r"resolved_commit: *'?([0-9a-f]{40})", lock.read_text()) if lock.exists() else None
                    out.append(r2)
                finally:
                    subprocess.run(["kill", pid])
        A = ["install", "--ssh", spec]
        for name, argv, km, extra in ((f"{host}-ctl-fallback", ["install", "--ssh", "--allow-protocol-fallback", spec], "bad", {}),
                                      (f"{host}-ctl-nopref", ["install", spec], "bad", {}),
                                      (f"{host}-ctl-ssh-success", A, "good", {})):
            _, _, r = run(name, argv, None, km, extra); r["role"] = "control"; out.append(r)
    return out

if __name__ == "__main__":
    res = {"builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7479", mitm=True)
        try:
            res["commit"] = w.commit; res["builds"][lab] = {"binary": b, "cells": cells(w, b)}
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
