#!/usr/bin/env python3
"""#7290 / I7 gate: a failed (rc != 0) install of the MCP-bearing bundle must preserve state.
Usage: i7_gate.py <out-json> <bundle> <label>=<bin> ...
Legs: codex -g with ~/.codex present; codex -g with CODEX_HOME outside HOME; and the targets whose real
install refuses the MCP server in the #7287 matrix: agent-skills (project, -g), antigravity -g,
grok-bot (project, -g), grok-build (project, -g), opencode project.
PASS per leg (only when rc != 0): the world is byte-identical after the command apart from APM's
lifecycle bookkeeping (*.apm-lifecycle.lock and their dirs), and no deployment receipt says "created".
A leg that exits 0 is reported as rc0 (no refusal to judge)."""
import json, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm

LEGS = [("codex", "user", "default"), ("codex", "user", "relocated"), ("agent-skills", "project", ""),
        ("agent-skills", "user", ""), ("antigravity", "user", ""), ("grok-bot", "project", ""), ("grok-bot", "user", ""),
        ("grok-build", "project", ""), ("grok-build", "user", ""), ("opencode", "project", "")]
BOOK = (".apm-lifecycle.lock", "home/.apm-local/")


def tree(base):
    d = {}
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).as_posix()
        if rel.startswith(("apmcache/", "home/.cache/")):
            continue
        d[rel + ("/" if p.is_dir() and not p.is_symlink() else "")] = (
            "-> " + str(p.readlink()) if p.is_symlink() else "<dir>" if p.is_dir()
            else p.read_bytes().decode(errors="replace").replace(str(base), "<BASE>"))
    return d


def one(b, bundle, t, scope, variant):
    base = Path(saferm.new("vercell-i7g-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, None, None); env.pop("CODEX_HOME", None)
        if scope == "user":
            (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
            cwd, args = home, ["install", "-g", "--target", t, bundle]
        else:
            proj = base / "proj"; proj.mkdir()
            (proj / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{t}]\n")
            cwd, args = proj, ["install", "--target", t, bundle]
        if variant == "default":
            (home / ".codex").mkdir()
        elif variant in ("relocated", "relocated-cfgdir"):
            r = base / "elsewhere" / "codex-root"; r.mkdir(parents=True); env["CODEX_HOME"] = str(r)
            if variant == "relocated-cfgdir":  # config.toml is a folder (with a user file in it)
                (r / "config.toml").mkdir(); (r / "config.toml" / "user.txt").write_text("mine\n")
        t0 = tree(base)
        rc, o, _ = run(b, args, cwd, env)
        t1 = tree(base)
        diff = sorted([("+", k) for k in t1 if k not in t0] + [("-", k) for k in t0 if k not in t1]
                      + [("~", k) for k in t1 if k in t0 and t0[k] != t1[k]])
        real = [d for d in diff if not (d[1].endswith(BOOK[0]) or d[1].startswith(BOOK[1]))]
        created = [k for k in t1 if "deployment-receipts" in k and '"origin": "created"' in t1[k]]
        rec = {"rc": rc, "x": [norm(l.strip(), base) for l in o.splitlines() if "[x]" in l][:2],
               "diff_beyond_bookkeeping": real, "receipts_claiming_created": created}
        rec["verdict"] = "rc0" if rc == 0 else ("PASS" if not real and not created else "FAIL")
        return rec
    finally:
        saferm.rm(base)  # recorded mktemp path only


import os
dest, bundle = sys.argv[1], sys.argv[2]
if os.environ.get("I7_LEGS"):
    LEGS = [tuple((x.split("/") + ["-"])[:3]) for x in os.environ["I7_LEGS"].split(",")]
    LEGS = [(t, s, "" if v == "-" else v) for t, s, v in LEGS]
res = {}
for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
    for t, scope, variant in LEGS:
        r = one(b, bundle, t, scope, variant); key = f"{t}|{scope}|{variant or '-'}"; res[f"{lab}|{key}"] = r
        files = [f"{s}{k}" for s, k in r["diff_beyond_bookkeeping"] if not k.endswith("/")]
        print(f"I7-GATE [{lab}] {key} {r['verdict']} rc{r['rc']} files={files} receipts-created={len(r['receipts_claiming_created'])} x={r['x'][:1]}")
Path(dest).write_text(json.dumps(res, indent=1))
