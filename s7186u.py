"""S140 #7186 (QL 16:06): uninstall of a NATIVE (and loose twin) local bundle by EVERY selector, policy ON, declared + cli, project + -g.
Selectors: (a) key `_local/producer-1.0.0` (parity uninstall-name), (b) dir name `producer-1.0.0`, (c) package == plugin name `producer`
(parity uninstall-plugin-name; package and plugin name coincide in this fixture), (d) bundle path (parity uninstall-path).
Every printed remedy is run VERBATIM in the same cwd, then the same uninstall is retried. Usage: s7186u.py <out.json> label=bin"""
import json, os, re, sys
sys.path.insert(0, "/opt/ver")
import parity7186 as P
from lib import World, snapshot, hint_argv
POL = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
LINE = re.compile(r"^\s*(\[[x!*+i]\]|Error|Usage)")

def short(out, w):
    return [l.strip()[:260] for l in out.replace(str(w.root), "<W>").splitlines() if LINE.match(l)][:8]

def delta(a, b):
    ch = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    return {"n": len(ch), "removed": [k for k in ch if k not in b][:6], "added": [k for k in ch if k not in a][:6], "changed": [k for k in ch if k in a and k in b][:6]}

def cell(b, bundle, scope, entry, route, sel):
    out = {"scope": scope, "entry": entry, "route": route, "selector": sel}
    with World("u7186") as w:
        pol = w.root / "org-policy.yml"; pol.write_text(POL)
        loose = route == "loose"
        if scope == "project":
            w.env["APM_POLICY_SOURCE"] = str(pol)
            dep = f"- path: {bundle}\n      skills: ['*']" if loose else f"- {bundle}"
            if entry == "declared":
                w.write("apm.yml", f"name: cons\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    {dep}\n")
                iargs = ("install",)
            else:
                w.write("apm.yml", "name: cons\nversion: 1.0.0\ntargets: [claude]\n")
                iargs = ("install", str(bundle)) + (("--skill", "*") if loose else ())
            root = cwd = w.proj; g = ()
            w.own()
            st = w.run(b, "policy", "status", cwd=cwd).out
        else:
            home = w.root / "home"; (home / ".claude").mkdir(parents=True, exist_ok=True)
            if entry == "declared":
                dep = f"- path: {bundle}\n      skills: ['*']" if loose else f"- {bundle}"
                w.write(".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    {dep}\n", home)
                iargs = ("install", "-g")
            else:
                iargs = ("install", "-g", "--target", "claude", str(bundle)) + (("--skill", "*") if loose else ())
            root = cwd = home; g = ("-g",)
            w.own()
            w.run(b, "config", "set", "policy-source", str(pol), cwd=cwd)
            st = w.run(b, "policy", "status", "-g", cwd=cwd).out
        pr = {l.split("|")[1].strip(): l.split("|")[2].strip() for l in st.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")}
        out["policy"] = f"{pr.get('Outcome')}/{pr.get('Enforcement')}"
        ins = w.run(b, *iargs, cwd=cwd); out["install_rc"] = ins.rc; out["install_out"] = short(ins.out, w)[-2:]
        out["before"] = P.outcome(root, w, b, g)
        target = {"key": P.PKG, "dirname": "producer-1.0.0", "name": P.NAME, "path": str(bundle)}[sel]
        argv = ("uninstall", *g, target); out["argv"] = "apm " + " ".join(argv).replace(str(bundle), "<bundle>")
        s0 = snapshot(root, skip=("apm_modules",))
        u = w.run(b, *argv, cwd=cwd); s1 = snapshot(root, skip=("apm_modules",))
        out.update(rc=u.rc, out=short(u.out, w), delta=delta(s0, s1), after=P.outcome(root, w, b, g))
        rems = [c for c in P.remedies(u.out) if "<" not in c]
        out["remedies"] = []
        for c in rems:
            av = hint_argv(c.replace("<W>", str(w.root)))
            sa = snapshot(root, skip=("apm_modules",)); x = w.run(b, *av, cwd=cwd); sb = snapshot(root, skip=("apm_modules",))
            again = w.run(b, *argv, cwd=cwd); sc = snapshot(root, skip=("apm_modules",))
            out["remedies"].append({"printed": c, "carries_g": "-g" in av, "rc": x.rc, "out": short(x.out, w)[-3:], "delta": delta(sa, sb),
                                    "retry_rc": again.rc, "retry_out": short(again.out, w)[-2:], "retry_delta": delta(sb, sc), "final": P.outcome(root, w, b, g)})
    return out

def run_build(lab, b):
    with World("u7186prod") as pw:
        pw.own()
        bundle = P.producer(pw, b)
        keep = pw.root
        res = []
        for scope in ("project", "-g"):
            for entry in ("declared", "cli"):
                for route in ("native", "loose"):
                    for sel in ("key", "dirname", "name", "path"):
                        r = cell(b, bundle, scope, entry, route, sel); r["label"] = lab; res.append(r)
                        print(f"{lab} {scope:7} {entry:8} {route:6} {sel:7} pol={r['policy']} inst={r['install_rc']} rc={r['rc']} d={r['delta']['n']} after={r['after']['skills']}/{r['after']['lock-row']} rem={[(x['printed'], x['rc'], x['retry_rc']) for x in r['remedies']]}", flush=True)
    return res

if __name__ == "__main__":
    lab, b = sys.argv[2].split("=", 1)
    json.dump(run_build(lab, b), open(sys.argv[1], "w"), indent=1)
