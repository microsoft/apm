#!/usr/bin/env python3
"""#7425 black-box: `apm deps list` (+ -f json). Usage: bb7425.py <out-dir> <label>=<apm> ...
(a) a path package NAMED 'bundle:evil' (MCP srv-pkg, targets [cursor]) + a local bundle 'evil'
    (provenance bundle:evil, MCP srv-bun) installed with --target claude: each row's own targets only.
(b) MCP-only path package installed with --runtime intellij: Targets shows intellij, JSON known+[intellij]."""
import json, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
import yaml
def mcp(name): return {"name": name, "registry": False, "transport": "stdio", "command": "echo", "args": ["hi"]}
def run_list(w, b, cwd, rec):
    s0 = L.snap(b); rc, out = w.run([w.binary, "deps", "list"], cwd); rcj, oj = w.run([w.binary, "deps", "list", "-f", "json"], cwd); s1 = L.snap(b)
    rec["list_rc"], rec["json_rc"] = rc, rcj
    rec["table"] = [l.rstrip() for l in out.replace(str(b), "<W>").splitlines() if l.strip()]
    try:
        d = json.loads(oj); rec["json_rows"] = [{"name": p.get("name") or p.get("package") or p.get("id"), "targets": p.get("targets"), "mcps": p.get("mcps", p.get("mcp"))} for s in d["data"]["scopes"] for p in s["packages"]]
    except Exception as e:
        rec["json_err"] = f"{e}: {oj[-300:]}"
    rec["list_writes"] = L.delta(s0, s1)
def cell_a(binary):
    w = L.W(binary, 0o022); b = w.base; rec = {"cell": "a-bundle-evil"}
    try:
        pkg = b / "work/evilpkg"; (pkg / ".apm/skills/p").mkdir(parents=True); (pkg / ".apm/skills/p/SKILL.md").write_text("---\nname: p\ndescription: p\n---\nP\n")
        (pkg / "apm.yml").write_text(yaml.safe_dump({"name": "bundle:evil", "version": "1.0.0", "description": "d", "dependencies": {"mcp": [mcp("srv-pkg")]}}))
        src = b / "work/evil"; (src / ".apm/skills/e").mkdir(parents=True); (src / ".apm/skills/e/SKILL.md").write_text("---\nname: e\ndescription: e\n---\nE\n")
        (src / "apm.yml").write_text(yaml.safe_dump({"name": "evil", "version": "1.0.0", "license": "MIT", "description": "d", "targets": ["claude"], "dependencies": {"apm": [], "mcp": [mcp("srv-bun")]}}))
        for a in (["install", "--no-policy"], ["pack", "--format", "claude-plugin", "-o", "dist"]):
            rc, out = w.run([binary, *a], src); assert rc == 0, out[-300:]
        bundle = src / "dist/evil-1.0.0"
        cons = b / "work/consumer"; cons.mkdir()
        (cons / "apm.yml").write_text(yaml.safe_dump({"name": "cons", "version": "1.0.0", "targets": ["cursor"], "dependencies": {"apm": ["../evilpkg"]}}))
        (cons / ".cursor").mkdir(); (cons / ".claude").mkdir()
        rc1, o1 = w.run([binary, "install", "--no-policy"], cons); rc2, o2 = w.run([binary, "install", "--no-policy", str(bundle), "--target", "claude"], cons)
        rec["install_rcs"] = [rc1, rc2]; rec["install_tail"] = [" ".join(o.replace(str(b), "<W>").split())[-250:] for o in (o1, o2)]
        rec["mcp_files"] = {f: json.loads((cons / f).read_text()).get("mcpServers", {}).keys().__repr__() for f in (".cursor/mcp.json", ".mcp.json") if (cons / f).exists()}
        run_list(w, b, cons, rec); return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally:
        rm(str(b))
def cell_b(binary):
    w = L.W(binary, 0o022); b = w.base; rec = {"cell": "b-mcp-only-intellij"}
    try:
        pkg = b / "work/mcponly"; pkg.mkdir(parents=True)
        (pkg / "apm.yml").write_text(yaml.safe_dump({"name": "mcponly", "version": "1.0.0", "description": "d", "dependencies": {"mcp": [mcp("echo-srv")]}}))
        cons = b / "work/consumer"; cons.mkdir()
        (cons / "apm.yml").write_text("name: cons\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - ../mcponly\n")
        rc, o = w.run([binary, "install", "--runtime", "intellij", "--no-policy"], cons); rec["install_rc"] = rc; rec["install_tail"] = " ".join(o.replace(str(b), "<W>").split())[-250:]
        run_list(w, b, cons, rec); return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally:
        rm(str(b))
if __name__ == "__main__":
    od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True)
    for a in sys.argv[2:]:
        lab, bb = a.split("=", 1); res = [cell_a(bb), cell_b(bb)]
        (od / f"bb7425-{lab}.json").write_text(json.dumps(res, indent=1))
        for r in res:
            print(f"== {lab} {r['cell']}: {r.get('harness_error', '')} installs={r.get('install_rcs', r.get('install_rc'))} mcp_files={r.get('mcp_files')} list_rc={r.get('list_rc')} json_rc={r.get('json_rc')} list_writes={r.get('list_writes')}")
            for l in r.get("table", []): print("   |", l[:200])
            for j in r.get("json_rows", []): print("   json:", j)
            if r.get("json_err"): print("   json_err:", r["json_err"])
