"""QL #7460 docs truth: GitHub virtual file, `apm install --ssh acme/tools/prompts/hello.prompt.md`, with a fake credential present
via GITHUB_APM_PAT / GITHUB_TOKEN / `gh auth token` (shim). Records the Authorization SCHEME per request (never the value)."""
import json, os, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
VF = "acme/tools/prompts/hello.prompt.md"
TOK = "ghp_VERFAKE" + "9" * 34
res = {"builds": {}}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1); w = World(lab + "-7460f", mitm=True)
    try:
        gh = w.root / "gh-shim"; gh.mkdir()
        (gh / "gh").write_text(f'#!/bin/sh\nif [ "$1 $2" = "auth token" ]; then echo {TOK}; exit 0; fi\nexit 1\n'); (gh / "gh").chmod(0o755)
        out = []
        for mode, extra, ghs in (("none", {}, False), ("GITHUB_APM_PAT", {"GITHUB_APM_PAT": TOK}, False),
                                 ("GITHUB_TOKEN", {"GITHUB_TOKEN": TOK}, False), ("gh-auth-token", {}, True)):
            p = w.project(mode); env = w.env(mode, extra)
            if ghs: env["PATH"] = f"{gh}:{env['PATH']}"
            r = w.run(b, ["install", "--ssh", VF], p, env, mode)
            out.append({"mode": mode, "rc": r["rc"], "argv": ["apm", *r["argv"][1:]],
                        "requests": [h for h in r["https"] if h.startswith("REQ") and "releases/latest" not in h],
                        "ssh": sorted({c.get("target") for c in r["ssh_client"] if c.get("target")}),
                        "token_echoed": TOK in r["stdout"] + r["stderr"],
                        "result": [l.strip()[:260] for l in r["stderr"].splitlines() if "[x]" in l]})
        res["builds"][lab] = {"binary": b, "cells": out}
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, B in res["builds"].items():
    print(f"##### {lab}")
    for c in B["cells"]:
        print(f"=== credential={c['mode']} `{' '.join(c['argv'])}` rc={c['rc']} ssh={c['ssh']} token_echoed={c['token_echoed']}")
        for h in c["requests"]: print("    " + h[:240])
        for l in c["result"]: print("    RESULT " + l)
