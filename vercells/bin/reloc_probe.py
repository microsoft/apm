#!/usr/bin/env python3
"""Probes: dump relocated claude hook files; default-root codex install+uninstall (hooks bundle)."""
import json, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap
hooks = Path(sys.argv[1]); bins = dict(a.split("=", 1) for a in sys.argv[2:])
for lab, b in bins.items():
    base = Path(saferm.new("vercell-probe-"))
    try:
        home = base / "home"; root = base / "elsewhere" / "claude-root"
        (home / ".apm").mkdir(parents=True); root.mkdir(parents=True)
        (home / ".apm" / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [claude]\n")
        env = env_for(base, home, "CLAUDE_CONFIG_DIR", root)
        rc, out, _ = run(b, ["install", "-g", "--target", "claude", str(hooks)], home, env)
        print(f"===== {lab} claude relocated rc{rc}")
        for f in ("settings.json", "apm-hooks.json"):
            print(f"--- {f}:", norm((root / f).read_text(), base))
    finally:
        saferm.rm(base)
    base = Path(saferm.new("vercell-probe-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True); (home / ".codex").mkdir()
        (home / ".apm" / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [codex]\n")
        env = env_for(base, home, "CODEX_HOME", None); env.pop("CODEX_HOME", None)
        s0 = snap(home)
        rc, out, _ = run(b, ["install", "-g", "--target", "codex", str(hooks)], home, env)
        s1 = snap(home)
        rc2, out2, _ = run(b, ["uninstall", "-g", "nb-hooked"], home, env)
        s2 = snap(home)
        wrote = [k for k in s1 if k not in s0 and not k.startswith((".apm/", ".apm-local/"))]
        print(f"===== {lab} codex DEFAULT root install rc{rc} wrote={wrote} uninstall rc{rc2} left={[k for k in wrote if k in s2]}")
    finally:
        saferm.rm(base)
