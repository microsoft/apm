#!/usr/bin/env python3
"""I7 probe: exact world diff left by a refused codex install of the MCP-bearing bundle."""
import difflib, shutil, sys, tempfile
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


bundle, lab, b = sys.argv[1], *sys.argv[2].split("=", 1)
for kind in ("default", "relocated"):
    base = Path(saferm.new("vercell-i7-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        (home / ".apm" / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [codex]\n")
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, None, None); env.pop("CODEX_HOME", None)
        if kind == "default":
            (home / ".codex").mkdir()
        else:
            r = base / "elsewhere" / "codex-root"; r.mkdir(parents=True); env["CODEX_HOME"] = str(r)
        t0 = tree(base)
        rc, o, _ = run(b, ["install", "-g", "--target", "codex", bundle], home, env)
        t1 = tree(base)
        print(f"===== [{lab}] codex {kind}: install rc{rc}")
        print("  [x]:", [norm(l.strip(), base) for l in o.splitlines() if "[x]" in l])
        added = sorted(k for k in t1 if k not in t0); removed = sorted(k for k in t0 if k not in t1)
        changed = sorted(k for k in t1 if k in t0 and t0[k] != t1[k])
        print("  ADDED:", added); print("  REMOVED:", removed); print("  CHANGED:", changed)
        for k in changed:
            print(f"  --- diff {k}")
            for l in difflib.unified_diff(t0[k].splitlines(), t1[k].splitlines(), lineterm="", n=0):
                if l[:1] in "+-" and not l.startswith(("+++", "---")):
                    print("     ", l[:200])
        for k in added:
            if k.endswith(("lock.yaml", ".json", ".toml")) and not k.endswith("/"):
                print(f"  +++ {k}:"); [print("     ", l[:200]) for l in t1[k].splitlines()[:40]]
    finally:
        saferm.rm(base)
