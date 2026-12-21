"""#7479 f7c72148 binding extras. G2: strict ssh://git@gitlab.com:2222 dep, unknown host key -> printed `ssh-keyscan -p 2222 gitlab.com`;
run it VERBATIM (real network) and world-mapped (append), same install converges with the client asking for port 2222.
G5: generic hosts (ssh://git@bitbucket.example.com:7999/project/repo.git, gitea.example.org/acme/tools) x {hostkey-unknown, refused}
x {cli, declared, update}: output byte-equal to main (host:port kept). G4: every --update failure cell has ZERO CONNECT.
Usage: s7479g.py <out.json> head=bin main=bin"""
import json, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7479m import cell

P2222 = "ssh://git@gitlab.com:2222/acme/tools.git"
GENERIC = {"bitbucket7999": "ssh://git@bitbucket.example.com:7999/project/repo.git", "gitea": "gitea.example.org/acme/tools"}

def forms(spec):
    return {"cli": ([], ["install", "--ssh", "--policy", "{pol}", spec]), "declared": ([spec], ["install", "--ssh", "--policy", "{pol}"]),
            "update": ([spec], ["install", "--ssh", "--update", "--policy", "{pol}"])}

def g2(w, b):
    out = []
    for form in ("cli", "declared"):
        deps, argv = forms(P2222)[form]; name = f"G2-2222-{form}"
        c = cell(w, b, name, deps, argv, mode="hostkey-unknown"); c["role"] = "G2"
        printed = sorted({m.group(0) for k in c["keyscan"] for m in [re.search(r"ssh-keyscan (?:-p \d+ )?[\w.-]+", k)] if m})
        c["printed"] = printed
        if printed:
            lit = shlex.split(printed[0])
            l = subprocess.run(["timeout", "20", *lit], capture_output=True, text=True)
            c["literal"] = {"cmd": printed[0], "rc": l.returncode, "keys": len([x for x in l.stdout.splitlines() if x and not x.startswith("#")]), "err": l.stderr.strip()[-160:]}
        kh = w.sshd_dir / "kh_unknown"; before = kh.read_text()
        scan = subprocess.run(["ssh-keyscan", "-T", "5", "-p", str(w.port), "127.0.0.1"], capture_output=True, text=True).stdout
        kh.write_text(before + scan)
        try:
            r = cell(w, b, name + "-conv", deps, argv, mode="hostkey-unknown")
        finally:
            kh.write_text(before)
        lock = open(r["project"] + "/apm.lock.yaml").read() if __import__("os").path.exists(r["project"] + "/apm.lock.yaml") else ""
        c["converge"] = {"rc": r["rc"], "ssh": r["ssh_server"], "locked": bool(re.search(r"resolved_commit", lock)), "443": r["connect_443"]}
        out.append(c)
    return out

def g5(w, b):
    out = []
    for gid, spec in GENERIC.items():
        for mode in ("hostkey-unknown", "refused"):
            for form, (deps, argv) in forms(spec).items():
                c = cell(w, b, f"G5-{gid}-{mode}-{form}", deps, argv, mode=mode); c["role"] = "G5"; c["gid"] = gid; c["mode"] = mode; c["form"] = form; out.append(c)
    return out

if __name__ == "__main__":
    res = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1); w = World(lab + "-7479g")
        try:
            res[lab] = g2(w, b) + g5(w, b)
            for c in res[lab]:
                client = None
            res[lab + "_port"] = w.port
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
