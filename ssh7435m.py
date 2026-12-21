"""INT #7435 record: full PACKAGE named on the CLI, `apm install --ssh github.com/acme/tools`, GITHUB_TOKEN=<seed>; the
api.github.com/repos/acme/tools metadata request answered 200 / 401 / 404 (everything else default 502). Authorization per request."""
import json, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm
SEED = "ghp_VERSEEDMETA" + "5" * 31
META = json.dumps({"id": 1, "name": "tools", "full_name": "acme/tools", "private": False, "default_branch": "main",
                   "owner": {"login": "acme"}}).encode()
res = {}
b = sys.argv[2]
for case, code, body in (("a-200", 200, META), ("b-401", 401, b""), ("b-404", 404, b"")):
    w = World("7435m-" + case, mitm=True)
    try:
        sshworld._Proxy.overrides = [("api.github.com", "/repos/acme/tools", code, body)]
        p = w.project(case); r = w.run(b, ["install", "--ssh", "github.com/acme/tools"], p, w.env(case, {"GITHUB_TOKEN": SEED}), case, key="good")
        reqs = [x for x in r["req_headers"] if "releases/latest" not in x["line"]]
        res[case] = {"rc": r["rc"], "ssh": sorted(set(r["ssh_server"])), "seed_out": SEED in r["stdout"] + r["stderr"],
                     "reqs": [(x["host"], x["line"], x["status"], [f"{k}: {v.replace(SEED, '<seed>')}" for k, v in x["headers"]]) for x in reqs]}
    finally:
        sshworld._Proxy.overrides = []; w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for case, c in res.items():
    print(f"=== {case}: `apm install --ssh github.com/acme/tools` GITHUB_TOKEN=<seed> rc={c['rc']} ssh={c['ssh']} seed_in_output={c['seed_out']}")
    for h, l, st, hd in c["reqs"]:
        auth = [x for x in hd if x.lower().startswith("authorization")]
        print(f"    {h} {l} -> answered {st}; Authorization: {auth or 'NONE'}")
        if h == "api.github.com": print("        headers: " + " | ".join(hd))
