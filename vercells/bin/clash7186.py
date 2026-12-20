#!/usr/bin/env python3
"""#7186 push-1 MCP server-name clash (L1/QL/VER): bundle A (nb-hooked) owns server nb-hooked-mcp; bundle B
(nb-other) declares nb-hooked-mcp again. Per binary x scope {project, user} x targets {claude+copilot (native), copilot (loose)}:
  CLASH  install A, then install B: rc 1, the refusal line, the world byte-identical (MCP configs, lock, deployed files).
  FORCE  install B --force: still rc 1, the same refusal, byte-identical.
  HINTS  every printed 'apm ...' command line runs verbatim (shlex, same cwd), recorded.
  REM-A  (own world) rename the server in B (nb-other-mcp), repack, reinstall: rc 0, both servers configured, rerun idempotent.
  REM-B  (own world) remove the owner: uninstall A by the printed owner, reinstall B: rc 0, B's server configured, rerun idempotent.
Usage: clash7186.py <out-json> <src-hooked-dir> <label>=<bin> ..."""
import hashlib, json, os, re, shlex, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm

def world_snap(base):
    out = {}
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).as_posix()
        if rel.split("/")[0] in ("apmcache", "src") or rel.startswith("home/.cache") or rel.endswith("lifecycle.lock"):
            continue
        if p.is_symlink():
            out[rel] = "->" + os.readlink(p)
        elif p.is_file():
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return out

def mcp_servers(base):
    found = {}
    for p in base.rglob("*"):
        rel = p.relative_to(base).as_posix()
        if p.is_file() and rel.split("/")[0] not in ("src", "apmcache") and p.name in (".mcp.json", "mcp-config.json", ".claude.json", "mcp.json"):
            try:
                found[rel] = sorted((json.loads(p.read_text()) or {}).get("mcpServers", {}) or (json.loads(p.read_text()) or {}).get("servers", {}))
            except ValueError:
                found[rel] = ["<unparsable>"]
    return found

def pack(b, src, env, name, server):
    y = src / "apm.yml"; t = y.read_text()
    t = re.sub(r"^name: .*$", f"name: {name}", t, flags=re.M).replace('"name": "nb-hooked-mcp"', f'"name": "{server}"')
    y.write_text(t)
    for d in ("dist", "build", ".claude-plugin"):
        shutil.rmtree(src / d, ignore_errors=True)
    rci, oi, _ = run(b, ["install"], src, env)
    rc, out, _ = run(b, ["pack", "--format", "claude-plugin"], src, env)
    m = re.search(r"Share with: apm install (\S+)", out)
    if rc != 0 or not m:
        raise RuntimeError(f"pack {name} rc{rc} install rc{rci}: {out[-400:]} {oi[-300:]}")
    p = Path(m.group(1)); return p if p.is_absolute() else src / p

def setup(b, srcdir, scope, targets):
    base = Path(saferm.new("vercell-clash-"))
    home = base / "home"; (home / ".apm").mkdir(parents=True)
    st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
    env = env_for(base, home, None, None)
    bundles = {}
    for key, name, server in (("A", "nb-hooked", "nb-hooked-mcp"), ("B", "nb-other", "nb-hooked-mcp"), ("B2", "nb-other", "nb-other-mcp")):
        src = base / "src" / key; shutil.copytree(srcdir, src, ignore=shutil.ignore_patterns("dist", "build"))
        bundles[key] = pack(b, src, env, name, server)
    tl = ", ".join(targets)
    if scope == "project":
        cwd = base / "proj"; cwd.mkdir(); (cwd / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{tl}]\n"); flags = []
    else:
        cwd = home; (home / ".apm/apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{tl}]\n"); flags = ["-g"]
        for h in (".claude", ".copilot"):
            (home / h).mkdir(exist_ok=True)
    return base, cwd, env, flags, bundles

def hints(text):
    return sorted({m.group(1).strip() for m in re.finditer(r"(?:'|`|run: |Run: )(apm [^'`\n]+?)(?:'|`|$)", text, re.M) if "<" not in m.group(1)})

def one(b, srcdir, scope, targets):
    rec = {"scope": scope, "targets": targets}
    base, cwd, env, flags, bd = setup(b, srcdir, scope, targets)
    try:
        rca, oa, _ = run(b, ["install", *flags, str(bd["A"])], cwd, env)
        rec["install_A_rc"] = rca
        s0 = world_snap(base); m0 = mcp_servers(base)
        rcb, ob, _ = run(b, ["install", *flags, str(bd["B"])], cwd, env)
        s1 = world_snap(base)
        clash = [norm(l.strip(), base) for l in ob.splitlines() if "conflicts with another owner" in l]
        rec.update(clash_rc=rcb, clash_lines=clash, clash_unchanged=s0 == s1, mcp_before=m0,
                   clash_x=[norm(l.strip(), base) for l in ob.splitlines() if l.strip().startswith("[x]")][:3])
        rcf, of, _ = run(b, ["install", *flags, str(bd["B"]), "--force"], cwd, env)
        s2 = world_snap(base)
        rec.update(force_rc=rcf, force_lines=[norm(l.strip(), base) for l in of.splitlines() if "conflicts with another owner" in l],
                   force_unchanged=s0 == s2)
        hr = []
        for h in hints(ob + of):
            rch, oh, _ = run(b, shlex.split(h)[1:], cwd, env)
            hr.append([norm(h, base), rch, [norm(l.strip(), base) for l in oh.splitlines() if l.strip().startswith(("[x]", "[+]", "[*]"))][:3]])
        rec["hint_runs"] = hr
        owner = re.search(r"owned by (?:the bundle )?([^)]+)\)", " ".join(clash))
        rec["owner_label"] = owner.group(1) if owner else None
    finally:
        saferm.rm(base)
    # REM-A: rename the server in the redeclaring bundle
    base, cwd, env, flags, bd = setup(b, srcdir, scope, targets)
    try:
        run(b, ["install", *flags, str(bd["A"])], cwd, env); run(b, ["install", *flags, str(bd["B"])], cwd, env)
        rc1, o1, _ = run(b, ["install", *flags, str(bd["B2"])], cwd, env); s1 = world_snap(base)
        rc2, o2, _ = run(b, ["install", *flags, str(bd["B2"])], cwd, env); s2 = world_snap(base)
        rec["remA"] = {"rc": rc1, "rerun_rc": rc2, "idempotent": s1 == s2, "mcp": mcp_servers(base),
                       "x": [norm(l.strip(), base) for l in o1.splitlines() if l.strip().startswith("[x]")][:2]}
    finally:
        saferm.rm(base)
    # REM-B: remove the owning package (uninstall A), then reinstall B
    base, cwd, env, flags, bd = setup(b, srcdir, scope, targets)
    try:
        run(b, ["install", *flags, str(bd["A"])], cwd, env)
        _, ob, _ = run(b, ["install", *flags, str(bd["B"])], cwd, env)
        m = re.search(r"owned by (?:the bundle )?([^)]+)\)", ob)
        owner = (m.group(1).strip() if m else "nb-hooked")
        rcu, ou, _ = run(b, ["uninstall", *flags, owner], cwd, env)
        if rcu != 0:  # the owner as printed did not select; fall back to the bundle path (recorded)
            rcu2, ou2, _ = run(b, ["uninstall", *flags, str(bd["A"])], cwd, env)
        else:
            rcu2, ou2 = None, ""
        rc1, o1, _ = run(b, ["install", *flags, str(bd["B"])], cwd, env); s1 = world_snap(base)
        rc2, o2, _ = run(b, ["install", *flags, str(bd["B"])], cwd, env); s2 = world_snap(base)
        rec["remB"] = {"owner_arg": norm(owner, base), "uninstall_rc": rcu, "uninstall_x": [norm(l.strip(), base) for l in ou.splitlines() if l.strip().startswith(("[x]", "[*]", "[+]"))][:3],
                       "fallback_uninstall_rc": rcu2, "rc": rc1, "rerun_rc": rc2, "idempotent": s1 == s2, "mcp": mcp_servers(base),
                       "x": [norm(l.strip(), base) for l in o1.splitlines() if l.strip().startswith("[x]")][:2]}
    finally:
        saferm.rm(base)
    return rec

def main():
    out, srcdir = sys.argv[1], sys.argv[2]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
        for scope in ("project", "user"):
            for targets in (["claude", "copilot"], ["copilot"]):
                key = f"{lab}|{scope}|{'+'.join(targets)}"
                try:
                    res[key] = one(b, srcdir, scope, targets)
                except Exception as e:
                    res[key] = {"error": str(e)[:600]}
                print("CLASH", key, json.dumps(res[key])[:3000], flush=True)
    Path(out).write_text(json.dumps(res, indent=1))

if __name__ == "__main__":
    main()
