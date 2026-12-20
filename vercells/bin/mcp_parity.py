#!/usr/bin/env python3
"""#7287 MCP dry-run parity gate. Usage: mcp_parity.py <out-json> <label>=<bin> ... -- <bname>=<bundle> ...
For every KNOWN target (passed via $TARGETS, comma list) x scope (project, user/-g) x bundle:
dry run and real install in fresh worlds. PASS when:
  (1) the dry listing (every "[dry-run] Would ..." group) == the real write set (bookkeeping excluded);
  (2) the same [!] skip lines (lines with "[!]" and "Skip") appear in both;
  (3) a refusal is reported the same way (dry rc != 0 iff real rc != 0, same first [x] line);
  (4) the dry run leaves the world byte-identical.
Usage-error exits (rc 2, both) count as consistent refusals."""
import json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap

BOOK = re.compile(r"(^|/)(\.apm|\.apm-local)/|^home/\.cache/|^apmcache/|(^|/)apm\.lock\.yaml$|(^|/)apm\.yml$|\.gitignore$")


def listing(out):
    lines = out.splitlines(); res = set(); heads = [n for n, l in enumerate(lines) if "[dry-run] Would " in l]
    for i in heads:
        for l in lines[i + 1:]:
            l = l.strip()
            if not l or l.startswith("["):
                break
            res.add(l)
    return res


def one(b, bundle, t, scope, mode):
    base = Path(saferm.new(f"vercell-mcpp-{t}-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, None, None)
        if scope == "user":
            (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n"); cwd = home
            args = ["install", "-g", "--target", t, bundle]
        else:
            cwd = base / "proj"; cwd.mkdir(); (cwd / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{t}]\n")
            args = ["install", "--target", t, bundle]
        if mode == "dry":
            args.append("--dry-run")
        s0 = snap(base, base)
        rc, o, _ = run(b, args, cwd, env)
        s1 = snap(base, base)
        o = norm(o, base)
        ch = sorted(k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k) and not k.startswith(".safe_rm_owner"))
        writes = {k for k in ch if not BOOK.search(k)}
        rel = "proj/" if scope == "project" else "home/"
        pred = set()
        for p in listing(o):
            pred.add(p[len("<BASE>/"):] if p.startswith("<BASE>/") else rel + p)
        return {"rc": rc, "writes": sorted(writes), "all_changed": ch, "pred": sorted(pred),
                "skips": sorted({l.strip() for l in o.splitlines() if "[!]" in l and "Skip" in l}),
                "x": [l.strip() for l in o.splitlines() if l.strip().startswith("[x]")][:2]}
    finally:
        saferm.rm(base)


def main():
    a = sys.argv[1:]; dest = a[0]; sep = a.index("--")
    bins = [x.split("=", 1) for x in a[1:sep]]; bundles = [x.split("=", 1) for x in a[sep + 1:]]
    targets = os.environ["TARGETS"].split(",")
    res = {}
    for lab, b in bins:
        for bn, bp in bundles:
            for t in targets:
                for scope in ("project", "user"):
                    d = one(b, bp, t, scope, "dry"); r = one(b, bp, t, scope, "real")
                    c1 = r["rc"] != 0 or set(d["pred"]) == set(r["writes"])
                    c2 = d["skips"] == r["skips"]
                    c3 = (d["rc"] != 0) == (r["rc"] != 0) and (r["rc"] == 0 or d["x"][:1] == r["x"][:1])
                    c4 = not d["all_changed"] or all(".apm-lifecycle.lock" in k for k in d["all_changed"])
                    ok = c1 and c2 and c3 and c4
                    if os.environ.get("OUTCOME_ONLY"):  # QL bar: (b) listing == real writes, dry writes nothing
                        c2 = c3 = True; ok = c1 and c4
                    k = f"{lab}|{bn}|{t}|{scope}"; res[k] = {"dry": d, "real": r, "c": [c1, c2, c3, c4]}
                    why = []
                    if not c1: why.append(f"pred-only={sorted(set(d['pred']) - set(r['writes']))[:4]} real-only={sorted(set(r['writes']) - set(d['pred']))[:4]}")
                    if not c2: why.append(f"skips dry={d['skips'][:2]} real={r['skips'][:2]}")
                    if not c3: why.append(f"refusal dry rc{d['rc']} {d['x'][:1]} real rc{r['rc']} {r['x'][:1]}")
                    if not c4: why.append(f"dry-changed={d['all_changed'][:4]}")
                    print(f"MCP-PARITY [{lab}] {bn} {t} {scope} {'PASS' if ok else 'FAIL'} dry rc{d['rc']} real rc{r['rc']} {' | '.join(why)}", flush=True)
    Path(dest).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
