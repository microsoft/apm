"""QL S140 cell for docs PR #7414: consumer targets [claude, copilot, codex]; dep = packed Claude plugin with an MCP server,
dependency-level targets: [claude]. Which harness gets what?"""
import sys, re, json
sys.path.insert(0, "/opt/ver")
import parity7186 as P
from cells import *
b = bin_for(sys.argv[1] if len(sys.argv) > 1 else "6f0a7b47")
TG = sys.argv[2]
print("===== consumer targets: [" + TG + "]")
with World("p7414") as w:
    P.producer(w, b)
    w.write("apm.yml", f"name: cons\nversion: 1.0.0\ntargets: [{TG}]\ndependencies:\n  apm:\n"
            "    - path: ../dist/producer-1.0.0\n      targets: [claude]\n")
    print("apm.yml:"); [print("  >", l) for l in (w.proj / "apm.yml").read_text().splitlines()]
    print("package: <W>/dist/producer-1.0.0 (packed Claude plugin: 2 skills, 1 PreToolUse hook, .mcp.json server 'echo-srv' stdio `echo`)")
    s0 = snapshot(w.proj, SKIP)
    r = w.run(b, "install")
    print(f"$ apm install   -> rc={r.rc}   (stdout+stderr combined, full)")
    for l in r.out.splitlines():
        print("  |", l.replace(str(w.root), "<W>").rstrip()[:200])
    print("files written by the install (project):")
    for x in diff(s0, snapshot(w.proj, SKIP)):
        p = x.split(":")[0]
        if not p.startswith("apm_modules/") and (w.proj / p).is_file():
            print("  +", p)
    for rel in (".claude/settings.json", ".github/copilot/settings.json", ".vscode/mcp.json", ".mcp.json", ".codex/config.toml", ".github/copilot/mcp.json"):
        f = w.proj / rel
        print(f"FILE {rel}:", ("\n" + f.read_text()) if f.exists() else "(absent)")
    cs = w.proj / ".github/copilot/settings.json"
    print("(a) .github/copilot/settings.json:", cs.read_text() if cs.exists() else "(absent)")
    print("(b)/(c) every project file that names echo-srv (outside apm_modules/ and the deployed plugin copy):")
    for p in sorted(w.proj.rglob("*")):
        rel = str(p.relative_to(w.proj))
        if p.is_file() and not rel.startswith(("apm_modules/", ".agents/plugins/")):
            try:
                t = p.read_text()
            except Exception:
                continue
            if "echo-srv" in t:
                print(f"  - {rel}:")
                for l in t.splitlines():
                    if "echo-srv" in l or '"command"' in l:
                        print("      ", l.strip()[:150])
    print("deployed plugin copy carries .mcp.json:", (w.proj / ".agents/plugins/producer/.mcp.json").exists())
    home = Path(w.env["HOME"])
    print("user-scope MCP files naming echo-srv:", [str(p.relative_to(home)) for p in home.rglob("*") if p.is_file() and "echo-srv" in p.read_text(errors="ignore")][:5])
