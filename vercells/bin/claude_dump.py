#!/usr/bin/env python3
"""Dump the relocated-claude settings.json and marketplace.json per binary (normalized)."""
import shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm
bundle = sys.argv[1]
for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
    base = Path(saferm.new("vercell-cdump-"))
    try:
        home = base / "home"; root = base / "elsewhere" / "claude-root"
        (home / ".apm").mkdir(parents=True); root.mkdir(parents=True)
        (home / ".apm" / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [claude]\n")
        rc, out, _ = run(b, ["install", "-g", "--target", "claude", bundle], home, env_for(base, home, "CLAUDE_CONFIG_DIR", root))
        print(f"===== {lab} rc{rc}")
        for f in (root / "settings.json", home / ".agents/plugins/.claude-plugin/marketplace.json"):
            print(f"--- {f.name}\n" + norm(f.read_text(), base))
    finally:
        saferm.rm(base)
