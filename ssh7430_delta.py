"""Diff per-cell signatures between two ssh7430 runs (old head vs new head); commit shas masked."""
import json, re, sys
def sig(r, commit):
    m = lambda s: re.sub(r"\b[0-9a-f]{7,40}\b", "<sha>", s or "")
    return {"rc": r["rc"], "ssh": sorted({(c.get("target"), c.get("port")) for c in r["ssh_client"] if c.get("target")}),
            "srv": sorted(set(r["ssh_server"])), "https": sorted(r["https"]), "remote_https": r["git_remote_https"],
            "conn": sorted({x.split(":")[0] for x in r["connects"]}),
            "lock_ok": (r.get("lock_commit") == [commit]) if r.get("lock_commit") else r.get("lock_commit"),
            "lock_repo": r.get("lock_repo"), "out": m(r["norm_stdout"]), "err": m(r["norm_stderr"])}
for old_f, new_f in zip(sys.argv[1::2], sys.argv[2::2]):
    O, N = json.load(open(old_f)), json.load(open(new_f))
    for lab in N["builds"]:
        oc = {c["cell"]: c for c in O["builds"][lab]["cells"]}
        for c in N["builds"][lab]["cells"]:
            k = c["cell"]
            if k not in oc:
                print(f"{lab:5} {k}: NEW"); continue
            a, b = sig(oc[k], O["commit"]), sig(c, N["commit"])
            d = [f for f in a if a[f] != b[f]]
            print(f"{lab:5} {k}: {'UNCHANGED' if not d else 'CHANGED ' + ','.join(d)}")
            for f in d:
                print(f"        {f}: old={str(a[f])[:160]!s}")
                print(f"        {f}: new={str(b[f])[:160]!s}")
