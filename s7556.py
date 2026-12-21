"""#7556 (#7537 receipt rule) vs main 3b47f627. Policy-ON (block; compilation.target.allow [claude, copilot]).
Cases (from #7537's binding record / the lane's cells): a-relinked (CLAUDE_CONFIG_DIR=$HOME/.claude, ~/.claude moved into
dotfiles and linked back), a-unmoved, a-noconfig (CLAUDE_CONFIG_DIR unset + relink), b-shared (CLAUDE_CONFIG_DIR ==
COPILOT_HOME, [claude, copilot] -> [copilot], hooked dep), b-separate. G-PRIM variants: skill, agent, command, mixed (+hook).
Per cell: install, change, install; spellings per place in the lock; two `install -g --frozen` (bytes changed in HOME, rc,
"verified" line); `audit --ci` from APM_HOME; receipts cover every still-deployed file; receipt history never drops an entry;
an external `touch` of one deployed file then --frozen must change 0 bytes (in-process write record rule). World in /tmp.
Usage: s7556.py <out.json> label=bin ..."""
import hashlib, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, "/opt/ver")
import safe_rm

POLICY = 'name: org\nversion: "1.0"\nenforcement: block\ncompilation:\n  target:\n    allow:\n      - claude\n      - copilot\n'
HOOK = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo guard"}]}]}}
VERIFIED = "verified against apm.lock.yaml"
SKIP = re.compile(r"(^|/)\.apm/verdicts/[^/]+\.json$|(^|/)\.apm/verdict\.key$")


def tree(home):
    out = {}
    for dp, _d, names in os.walk(home):
        for n in names:
            p = Path(dp) / n
            if p.is_symlink():
                continue
            rel = str(p.relative_to(home))
            if not SKIP.search(rel):
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return out


def delta(a, b):
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def package(root, variant, hooked):
    pk = root / f"pkg-{variant}"
    if pk.exists():
        return pk
    (pk / ".apm").mkdir(parents=True)
    (pk / "apm.yml").write_text(f"name: g-{variant}\nversion: 1.0.0\n")
    if variant in ("skill", "mixed"):
        d = pk / ".apm/skills/g-skill"; d.mkdir(parents=True); (d / "SKILL.md").write_text("---\nname: g-skill\ndescription: G skill.\n---\n\nNo links here.\n")
    if variant in ("agent", "mixed"):
        d = pk / ".apm/agents"; d.mkdir(parents=True); (d / "g-agent.agent.md").write_text("---\ndescription: G agent.\n---\nAgent body.\n")
    if variant in ("command", "mixed"):
        d = pk / ".apm/prompts"; d.mkdir(parents=True); (d / "g-cmd.prompt.md").write_text("---\ndescription: G command.\n---\nCommand body.\n")
    if hooked:
        d = pk / ".apm/hooks"; d.mkdir(parents=True); (d / "guard.json").write_text(json.dumps(HOOK) + "\n")
    return pk


def receipts(home):
    out = {}
    for base in (home / ".apm", home / ".apm-local"):
        for p in base.rglob("*.json") if base.exists() else []:
            try:
                d = json.loads(p.read_text())
            except Exception:
                continue
            if isinstance(d, dict) and "destinations" in d:
                out[str(p.relative_to(home))] = d
    return out


def lock_claims(ah):
    import yaml
    lp = ah / "apm.lock.yaml"
    if not lp.exists():
        return []
    lock = yaml.safe_load(lp.read_text()) or {}
    return sorted(p for dep in lock.get("dependencies") or [] for p in dep.get("deployed_files") or [])


def cell(lab, b, case, variant):
    w = Path(tempfile.mkdtemp(prefix=f"ver-r7556-{lab}-", dir="/tmp")); (w / safe_rm.MARK).write_text(safe_rm.OWNER_ID + "\n")
    try:
        home = w / "home"; ah = home / ".apm"; ah.mkdir(parents=True); elsewhere = w / "elsewhere"; elsewhere.mkdir()
        (w / "pol.yml").write_text(POLICY)
        env = {"HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "COLUMNS": "400",
               "XDG_CONFIG_HOME": str(home / ".config"), "XDG_CACHE_HOME": str(w / "xc"), "GIT_CONFIG_NOSYSTEM": "1"}
        hooked = case.startswith("b") or variant == "mixed"
        if case in ("a-relinked", "a-unmoved"):
            env["CLAUDE_CONFIG_DIR"] = str(home / ".claude")
        targets = ["claude"]
        if case.startswith("b"):
            shared = home / ".shared"
            cl = shared if case == "b-shared" else home / ".claude-own"
            co = shared if case == "b-shared" else home / ".copilot-own"
            for f in {cl, co}:
                f.mkdir(parents=True, exist_ok=True)
            env.update({"CLAUDE_CONFIG_DIR": str(cl), "COPILOT_HOME": str(co)}); targets = ["claude", "copilot"]
        pk = package(w, variant, hooked)
        def man(t):
            (ah / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [" + ", ".join(t) + "]\ndependencies:\n  apm:\n    - " + str(pk) + "\n")
        def run(argv, cwd=elsewhere):
            r = subprocess.run([b, *argv], cwd=cwd, env=env, capture_output=True, text=True, timeout=240)
            return r.returncode, (r.stdout + r.stderr).replace(str(w), "<W>")
        log = []
        def step(nm, argv, cwd=elsewhere):
            t0 = tree(home); rc, t = run(argv, cwd); t1 = tree(home)
            rec = {"step": nm, "rc": rc, "changed": delta(t0, t1), "verified": VERIFIED in t, "non_ascii": any(ord(c) > 126 for c in t),
                   "tail": [l.strip()[:220] for l in t.splitlines() if l.strip().startswith(("[x]", "[!]"))][-3:],
                   "receipts": receipts(home)}
            log.append(rec); return rec
        run(["config", "set", "policy-source", str(w / "pol.yml")])
        _, st = run(["policy", "status", "-g"])
        pol = [l.split("|")[2].strip() for l in st.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")]
        man(targets)
        step("install-1", ["install", "-g"])
        if case in ("a-relinked", "a-noconfig"):
            real = home / "dotfiles" / "claude"; real.parent.mkdir(parents=True)
            if (home / ".claude").exists():
                shutil.move(str(home / ".claude"), str(real)); os.symlink(real, home / ".claude")
        if case in ("b-shared", "b-separate"):
            man(["copilot"])
        if case == "b-hardlink":  # two deployed paths become hard links to one file; both claims must stay
            hl = []
            cs = [c for c in lock_claims(ah) if (home / c).is_file()]
            for c in cs:
                pth = home / c
                if str(cl) in str(pth):
                    continue
                for c2 in cs:
                    twin = home / c2
                    if str(cl) in str(twin) and c2.split("/")[-3:] == c.split("/")[-3:] and twin.read_bytes() == pth.read_bytes():
                        pth.unlink(); os.link(twin, pth); hl.append(f"{c} == {c2}"); break
            log.append({"step": "hardlinked", "rc": 0, "changed": hl, "verified": None, "non_ascii": False, "tail": [], "receipts": receipts(home)})
        step("install-2 (after change)", ["install", "-g"])
        claims = lock_claims(ah)
        places = {}
        for c in claims:
            places.setdefault(os.path.realpath(home / c), []).append(c)
        multi = {k.replace(str(w), "<W>"): v for k, v in places.items() if len(v) > 1}
        step("frozen-1", ["install", "-g", "--frozen"]); step("frozen-2", ["install", "-g", "--frozen"])
        audit_rc, audit_t = run(["audit", "--ci"], cwd=ah)
        # external touch of one deployed file (metadata only), then --frozen must change 0 bytes
        deployed = [home / c for c in claims if (home / c).is_file()]
        touched = None
        if deployed:
            touched = deployed[0]; time.sleep(0.05); os.utime(touched, None)
        step("frozen-after-touch", ["install", "-g", "--frozen"])
        audit2_rc, _ = run(["audit", "--ci"], cwd=ah)
        step("uninstall", ["uninstall", "-g", str(pk)])
        # receipts cover still-deployed files; history never drops an entry
        lost, hist_drop = [], []
        for rec in log:
            dests = {os.path.realpath(v) for r in rec["receipts"].values() for v in (r.get("destinations") or {}).values()}
            if rec["step"] not in ("install-1", "uninstall"):
                for c in claims:
                    pth = home / c
                    if pth.exists() and os.path.realpath(pth) not in dests:
                        lost.append((rec["step"], c))
        prev = None
        for rec in log:
            hist = {}
            for r in rec["receipts"].values():
                for k, v in (r.get("history") or {}).items():
                    hist.setdefault(k, []).extend(v if isinstance(v, list) else [v])
            if prev is not None:
                for k, v in prev.items():
                    if k in hist:
                        missing = [e for e in v if e not in hist[k]]
                        if missing:
                            hist_drop.append((rec["step"], k[:60], len(missing)))
            prev = hist
        for rec in log:
            rec["receipt_files"] = sorted(rec.pop("receipts"))
        return {"label": lab, "case": case, "variant": variant, "policy_g": pol, "steps": log, "claims": claims, "multi_spelling": multi,
                "audit_rc": audit_rc, "audit_x": [l.strip()[:200] for l in audit_t.splitlines() if "[x]" in l][-3:],
                "audit_after_touch_rc": audit2_rc, "touched": str(touched.relative_to(home)) if touched else None,
                "receipt_lost_deployed": lost, "history_dropped": hist_drop}
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(w))


CASES = ["a-relinked", "a-unmoved", "a-noconfig", "b-shared", "b-separate", "b-hardlink"]
VARIANTS = ["skill", "agent", "command", "mixed"]
if __name__ == "__main__":
    only = os.environ.get("VER_7556_ONLY")
    res = {}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1)
        res[lab] = [cell(lab, b, c, v) for c in CASES for v in VARIANTS if not only or f"{c}/{v}" in only.split(",")]
    json.dump(res, open(sys.argv[1], "w"), indent=1)
    labs = list(res)
    for i, c in enumerate(res[labs[0]]):
        print(f"##### {c['case']} / {c['variant']}")
        for lab in labs:
            x = res[lab][i]; s = {st["step"]: st for st in x["steps"]}
            fz = [(st["step"].replace("frozen", "fz"), st["rc"], len(st["changed"]), st["verified"]) for st in x["steps"] if "frozen" in st["step"]]
            if x["case"] == "b-hardlink":
                hl = [st for st in x["steps"] if st["step"] == "hardlinked"]
                print(f"        hardlinked={hl[0]['changed'] if hl else None} claims_after={len(x['claims'])}")
            print(f"  {lab:7} i1={s['install-1']['rc']} i2={s['install-2 (after change)']['rc']} multi={len(x['multi_spelling'])} frozen={fz} audit={x['audit_rc']}/{x['audit_after_touch_rc']} lost={len(x['receipt_lost_deployed'])} histdrop={len(x['history_dropped'])} unin={s['uninstall']['rc']} pol={x['policy_g']}")
            for st in x["steps"]:
                if "frozen" in st["step"] and st["changed"]:
                    print(f"        {st['step']} changed: {st['changed'][:4]}")
            if x["multi_spelling"]: print("        multi:", list(x["multi_spelling"].values())[:2])
            if x["audit_rc"]: print("        audit:", x["audit_x"])
