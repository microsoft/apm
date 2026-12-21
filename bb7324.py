"""#7324 black-box (S140): bundle installed --as custom, record removed, upgrade withheld -> printed fix run verbatim.
Approvals through the CLI (`apm approve --all`), as a user would. Usage: bb7324.py <out.json> label=bin ..."""
import hashlib, json, os, re, shlex, sys
sys.path.insert(0, "/opt/ver")
from lib import World
import safe_rm

def entries(cfg, needle):
    if not cfg.exists(): return []
    found = []
    def walk(n):
        if isinstance(n, dict):
            if (isinstance(n.get("hooks"), list) or isinstance(n.get("command"), str)) and needle in json.dumps(n):
                found.append(json.dumps(n, sort_keys=True)); return
            for v in n.values(): walk(v)
        elif isinstance(n, list):
            for v in n: walk(v)
    walk(json.loads(cfg.read_text() or "{}")); return found

def drop_entries(cfg, needle):
    """The printed instruction's manual step: remove the old hook entries of the package from the config, by hand."""
    doc = json.loads(cfg.read_text() or "{}")
    def walk(n):
        if isinstance(n, dict):
            for k, v in list(n.items()):
                if isinstance(v, list):
                    n[k] = [x for x in v if not ((isinstance(x, dict) and (isinstance(x.get("hooks"), list) or isinstance(x.get("command"), str))) and needle in json.dumps(x))]
                    for x in n[k]: walk(x)
                else: walk(v)
        elif isinstance(n, list):
            for x in n: walk(x)
    walk(doc); cfg.write_text(json.dumps(doc, indent=2) + "\n")

def one(lab, b):
    w = World("7324-" + lab); steps = []
    try:
        prod = w.root / "producer"
        w.write("apm.yml", "name: hookpkg\nversion: 1.0.1\ndescription: h\nlicense: MIT\ntargets: [claude]\ndependencies:\n  apm: []\n", prod)
        w.write(".apm/skills/hs/SKILL.md", "---\nname: hs\ndescription: hs\n---\nskill\n", prod)
        hooks = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}
        w.write(".apm/hooks/hooks.json", json.dumps(hooks), prod)
        s = w.write(".apm/hooks/scripts/x.sh", "#!/bin/sh\necho v1\n", prod); os.chmod(s, 0o755)
        (prod / ".claude").mkdir(exist_ok=True)
        w.run(b, "install", "--no-policy", cwd=prod); w.run(b, "pack", "-o", str(w.root / "out"), cwd=prod)
        v1 = w.root / "out/hookpkg-1.0.1"
        w.write("apm.yml", (prod / "apm.yml").read_text().replace("version: 1.0.1", "version: 2.0.0"), prod)
        hooks["hooks"]["PreToolUse"][0]["matcher"] = "Read"; w.write(".apm/hooks/hooks.json", json.dumps(hooks), prod)
        s = w.write(".apm/hooks/scripts/x.sh", "#!/bin/sh\necho v2\n", prod); os.chmod(s, 0o755)
        w.run(b, "install", "--no-policy", cwd=prod); w.run(b, "pack", "-o", str(w.root / "out"), cwd=prod)
        v2 = w.root / "out/hookpkg-2.0.0"
        w.write("apm.yml", "name: consumer\nversion: 0.1.0\ntargets: [claude]\n"); (w.proj / ".claude").mkdir(exist_ok=True)
        cfg = w.proj / ".claude/settings.json"; rec = w.proj / ".claude/apm-hooks.json"
        R = lambda *a: w.run(b, *a, cwd=w.proj)
        def log(name, r): steps.append({"step": name, "rc": r.rc, "out": r.out.replace(str(w.root), "<W>")}); return r
        log("install v1 --as custom", R("install", str(v1), "--as", "custom", "--no-policy"))
        log("approve --all", R("approve", "--all"))
        log("install v1 --as custom (approved)", R("install", str(v1), "--as", "custom", "--no-policy"))
        old_alias = entries(cfg, "custom")
        log("approve --all (pre-v2)", R("approve", "--all"))
        rec_existed = rec.exists(); rec.unlink(missing_ok=True)
        up = log("install v2 --as custom (record missing)", R("install", str(v2), "--as", "custom", "--no-policy"))
        if "approve" in up.out and "pending" in up.out.lower():
            log("approve --all (v2)", R("approve", "--all")); up = log("install v2 --as custom (approved, record missing)", R("install", str(v2), "--as", "custom", "--no-policy"))
        warn = [l for l in up.out.splitlines() if "again" in l and "run '" in l]
        m = re.search(r"run '(.+?)' again", up.out.replace("\n", " "))
        printed = m.group(1) if m else None
        res = {"label": lab, "binary": b, "v1": str(v1).replace(str(w.root), "<W>"), "v2": str(v2).replace(str(w.root), "<W>"),
               "record_existed_before_removal": rec_existed, "alias_entries_after_v1": len(old_alias),
               "upgrade_rc": up.rc, "warn_lines": [l.replace(str(w.root), "<W>").strip()[:400] for l in warn],
               "printed_fix": printed.replace(str(w.root), "<W>") if printed else None,
               "printed_is_exact": printed == f"apm install {v2} --as custom" if printed else False,
               "alias_entries_after_upgrade": len(entries(cfg, "custom")), "upgrade_kept_old": entries(cfg, "custom") == old_alias}
        if printed:
            argv = shlex.split(printed)[1:]
            drop_entries(cfg, "custom"); res["manual_step"] = "removed the old custom hook entries from .claude/settings.json by hand (as the [!] line asks)"
            res["entries_after_manual_step"] = len(entries(cfg, ""))
            fx = log("printed fix verbatim", w.run(b, *argv, cwd=w.proj))
            alias_now = entries(cfg, "custom"); all_now = entries(cfg, "")
            res.update({"fix_rc": fx.rc, "fix_alias_entries": len(alias_now), "fix_total_entries": len(all_now),
                        "fix_alias_entry_is_v2": alias_now != old_alias, "default_slug_entries": len([e for e in all_now if "hookpkg" in e and "custom" not in e]),
                        "record_exists": rec.exists(), "record_names_alias": rec.exists() and "custom" in rec.read_text(),
                        "record_names_default_slug": rec.exists() and re.search(r'"hookpkg"|/hookpkg/', rec.read_text()) is not None,
                        "hook_dirs": sorted(str(p.relative_to(w.proj)) for p in (w.proj / ".claude").rglob("x.sh"))})
            snap = lambda: {str(p.relative_to(w.proj)): hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in w.proj.rglob("*") if p.is_file() and "apm_modules" not in p.parts}
            s1 = snap(); again = log("rerun printed fix", w.run(b, *argv, cwd=w.proj)); s2 = snap()
            res.update({"rerun_rc": again.rc, "rerun_byte_noop": s1 == s2, "rerun_changed": sorted(k for k in set(s1) | set(s2) if s1.get(k) != s2.get(k))})
        res["steps"] = steps
        return res
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(w.root))

out = [one(*s.split("=", 1)) for s in sys.argv[2:]]
json.dump(out, open(sys.argv[1], "w"), indent=1)
for r in out:
    print(f"##### {r['label']} {r['binary']}")
    for k, v in r.items():
        if k not in ("steps", "label", "binary"): print(f"  {k}: {v}")
    for s in r["steps"]: print(f"  STEP {s['step']}: rc={s['rc']} | " + " / ".join(l.strip() for l in s["out"].splitlines() if l.strip().startswith(("[!]", "[x]", "[+]", "[*] Installed")))[:300])
