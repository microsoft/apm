"""#7517 2085b0b7 G5 fold: --ssh --update on generic hosts [gitea shorthand, ssh://bitbucket:7999] x [hostkey-unknown, hostkey-changed]:
"Failed to clone repository ... via SSH." + git's host-key line, NO "SSH authentication", NO ssh-add, 0 git-remote-https, project
state unchanged. Key-refused control (bad key). Policy-ON, S142 404. Usage: s7517g5.py <out> label=bin .."""
import hashlib, json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7479m import mask
SPECS = {"gitea": "gitea.example.org/acme/tools", "bitbucket7999": "ssh://git@bitbucket.example.com:7999/project/repo.git"}
def snap(p):
    return {str(x.relative_to(p)): hashlib.sha256(x.read_bytes()).hexdigest()[:10] for x in p.rglob("*") if x.is_file()}
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-g5"); rows = []
    try:
        for nm, spec in SPECS.items():
            for mode, key in (("hostkey-unknown", "good"), ("hostkey-changed", "good"), ("key-refused", "bad")):
                name = f"{nm}-{mode}"; p = w.project(name, [spec])
                env = w.env(name, {"VER_SSH_MODE": mode} if mode.startswith("hostkey") else {})
                w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
                s0 = snap(p)
                r = w.run(b, ["install", "--ssh", "--update", "--policy", w.policy], p, env, name, key=key)
                s1 = snap(p)
                t = mask(w.norm(r["stdout"] + "\n" + r["stderr"], b))
                lines = [l.strip() for l in t.splitlines() if l.strip()]
                rows.append({"cell": name, "rc": r["rc"], "failed_to_clone": any("Failed to clone repository" in l and "via SSH" in l for l in lines),
                             "git_hostkey": [l[:160] for l in lines if "host key" in l.lower() or "REMOTE HOST IDENTIFICATION" in l][:2],
                             "ssh_auth": [l[:200] for l in lines if "SSH authentication" in l], "ssh_add": [l[:200] for l in lines if "ssh-add" in l],
                             "remote_https": r["git_remote_https"], "egress": [h for h in r["https"] if "releases/latest" not in h],
                             "state_changed": sorted(k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k)),
                             "out": t.strip()[:2500], "sig": hashlib.sha256((str(r["rc"]) + t).encode()).hexdigest()[:16]})
        res[lab] = rows
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, rows in res.items():
    for r in rows:
        print(f"{lab:6} {r['cell']:30} rc={r['rc']} clone-fail={r['failed_to_clone']} hostkey={bool(r['git_hostkey'])} ssh-auth={len(r['ssh_auth'])} ssh-add={len(r['ssh_add'])} remote-https={len(r['remote_https'])} egress={len(r['egress'])} state-changed={r['state_changed']}")
