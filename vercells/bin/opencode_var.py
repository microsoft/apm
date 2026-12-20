#!/usr/bin/env python3
"""OpenCode ${CLAUDE_PLUGIN_ROOT} leg (QL via PGM/VER): a server whose args use ${CLAUDE_PLUGIN_ROOT}
must be SKIPPED for opencode with a [!] (as pi/antigravity do), rc 0, NO opencode.json entry for it,
and dry == real. Every route:
  BUNDLE-P  apm install --target opencode <bundle>           (project)
  BUNDLE-G  apm install -g --target opencode <bundle>        (user)
  YML       apm.yml dependencies.mcp entry, apm install --target opencode
  MCPFLAG   apm install --target opencode --mcp nb-hooked-mcp -- node ${CLAUDE_PLUGIN_ROOT}/skills/s/server.js
Usage: opencode_var.py <out-json> <var-bundle> <label>=<bin> ...
Verdicts (QL pre-rulings, 2026-12-20):
  BUNDLE-P/BUNDLE-G  [!] skip naming CLAUDE_PLUGIN_ROOT and NO entry (a {env:CLAUDE_PLUGIN_ROOT} write is a
                     blocker, B2+B5); BUNDLE-P's rc is judged on the composed head (#7305), recorded only.
  MCPFLAG            writing {env:CLAUDE_PLUGIN_ROOT} is CORRECT (the user typed the reference); rc 0.
  YML                an expansion is CORRECT only when the path IS the package root (here the project, which
                     declares it) AND the written command starts (proj/skills/s/server.js prints a marker);
                     anywhere else is B2.
The dry run's opencode listing is recorded, not binding (#7287's planner)."""
import json, subprocess, sys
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


import re as _re
HINT_RE = _re.compile(r"from (\S+): it runs from .*Declare the bundle folder under dependencies\.apm in (\S+), then run '([^']+)'")


def follow_hint(b, o, base, cwd, env, proj, home):
    """Hint rule: do what the skip line says, then run its quoted command byte-identical."""
    line = next((l for l in o.splitlines() if "Declare the bundle folder" in l), None)
    m = HINT_RE.search(line or "")
    if not m:
        return {"hint": line, "followed": False}
    folder, manifest, cmd = m.group(1), m.group(2), m.group(3)
    mpath = Path(manifest.replace("<BASE>", str(base))) if manifest != "apm.yml" else cwd / "apm.yml"
    folder = folder.replace("<BASE>", str(base))
    mpath.write_text(mpath.read_text() + f"dependencies:\n  apm:\n    - {folder}\n")
    import shlex
    argv = shlex.split(cmd)
    rc, out, _ = run(b, argv[1:], cwd, env)
    out = norm(out, base)
    got = {**entries(proj), **entries(home)}
    started = None
    for e in got.values():
        c = e.get("command") if isinstance(e, dict) else None
        if isinstance(c, list) and c and not any("{env:" in x for x in c):
            p = subprocess.run(c, cwd=str(base), capture_output=True, text=True, timeout=30, env={"PATH": "/usr/local/bin:/usr/bin:/bin"})
            started = {"rc": p.returncode, "out": (p.stdout + p.stderr)[:160], "entry_exists": Path(c[-1]).is_file()}
    return {"hint": norm(line.strip(), base), "followed": True, "argv": argv, "rc": rc, "entries": got, "started": started,
            "skip_lines": [l.strip() for l in out.splitlines() if "[!]" in l and "CLAUDE_PLUGIN_ROOT" in l][:1],
            "x": [l.strip() for l in out.splitlines() if l.strip().startswith("[x]")][:2],
            "env_ref_written": any("{env:CLAUDE_PLUGIN_ROOT}" in json.dumps(v) for v in got.values())}


def world(b, bundle, route, dry):
    base = Path(saferm.new("vercell-ocvar-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        proj = base / "proj"; proj.mkdir(); env = env_for(base, home, None, None)
        srv = proj / "skills/s/server.js"; srv.parent.mkdir(parents=True); srv.write_text('console.log("SRV-STARTED")\n')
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
        started = None
        for e in got.values():
            cmd = e.get("command") if isinstance(e, dict) else None
            if isinstance(cmd, list) and cmd and not any("{env:" in c for c in cmd):
                p = subprocess.run(cmd, cwd=str(base), capture_output=True, text=True, timeout=30,
                                   env={"PATH": "/usr/local/bin:/usr/bin:/bin"})
                started = p.returncode == 0 and "SRV-STARTED" in p.stdout
        hint = None
        if not dry and route.startswith("BUNDLE"):
            hint = follow_hint(b, o, base, cwd, env, proj, home)
        return {"rc": rc, "entries": got, "started": started, "proj": str(proj), "hint": hint,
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
            ents = list(r["entries"].values())
            cmd = ents[0].get("command") if ents and isinstance(ents[0], dict) else None
            if route == "BUNDLE-P":
                ok = bool(r["skip_lines"]) and not r["entries"] and not d["entries"]
            elif route == "BUNDLE-G":
                ok = r["rc"] == 0 and bool(r["skip_lines"]) and not r["entries"] and not d["entries"]
            elif route == "MCPFLAG":
                ok = r["rc"] == 0 and cmd == ["node", "{env:CLAUDE_PLUGIN_ROOT}/skills/s/server.js"]
            else:
                ok = (r["rc"] == 0 and isinstance(cmd, list) and len(cmd) == 2
                      and cmd[1] == r["proj"] + "/skills/s/server.js" and r["started"] is True)
            res[f"{lab}|{route}"] = {"dry": d, "real": r, "verdict": "PASS" if ok else "FAIL"}
            print(f"OC-VAR [{lab}] {route} {'PASS' if ok else 'FAIL'} real rc{r['rc']} entry-command={cmd} started={r['started']} "
                  f"skip={r['skip_lines'][:1]} wrote={r['wrote_line'][:1]} x={r['x'][:1]} | dry rc{d['rc']} "
                  f"dry-entry={bool(d['entries'])} dry-lists-opencode={d['lists_opencode']} (recorded, #7287)", flush=True)
            if r.get("hint"):
                print(f"OC-HINT [{lab}] {route} " + json.dumps(r["hint"])[:900], flush=True)
    Path(dest).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
