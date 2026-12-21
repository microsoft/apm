"""#7430 e2220606: (a) strict SSH key failure on 3 forms prints only the SSH remedy; (b) HINT RULE with a real ssh-agent:
run the printed ssh-add literally (placeholder -> real key path), re-run the same install. Usage: ssh7430e.py <out> label=bin ..."""
import json, os, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
from ssh7430 import ADO, ado_https
HIT = re.compile(r"az login|ADO_APM_PAT|Personal Access Token|Git Credential Manager|To fix:|credential helper|az cli", re.I)
SSHADD = re.compile(r'''(ssh-add(?: [^\s`'")]+)*)''')
FORMS = {"A-cli-arg": ([], ["install", "--ssh", "--policy", "{pol}", ADO]),
         "D-declared": ([ADO], ["install", "--ssh", "--policy", "{pol}"]),
         "U-update": ([ADO], ["install", "--ssh", "--update", "--policy", "{pol}"])}

def finish(w, b, r):
    r["ado_https"] = ado_https(r); r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
    r["hits"] = [f"{s}:{i}: {l}" for s in ("stdout", "stderr") for i, l in enumerate(r["norm_" + s].splitlines(), 1) if HIT.search(l)]
    return r

def cells(w, b):
    out = []
    for form, (deps, argv) in FORMS.items():
        for cache in ("cache", "nocache"):
            name = f"a-{form}-{cache}"; p = w.project(name, deps)
            env = w.env(name, {"APM_NO_CACHE": "1"} if cache == "nocache" else {})
            out.append(finish(w, b, w.run(b, [a.format(pol=w.policy) for a in argv], p, env, name, key="bad")))
    key = str(w.sshd_dir / "good_key")
    for form, (deps, argv) in FORMS.items():
        name = f"b-{form}-agent"; p = w.project(name, deps)
        sock = str(w.root / f"agent-{form}.sock")
        ag = subprocess.run(["ssh-agent", "-a", sock], capture_output=True, text=True, check=True).stdout
        pid = re.search(r"SSH_AGENT_PID=(\d+)", ag).group(1)
        try:
            env = w.env(name, {"SSH_AUTH_SOCK": sock})
            av = [a.format(pol=w.policy) for a in argv]
            r1 = finish(w, b, w.run(b, av, p, env, name + "-1-fail", key="agent")); r1["role"] = "fail-with-empty-agent"
            text = r1["stdout"] + r1["stderr"]
            printed = sorted(set(m.strip() for m in SSHADD.findall(text)))
            r1["printed_ssh_add"] = printed
            r1["agent_list_before"] = subprocess.run(["ssh-add", "-l"], env={**os.environ, "SSH_AUTH_SOCK": sock}, capture_output=True, text=True).stdout.strip()
            out.append(r1)
            runs = []
            for cmd in printed:
                toks = shlex.split(cmd)
                lit = [key if re.fullmatch(r"<[^>]+>|\[[^]]+\]", t) else t for t in toks]
                if lit == toks and len(toks) > 1 and not toks[-1].startswith("-"):
                    lit = toks  # a concrete path printed: run as printed
                pr = subprocess.run(lit, env={**os.environ, "SSH_AUTH_SOCK": sock}, capture_output=True, text=True)
                runs.append({"printed": cmd, "ran": lit, "rc": pr.returncode, "out": (pr.stdout + pr.stderr).strip()[:300]})
            listed = subprocess.run(["ssh-add", "-l"], env={**os.environ, "SSH_AUTH_SOCK": sock}, capture_output=True, text=True).stdout.strip()
            r2 = finish(w, b, w.run(b, av, p, env, name + "-2-rerun", key="agent")); r2["role"] = "rerun-after-ssh-add"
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
        lab, b = spec.split("=", 1); w = World(lab + "e")
        try:
            res["commit"] = w.commit; res["builds"][lab] = {"binary": b, "world": str(w.root), "cells": cells(w, b)}
        finally:
            w.close()
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
