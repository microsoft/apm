import json, sys, collections
d = json.load(open(sys.argv[1]))
print("origin commit", d["commit"][:12])
for lab, B in d["builds"].items():
    print(f"=== {lab} {B['binary']}")
    for r in B["cells"]:
        ssh_t = sorted({f'{c.get("target")}:{c.get("port") or "default"}' for c in r["ssh_client"] if c.get("kind") != "G" and c.get("target")})
        srv = sorted(set(r["ssh_server"]))
        https = collections.Counter(h for h in r["https"])
        dc = collections.Counter(c.split(":")[0] for c in r["connects"])
        direct = sorted({c for c in r["connects"] if c.startswith("DIRECT")})
        err = (r["stderr"].strip().splitlines() or [""])
        xl = [l for l in (r["stdout"] + r["stderr"]).splitlines() if "[x]" in l or "SSH" in l][:3]
        print(f"- {r['cell']} rc={r['rc']} {r['secs']}s ssh_target={ssh_t} ssh_srv={srv} auth={[a[:40] for a in r['sshd_auth']][:2]}")
        print(f"    https={dict(https)} ado_https={r['ado_https']} connects={dict(dc)} direct={direct[:4]} git_remote_https={r['git_remote_https']}")
        print(f"    lock={r.get('lock_commit') and [c[:12] for c in r['lock_commit']]} repo={r.get('lock_repo')} block={'enforcement=block' in r['stdout']} leak={r['secret_leak']}")
        if r.get("printed") is not None: print(f"    printed={r['printed']}")
        if r.get("hint"): print(f"    hint={r['hint']}")
        for l in xl: print("    | " + l.strip()[:230])
