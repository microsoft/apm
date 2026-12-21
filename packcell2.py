"""EXIT-GATE pack cell, widened (QL/VER 13:34; #6899 (b) from pack.py share line). Producer with a REMOTE dependency (acme/depkg via a
local bare repo + git insteadOf, offline). Formats: default; --format apm (after install); --format claude-plugin. Each: NO paste-able
`dependencies:`/`apm:` YAML block, AT MOST one `apm install <path>` line; that line run VERBATIM in a FRESH consumer that already has an
`apm init --yes` manifest WITH a `dependencies:` key converges (rc0); rerun a byte no-op. Usage: packcell2.py <out.json> label=bin ..."""
import hashlib, json, os, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
from lib import World
import safe_rm
INSTALL = re.compile(r"(apm install [^\s'`\"]+(?: --[a-z-]+(?: [^\s'`\"-][^\s'`\"]*)?)*)")
SHARE = re.compile(r"(apm (?:unpack|install) [^\s'`\"()]+)")
YAML = re.compile(r"^\s*(dependencies|apm)\s*:\s*$|^\s*-\s+(acme/|[\w.-]+/[\w.-]+)")
snap = lambda root: {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in root.rglob("*") if p.is_file() and "apm_modules" not in p.parts}

def git(w, *a, cwd=None):
    env = {**w.env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
    return subprocess.run(["git", *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()

def one(lab, b):
    w = World("pack2-" + lab); out = []
    _pol = w.root / "org-policy.yml"; _pol.write_text("name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"); w.env["APM_POLICY_SOURCE"] = str(_pol)  # policy ON (VER rule: no policy opt-out)
    try:
        dep = w.root / "src-depkg"
        w.write("apm.yml", "name: depkg\nversion: 1.0.0\ndescription: remote dep\n", dep)
        w.write(".apm/skills/d0/SKILL.md", "---\nname: d0\ndescription: d0\n---\nremote dep skill\n", dep)
        git(w, "init", "-q", "-b", "main", cwd=dep); git(w, "add", "-A", cwd=dep); git(w, "commit", "-q", "-m", "seed", cwd=dep)
        remotes = w.root / "remotes" / "acme"; remotes.mkdir(parents=True)
        git(w, "clone", "-q", "--bare", str(dep), str(remotes / "depkg.git"))
        with open(w.root / "gitconfig", "a") as f:
            f.write(f'[url "file://{w.root}/remotes/"]\n\tinsteadOf = https://github.com/\n')
        prod = w.root / "producer"
        w.write("apm.yml", "name: packdemo\nversion: 1.0.0\ndescription: d\nlicense: MIT\ntargets: [claude, copilot]\ndependencies:\n  apm:\n    - acme/depkg\n", prod)
        w.write(".apm/skills/s0/SKILL.md", "---\nname: s0\ndescription: s0\n---\nskill zero\n", prod)
        pi = w.run(b, "install", cwd=prod)
        prod_ok = {"producer_install_rc": pi.rc, "producer_has_dep": (prod / "apm_modules").exists() and any("depkg" in str(p) for p in (prod / "apm_modules").rglob("SKILL.md")),
                   "producer_install_tail": [l.strip()[:200] for l in pi.out.replace(str(w.root), "<W>").splitlines() if l.strip().startswith(("[x]", "[*]", "[!]"))][-3:]}
        for fmt, extra in (("default", []), ("apm", ["--format", "apm"]), ("claude-plugin", ["--format", "claude-plugin"])):
            r = w.run(b, "pack", "-o", str(w.root / f"dist-{fmt}"), *extra, cwd=prod)
            text = r.out.replace(str(w.root), "<W>"); lines = text.splitlines()
            yaml_lines = [l for l in lines if YAML.search(l)]
            inst = [m.strip() for l in lines for m in INSTALL.findall(l)]
            share = sorted(set(m.strip() for l in lines for m in SHARE.findall(l)))
            res = {"label": lab, "format": fmt, "pack_rc": r.rc, "yaml_block_lines": yaml_lines, "install_lines": inst, "share_lines": share,
                   "pack_out": " / ".join(l.strip() for l in lines if l.strip())[:900], "non_ascii": any(ord(c) > 126 for c in text), **prod_ok}
            if len(set(inst)) == 1:
                cons = w.root / f"consumer-{fmt}"; cons.mkdir()
                ini = w.run(b, "init", "--yes", "--name", "consumer", "--target", "claude", cwd=cons)
                man = (cons / "apm.yml").read_text() if (cons / "apm.yml").exists() else ""
                res.update({"init_rc": ini.rc, "consumer_manifest_has_dependencies_key": bool(re.search(r"^dependencies\s*:", man, re.M)), "consumer_manifest": man[:300]})
                argv = shlex.split(inst[0].replace("<W>", str(w.root)))
                r1 = w.run(b, *argv[1:], cwd=cons); s1 = snap(cons)
                r2 = w.run(b, *argv[1:], cwd=cons); s2 = snap(cons)
                res.update({"verbatim_rc": r1.rc, "deployed": sorted(k for k in s1 if k.startswith((".claude/", ".agents/"))), "skills_deployed": sorted({k.split("/skills/")[1].split("/")[0] for k in s1 if "/skills/" in k and k.endswith("SKILL.md")}), "rerun_rc": r2.rc,
                            "rerun_byte_noop": s1 == s2, "rerun_changed": sorted(k for k in set(s1) | set(s2) if s1.get(k) != s2.get(k)),
                            "verbatim_tail": [l.strip()[:220] for l in r1.out.replace(str(w.root), "<W>").splitlines() if l.strip().startswith(("[x]", "[!]", "[*]", "[+]"))][-4:]})
            unp = [x for x in share if x.startswith("apm unpack ")]
            if unp:  # HINT RULE: the printed share line is a hint too -> run it verbatim in a fresh `apm init --yes` consumer
                res["unpack_line"] = unp[0]; res["unpack_wording"] = [l.strip() for l in lines if "apm unpack" in l]
                cons = w.root / f"consumer-unpack-{fmt}"; cons.mkdir()
                ini = w.run(b, "init", "--yes", "--name", "consumer", "--target", "claude", cwd=cons)
                man = (cons / "apm.yml").read_text() if (cons / "apm.yml").exists() else ""
                argv = shlex.split(unp[0].replace("<W>", str(w.root)))
                s0 = snap(cons); u1 = w.run(b, *argv[1:], cwd=cons); s1 = snap(cons); u2 = w.run(b, *argv[1:], cwd=cons); s2 = snap(cons)
                res.update({"unpack_init_rc": ini.rc, "unpack_consumer_has_dependencies_key": bool(re.search(r"^dependencies\s*:", man, re.M)),
                            "unpack_verbatim_rc": u1.rc, "unpack_landed": sorted(k for k in s1 if s0.get(k) != s1.get(k)),
                            "unpack_rerun_rc": u2.rc, "unpack_rerun_byte_noop": s1 == s2, "unpack_rerun_changed": sorted(k for k in set(s1) | set(s2) if s1.get(k) != s2.get(k)),
                            "unpack_out": [l.strip()[:220] for l in u1.out.replace(str(w.root), "<W>").splitlines() if l.strip()][-6:],
                            "unpack_rerun_out": [l.strip()[:220] for l in u2.out.replace(str(w.root), "<W>").splitlines() if l.strip()][-3:]})
            out.append(res)
        return out
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(w.root))

allr = [x for s in sys.argv[2:] for x in one(*s.split("=", 1))]
json.dump(allr, open(sys.argv[1], "w"), indent=1)
for r in allr:
    n = len(set(r["install_lines"]))
    ok = r["pack_rc"] == 0 and not r["yaml_block_lines"] and n <= 1 and (n == 0 or (r.get("verbatim_rc") == 0 and r.get("rerun_byte_noop") and r.get("consumer_manifest_has_dependencies_key")))
    print(f"=== {r['label']} [{r['format']}] {'PASS' if ok else 'FAIL'}: producer install rc={r['producer_install_rc']} dep-resolved={r['producer_has_dep']} | pack rc={r['pack_rc']} yaml={r['yaml_block_lines']} install-lines={r['install_lines']} share={r['share_lines']}"
          + (f" | init rc={r.get('init_rc')} deps-key={r.get('consumer_manifest_has_dependencies_key')} verbatim rc={r.get('verbatim_rc')} deployed={len(r.get('deployed', []))} rerun noop={r.get('rerun_byte_noop')} {r.get('rerun_changed')}" if n == 1 else "") + f" ascii={not r['non_ascii']}")
    if not ok or r["format"] == "apm": print("    pack out: " + r["pack_out"][:600]);
    if r.get("unpack_line"):
        print(f"    UNPACK HINT `{r['unpack_line']}` verbatim: init rc={r['unpack_init_rc']} deps-key={r['unpack_consumer_has_dependencies_key']} rc={r['unpack_verbatim_rc']} landed={r['unpack_landed']} rerun rc={r['unpack_rerun_rc']} noop={r['unpack_rerun_byte_noop']} {r['unpack_rerun_changed']}")
        print("      out: " + " / ".join(r["unpack_out"])); print("      rerun out: " + " / ".join(r["unpack_rerun_out"]))
    if r.get("verbatim_rc") not in (None, 0): print("    verbatim tail: " + " / ".join(r["verbatim_tail"]))
