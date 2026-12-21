"""QL 16:55 localization, full capture: --ssh --update, unknown host key, policy-ON, S142 404. Generic shorthand gitea on each build;
ssh://bitbucket.example.com:7999 control. Usage: s7479own2.py <out> label=bin[,bb] ..."""
import json, re, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7479m import cell
res = {}
for s in sys.argv[2:]:
    lab, rest = s.split("=", 1); b, _, bb = rest.partition(","); w = World(lab + "-own2")
    try:
        specs = [("gitea", "gitea.example.org/acme/tools")] + ([("bitbucket7999", "ssh://git@bitbucket.example.com:7999/project/repo.git")] if bb else [])
        res[lab] = []
        for nm, spec in specs:
            c = cell(w, b, f"{nm}-hostkey-unknown-update", [spec], ["install", "--ssh", "--update", "--policy", "{pol}"], mode="hostkey-unknown")
            t = c["stdout"] + "\n" + c["stderr"]
            res[lab].append({"cell": c["cell"], "rc": c["rc"], "stdout": c["stdout"], "stderr": c["stderr"], "egress": c["https"],
                             "git_hostkey_line": [l.strip() for l in t.splitlines() if "host key" in l.lower() and ("known" in l.lower() or "verification" in l.lower())][:2],
                             "wrong_cause": "SSH authentication" in t, "ssh_add": "ssh-add" in t})
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, rows in res.items():
    for r in rows:
        print(f"##### {lab} {r['cell']} rc={r['rc']} egress={r['egress']} wrong_cause={r['wrong_cause']} ssh-add={r['ssh_add']} git={r['git_hostkey_line']}")
        print("  STDOUT:\n" + "\n".join("    " + l[:260] for l in r["stdout"].splitlines() if l.strip()))
        print("  STDERR:\n" + "\n".join("    " + l[:260] for l in r["stderr"].splitlines() if l.strip()))
