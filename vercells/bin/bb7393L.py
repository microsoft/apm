#!/usr/bin/env python3
"""#7393 legend leg: `apm approve --list` with [x] rows. ALL-DENIED: two hooked git packages, gate on, the org policy
(APM_POLICY_SOURCE, block) has executables.deny for both. MIXED: one denied + one merely pending. NONE: nothing pending.
Check: "[x] = parked." legend present iff an [x] row prints; no `apm approve <denied key>`; no <\\w+>. Usage: bb7393L.py <out.json> <label>=<apm> ..."""
import json, os, re, sys
OUT, ARGS = sys.argv[1], sys.argv[2:]; sys.argv = sys.argv[:1]
exec(open("/opt/vercells/bin/bb7393c.py").read().split("if __name__")[0])
def world(binary, kind):
    W = World(binary); b = W.b; rec = {"kind": kind}
    try:
        for n, m in (("gitpkg", "Read"), ("otherpkg", "Grep")):
            W.publish(n, hooked(b / f"work/{n}-src", n, m, n))
        cons = b / "work/consumer"; cons.mkdir(parents=True)
        allow = {f"{HOST}/acme/gitpkg": {"hooks": True}, f"{HOST}/acme/otherpkg": {"hooks": True}} if kind == "none" else {}
        cons.joinpath("apm.yml").write_text(yaml.safe_dump({"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": [{"git": f"https://{HOST}/acme/gitpkg"}, {"git": f"https://{HOST}/acme/otherpkg"}]}, "executables": {"allow": allow}}))
        denied = {"all-denied": [f"{HOST}/acme/gitpkg", f"{HOST}/acme/otherpkg"], "mixed": [f"{HOST}/acme/gitpkg"], "none": []}[kind]
        pol = b / "org-policy.yml"; pol.write_text(yaml.safe_dump({"name": "org", "version": "1.0", "enforcement": "block", **({"executables": {"deny": denied}} if denied else {})}))
        W.w.env["APM_POLICY_SOURCE"] = str(pol)
        rc, o = W.apm(cons, "install"); rec["install_rc"] = rc
        rc, o = W.apm(cons, "policy", "status"); t = " ".join(o.split()); rec["policy"] = (re.search(r"Enforcement \| (\w+)", t) or [None, None])[1]
        rc, o = W.apm(cons, "approve", "--list"); t = o.replace(str(b), "<W>")
        xrows = re.findall(r"\[x[:\]]", t.replace("[x] = parked.", ""))
        cmds = sorted(set(re.findall(r"apm approve [^\s'|]+(?: [^\s'|]+)*", t)))
        rec.update(list_rc=rc, x_rows=len(xrows), legend="[x] = parked." in t, placeholders=sorted(set(re.findall(r"<\w[\w-]*>", t)) - {"<W>"}),
                   approve_denied=[c for c in cmds if any(d in c for d in denied)], cmds=cmds, out=" ".join(t.split())[-700:])
        ran = []
        env = dict(W.w.env, PATH=f"{os.path.dirname(binary)}:{W.w.env.get('PATH', '/usr/bin:/bin')}")
        import subprocess
        for c in rec["approve_denied"]:
            q = subprocess.run(["bash", "-c", c], cwd=cons, env=env, capture_output=True, text=True, timeout=300)
            ran.append({"cmd": c, "rc": q.returncode, "tail": " ".join((q.stdout + q.stderr).replace(str(b), "<W>").split())[-260:]})
        rec["ran_denied"] = ran
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:400]}"; return rec
    finally: rm(str(b))
res = {}
for a in ARGS:
    lab, b = a.split("=", 1); res[lab] = [world(b, k) for k in ("all-denied", "mixed", "none")]
    for r in res[lab]:
        print(lab, {k: r.get(k) for k in ("kind", "install_rc", "policy", "list_rc", "x_rows", "legend", "placeholders", "approve_denied", "ran_denied", "harness_error")})
json.dump(res, open(OUT, "w"), indent=1)
