import json,sys
for l in open(sys.argv[1]):
    r=json.loads(l)
    links=";".join(f"{k}->{v}" for k,v in r["links"].items())
    lk=r["lock"]; dfh=lk.get("deployed_file_hashes") or []
    print(f'{r["bin"]:4} {r["form"]:2} {r["order"]:10} s{r["step"]} {r["home"]:4} rc={r["rc"]} {"REWRITE" if r["lock_rewritten"] else "       "} lock={lk.get("sha256")} ch={",".join(c[:19] for c in lk.get("content_hash") or [])} link=[{links}] dfh={[d.strip()[:60] for d in dfh]}')
    if r["rc"]: print("      ERR:", (r["stderr_tail"] or r["stdout_tail"])[-300:].replace("\n"," | "))
