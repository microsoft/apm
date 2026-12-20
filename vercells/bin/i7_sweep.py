#!/usr/bin/env python3
"""I7 sweep: every target (from the build's KNOWN_TARGETS) x scope (project, -g) installing the
MCP-bearing bundle; for every rc != 0 install, the exact world diff (added/removed/changed).
Usage: i7_sweep.py <out-json> <bundle> <targets,comma> <label>=<bin> ..."""
import json, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm


def tree(base):
    d = {}
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).as_posix()
        if rel.startswith(("apmcache/", "home/.cache/")):
            continue
        if p.is_symlink():
            d[rel] = "-> " + str(p.readlink())
        elif p.is_dir():
            d[rel + "/"] = "<dir>"
        else:
            d[rel] = p.read_bytes().decode(errors="replace").replace(str(base), "<BASE>")
    return d


def one(b, bundle, t, scope):
    base = Path(saferm.new("vercell-i7s-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, None, None)
        if scope == "user":
            (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
            cwd, args = home, ["install", "-g", "--target", t, bundle]
        else:
            proj = base / "proj"; proj.mkdir()
            (proj / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{t}]\n")
            cwd, args = proj, ["install", "--target", t, bundle]
        t0 = tree(base)
        rc, o, _ = run(b, args, cwd, env)
        t1 = tree(base)
        rec = {"rc": rc, "x": [norm(l.strip(), base) for l in o.splitlines() if "[x]" in l][:3]}
        if rc != 0:
            rec["added"] = sorted(k for k in t1 if k not in t0)
            rec["removed"] = sorted(k for k in t0 if k not in t1)
            rec["changed"] = sorted(k for k in t1 if k in t0 and t0[k] != t1[k])
            rec["mcp"] = any("MCP" in l for l in rec["x"])
        return rec
    finally:
        saferm.rm(base)  # recorded mktemp path only


dest, bundle, targets = sys.argv[1], sys.argv[2], sys.argv[3].split(",")
res = {}
for lab, b in (a.split("=", 1) for a in sys.argv[4:]):
    for t in targets:
        for scope in ("project", "user"):
            r = one(b, bundle, t, scope); res[f"{lab}|{t}|{scope}"] = r
            if r["rc"] != 0:
                files = [k for k in r["added"] if not k.endswith("/") and ".apm-lifecycle.lock" not in k]
                print(f"I7 [{lab}] {t} {scope} rc{r['rc']} mcp={r['mcp']} added-files={files} removed={r['removed']} changed={r['changed']} x={r['x'][:1]}")
            else:
                print(f"I7 [{lab}] {t} {scope} rc0")
Path(dest).write_text(json.dumps(res, indent=1))
