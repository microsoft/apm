#!/usr/bin/env python3
"""QL ruling (4): codex + B2 bundle (MCP args use ${CLAUDE_PLUGIN_ROOT}), default ~/.codex and
relocated CODEX_HOME, dry + real. Usage: reloc_codexmcp.py <b2-bundle> <label>=<bin> ..."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reloc_cells import world_run
b2 = Path(sys.argv[1])
for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
    for kind in ("default", "outside"):
        for mode in ("dry", "real"):
            r = world_run(b, b2, "codex", "CODEX_HOME", mode, root_kind=kind)
            warn = [l.strip() for l in r["out"].splitlines() if "CLAUDE_PLUGIN_ROOT" in l or "nb-hooked-mcp" in l and "[!]" in l]
            print(f"[{lab}] codex {kind} {mode} rc{r['rc']} wrote={sorted(r['all_written_nonbook'])} "
                  f"x={r['x'][:2]} plugin-root-lines={warn[:3]}" + (f" predicted={r.get('predicted')}" if mode == "dry" else ""))
