"""User-wide MCP line vs a block-mode policy (#7353/#7354 and PGM's apm.yml-route probe).
Usage: uw7340.py <route: bundle|apmyml> <label>=<bin> ...
Project scope, target windsurf (user-wide ~/.codeium/windsurf/mcp_config.json, seeded with the user's own 'mine').
Per policy (deny=block mcp.deny, warn=same deny in warn mode, allow): dry run then real run; record the
user-wide line, Would configure / Would be blocked lines, rcs, windsurf config sha before/after, tree change,
and every printed 'apm ...' hint line (executed verbatim afterwards in a copy of the world)."""
import hashlib, json, re, shlex, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import bmt7340 as B

SRV = "    - name: srv\n      registry: false\n      transport: http\n      url: https://srv.example.test/mcp\n"
HINT_RE = re.compile(r"(?:'|`|: )(apm [^'`]+?)(?:'|`|$)")

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.is_file() else None

def hints(text):
    return sorted({m.group(1).strip() for l in text.splitlines() for m in [HINT_RE.search(l)] if m})

import os
SCOPE = os.environ.get("UW_SCOPE", "project")
TARGET = os.environ.get("UW_TARGET", "windsurf")


def one(b, route, policy):
    base = Path(B.saferm.new("vercell-uw7340-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = B.env_for(base, home, None, None)
        deny_srv = B.DENY.replace("srv-claude", "srv")
        pol = base / "org-policy.yml"
        pol.write_text({"deny": deny_srv if route == "apmyml" else B.DENY,
                        "warn": (deny_srv if route == "apmyml" else B.DENY).replace("enforcement: block", "enforcement: warn")}.get(policy, B.ALLOW))
        cons = base / "consumer"; cons.mkdir()
        rec = {"route": route, "policy": policy}
        if route == "bundle":
            prod = base / "producer"; (prod / "skills/hi").mkdir(parents=True)
            (prod / "apm.yml").write_text(B.producer_yml()); (prod / "skills/hi/SKILL.md").write_text("---\nname: hi\ndescription: hi\n---\n# hi\n")
            (base / "allow.yml").write_text(B.ALLOW)
            rcp, op, _ = B.run(b, ["pack", "--format", "claude-plugin"], prod, dict(env, APM_POLICY_SOURCE=str(base / "allow.yml")))
            hint = [l for l in op.splitlines() if "Share with: apm " in l][0]
            bundle = prod / "build/prod7340-1.0.0"; shutil.copytree(bundle, cons / "build" / bundle.name)
            (cons / "apm.yml").write_text(f"name: consumer\nversion: 1.0.0\ntargets: [{TARGET}]\ndependencies:\n  apm: []\n")
            argv = shlex.split(hint.split("apm ", 1)[1]); rec["pack_hint"] = B.norm(hint.strip(), base)
            if SCOPE == "user":
                argv = ["install", "-g", str(bundle)]
        else:
            (cons / "apm.yml").write_text(f"name: consumer\nversion: 1.0.0\ntargets: [{TARGET}]\ndependencies:\n  apm: []\n  mcp:\n" + SRV)
            argv = ["install"]
            if SCOPE == "user":
                (home / ".apm/apm.yml").write_text((cons / "apm.yml").read_text())
                argv = ["install", "-g"]
        ws = home / ".codeium/windsurf/mcp_config.json"; ws.parent.mkdir(parents=True); ws.write_text('{"mcpServers": {"mine": {"command": "mine"}}}\n')
        if SCOPE == "user":
            for h in (".codeium/windsurf", ".grok"):
                (home / h).mkdir(parents=True, exist_ok=True)
            B.run(b, ["config", "set", "policy-source", str(pol)], cons, env)
        else:
            env["APM_POLICY_SOURCE"] = str(pol)
        snap = lambda: {**B.tree(cons), **{"HOME/" + k: v for k, v in B.tree(home).items()}}
        t0 = snap(); ws0 = sha(ws)
        rcd, od, _ = B.run(b, argv + ["--dry-run"], cons, env)
        dry_unchanged = snap() == t0
        rcr, orl, _ = B.run(b, argv, cons, env)
        t1 = snap()
        rec.update(argv=B.norm(" ".join(argv), base), dry_rc=rcd, dry_unchanged=dry_unchanged, real_rc=rcr,
                   user_wide_listed=[B.norm(l.strip(), base) for l in od.splitlines() if "user-wide MCP config" in l],
                   would_configure=[l.strip() for l in od.splitlines() if "Would configure MCP server" in l],
                   blocked=[l.strip() for l in od.splitlines() if "blocked by policy" in l.lower()],
                   policy_lines_dry=[B.norm(l.strip(), base) for l in od.splitlines() if "denied by pattern" in l or "Policy:" in l or "policy" in l.lower() and l.strip().startswith("[!]")],
                   mcp_files=sorted(k for k in snap() if "mcp" in k.lower() and not k.startswith(("bundles", "producer", "consumer/build")) and "receipt" not in k),
                   real_x=[B.norm(l.strip(), base) for l in orl.splitlines() if l.strip().startswith("[x]")][:3],
                   ws_sha_before=ws0, ws_sha_after=sha(ws), ws_servers=B.servers(ws),
                   changed=sorted(k for k in set(t0) | set(t1) if t0.get(k) != t1.get(k) and "lock" not in k and "deployment-receipts" not in k)[:8],
                   hints_dry=hints(B.norm(od, base)), hints_real=hints(B.norm(orl, base)))
        hres = []
        for h in rec["hints_dry"] + rec["hints_real"]:
            if "<" in h or "BASE" in h:
                hres.append([h, "not-runnable(placeholder)"]); continue
            rch, oh, _ = B.run(b, shlex.split(h)[1:], cons, env)
            hres.append([h, rch, [B.norm(l.strip(), base) for l in oh.splitlines() if l.strip().startswith(("[x]", "[+]", "[!]"))][:3]])
        rec["hint_runs"] = hres
        return rec
    finally:
        B.saferm.rm(base)

if __name__ == "__main__":
    route = sys.argv[1]
    for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
        for p in ("deny", "warn", "allow"):
            print(f"UW [{lab}|{SCOPE}|{TARGET}] " + json.dumps(one(b, route, p)), flush=True)
