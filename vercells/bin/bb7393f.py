#!/usr/bin/env python3
"""#7393 747da9c7: no <placeholder> in --pending / approve --all (PTY y) / named bundle approve outputs; the sentence at both sites;
the retired bundle-executables-allow remediation absent. Usage: bb7393f.py <out.json> <apm>"""
import json, os, re, shlex, subprocess, sys
sys.argv, OUT, BIN = sys.argv[:1], sys.argv[1], sys.argv[2]
exec(open("/opt/vercells/bin/bb7393c.py").read().split("if __name__")[0])
SENT = "rerun the same install command you used for each bundle to deploy it"
RETIRED = ("apm install <bundle>", "to deploy its executables", "Rerun 'apm install")
def scan(text):
    t = " ".join(text.split())
    return {"placeholders": sorted(set(re.findall(r"<\w[\w-]*>", t))), "sentence": t.lower().count(SENT), "retired": [r for r in RETIRED if r in t]}
def world(named):
    W = World(BIN); b = W.b; rec = {"world": "named-bundle-approve" if named else "pending+all"}
    try:
        bun = W.bundle("hookpkg", "Bash", "hs")
        W.publish("gitpkg", hooked(b / "work/gitpkg-src", "gitpkg", "Read", "gitpkg"))
        cons = b / "work/consumer"; cons.mkdir(parents=True)
        man = {"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": [{"git": f"https://{HOST}/acme/gitpkg"}]}}
        cons.joinpath("apm.yml").write_text(yaml.safe_dump(man)); assert W.apm(cons, "install")[0] == 0
        cons.joinpath("apm.yml").write_text(yaml.safe_dump({**man, "executables": {}})); assert W.apm(cons, "install", str(bun))[0] == 0
        m2 = yaml.safe_load(cons.joinpath("apm.yml").read_text()); m2.pop("executables", None); cons.joinpath("apm.yml").write_text(yaml.safe_dump(m2))
        rc, o = W.apm(cons, "approve", "--pending"); rec["pending"] = {"rc": rc, **scan(o), "out": " ".join(o.replace(str(b), "<W>").split())[-500:]}
        if named:
            key = re.search(r"apm approve '(hookpkg[^']+)'", o).group(1)
            rc, t, ans = W.pty_run(cons, b"y", "approve", key)
        else:
            rc, t, ans = W.pty_run(cons, b"y", "approve", "--all")
        rec["approve"] = {"rc": rc, "answered": ans, **scan(t), "updated": len(re.findall(r"Updated apm\.yml \(", t)), "out": " ".join(t.replace(str(b), "<W>").split())[-700:]}
        env = dict(W.w.env, PATH=f"{os.path.dirname(BIN)}:{W.w.env.get('PATH', '/usr/bin:/bin')}")
        line = "apm install " + shlex.quote(str(bun))
        def sh():
            p = subprocess.run(["bash", "-c", line], cwd=cons, env=env, capture_output=True, text=True, timeout=300); return p.returncode, p.stdout + p.stderr
        rc, o = sh(); s = cons / ".claude/settings.json"; rec["followed"] = {"rc": rc, "hook_deployed": s.is_file() and "hookpkg" in s.read_text(), **scan(o)}
        t1 = tree(cons); rc, o = sh(); t2 = tree(cons); rec["rerun"] = {"rc": rc, "changed": sorted(k for k in set(t1) | set(t2) if t1.get(k) != t2.get(k)), **scan(o)}
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally: rm(str(b))
res = [world(False), world(True)]; json.dump(res, open(OUT, "w"), indent=1); print(json.dumps(res, indent=1))
