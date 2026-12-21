#!/usr/bin/env python3
"""#7324 56e2d484 black-box. A hooked bundle v1 (echo v1) and v2 (matcher changed, echo v2), both approved; the record
(apm-hooks.json) is then removed and v2 installed; the withheld [!] line's printed steps are followed verbatim.
W1 --target gemini over a Claude manifest; W2 --root <dir>; W3 v2 under an accented dir (ASCII output);
W4 twin notice + withheld q in one config (rc 0). Host-user dirs snapshotted. Usage: bb7324c.py <out.json> <label>=<apm> ..."""
import hashlib, json, os, re, shlex, shutil, subprocess, sys
from pathlib import Path
sys.argv, OUT, ARGS = sys.argv[:1], sys.argv[1], sys.argv[2:]
exec(open("/opt/vercells/bin/bb7393c.py").read().split("if __name__")[0])
WITHHELD = "were not added beside them"
KEYPY = "/opt/vercells/w/G7324c/.venv/bin/python"
def key_of(bundle):
    return subprocess.run([KEYPY, "-c", "import sys\nfrom apm_cli.bundle.local_bundle import detect_local_bundle as d\nfrom apm_cli.security.executables import local_bundle_approval_key as k\ni=d(sys.argv[1]);print(k(i.package_id,str(i.plugin_json.get('version') or ''),i.source_dir,i.lockfile))", str(bundle)], capture_output=True, text=True, check=True).stdout.strip()
def host_snap():
    h = Path(os.path.expanduser("~")); out = {}
    for d in (".claude", ".copilot", ".agents", ".apm", ".gemini"):
        for p in sorted((h / d).rglob("*")) if (h / d).exists() else []:
            try: out[str(p)] = "L" if p.is_symlink() else (hashlib.sha256(p.read_bytes()).hexdigest()[:12] if p.is_file() else "D")
            except OSError: out[str(p)] = "ERR"
    return out
def bundles(W, target):
    p = hooked(W.b / "work/hookpkg", "hookpkg", "Bash", "hs")
    (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("[claude, copilot]", f"[{target}]"))
    out = []
    for ver, matcher, echo in (("1.0.1", "Bash", "v1"), ("2.0.0", "Read", "v2")):
        (p / "apm.yml").write_text(re.sub(r"version: \S+", f"version: {ver}", (p / "apm.yml").read_text()))
        hj = p / ".apm/hooks/hooks.json"; hj.write_text(hj.read_text().replace('"Bash"', f'"{matcher}"').replace('"Read"', f'"{matcher}"'))
        (p / ".apm/hooks/scripts/x.sh").write_text(f"#!/bin/sh\necho {echo}\n")
        for a in (["install", "--no-policy"], ["pack", "-o", str(W.b / f"out-{ver}")]):
            rc, o = W.apm(p, *a); assert rc == 0, o[-300:]
        out.append(next((W.b / f"out-{ver}").glob("hookpkg-*")))
    return out
def consumer(W, target, keys, policy_target=None):
    c = W.b / "work/consumer"; c.mkdir(parents=True, exist_ok=True)
    c.joinpath("apm.yml").write_text(yaml.safe_dump({"name": "consumer", "version": "0.1.0", "targets": [target], "executables": {"allow": {k: {"hooks": True} for k in keys}}}))
    pol = W.b / "org-policy.yml"; pol.write_text(f'name: org\nversion: "1.0"\nenforcement: block\ncompilation:\n  target:\n    allow: [{policy_target or target}]\n'); W.w.env["APM_POLICY_SOURCE"] = str(pol)
    return c
def configs(root):
    return {str(p.relative_to(root)): p for p in root.rglob("*.json") if "apm_modules" not in p.parts and p.name != "apm-hooks.json" and "hookpkg" in p.read_text(errors="ignore") and ("x.sh" in p.read_text(errors="ignore"))}
def entries(cfg):
    t = cfg.read_text(); return {"v1": "v1" in "".join(re.findall(r"[^\"]*x\.sh[^\"]*", t)), "matchers": re.findall(r'"matcher":\s*"(\w+)"', t), "x_sh_refs": len(re.findall(r"x\.sh", t))}
def scripts_say(root):
    return sorted({p.read_text().strip().splitlines()[-1] for p in root.rglob("x.sh") if "apm_modules" not in p.parts and "out-" not in p.as_posix() and "work/hookpkg" not in p.as_posix()})
def follow(W, cwd, line, rec, env_bin):
    m = re.search(r"run '(.+)' again", line); rec["printed_cmd"] = m.group(1) if m else None
    rec["printed_steps_text"] = line.strip()
    if not m: return
    env = dict(W.w.env, PATH=f"{os.path.dirname(env_bin)}:{W.w.env.get('PATH', '/usr/bin:/bin')}")
    p = subprocess.run(["bash", "-c", m.group(1)], cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    rec["fix_rc"] = p.returncode; rec["fix_withheld_again"] = WITHHELD in p.stdout + p.stderr; rec["fix_tail"] = " ".join((p.stdout + p.stderr).split())[-300:]
def drop_old(cfg, b):
    """The [!] line's own first step, as printed: remove the earlier entries (the v1 hook, matcher Bash) from the config."""
    d = json.loads(cfg.read_text())
    def walk(n):
        if isinstance(n, dict): return {k: walk(v) for k, v in n.items()}
        if isinstance(n, list): return [walk(i) for i in n if not (isinstance(i, dict) and "matcher" in i and "x.sh" in json.dumps(i))]
        return n
    cfg.write_text(json.dumps(walk(d), indent=2) + "\n")
def w12(binary, kind):
    W = World(binary); b = W.b; rec = {"world": kind}
    try:
        target = "gemini" if kind == "W1-target-gemini" else "claude"
        v1, v2 = bundles(W, target); c = consumer(W, "claude" if kind == "W1-target-gemini" else target, [key_of(v1), key_of(v2)], policy_target=target)
        (c / ".claude").mkdir(exist_ok=True)
        if kind == "W1-target-gemini": (c / ".gemini").mkdir(exist_ok=True)
        root = c; extra = []
        if kind == "W1-target-gemini": extra = ["--target", "gemini"]
        if kind == "W2-root":
            root = b / "work/elsewhere"; (root / ".claude").mkdir(parents=True); extra = ["--root", str(root)]
        bundle2 = v2
        if kind == "W3-accented":
            acc = b / "work" / "b\u00fcndle" / v2.name; shutil.copytree(v2, acc); bundle2 = acc
        rc, o = W.apm(c, "install", *([] if kind != "W2-root" else extra), str(v1), *(extra if kind == "W1-target-gemini" else [])); rec["v1_rc"] = rc; rec["v1_tail"] = " ".join(o.replace(str(b), "<W>").split())[-300:] if rc else None
        cf = configs(root); rec["configs"] = sorted(cf)
        for p in root.rglob("apm-hooks.json"): p.unlink(); rec.setdefault("records_removed", []).append(str(p.relative_to(root)))
        rc, o = W.apm(c, "install", *([] if kind != "W2-root" else extra), str(bundle2), *(extra if kind == "W1-target-gemini" else [])); t = o.replace(str(b), "<W>")
        rec["v2_rc"] = rc; rec["ascii"] = o.isascii(); rec["qmark_in_withheld"] = any("?" in ln for ln in o.splitlines() if WITHHELD in ln)
        named = [ln for ln in o.splitlines() if WITHHELD in ln]; rec["withheld_lines"] = [ln.replace(str(b), "<W>") for ln in named]
        rec["entries_after_v2"] = {k: entries(p) for k, p in configs(root).items()}
        if named and kind == "W3-accented" and "repeat the install command you ran" in named[0]:
            for k, p in configs(root).items(): drop_old(p, b)
            env = dict(W.w.env, PATH=f"{os.path.dirname(binary)}:{W.w.env.get('PATH')}"); orig = "apm install " + shlex.quote(str(bundle2))
            p1 = subprocess.run(["bash", "-c", orig], cwd=c, env=env, capture_output=True, text=True, timeout=300)
            rec["repeat_original"] = {"rc": p1.returncode, "withheld_again": WITHHELD in p1.stdout + p1.stderr, "ascii": (p1.stdout + p1.stderr).isascii()}
            rec["entries_after_fix"] = {k: entries(p) for k, p in configs(root).items()}; rec["scripts_after_fix"] = scripts_say(root)
            t1 = tree(b / "work"); p2 = subprocess.run(["bash", "-c", orig], cwd=c, env=env, capture_output=True, text=True, timeout=300); t2 = tree(b / "work")
            rec["fix_rerun"] = {"rc": p2.returncode, "changed": sorted(k for k in set(t1) | set(t2) if t1.get(k) != t2.get(k))}
        if named and kind != "W3-accented":
            for k, p in configs(root).items(): drop_old(p, b)
            follow(W, c, named[0], rec, binary)
            rec["entries_after_fix"] = {k: entries(p) for k, p in configs(root).items()}; rec["scripts_after_fix"] = scripts_say(root)
            rec["wrong_root_hooks"] = sorted(str(p.relative_to(b)) for p in (c / ".claude").rglob("*") if p.is_file()) if kind == "W2-root" else None
            rec["wrong_harness_claude_hooks"] = sorted(str(p.relative_to(b)) for p in (c / ".claude").rglob("*") if p.is_file()) if kind == "W1-target-gemini" else None
            if rec.get("printed_cmd"):
                t1 = tree(b / "work"); env = dict(W.w.env, PATH=f"{os.path.dirname(binary)}:{W.w.env.get('PATH')}")
                p2 = subprocess.run(["bash", "-c", rec["printed_cmd"]], cwd=c, env=env, capture_output=True, text=True, timeout=300); t2 = tree(b / "work")
                rec["fix_rerun"] = {"rc": p2.returncode, "changed": sorted(k for k in set(t1) | set(t2) if t1.get(k) != t2.get(k))}
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally: rm(str(b))
def w4(binary):
    W = World(binary); b = W.b; rec = {"world": "W4-twin-then-withheld"}
    try:
        proj = b / "work/proj"; proj.mkdir(parents=True); (proj / ".claude").mkdir()
        def hp(root, name, cmd):
            (root / ".apm/hooks/scripts").mkdir(parents=True, exist_ok=True)
            (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n")
            (root / f".apm/hooks/{name}.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]}]}}))
            (root / f".apm/hooks/scripts/{name}.sh").write_text("#!/bin/bash\nexit 0\n")
            (root / ".apm/instructions").mkdir(parents=True, exist_ok=True); (root / f".apm/instructions/{name}.instructions.md").write_text("---\n---\nKeep.\n")
        hp(proj / "vendor/p", "p", "bash ./scripts/p.sh"); hp(proj / "vendor/q", "q", "bash ./scripts/q.sh")
        deps = ["./vendor/p", "./vendor/q"]
        proj.joinpath("apm.yml").write_text(yaml.safe_dump({"name": "proj", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": deps}, "executables": {"allow": {d: {"hooks": True} for d in deps}}}))
        rc, o = W.apm(proj, "install"); rec["first_rc"] = rc
        sidecar = proj / ".claude/apm-hooks.json"; v1_record = json.loads(sidecar.read_text())
        (proj / "vendor/p/.apm/hooks/p.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./scripts/p.sh --v2"}]}]}}))
        rc, o = W.apm(proj, "install"); rec["p_v2_rc"] = rc
        def drop(n):
            if isinstance(n, list): return [drop(i) for i in n if "q.sh" not in json.dumps(i)]
            if isinstance(n, dict): return {k: drop(v) for k, v in n.items()}
            return n
        sidecar.write_text(json.dumps(drop(v1_record), indent=2) + "\n")
        (proj / "vendor/q/.apm/hooks/q.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./scripts/q.sh --v2"}]}]}}))
        rc, o = W.apm(proj, "install"); t = " ".join(o.replace(str(b), "<W>").split())
        rec.update(rc=rc, traceback=("Traceback" in o or "TypeError" in o), q_withheld="the new hooks of q were not added beside them" in o, ascii=o.isascii(),
                   warn_lines=re.findall(r"\[!\][^\[]{0,260}", t)[:4], tail=t[-500:])
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally: rm(str(b))
res = {}
for a in ARGS:
    lab, binary = a.split("=", 1); h0 = host_snap()
    ws = os.environ.get("WORLDS", "W1-target-gemini,W2-root,W3-accented,W4").split(",")
    res[lab] = [w12(binary, k) for k in ws if k != "W4"] + ([w4(binary)] if "W4" in ws else [])
    h1 = host_snap(); res[lab].append({"host_guard_changed": sorted(k for k in set(h0) | set(h1) if h0.get(k) != h1.get(k))})
    print(json.dumps({lab: res[lab]}, indent=1)[:9000])
json.dump(res, open(OUT, "w"), indent=1)
