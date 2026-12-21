"""#7479 4350c981 L2 legs (VER 20:03/20:05), sshworld (roots in /tmp), policy-ON, head vs main 3b47f627.
Client mode hostkey-home: StrictHostKeyChecking=yes against $HOME/.ssh/known_hosts, HostKeyAlias = the user-facing [host]:port.
Shims on PATH: ssh-keyscan (scans the world sshd, prints the entry under the name it was asked for) and ssh-keygen (-R gets
-f $HOME/.ssh/known_hosts; the real binary would resolve ~ through passwd = the operator's REAL ~/.ssh).
Legs: a insteadOf -> :2222 unknown key; b changed key on strict :2222; c type: gitlab self-managed unknown key (+ no-type control);
d ADO Services with a declared port; e --update preflight sentence; every printed step is run VERBATIM, then the install re-runs.
Usage: s7479h.py <out.json> label=bin ..."""
import hashlib, json, os, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm

KEYSCAN = r'''#!/usr/bin/python3
import json, os, subprocess, sys
a = sys.argv[1:]; port = "22"
if a[:1] == ["-p"]: port = a[1]; a = a[2:]
host = a[-1]
with open(os.environ["VER_SHIM_LOG"], "a") as f: f.write(json.dumps({"shim": "ssh-keyscan", "argv": sys.argv[1:]}) + "\n")
out = subprocess.run(["/usr/bin/ssh-keyscan", "-T", "5", "-p", "%(wport)s", "127.0.0.1"], capture_output=True, text=True).stdout
name = host if port == "22" else "[" + host + "]:" + port
sys.stdout.write("".join(name + " " + l.split(" ", 1)[1] + "\n" for l in out.splitlines() if l and not l.startswith("#")))
'''
KEYGEN = r'''#!/usr/bin/python3
import json, os, sys
a = sys.argv[1:]
with open(os.environ["VER_SHIM_LOG"], "a") as f: f.write(json.dumps({"shim": "ssh-keygen", "argv": a}) + "\n")
if "-R" in a and "-f" not in a:
    a = a + ["-f", os.environ["HOME"] + "/.ssh/known_hosts"]
os.execv("/usr/bin/ssh-keygen", ["ssh-keygen", *a])
'''


def real_ssh_digest():
    out = {}
    for d in ("/home/vscode/.ssh", "/root/.ssh"):
        try:
            for f in sorted(os.listdir(d)):
                fp = os.path.join(d, f)
                out[fp] = hashlib.sha256(open(fp, "rb").read()).hexdigest()[:12] if os.path.isfile(fp) else "d"
        except OSError as e:
            out[d] = type(e).__name__
    return out


def mask(w, b, s):
    s = w.norm(s, b)
    return re.sub(r"SHA256:[A-Za-z0-9+/=]+", "SHA256:<FP>", s)


def setup(w, name, deps_yaml, gitcfg=None, seed_known=None):
    p = w.root / "work" / name; (p / ".github").mkdir(parents=True)
    (p / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\ntargets:\n  - copilot\ndependencies:\n  apm:\n{deps_yaml}")
    env = w.env(name, {"VER_SSH_MODE": "hostkey-home", "VER_SHIM_LOG": str(w.root / "cells" / name / "shims.jsonl")})
    home = env["HOME"]; binp = os.path.join(home, "bin"); os.makedirs(binp, exist_ok=True); os.makedirs(home + "/.ssh", exist_ok=True)
    open(binp + "/ssh-keyscan", "w").write(KEYSCAN % {"wport": w.port}); open(binp + "/ssh-keygen", "w").write(KEYGEN)
    os.chmod(binp + "/ssh-keyscan", 0o755); os.chmod(binp + "/ssh-keygen", 0o755)
    env["PATH"] = binp + ":" + env["PATH"]
    if gitcfg:
        for k, v in gitcfg:
            subprocess.run(["git", "config", "--file", home + "/.gitconfig", k, v], check=True)
    if seed_known:
        open(home + "/.ssh/known_hosts", "w").write(seed_known)
    return p, env


def summarize(w, b, r):
    t = mask(w, b, r["stdout"] + "\n" + r["stderr"])
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    return {"rc": r["rc"], "lines": lines[-40:],
            "connect": [h for h in r["https"] if "releases/latest" not in h],
            "git_remote_https": r["git_remote_https"], "ssh_ports": sorted({c.get("port") or "22" for c in r["ssh_client"] if c.get("target")}),
            "ssh_server": r["ssh_server"], "ssh_add": sum("ssh-add" in l for l in lines), "pat": sum(bool(re.search(r"\bPAT\b|GITHUB_APM_PAT|token", l)) for l in lines)}


def steps_from(lines):
    text = " ".join(lines)
    return re.findall(r"'(ssh-keygen -R [^']+|ssh-keyscan [^']+)'", text)


def converge(w, b, name, p, env, argv, steps):
    ran = []
    for st in steps:
        if st.startswith("ssh-keyscan"):
            r = subprocess.run(["bash", "-c", st + " >> ~/.ssh/known_hosts"], env=env, capture_output=True, text=True, timeout=60)
        else:
            r = subprocess.run(["bash", "-c", st], env=env, capture_output=True, text=True, timeout=60)
        ran.append({"step": st, "rc": r.returncode, "err": r.stderr.strip()[-200:]})
    kh = open(env["HOME"] + "/.ssh/known_hosts").read() if os.path.exists(env["HOME"] + "/.ssh/known_hosts") else ""
    r2 = w.run(b, argv, p, env, name + "-again", timeout=400)
    lock = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
    s2 = summarize(w, b, r2)
    return {"ran": ran, "known_hosts_names": sorted({l.split(" ", 1)[0] for l in kh.splitlines() if l.strip()}),
            "again": {"rc": s2["rc"], "ssh_server": s2["ssh_server"], "connect": s2["connect"], "ssh_ports": s2["ssh_ports"],
                      "locked_commit": bool(re.search(r"resolved_commit:\s*[0-9a-f]{40}", lock)), "tail": s2["lines"][-4:]}}


def legs(w, b):
    pol = ["--policy", w.policy]; out = []
    bad = " ".join((w.sshd_dir / "bad_key.pub").read_text().split()[:2])
    cells = [
        ("a-insteadof-2222", "    - gitlab.com/acme/tools\n", [("url.ssh://git@gitlab.com:2222/.insteadOf", "git@gitlab.com:")], None, ["install", "--ssh", *pol]),
        ("b-changed-2222-cli", "", None, f"[gitlab.com]:2222 {bad}\n", ["install", "--ssh", *pol, "ssh://git@gitlab.com:2222/acme/tools.git"]),
        ("b-changed-2222-declared", "    - ssh://git@gitlab.com:2222/acme/tools.git\n", None, f"[gitlab.com]:2222 {bad}\n", ["install", "--ssh", *pol]),
        ("c-type-gitlab-unknown", "    - git: ssh://git@git.corp.example/acme/tools.git\n      type: gitlab\n", None, None, ["install", "--ssh", *pol]),
        ("c-ctl-no-type-unknown", "    - git: ssh://git@git.corp.example/acme/tools.git\n", None, None, ["install", "--ssh", *pol]),
        ("d-ado-services-declared-port-ssh", "    - ssh://git@ssh.dev.azure.com:2222/v3/acmeorg/proj/tools\n", None, None, ["install", "--ssh", *pol]),
        ("d-ado-services-declared-port-https", "    - https://dev.azure.com:8443/acmeorg/proj/_git/tools\n", None, None, ["install", "--ssh", *pol]),
        ("e-update-preflight-unknown", "    - gitlab.com/acme/tools\n", None, None, ["install", "--ssh", "--update", *pol]),
        ("e-update-preflight-changed-2222", "    - ssh://git@gitlab.com:2222/acme/tools.git\n", None, f"[gitlab.com]:2222 {bad}\n", ["install", "--ssh", "--update", *pol]),
    ]
    ado = "dev.azure.com/acmeorg/proj/_git/tools"
    if os.environ.get("VER_7479H_SET") == "ado":
        cells = [
            ("d-ado-shorthand-port-2222-unknown", "    - dev.azure.com:2222/acmeorg/proj/_git/tools\n", None, None, ["install", "--ssh", *pol]),
            ("d-ado-scp-v3-unknown", "    - git@ssh.dev.azure.com:v3/acmeorg/proj/tools\n", None, None, ["install", "--ssh", *pol]),
            ("d-ctl-ado-no-port-unknown", f"    - {ado}\n", None, None, ["install", "--ssh", *pol]),
            ("e-ado-update-preflight-unknown", f"    - {ado}\n", None, None, ["install", "--ssh", "--update", *pol]),
            ("e-ado-update-preflight-changed", f"    - {ado}\n", None, f"ssh.dev.azure.com {bad}\n", ["install", "--ssh", "--update", *pol]),
            ("e-ado-port-update-preflight-unknown", "    - dev.azure.com:2222/acmeorg/proj/_git/tools\n", None, None, ["install", "--ssh", "--update", *pol]),
        ]
    for name, deps, gitcfg, seed, argv in cells:
        p, env = setup(w, name, deps, gitcfg, seed)
        if "--update" in argv:  # seed a lock first with a trusting client, then the update meets the host-key failure
            e0 = {**env, "VER_SSH_MODE": ""}
            sr = w.run(b, ["install", "--ssh", *pol], p, e0, name + "-seed", timeout=400)
            seed_rc = sr["rc"]
        r = w.run(b, argv, p, env, name, timeout=400)
        s = summarize(w, b, r); s["cell"] = name; s["steps"] = steps_from(s["lines"])
        s["seed_rc"] = seed_rc if "--update" in argv else None
        s["preflight_lines"] = [l for l in s["lines"] if "probe" in l.lower() or "No files were modified" in l]
        s["verify_first"] = any("verify" in l.lower() for l in s["lines"])
        s["probe_sentence"] = [l for l in s["lines"] if "HTTPS request" in l or "https request" in l.lower()]
        if s["steps"] and s["rc"]:
            s["converge"] = converge(w, b, name, p, env, argv, s["steps"])
        out.append(s)
    return out


if __name__ == "__main__":
    res = {"real_ssh_before": real_ssh_digest()}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7479h")
        try:
            res[lab] = legs(w, b)
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    res["real_ssh_after"] = real_ssh_digest()
    json.dump(res, open(sys.argv[1], "w"), indent=1)
    print("real ~/.ssh unchanged:", res["real_ssh_before"] == res["real_ssh_after"], res["real_ssh_before"])
    labs = [k for k in res if not k.startswith("real_")]
    for i, c in enumerate(res[labs[0]]):
        print("#####", c["cell"])
        for lab in labs:
            x = res[lab][i]
            cv = x.get("converge")
            print(f"  {lab:5} rc={x['rc']} ports={x['ssh_ports']} steps={x['steps']} verify={x['verify_first']} ssh-add={x['ssh_add']} pat={x['pat']} connect={len(x['connect'])} remote-https={len(x['git_remote_https'])}")
            if x["probe_sentence"]: print(f"        probe: {x['probe_sentence']}")
            if cv: print(f"        converge: ran={[(r['step'], r['rc']) for r in cv['ran']]} kh={cv['known_hosts_names']} again rc={cv['again']['rc']} ports={cv['again']['ssh_ports']} upload-pack={len(cv['again']['ssh_server'])} locked={cv['again']['locked_commit']} connect={len(cv['again']['connect'])}")
