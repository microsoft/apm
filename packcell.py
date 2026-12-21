"""EXIT-GATE cell (QL, 21 Dec): `apm pack` prints NO paste-able `dependencies:` block and exactly ONE `apm install <path>` line;
that line run VERBATIM in a fresh consumer converges (rc0, content deployed, rerun a byte no-op). Usage: packcell.py <out.json> label=bin ..."""
import hashlib, json, os, re, shlex, sys
sys.path.insert(0, "/opt/ver")
from lib import World
import safe_rm
INSTALL = re.compile(r"(apm install [^\s'`\"]+(?: --[a-z-]+(?: [^\s'`\"]+)?)*)")

def snap(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in root.rglob("*")
            if p.is_file() and "apm_modules" not in p.parts}

def one(lab, b, variant):
    w = World("pack-" + lab)
    _pol = w.root / "org-policy.yml"; _pol.write_text("name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"); w.env["APM_POLICY_SOURCE"] = str(_pol)  # policy ON (VER rule: no policy opt-out)
    try:
        prod = w.root / "producer"
        w.write("apm.yml", "name: packdemo\nversion: 1.0.0\ndescription: d\nlicense: MIT\ntargets: [claude, copilot]\ndependencies:\n  apm: []\n", prod)
        w.write(".apm/skills/s0/SKILL.md", "---\nname: s0\ndescription: s0\n---\nskill zero\n", prod)
        w.write(".apm/instructions/i0.instructions.md", "---\napplyTo: \"**\"\n---\nbe nice\n", prod)
        w.run(b, "install", cwd=prod)
        args = ["pack", "-o", str(w.root / "dist")] + {"dir": [], "archive": ["--archive"], "fmt-apm": ["--format", "apm"],
                "fmt-agent-plugin": ["--format", "agent-plugin"]}[variant]
        r = w.run(b, *args, cwd=prod)
        out = r.out.replace(str(w.root), "<W>")
        lines = out.splitlines()
        dep_block = [l for l in lines if re.match(r"^\s*dependencies:\s*$", l) or re.match(r"^\s*apm:\s*$", l)]
        installs = sorted(set(m.strip() for l in lines for m in INSTALL.findall(l)))
        res = {"label": lab, "variant": variant, "pack_rc": r.rc, "pack_out": out[-1500:], "dependencies_block_lines": dep_block,
               "install_lines": installs, "n_install_lines": len([l for l in lines if INSTALL.search(l)]), "non_ascii": any(ord(c) > 126 for c in out)}
        if len(installs) == 1:
            argv = shlex.split(installs[0].replace("<W>", str(w.root)))
            w.write("apm.yml", "name: consumer\nversion: 0.1.0\ntargets: [claude]\n")
            r1 = w.run(b, *argv[1:], cwd=w.proj); s1 = snap(w.proj)
            r2 = w.run(b, *argv[1:], cwd=w.proj); s2 = snap(w.proj)
            res.update({"verbatim_rc": r1.rc, "deployed": sorted(k for k in s1 if k.startswith(".claude/")),
                        "lock": (w.proj / "apm.lock.yaml").exists(), "rerun_rc": r2.rc, "rerun_byte_noop": s1 == s2,
                        "rerun_changed": sorted(k for k in set(s1) | set(s2) if s1.get(k) != s2.get(k)),
                        "verbatim_tail": [l.strip()[:200] for l in r1.out.replace(str(w.root), "<W>").splitlines() if l.strip().startswith(("[x]", "[!]", "[*]", "[+]"))][-4:]})
        return res
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(w.root))

out = [one(*s.split("=", 1), v) for s in sys.argv[2:] for v in ("dir", "archive")]
json.dump(out, open(sys.argv[1], "w"), indent=1)
for r in out:
    ok = r["pack_rc"] == 0 and not r["dependencies_block_lines"] and len(r["install_lines"]) == 1 and r["n_install_lines"] == 1 and r.get("verbatim_rc") == 0 and r.get("rerun_byte_noop")
    print(f"=== {r['label']} [{r['variant']}] {'PASS' if ok else 'FAIL'}: pack rc={r['pack_rc']} dep-block={r['dependencies_block_lines']} install-lines={r['n_install_lines']} {r['install_lines']} verbatim rc={r.get('verbatim_rc')} deployed={len(r.get('deployed', []))} rerun noop={r.get('rerun_byte_noop')} ascii={not r['non_ascii']}")
    if not ok: print("   pack output tail: " + " / ".join(l.strip() for l in r["pack_out"].splitlines()[-12:])[:700])
