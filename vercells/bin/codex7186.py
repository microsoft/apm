#!/usr/bin/env python3
"""#7186 CODEX_HOME parity (QL 19:54c): main's three cells, both routes, -g --target codex.
Usage: codex7186.py <out-json> <bundle-dir> <label>=<bin> ...
Cases: plain  CODEX_HOME=<base>/elsewhere/codex (exists, outside HOME)
       above  CODEX_HOME=<base> (holds HOME=<base>/home)
       rel    CODEX_HOME=rel-codex (relative; cwd <base>/work)
Routes: LOOSE      apm install -g --target codex <bundle>
        NATIVE     <bundle> declared in ~/.apm/apm.yml, apm install -g --target codex
        NATIVECMD  apm install -g --target claude,codex <bundle> (info: the command's declared route)
Per cell: dry run then real run; the world snapshot (whole base, caches and lifecycle locks excluded)
before/after each. ~/.codex holds a sentinel file."""
import json, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap

SKIP = ("apmcache/", "home/.cache/")

def world(base):
    s = snap(base, base)
    return {k: v for k, v in s.items() if not k.startswith(SKIP) and not k.endswith("lifecycle.lock")}

def one(b, bundle_src, route, case):
    base = Path(saferm.new("vercell-cx7186-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        (home / ".codex").mkdir(); (home / ".codex/SENTINEL").write_text("mine\n")
        work = base / "work"; work.mkdir()
        bundle = base / "bundles" / Path(bundle_src).name; shutil.copytree(bundle_src, bundle)
        codex = {"plain": base / "elsewhere/codex", "above": base, "holding": home, "rel": "rel-codex"}[case]
        if case == "plain":
            Path(codex).mkdir(parents=True)
        env = env_for(base, home, "CODEX_HOME", codex)
        yml = "name: user\nversion: 1.0.0\ntargets: [codex]\n"
        if route == "NATIVE":
            yml += f"dependencies:\n  apm:\n    - {bundle}\n"
            argv = ["install", "-g", "--target", "codex"]
        elif route == "LOOSE":
            argv = ["install", "-g", "--target", "codex", str(bundle)]
        else:
            argv = ["install", "-g", "--target", "claude,codex", str(bundle)]
        (home / ".apm/apm.yml").write_text(yml)
        t0 = world(base)
        rcd, od, _ = run(b, argv + ["--dry-run"], work, env)
        t1 = world(base)
        rcr, orl, _ = run(b, argv, work, env)
        t2 = world(base)
        ch = sorted(k for k in set(t1) | set(t2) if t1.get(k) != t2.get(k))
        return {"route": route, "case": case, "argv": norm(" ".join(argv), base), "codex_home": norm(str(codex), base),
                "dry_rc": rcd, "dry_unchanged": t0 == t1, "dry_x": [norm(l.strip(), base) for l in od.splitlines() if l.strip().startswith("[x]")][:3],
                "real_xx": [norm(l.strip(), base) for l in orl.splitlines() if l.strip().startswith("[x]")][:3],
                "real_rc": rcr, "real_x": [norm(l.strip(), base) for l in orl.splitlines() if l.strip().startswith(("[x]", "[!]"))][:3],
                "changed": {k: t2.get(k, "DELETED") for k in ch},
                "codex_home_files": sorted(k for k in ch if k.startswith(("elsewhere/codex/", "work/rel-codex/")) or (case == "above" and not k.startswith(("home/", "bundles/", "work/")))),
                "home_codex_untouched": all(not k.startswith("home/.codex/") for k in ch)}
    finally:
        saferm.rm(base)

def main():
    out, bundle = sys.argv[1], sys.argv[2]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
        for route in ("LOOSE", "NATIVE", "NATIVECMD"):
            for case in ("plain", "above", "holding", "rel"):
                r = one(b, bundle, route, case); res[f"{lab}|{route}|{case}"] = r
                same = r["dry_rc"] == r["real_rc"] and [x for x in r["dry_x"] if "failed after" not in x and "Install failed" not in x] == [x for x in r["real_xx"] if "failed after" not in x and "Install failed" not in x]
                r["dry_eq_real"] = same
                print(f"CX [{lab}] {route:9} {case:7} dry==real={same} dry rc{r['dry_rc']} unch={r['dry_unchanged']} real rc{r['real_rc']} codex_files={len(r['codex_home_files'])} ~/.codex untouched={r['home_codex_untouched']} changed={len(r['changed'])} x={r['real_x'][:1]}", flush=True)
    Path(out).write_text(json.dumps(res, indent=1))

if __name__ == "__main__":
    main()
