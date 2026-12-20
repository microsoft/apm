"""T3 probe: a block-mode deny at project scope, target windsurf (user-wide MCP config).
Does the dry run still name the user-wide config the refused install never writes? Also: allow control."""
import json, shlex, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import bmt7340 as B

def one(b, policy):
    base = Path(B.saferm.new("vercell-uw7340-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = B.env_for(base, home, None, None)
        pol = base / "org-policy.yml"; pol.write_text(B.DENY if policy == "deny" else B.ALLOW)
        prod = base / "producer"; (prod / "skills/hi").mkdir(parents=True)
        (prod / "apm.yml").write_text(B.producer_yml()); (prod / "skills/hi/SKILL.md").write_text("---\nname: hi\ndescription: hi\n---\n# hi\n")
        (base / "allow.yml").write_text(B.ALLOW)
        rcp, op, _ = B.run(b, ["pack", "--format", "claude-plugin"], prod, dict(env, APM_POLICY_SOURCE=str(base / "allow.yml")))
        hint = [l for l in op.splitlines() if "Share with: apm " in l][0]
        cons = base / "consumer"; cons.mkdir(); bundle = prod / "build/prod7340-1.0.0"
        import shutil; shutil.copytree(bundle, cons / "build" / bundle.name)
        (cons / "apm.yml").write_text("name: consumer\nversion: 1.0.0\ntargets: [windsurf]\ndependencies:\n  apm: []\n")
        ws = home / ".codeium/windsurf/mcp_config.json"; ws.parent.mkdir(parents=True); ws.write_text('{"mcpServers": {"mine": {"command": "mine"}}}\n')
        env["APM_POLICY_SOURCE"] = str(pol)
        argv = shlex.split(hint.split("apm ", 1)[1])
        t0 = {**B.tree(cons), **{"HOME/" + k: v for k, v in B.tree(home).items()}}
        rcd, od, _ = B.run(b, argv + ["--dry-run"], cons, env)
        rcr, orl, _ = B.run(b, argv, cons, env)
        t1 = {**B.tree(cons), **{"HOME/" + k: v for k, v in B.tree(home).items()}}
        uw = [B.norm(l.strip(), base) for l in od.splitlines() if "user-wide MCP config" in l]
        cfg = [l.strip() for l in od.splitlines() if "Would configure MCP server" in l]
        blk = [l.strip() for l in od.splitlines() if "Would be blocked" in l]
        changed = sorted(k for k in set(t0) | set(t1) if t0.get(k) != t1.get(k))
        return dict(policy=policy, argv=B.norm(" ".join(argv), base), dry_rc=rcd, real_rc=rcr, user_wide_listed=uw, would_configure=cfg,
                    blocked=blk, ws_servers=B.servers(ws), changed=[c for c in changed if "lock" not in c][:8])
    finally:
        B.saferm.rm(base)

if __name__ == "__main__":
    for p in ("deny", "allow"):
        print("UW7340", json.dumps(one(sys.argv[1], p)), flush=True)
