#!/usr/bin/env python3
"""#7368 remedy families, black-box: every printed 'apm ...' remedy line run VERBATIM (shlex, cwd ~ at user scope,
the project at project scope). User scope must print -g; project scope must not.
Families: FROZEN (deployed file removed -> --frozen refusal tip), APPROVE (executables gate on, hooked bundle ->
approve tip, pending listing), LOCK (lock export with no lockfile).
Usage: h7368b.py <out-json> <bundle> <label>=<bin> ..."""
import json, re, shlex, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm

CMD = re.compile(r"(?:'|`)(apm (?:install|approve|deny|lock|update|uninstall|deps)[^'`]*)(?:'|`)|^\s+(apm approve[^\n]*)$", re.M)

def cmds(text):
    out = []
    for a, b in CMD.findall(text):
        c = (a or b).strip()
        if c and "<" not in c and c not in out:
            out.append(c)
    return out

def world(scope):
    base = Path(saferm.new("vercell-h7368b-"))
    home = base / "home"; (home / ".apm").mkdir(parents=True); (home / ".claude").mkdir()
    st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
    pkg = base / "pkg"; (pkg / ".apm/skills/s").mkdir(parents=True)
    (pkg / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: s\n---\n# s\n"); (pkg / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n")
    if scope == "user":
        cwd, mani, flags = home, home / ".apm/apm.yml", ["-g"]
    else:
        cwd = base / "proj"; cwd.mkdir(); mani, flags = cwd / "apm.yml", []
    return base, home, cwd, mani, flags, pkg, env_for(base, home, None, None)

def runcmds(b, text, cwd, env, base, scope, done):
    res = []
    for c in cmds(text):
        if c in done:
            continue
        done.add(c)
        argv = shlex.split(c)
        has_g = "-g" in argv or "--global" in argv
        rc, o, _ = run(b, argv[1:], cwd, env)
        res.append({"cmd": c, "rc": rc, "scope_ok": has_g == (scope == "user") or argv[1] in ("deps",) and False or (scope == "project" and not has_g),
                    "out": [norm(l.strip(), base) for l in o.splitlines() if l.strip().startswith(("[x]", "[+]", "[*]"))][:2]})
    return res

def frozen(b, scope):
    base, home, cwd, mani, flags, pkg, env = world(scope)
    try:
        mani.write_text(f"name: c\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {pkg}\n")
        rc0, o0, _ = run(b, ["install", *flags], cwd, env)
        root = home if scope == "user" else cwd
        skill = root / ".claude/skills/s/SKILL.md"
        lockp = (home / ".apm" if scope == "user" else cwd) / "apm.lock.yaml"
        lines = lockp.read_text().splitlines(True)
        drop = [i for i, l in enumerate(lines) if "skills/s/SKILL.md" in l and l.lstrip().startswith("- ")]
        dropped = lines.pop(drop[0]).strip() if drop else None
        lockp.write_text("".join(lines))
        rc1, o1, _ = run(b, ["install", *flags, "--frozen"], cwd, env)
        done = set(); hr = runcmds(b, o1, cwd, env, base, scope, done)
        rc2, o2, _ = run(b, ["install", *flags, "--frozen"], cwd, env)
        return {"dropped": dropped, "install_rc": rc0, "frozen_rc": rc1, "tip": [norm(l.strip(), base) for l in o1.splitlines() if "apm install" in l][:2],
                "hints": hr, "frozen_after_rc": rc2, "skill_back": skill.exists()}
    finally:
        saferm.rm(base)

def approve(b, scope, bundle_src):
    base, home, cwd, mani, flags, pkg, env = world(scope)
    try:
        bundle = base / "b" / Path(bundle_src).name; shutil.copytree(bundle_src, bundle)
        mani.write_text("name: c\nversion: 1.0.0\ntargets: [claude]\nexecutables:\n  allow: {}\n")
        rc0, o0, _ = run(b, ["install", *flags, "--no-policy", str(bundle)], cwd, env)
        rcp, op, _ = run(b, ["approve", *flags, "--pending"], cwd, env)
        done = set(); hr = runcmds(b, o0 + "\n" + op, cwd, env, base, scope, done)
        rci, oi, _ = run(b, ["install", *flags, "--no-policy", str(bundle)], cwd, env)
        hr += runcmds(b, oi, cwd, env, base, scope, done)
        rcq, oq, _ = run(b, ["approve", *flags, "--pending"], cwd, env)
        return {"install_rc": rc0, "pending_rc": rcp, "printed": [norm(c, base) for c in cmds(o0 + op)], "hints": hr,
                "reinstall_rc": rci, "pending_after": [l.strip() for l in oq.splitlines() if l.strip()][:2]}
    finally:
        saferm.rm(base)

def lock(b, scope):
    base, home, cwd, mani, flags, pkg, env = world(scope)
    try:
        mani.write_text(f"name: c\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {pkg}\n")
        rc1, o1, _ = run(b, ["lock", "export", *flags, "--format", "cyclonedx"], cwd, env)
        done = set(); hr = runcmds(b, o1, cwd, env, base, scope, done)
        rc2, o2, _ = run(b, ["lock", "export", *flags, "--format", "cyclonedx"], cwd, env)
        return {"export_rc": rc1, "hints": hr, "export_after_rc": rc2}
    finally:
        saferm.rm(base)

def main():
    out, bundle = sys.argv[1], sys.argv[2]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
        for scope in ("user", "project"):
            fams = (("FROZEN", lambda: frozen(b, scope)), ("APPROVE", lambda: approve(b, scope, bundle)), ("LOCK", lambda: lock(b, scope)))
            import os as _os
            only = _os.environ.get("H7368_ONLY")
            for fam, fn in fams:
                if only and fam != only:
                    continue
                try:
                    r = fn()
                except Exception as e:
                    r = {"error": str(e)[:400]}
                res[f"{lab}|{scope}|{fam}"] = r
                print(f"H7368 [{lab}] {scope:7} {fam:7} " + json.dumps(r)[:1400], flush=True)
    Path(out).write_text(json.dumps(res, indent=1))

if __name__ == "__main__":
    main()
