"""#7479 L2/QL ADO az-bearer control rerun (long JWT): no --ssh, no ADO_APM_PAT, az token available; head vs main."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7479m import cell, AZ_OK, ADO
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-7479bear")
    try:
        az = w.root / "az-ok"; az.mkdir(); (az / "az").write_text(AZ_OK); (az / "az").chmod(0o755); w.az_dir = str(az)
        res[lab] = [cell(w, b, f"ado-bearer-{f}", d, a) for f, d, a in (("validation", None, ["install", "--policy", "{pol}", ADO]), ("download", [ADO], ["install", "--policy", "{pol}"]))]
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for i, c in enumerate(res["head"]):
    m = res["main"][i]
    print(c["cell"], "rc", c["rc"], "/main", m["rc"], "sig", "==" if c["sig"] == m["sig"] else "!=", "| https", c["https"][:2], "| main https", m["https"][:2])
    print("   out:", [l for l in (c["stdout"] + c["stderr"]).splitlines() if "[x]" in l or "+-" in l][:2])
