"""#7430 a9d411a7: passphrase-protected key + REAL ssh-agent on the 3 ADO strict forms (A CLI arg, U --update, D download).
(1) failing run with the key NOT in the agent: count printed `ssh-add <key-file>` lines (must be exactly 1), `ssh-add -l` (0),
az/PAT/GCM/"To fix:" (0). (2) HINT RULE: run the printed `ssh-add <key-file>` literally (placeholder -> real key path),
passphrase typed via a PTY (mode=pty) or via SSH_ASKPASS + SSH_ASKPASS_REQUIRE=force (mode=askpass); then the SAME apm
command: rc0 over SSH, 0 ADO HTTPS. Usage: ssh7430f.py <out.json> label=binary ..."""
import json, os, pty, re, select, shlex, subprocess, sys, time
sys.path.insert(0, "/opt/ver")
from sshworld import World
from ssh7430 import ADO, ado_https
PASS = "ver-passphrase-7430"
BAD = re.compile(r"az login|ADO_APM_PAT|Personal Access Token|Git Credential Manager|To fix:|credential helper|az cli", re.I)
ADD_KEY = re.compile(r"ssh-add <key-file>")
ADD_L = re.compile(r"ssh-add -l")
SSHADD = re.compile(r"""(ssh-add(?: [^\s`'")]+)*)""")
FORMS = {"A-cli-arg": ([], ["install", "--ssh", "--policy", "{pol}", ADO]),
         "U-update": ([ADO], ["install", "--ssh", "--update", "--policy", "{pol}"]),
         "D-download": ([ADO], ["install", "--ssh", "--policy", "{pol}"])}

def ssh_add_pty(argv, env):
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(argv[0], argv, env)
    buf, sent, t0 = b"", False, time.time()
    while time.time() - t0 < 20:
        r, _, _ = select.select([fd], [], [], 0.5)
        if r:
            try:
                chunk = os.read(fd, 1024)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            if not sent and b"passphrase" in buf.lower():
                os.write(fd, (PASS + "\n").encode()); sent = True
    _, st = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(st), buf.decode(errors="replace").replace(PASS, "<PASS>").strip()

def ssh_add_askpass(argv, env, w):
    ap = w.root / "askpass.sh"
    ap.write_text(f"#!/bin/sh\necho '{PASS}'\n"); ap.chmod(0o700)
    e = {**env, "SSH_ASKPASS": str(ap), "SSH_ASKPASS_REQUIRE": "force", "DISPLAY": ":0"}
    p = subprocess.run(argv, env=e, capture_output=True, text=True, stdin=subprocess.DEVNULL, start_new_session=True)
    return p.returncode, (p.stdout + p.stderr).strip()

def finish(w, b, r):
    r["ado_https"] = ado_https(r); r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
    t = r["stdout"] + r["stderr"]
    r["n_ssh_add_keyfile_lines"] = sum(1 for l in t.splitlines() if ADD_KEY.search(l))
    r["n_ssh_add_l_lines"] = sum(1 for l in t.splitlines() if ADD_L.search(l))
    r["bad_hits"] = [l.strip() for l in t.splitlines() if BAD.search(l)]
    return r

def cells(w, b):
    key = w.sshd_dir / "pp_key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", PASS, "-f", str(key)], check=True)
    with open(w.sshd_dir / "authorized_keys", "a") as f:
        f.write((w.sshd_dir / "pp_key.pub").read_text())
    out = []
    for mode in ("pty", "askpass"):
        for form, (deps, argv) in FORMS.items():
            name = f"{form}-{mode}"; p = w.project(name, deps)
            sock = str(w.root / f"agent-{name}.sock")
            ag = subprocess.run(["ssh-agent", "-a", sock], capture_output=True, text=True, check=True).stdout
            pid = re.search(r"SSH_AGENT_PID=(\d+)", ag).group(1)
            try:
                env = w.env(name, {"SSH_AUTH_SOCK": sock})
                av = [a.format(pol=w.policy) for a in argv]
                r1 = finish(w, b, w.run(b, av, p, env, name + "-1-fail", key="agent")); r1["role"] = "fail-key-not-in-agent"
                printed = [m.strip() for m in SSHADD.findall(r1["stdout"] + r1["stderr"])]
                r1["printed_ssh_add"] = printed
                out.append(r1)
                runs = []
                for cmd in sorted(set(printed)):
                    toks = shlex.split(cmd)
                    lit = [str(key) if re.fullmatch(r"<[^>]+>", t) else t for t in toks]
                    aenv = {**os.environ, "SSH_AUTH_SOCK": sock}
                    rc, o = ssh_add_pty(lit, aenv) if mode == "pty" else ssh_add_askpass(lit, aenv, w)
                    runs.append({"printed": cmd, "ran": " ".join(lit).replace(str(w.root), "<W>"), "mode": mode, "rc": rc, "out": o.replace(str(w.root), "<W>")[:300]})
                listed = subprocess.run(["ssh-add", "-l"], env={**os.environ, "SSH_AUTH_SOCK": sock}, capture_output=True, text=True).stdout.strip()
                r2 = finish(w, b, w.run(b, av, p, env, name + "-2-rerun", key="agent")); r2["role"] = "rerun-same-command"
                r2["ssh_add_runs"] = runs; r2["agent_list_after"] = listed
                lock = p / "apm.lock.yaml"
                r2["lock_commit"] = re.findall(r"resolved_commit: *'?([0-9a-f]{40})", lock.read_text()) if lock.exists() else None
                out.append(r2)
            finally:
                subprocess.run(["kill", pid])
    return out

if __name__ == "__main__":
    res = {"builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "f")
        try:
            res["commit"] = w.commit
            res["builds"][lab] = {"binary": b, "version": subprocess.run([b, "--version"], capture_output=True, text=True).stdout.strip().splitlines()[-1],
                                  "world": str(w.root), "cells": cells(w, b)}
        finally:
            w.close()
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
