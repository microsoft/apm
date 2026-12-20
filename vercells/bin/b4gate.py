#!/usr/bin/env python3
"""B4 gate (#7305): project install of a LOCAL BUNDLE to cursor/gemini/pi with no .<t>/ dir.
Usage: b4gate.py <out-json> <bundle> <label>=<bin> ...   (first label = RED control)
Per target and build, three worlds:
  NODIR  bundle route, no target dir      -> the cell
  PREDIR bundle route, target dir created -> what the bundle route writes once the root exists
  YML    apm.yml route, same server def   -> the reference MCP file content
PASS (NODIR): rc 0; the MCP file exists; its parsed content == YML's; the "wrote: <file>" line is
printed (so true); the NODIR file set == PREDIR's (no path beyond what an existing root gets)."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap

MCPF = {"cursor": ".cursor/mcp.json", "gemini": ".gemini/settings.json", "pi": ".pi/mcp.json"}
SKIP = ("apm.lock.yaml", ".apm-local/", "apm.yml")
YML = """name: proj
version: 1.0.0
targets: [{t}]
dependencies:
  mcp:
    - {{"name": "nb-hooked-mcp", "registry": false, "transport": "stdio", "command": "node", "args": ["--stdio"]}}
"""


def world(b, bundle, t, kind):
    base = Path(saferm.new(f"vercell-b4-{t}-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        proj = base / "proj"; proj.mkdir(); env = env_for(base, home, None, None)
        if kind == "YML":
            (proj / "apm.yml").write_text(YML.format(t=t)); args = ["install", "--target", t]
        else:
            (proj / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{t}]\n"); args = ["install", "--target", t, str(bundle)]
            if kind == "PREDIR":
                (proj / f".{t}").mkdir()
        h0 = snap(home, base)
        rc, o, _ = run(b, args, proj, env)
        files = {k: v for k, v in snap(proj, base).items() if not any(s in k for s in SKIP)}
        h1 = snap(home, base)
        home_changed = sorted(k for k in set(h0) | set(h1) if h0.get(k) != h1.get(k)
                              and "deployment-receipts" not in k and "lifecycle.lock" not in k and ".apm-local" not in k)
        mf = proj / MCPF[t]
        content = None
        if mf.is_file():
            try:
                content = json.loads(mf.read_text())
            except ValueError:
                content = mf.read_text()
        o = norm(o, base)
        return {"rc": rc, "files": sorted(files), "mcp_content": content, "home_changed": home_changed,
                "wrote_line": any(f"wrote: {MCPF[t]}" in l for l in o.splitlines()),
                "x": [l.strip() for l in o.splitlines() if l.strip().startswith("[x]")][:2]}
    finally:
        saferm.rm(base)


def main():
    dest, bundle = sys.argv[1], sys.argv[2]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
        for t in MCPF:
            w = {k: world(b, bundle, t, k) for k in ("NODIR", "PREDIR", "YML")}
            n, p, y = w["NODIR"], w["PREDIR"], w["YML"]
            p_rel = [f for f in p["files"]]
            n_rel = [f for f in n["files"]]
            extra = sorted(set(n_rel) - set(p_rel)); missing = sorted(set(p_rel) - set(n_rel))
            written = n["mcp_content"] is not None
            srv = lambda c: c.get("mcpServers") if isinstance(c, dict) else c  # gemini settings.json also holds the bundle's hooks
            same = written and srv(n["mcp_content"]) == srv(y["mcp_content"]) and n["mcp_content"] == p["mcp_content"]
            ok = n["rc"] == 0 and written and same and n["wrote_line"] and not extra and not missing and not n["home_changed"]
            res[f"{lab}|{t}"] = {**w, "extra_vs_predir": extra, "missing_vs_predir": missing, "verdict": "PASS" if ok else "FAIL"}
            print(f"B4 [{lab}] {t} {'PASS' if ok else 'FAIL'} rc{n['rc']} mcp-written={written} equals-yml-route={same} "
                  f"wrote-line={n['wrote_line']} (true={written}) files-vs-predir extra={extra} missing={missing} "
                  f"home-changed={n['home_changed']} nodir-files={n['files']}", flush=True)
            print(f"   yml-route mcp: {json.dumps(y['mcp_content'])[:300]}", flush=True)
    Path(dest).write_text(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
