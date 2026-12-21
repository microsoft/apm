#!/usr/bin/env python3
"""#7393 4480eddd accept leg + placeholder-hint leg. Usage: bb7393d.py <out.json> <apm>"""
import json, os, re, shlex, subprocess, sys
sys.argv, OUT, BIN = sys.argv[:1], sys.argv[1], sys.argv[2]
exec(open("/opt/vercells/bin/bb7393c.py").read().split("if __name__")[0])
W = World(BIN); b = W.b; rec = {}
try:
    bun = W.bundle("hookpkg", "Bash", "hs")
    for name, m in (("gitpkg", "Read"), ("driftpkg", "Write")):
        W.publish(name, hooked(b / f"work/{name}-src", name, m, name))
    cons = b / "work/consumer"; cons.mkdir(parents=True)
    man = {"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": [{"git": f"https://{HOST}/acme/gitpkg"}, {"git": f"https://{HOST}/acme/driftpkg"}]}}
    cons.joinpath("apm.yml").write_text(yaml.safe_dump(man)); assert W.apm(cons, "install")[0] == 0
    cons.joinpath("apm.yml").write_text(yaml.safe_dump({**man, "executables": {}})); assert W.apm(cons, "install", str(bun))[0] == 0
    m2 = yaml.safe_load(cons.joinpath("apm.yml").read_text()); m2.pop("executables", None); cons.joinpath("apm.yml").write_text(yaml.safe_dump(m2))
    for s in (cons / "apm_modules").rglob("x.sh"):
        if "driftpkg" in s.as_posix(): s.write_text("#!/bin/sh\necho drifted\n")
    tr = b / "strace.txt"; rc, t, ans = W.pty_run(cons, b"y", "approve", "--all", trace=tr)
    tt = " ".join(t.replace(str(b), "<W>").split())
    ap = str(cons / "apm.yml"); lines = tr.read_text().splitlines()
    rec["accept"] = {"rc": rc, "answered": ans, "updated_lines": re.findall(r"Updated apm\.yml \([^)]*\)[^\[]*", tt), "updated_count": tt.count("Updated apm.yml ("),
                     "apm_yml_syscalls": [l.split(None, 1)[1][:200].replace(str(b), "<W>") for l in lines if "apm.yml" in l and "ENOENT" not in l and "O_RDONLY" not in l],
                     "lock_writes": [l for l in lines if "apm.lock.yaml" in l and ("O_WRONLY" in l or "rename" in l)], "approved_lines": re.findall(r"\[\+\] Approved [^\[]*", tt)}
    hint = re.search(r"Rerun '([^']+)' to deploy each bundle", tt)
    rec["printed_rerun"] = hint.group(1) if hint else None
    env = dict(W.w.env, PATH=f"{os.path.dirname(BIN)}:{W.w.env.get('PATH', '/usr/bin:/bin')}")
    def sh(line):
        p = subprocess.run(["bash", "-c", line], cwd=cons, env=env, capture_output=True, text=True, timeout=300)
        return {"line": line.replace(str(b), "<W>"), "rc": p.returncode, "out": " ".join((p.stdout + p.stderr).replace(str(b), "<W>").split())[-500:]}
    def bundle_hook():
        s = cons / ".claude/settings.json"
        return "echo hookpkg" in s.read_text() or "hookpkg" in s.read_text() if s.is_file() else False
    if hint is None and "Rerun the same install command you used for each bundle to deploy it." in tt:
        rec["printed_sentence"] = "Rerun the same install command you used for each bundle to deploy it."
        orig = "apm install " + shlex.quote(str(bun))
        rec["followed"] = sh(orig); rec["followed"]["bundle_hook_deployed"] = bundle_hook()
        t1 = tree(cons); rec["rerun"] = sh(orig); t2 = tree(cons)
        rec["rerun"]["changed"] = sorted(k for k in set(t1) | set(t2) if t1.get(k) != t2.get(k))
        rc2, t3, ans2 = W.pty_run(cons, b"y", "approve", "--all"); rec["approve_all_again"] = {"rc": rc2, "asked": ans2, "changed": sorted(k for k in set(t2) | set(tree(cons)) if t2.get(k) != tree(cons).get(k))}
        rp, op = W.apm(cons, "approve", "--pending"); rec["pending_after"] = (rp, " ".join(op.replace(str(b), "<W>").split())[-300:])
    if hint:
        before = tree(cons)
        rec["literal"] = sh(hint.group(1)); rec["literal"]["tree_changed"] = sorted(k for k in set(before) | set(tree(cons)) if before.get(k) != tree(cons).get(k))
        rec["literal"]["stray_files"] = [p for p in ("bundle", "bundle>") if (cons / p).exists()]
        sub = hint.group(1).replace("<bundle>", shlex.quote(str(bun)))
        rec["substituted"] = sh(sub); rec["substituted"]["bundle_hook_deployed"] = bundle_hook()
        t1 = tree(cons); rec["rerun"] = sh(sub); t2 = tree(cons)
        rec["rerun"]["changed"] = sorted(k for k in set(t1) | set(t2) if t1.get(k) != t2.get(k))
        rc2, t3, ans2 = W.pty_run(cons, b"y", "approve", "--all"); rec["approve_all_again"] = {"rc": rc2, "asked": ans2, "changed": sorted(k for k in set(t2) | set(tree(cons)) if t2.get(k) != tree(cons).get(k))}
except Exception as e:
    rec["harness_error"] = f"{type(e).__name__}: {str(e)[:500]}"
finally:
    rm(str(b))
json.dump(rec, open(OUT, "w"), indent=1); print(json.dumps(rec, indent=1)[:5000])
