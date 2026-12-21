"""#7479: GitHub CLI-arg (validation) x {hostkey-unknown, hostkey-changed, refused} under a 502 upstream (VER ruling: #7486 owns
the 404/401 CLI-arg leg) + world-mapped keyscan convergence. Run with VER_MITM_STATUS=502. Usage: s7479gh502.py <out> label=bin .."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import sshworld, safe_rm
from s7479m import cell, converge, forms, HOSTS
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-7479gh502"); out = []
    try:
        deps, argv = forms(HOSTS["github"][0])["validation"]
        for mode in ("hostkey-unknown", "hostkey-changed", "refused"):
            c = cell(w, b, f"github-{mode}-validation-502", deps, argv, mode=mode); c["status"] = sshworld._Proxy.status_code
            out.append(c); out.append(converge(w, b, "github", mode, "validation", c["keyscan"]))
        res[lab] = out
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
