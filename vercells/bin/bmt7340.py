#!/usr/bin/env python3
"""#7340 black-box: a packed bundle with a `targets: [claude]` server, project and -g.
Usage: bmt7340.py <out-json> <label>=<bin> ...
Per scope: (1) dry run prints "Would configure MCP server srv-claude for: claude"; (2) PLANNED == WRITTEN for the
deployed files and the MCP map (lock mcp_target_servers), srv-claude only in Claude's config, srv-any in Cursor too;
(3) a block-mode org policy that DENIES srv-claude: rc 1 and nothing written.
Project scope runs pack's printed hint ("Share with: apm ...") byte-identical (VER hint rule)."""
import json, shlex, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm

URLS = {"srv-claude": "https://claude.example.test/mcp", "srv-any": "https://any.example.test/mcp"}
ALLOW = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
DENY = "name: org\nversion: '1.0'\nenforcement: block\nmcp:\n  deny:\n    - srv-claude\n"
WARN = DENY.replace("enforcement: block", "enforcement: warn")


def producer_yml():
    s = "name: prod7340\nversion: 1.0.0\ndescription: p\nauthor: a\nlicense: MIT\ntargets: [claude]\ndependencies:\n  apm: []\n  mcp:\n"
    for n, u in URLS.items():
        s += f"    - name: {n}\n      registry: false\n      transport: http\n      url: {u}\n" + ("      targets: [claude]\n" if n == "srv-claude" else "")
    return s


def servers(p):
    try:
        return sorted(json.loads(p.read_text()).get("mcpServers", {})) if p.is_file() else []
    except ValueError:
        return ["<unparsable>"]


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and not p.is_symlink() and ".cache" not in p.parts and not p.name.endswith("lifecycle.lock")}


def one(b, scope, policy):
    base = Path(saferm.new(f"vercell-7340-{scope}-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, None, None)
        pol = base / "org-policy.yml"; pol.write_text({"deny": DENY, "warn": WARN}.get(policy, ALLOW))
        prod = base / "producer"; (prod / "skills/hi").mkdir(parents=True)
        (prod / "apm.yml").write_text(producer_yml()); (prod / "skills/hi/SKILL.md").write_text("---\nname: hi\ndescription: hi\n---\n# hi\n")
        penv = dict(env, APM_POLICY_SOURCE=str(base / "allow.yml")); (base / "allow.yml").write_text(ALLOW)
        rcp, op, _ = run(b, ["pack", "--format", "claude-plugin"], prod, penv)
        hints = [l for l in op.splitlines() if "apm " in l]
        hint = hints[0] if len(hints) == 1 else None
        bundle = prod / "build" / "prod7340-1.0.0"
        rec = {"pack_rc": rcp, "hint": norm(hint or "", base), "bundle_mcp": servers(bundle / ".mcp.json")}
        cons = base / "consumer"; cons.mkdir()
        if scope == "project":
            env["APM_POLICY_SOURCE"] = str(pol)
            (cons / "apm.yml").write_text("name: consumer\nversion: 1.0.0\ntargets: [claude, cursor, copilot]\ndependencies:\n  apm: []\n")
            (cons / ".cursor").mkdir(); shutil.copytree(bundle, cons / "build" / bundle.name)
            argv = shlex.split(hint.split("apm ", 1)[1]) if hint and "Share with: apm " in hint else None
            root = cons; claude, cursor, copilot = cons / ".mcp.json", cons / ".cursor/mcp.json", cons / ".mcp.json"
            lockp = cons / "apm.lock.yaml"
        else:
            for h in (".claude", ".cursor", ".copilot"):
                (home / h).mkdir()
            run(b, ["config", "set", "policy-source", str(pol)], cons, env)
            argv = ["install", "-g", str(bundle)]
            root = home; claude, cursor, copilot = home / ".claude.json", home / ".cursor/mcp.json", home / ".copilot/mcp-config.json"
            lockp = home / ".apm/apm.lock.yaml"
        rec["argv_from_hint"] = scope == "project"
        rec["argv"] = [norm(a, base) for a in (argv or [])]
        if argv is None:
            rec["verdict"] = "FAIL(no hint)"; return rec
        t0 = tree(root)
        rcd, od, _ = run(b, argv + ["--dry-run"], cons, env)
        dry_unchanged = tree(root) == t0
        planned_files = {l.strip() for l in od.splitlines() if l.startswith(".")}
        planned_mcp = {}
        for l in od.splitlines():
            if "Would configure MCP server " in l:
                n, rts = l.split("Would configure MCP server ", 1)[1].split(" for: ", 1)
                planned_mcp[n.strip()] = sorted(rts.strip().split(", "))
        rcr, orl, _ = run(b, argv, cons, env)
        t1 = tree(root)
        rec.update(dry_rc=rcd, dry_unchanged=dry_unchanged, would_configure=[l.strip() for l in od.splitlines() if "Would configure MCP server" in l],
                   real_rc=rcr, real_x=[l.strip() for l in norm(orl, base).splitlines() if l.strip().startswith("[x]")][:3],
                   dry_x=[l.strip() for l in norm(od, base).splitlines() if l.strip().startswith(("[x]", "[!] Would fail"))][:3],
                   would_blocked=[l.strip() for l in od.splitlines() if "Would be blocked by policy" in l],
                   claude=servers(claude), cursor=servers(cursor), copilot=servers(copilot))
        if policy == "deny":
            changed = sorted(k for k in set(t0) | set(t1) if t0.get(k) != t1.get(k))
            rec["changed_by_real"] = changed
            no_cfg = not any("srv-claude" in l for l in rec["would_configure"])
            blocked = any("Would be blocked by policy: srv-claude " in l + " " for l in rec["would_blocked"])
            rec["verdict"] = "PASS" if (rcr == 1 and not changed and dry_unchanged and no_cfg and blocked) else "FAIL"
            return rec
        import yaml
        lock = yaml.safe_load(lockp.read_text()) if lockp.is_file() else {}
        written_mcp = {}
        for rt, names in (lock.get("mcp_target_servers") or {}).items():
            for n in names:
                written_mcp.setdefault(n, []).append(rt)
        written_mcp = {k: sorted(v) for k, v in written_mcp.items()}
        written_files = set(lock.get("local_deployed_files") or [])
        rec.update(planned_mcp=planned_mcp, written_mcp=written_mcp, planned_files=sorted(planned_files), written_files=sorted(written_files))
        ok = (rcp == 0 and rcd == 0 and rcr == 0 and dry_unchanged
              and any(l.endswith("Would configure MCP server srv-claude for: claude") for l in rec["would_configure"])
              and planned_mcp == written_mcp and planned_files == written_files and planned_files
              and written_mcp.get("srv-claude") == ["claude"] and "srv-claude" not in rec["cursor"]
              and (scope == "project" or "srv-claude" not in rec["copilot"]))
        rec["verdict"] = "PASS" if ok else "FAIL"
        return rec
    finally:
        saferm.rm(base)


def main():
    dest = sys.argv[1]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
        for scope in ("project", "user"):
            for policy in ("allow", "deny", "warn"):
                r = one(b, scope, policy); res[f"{lab}|{scope}|{policy}"] = r
                print(f"B7340 [{lab}] {scope} policy={policy} {r['verdict']} " + json.dumps({k: v for k, v in r.items() if k != "verdict"})[:1500], flush=True)
    Path(dest).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
