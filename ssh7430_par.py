import json, difflib, sys
d = json.load(open(sys.argv[1]))
M = {c["cell"]: c for c in d["builds"]["main"]["cells"]}; H = {c["cell"]: c for c in d["builds"]["head"]["cells"]}
pre = tuple(sys.argv[2].split(","))
def sig(r):
    return (r["rc"], sorted(set(c.get("target") for c in r["ssh_client"] if c.get("target"))), sorted(set(r["ssh_server"])),
            sorted(r["https"]), r["git_remote_https"], sorted(set(r["connects"])) and sorted(set(x.split(":")[0] for x in r["connects"])), r.get("lock_commit"), r.get("lock_repo"))
for k in M:
    if not k.startswith(pre): continue
    m, h = M[k], H[k]
    eq = lambda a, b: "EQUAL" if a == b else "DIFF"
    print(f"{k}: transport/requests/rc/lock {eq(sig(m), sig(h))}; stdout {eq(m['norm_stdout'], h['norm_stdout'])}; stderr {eq(m['norm_stderr'], h['norm_stderr'])}")
    if sig(m) != sig(h): print("    main", sig(m)); print("    head", sig(h))
    for a, b, n in ((m["norm_stdout"], h["norm_stdout"], "out"), (m["norm_stderr"], h["norm_stderr"], "err")):
        if a != b:
            for l in list(difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0))[2:14]: print("   ", n, l[:220])
