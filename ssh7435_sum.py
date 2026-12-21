import json, sys
d = json.load(open(sys.argv[1]))
for lab, B in d["builds"].items():
    print(f"=== {lab} {B['binary']}")
    for r in B["cells"]:
        ssh_t = sorted({c.get("target") for c in r["ssh_client"] if c.get("target")})
        print(f"- {r['cell']} rc={r['rc']} ssh={ssh_t} srv={sorted(set(r['ssh_server']))} deployed={r['deployed']} leak={r['leak']}")
        for h in r["https"]: print("    " + h[:230])
        xl = [l.strip() for l in (r["stdout"] + r["stderr"]).splitlines() if "[x]" in l or "[!]" in l][:3]
        for l in xl: print("    | " + l[:230])
