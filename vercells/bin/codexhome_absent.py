#!/usr/bin/env python3
"""#7295: targets [codex], CODEX_HOME=<absent dir under the world>; apm install -g <packed bundle> (no --target),
real and --dry-run in fresh worlds. Prints rc, full output, whether the root was created, files written."""
import shutil, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, snap
bundle = sys.argv[1]
for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
    for mode in ("real", "dry"):
        base = Path(saferm.new("vercell-7295-"))
        try:
            home = base / "home"; (home / ".apm").mkdir(parents=True)
            (home / ".apm" / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [codex]\n")
            st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
            root = base / "elsewhere" / "codex-home"  # absent: parent not created either
            env = env_for(base, home, "CODEX_HOME", root)
            pkg = base / "pkg" / "nb-hooked-1.0.0"; shutil.copytree(bundle, pkg, symlinks=True)
            s0 = snap(base, base)
            args = [b, "install", "-g", str(pkg)] + (["--dry-run"] if mode == "dry" else [])
            p = subprocess.run(args, cwd=home, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            s1 = snap(base, base)
            w = sorted(k for k in s1 if s0.get(k) != s1[k] and not k.startswith(("home/.apm/", "home/.apm-local/", "home/.cache/", "apmcache/")))
            out = (p.stdout + p.stderr).replace(str(base), "<W>")
            print(f"########## [{lab}] {mode.upper()}: apm install -g <W>/pkg/nb-hooked-1.0.0{' --dry-run' if mode == 'dry' else ''}  (CODEX_HOME=<W>/elsewhere/codex-home, absent)")
            print(f"rc={p.returncode}  CODEX_HOME created={root.exists()}  files written (excl. ~/.apm bookkeeping)={w}")
            print("----- output -----"); print(out.rstrip()); print("----- end -----")
        finally:
            saferm.rm(base)  # recorded mktemp path only
