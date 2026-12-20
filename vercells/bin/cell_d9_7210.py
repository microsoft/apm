"""D9-7210: a warm (cached) policy chain must name the parent policy that set a rule,
the same as a cold run. World from L3207: ent.yml <- org.yml (URL chain, same host),
plus --policy-add ./repo-policy.yml that excludes secrets/**; untracked secrets/key.txt."""
import json
from vlib import world, summarize

HOST = "policy.example.test"
ENT = f"https://{HOST}/ent.yml"
ORG = f"https://{HOST}/org.yml"


def run(label, B, OUT, emit):
    cell = "D9-7210"
    with world("d97210") as w:
        (w.svc / "ent.yml").write_text('name: ent\nversion: "1.0"\nunmanaged_files:\n  action: deny\n  directories: [docs]\n')
        (w.svc / "org.yml").write_text(f'name: org\nversion: "1.0"\nextends: {ENT}\nunmanaged_files:\n  action: warn\n  directories: [secrets]\n')
        ports = w.start_fake({"gh": {}, "pol": {"routes": [
            {"re": r"^/ent\.yml$", "file": str(w.svc / "ent.yml")},
            {"re": r"^/org\.yml$", "file": str(w.svc / "org.yml")}]}})
        w.start_proxy("refuse", {"api.github.com:443": f"map:127.0.0.1:{ports['gh']}",
                                 f"{HOST}:443": f"map:127.0.0.1:{ports['pol']}"})
        p = w.project
        (p / "apm.yml").write_text("name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
        (p / ".github").mkdir()
        (p / "repo-policy.yml").write_text('name: repo\nversion: "1.0"\nunmanaged_files:\n  exclude: ["secrets/**"]\n')
        w.git_init("https://github.com/ver-noorg-7210/proj.git")
        w.prewarm_update_check(B)
        (p / "secrets").mkdir(); (p / "secrets" / "key.txt").write_text("k\n")
        argv = ["audit", "--ci", "--policy", ORG, "--policy-add", "./repo-policy.yml"]
        res = {}
        for phase in ("cold", "warm"):
            m = w.mark()
            rc, out, t = w.apm(B, argv, timeout=120)
            c, f = w.since(m)
            with open(OUT / f"{cell}.txt", "a") as fh:
                fh.write(f"===== {phase} rc={rc} t={t:.1f}s {json.dumps(summarize(c))}\n{out[-4000:]}\n")
            one = " ".join(out.split())
            res[phase] = {"rc": rc, "fetches": [r["path"] for r in f],
                          "names_parent": f"(url:{ENT})" in one,
                          "exclude_hint": "exclude of the parent policy" in one,
                          "remedy": sorted({" ".join(l.split()) for l in out.splitlines() if "Next:" in l})}
    c, wm = res["cold"], res["warm"]
    ok = c["names_parent"] and wm["names_parent"] and c["rc"] == wm["rc"] and c["remedy"] == wm["remedy"]
    same = c["remedy"] == wm["remedy"]
    for r in res.values():
        r.pop("remedy")
    emit(cell, "GREEN" if ok else "RED", warm_from_cache=not wm["fetches"], same_remedy=same, **res)
