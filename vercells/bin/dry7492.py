#!/usr/bin/env python3
"""#7492: does `apm install --dry-run` create dirs/files? apm.yml declares an MCP server; per target.
Snapshot the whole project + HOME (dirs included, files by sha) before/after. Usage: dry7492.py <out-dir> <label>=<apm> ..."""
import json, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
import yaml
SRV = {"name": "srv", "registry": False, "transport": "stdio", "command": "node", "args": ["--stdio"]}
def cell(binary, target):
    w = L.W(binary, 0o022); b = w.base; rec = {"target": target}
    try:
        p = b / "work/proj"; p.mkdir(parents=True)
        (p / "apm.yml").write_text(yaml.safe_dump({"name": "proj", "version": "1.0.0", "targets": [target], "dependencies": {"apm": [], "mcp": [SRV]}}))
        roots = {"P": p, "H": w.home}
        s0 = {f"{k}:{r}": v for k, root in roots.items() for r, v in L.snap(root, True).items()}
        rc, out = w.run([binary, "install", "--dry-run"], p)
        s1 = {f"{k}:{r}": v for k, root in roots.items() for r, v in L.snap(root, True).items()}
        created = sorted(k for k in s1 if k not in s0); modified = sorted(k for k in s1 if k in s0 and s0[k] != s1[k]); removed = sorted(k for k in s0 if k not in s1)
        rec.update(rc=rc, created=created, modified=modified, removed=removed, created_dirs=[k for k in created if s1[k] == "D"],
                   out=" ".join(out.replace(str(b), "<W>").split())[-500:])
        return rec
    finally:
        rm(str(b))
if __name__ == "__main__":
    od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True)
    for a in sys.argv[2:]:
        lab, bb = a.split("=", 1); res = [cell(bb, t) for t in ("windsurf", "cursor", "codex", "claude")]
        (od / f"dry7492-{lab}.json").write_text(json.dumps(res, indent=1))
        for r in res:
            print(f"{lab} {r['target']}: rc={r['rc']} created={r['created']} modified={r['modified']} removed={r['removed']}")
