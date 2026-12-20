#!/usr/bin/env python3
"""#7308 since-version: project-scope `apm install <packed hooked bundle>`; does it print
"[!] Skipped packed bundle path 'scripts/start.sh' ..." AND deploy that script anyway?"""
import shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap
bundle = sys.argv[1]
for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
    base = Path(saferm.new("vercell-7308-"))
    try:
        home = base / "home"; home.mkdir()
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        proj = base / "proj"; proj.mkdir(); (proj / "apm.yml").write_text("name: proj\nversion: 1.0.0\ntargets: [claude]\n")
        pkg = base / "pkg" / "nb-hooked-1.0.0"; shutil.copytree(bundle, pkg, symlinks=True)
        env = env_for(base, home, None, None)
        s0 = snap(base, base)
        rc, o, _ = run(b, ["install", str(pkg)], proj, env)
        s1 = snap(base, base)
        w = sorted(k for k in s1 if s0.get(k) != s1[k] and not k.startswith(("pkg/", "home/.cache")))
        o = norm(o, base)
        skip = [l.strip() for l in o.splitlines() if "Skipped packed bundle path 'scripts/start.sh'" in l]
        dep = [k for k in w if k.endswith("start.sh")]
        print(f"===== [{lab}] cd <W>/proj && apm install <W>/pkg/nb-hooked-1.0.0   rc={rc}")
        print(f"skip line printed: {bool(skip)} -> {skip}")
        print(f"start.sh deployed: {bool(dep)} -> {dep}")
        print(f"all writes: {w}")
        print("----- output -----"); print(o.rstrip()); print("----- end -----")
    finally:
        saferm.rm(base)
