#!/usr/bin/env python3
"""OpenCode ${CLAUDE_PLUGIN_ROOT} leg (QL via PGM/VER): a server whose args use ${CLAUDE_PLUGIN_ROOT}
must be SKIPPED for opencode with a [!] (as pi/antigravity do), rc 0, NO opencode.json entry for it,
and dry == real. Every route:
  BUNDLE-P  apm install --target opencode <bundle>           (project)
  BUNDLE-G  apm install -g --target opencode <bundle>        (user)
  YML       apm.yml dependencies.mcp entry, apm install --target opencode
  MCPFLAG   apm install --target opencode --mcp nb-hooked-mcp -- node ${CLAUDE_PLUGIN_ROOT}/skills/s/server.js
Usage: opencode_var.py <out-json> <var-bundle> <label>=<bin> ...
A route that writes the entry is a parity finding at that route's owner (named by the caller)."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm

SRV = "nb-hooked-mcp"
ARGS = '["${CLAUDE_PLUGIN_ROOT}/skills/s/server.js"]'
YML = ('name: proj\nversion: 1.0.0\ntargets: [opencode]\ndependencies:\n  mcp:\n'
       '    - {"name": "nb-hooked-mcp", "registry": false, "transport": "stdio", "command": "node", "args": ' + ARGS + '}\n')


def entries(root):
    found = {}
    for p in [root / "opencode.json", root / ".opencode/opencode.json", root / ".config/opencode/opencode.json"]:
        if p.is_file():
            try:
                mcp = (json.loads(p.read_text()) or {}).get("mcp") or {}
            except ValueError:
                mcp = {"<unparsable>": p.read_text()[:80]}
            if SRV in mcp:
                found[p.relative_to(root.parent).as_posix()] = mcp[SRV]
    return found


def world(b, bundle, route, dry):
    base = Path(saferm.new("vercell-ocvar-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        proj = base / "proj"; proj.mkdir(); env = env_for(base, home, None, None)
        if route == "BUNDLE-G":
            (home / ".apm/apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [opencode]\n")
            cwd, args = home, ["install", "-g", "--target", "opencode", str(bundle)]
        else:
            cwd = proj
            if route == "YML":
                (proj / "apm.yml").write_text(YML); args = ["install", "--target", "opencode"]
            else:
                (proj / "apm.yml").write_text("name: proj\nversion: 1.0.0\ntargets: [opencode]\n")
                args = (["install", "--target", "opencode", str(bundle)] if route == "BUNDLE-P" else
                        ["install", "--target", "opencode", "--mcp", SRV, "--", "node", "${CLAUDE_PLUGIN_ROOT}/skills/s/server.js"])
        if dry:
            args = args + ["--dry-run"] if "--" not in args else args[:args.index("--")] + ["--dry-run"] + args[args.index("--"):]
        rc, o, _ = run(b, args, cwd, env)
        o = norm(o, base)
        got = {**entries(proj), **entries(home)}
        return {"rc": rc, "entries": got,
                "skip_lines": [l.strip() for l in o.splitlines() if "[!]" in l and "CLAUDE_PLUGIN_ROOT" in l],
                "lists_opencode": any("opencode.json" in l for l in o.splitlines() if "dry-run" in l.lower() or l.strip().endswith("opencode.json")),
                "wrote_line": [l.strip() for l in o.splitlines() if "wrote:" in l and "opencode" in l.lower()],
                "x": [l.strip() for l in o.splitlines() if l.strip().startswith("[x]")][:2]}
    finally:
        saferm.rm(base)


def main():
    dest, bundle = sys.argv[1], sys.argv[2]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
        for route in ("BUNDLE-P", "BUNDLE-G", "YML", "MCPFLAG"):
            d, r = world(b, bundle, route, True), world(b, bundle, route, False)
            ok = (r["rc"] == 0 and not r["entries"] and r["skip_lines"] and d["rc"] == 0 and not d["entries"]
                  and not d["lists_opencode"] and not r["wrote_line"])
            res[f"{lab}|{route}"] = {"dry": d, "real": r, "verdict": "PASS" if ok else "FAIL"}
            print(f"OC-VAR [{lab}] {route} {'PASS' if ok else 'FAIL'} real rc{r['rc']} entry={r['entries']} skip={r['skip_lines'][:1]} "
                  f"wrote={r['wrote_line'][:1]} x={r['x'][:1]} | dry rc{d['rc']} lists-opencode={d['lists_opencode']} skip={len(d['skip_lines'])}", flush=True)
    Path(dest).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
