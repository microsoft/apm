#!/usr/bin/env python3
"""#7393 package leg: TWO pending git packages (gitpkg, otherpkg) with hooks under a gate. Collect every `apm approve ...`
from (a) `apm approve --pending`, (b) the gated `apm install` output, (c) the status view `apm approve` (no args).
Check no `<word>` placeholder; run each distinct command verbatim through bash; then `apm install` must show no pending item.
Usage: bb7393g.py <out.json> <label>=<apm> ..."""
import json, os, re, shlex, subprocess, sys
OUT, ARGS = sys.argv[1], sys.argv[2:]; sys.argv = sys.argv[:1]
exec(open("/opt/vercells/bin/bb7393c.py").read().split("if __name__")[0])
QUOTED = re.compile(r"'(apm approve [^']+)'")
BARE = re.compile(r"(?<!')(apm approve(?: (?:'[^']*'|[^\s'|\[]+))+)")
def cmds_of(raw, b):
    out = set()
    for ln in raw.replace(str(b), "<W>").splitlines():
        q = QUOTED.findall(ln); out |= set(q)
        rest = QUOTED.sub("", ln); out |= {c.rstrip(".,;:") for c in BARE.findall(rest)}
    return sorted(out)
def norm(t, b): return " ".join(t.replace(str(b), "<W>").split())
def world(binary):
    W = World(binary); b = W.b; rec = {}
    try:
        for n, m in (("gitpkg", "Read"), ("otherpkg", "Grep")):
            W.publish(n, hooked(b / f"work/{n}-src", n, m, n))
        cons = b / "work/consumer"; cons.mkdir(parents=True)
        cons.joinpath("apm.yml").write_text(yaml.safe_dump({"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": [{"git": f"https://{HOST}/acme/gitpkg"}, {"git": f"https://{HOST}/acme/otherpkg"}]}, "executables": {}}))
        views = {}
        rc, o = W.apm(cons, "install"); views["install"] = (rc, o)
        rc, o = W.apm(cons, "approve", "--pending"); views["pending"] = (rc, o)
        rc, o = W.apm(cons, "approve", "--list"); views["status"] = (rc, o)
        for k, (rc, o) in views.items():
            t = norm(o, b)
            rec[k] = {"rc": rc, "placeholders": sorted(set(re.findall(r"<\w[\w-]*>", t)) - {"<W>"}), "cmds": cmds_of(o, b), "tail": t[-500:]}
        cmds = sorted({c for k in views for c in rec[k]["cmds"] if c.strip() != "apm approve" and "--pending" not in c and "--list" not in c and "--all" not in c and "--recommended" not in c})
        rec["distinct_cmds"] = cmds
        env = dict(W.w.env, PATH=f"{os.path.dirname(binary)}:{W.w.env.get('PATH', '/usr/bin:/bin')}")
        rec["ran"] = []
        for c in cmds:
            p = subprocess.run(["bash", "-c", c], cwd=cons, env=env, capture_output=True, text=True, timeout=300)
            rec["ran"].append({"cmd": c, "rc": p.returncode, "tail": norm(p.stdout + p.stderr, b)[-200:]})
        rc, o = W.apm(cons, "install"); t = norm(o, b)
        rec["after_install"] = {"rc": rc, "pending_words": bool(re.search(r"not approved|pending|apm approve", t)), "tail": t[-400:]}
        rc, o = W.apm(cons, "approve", "--pending"); rec["after_pending"] = {"rc": rc, "tail": norm(o, b)[-300:]}
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally: rm(str(b))
res = {}
for a in ARGS:
    lab, binary = a.split("=", 1); res[lab] = world(binary)
    r = res[lab]
    print("==", lab, r.get("harness_error", ""))
    for k in ("install", "pending", "status"):
        if k in r: print(f"   {k}: rc={r[k]['rc']} placeholders={r[k]['placeholders']} cmds={r[k]['cmds']}")
    print("   ran:", [(x['cmd'][:60], x['rc']) for x in r.get("ran", [])]); print("   after_install:", r.get("after_install", {}).get("rc"), r.get("after_install", {}).get("pending_words"), "| after_pending:", r.get("after_pending", {}).get("tail", "")[-160:])
json.dump(res, open(OUT, "w"), indent=1)
