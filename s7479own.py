"""L2 21:08: owner of the G5 gitea cell (generic shorthand host, --ssh --update, unknown host key; + refused twin). Usage: s7479own.py <out> label=bin .."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7479m import cell
SPEC = "gitea.example.org/acme/tools"
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-own")
    try:
        res[lab] = []
        for mode in ("hostkey-unknown", "refused"):
            for form, deps, argv in (("update", [SPEC], ["install", "--ssh", "--update", "--policy", "{pol}"]), ("download", [SPEC], ["install", "--ssh", "--policy", "{pol}"])):
                c = cell(w, b, f"{mode}-{form}", deps, argv, mode=mode)
                res[lab].append({"cell": c["cell"], "rc": c["rc"], "connect_443": c["connect_443"], "auth_lines": [l for l in (c["stdout"] + c["stderr"]).splitlines() if "authentication" in l.lower() or "ssh-add" in l][:3],
                                 "head": [l.strip()[:200] for l in (c["stdout"] + c["stderr"]).splitlines() if l.strip()][4:8]})
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, rows in res.items():
    for r in rows: print(f"{lab:6} {r['cell']:26} rc={r['rc']} 443={r['connect_443']} auth/ssh-add lines={[l.strip()[:120] for l in r['auth_lines']]}")
