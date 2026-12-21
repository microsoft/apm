"""S140 #7186 parity FAIL-row sequence: install -> uninstall <plugin-name> -> (re-run install args) -> uninstall <key>, policy ON,
project + -g, declared + cli, native. Dumps apm.yml deps + lock rows + outputs at every step. Usage: s7186seq.py <out> label=bin .."""
import json, re, sys
sys.path.insert(0, "/opt/ver")
import parity7186 as P
from lib import World
from s7186u import POL, short

def deps_and_lock(root, g):
    man = root / (".apm/apm.yml" if g else "apm.yml"); lk = root / (".apm/apm.lock.yaml" if g else "apm.lock.yaml")
    m = man.read_text() if man.exists() else ""
    l = lk.read_text() if lk.exists() else ""
    rows = [b[:400] for b in re.split(r"\n- ", l) if "producer" in b]
    return {"manifest_deps": m[m.find("dependencies"):][:300] if "dependencies" in m else "", "lock_rows": rows}

def seq(b, bundle, scope, entry):
    with World("s7186seq") as w:
        pol = w.root / "org-policy.yml"; pol.write_text(POL)
        if scope == "project":
            w.env["APM_POLICY_SOURCE"] = str(pol)
            if entry == "declared":
                w.write("apm.yml", f"name: cons\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {bundle}\n"); iargs = ("install",)
            else:
                w.write("apm.yml", "name: cons\nversion: 1.0.0\ntargets: [claude]\n"); iargs = ("install", str(bundle))
            root = cwd = w.proj; g = (); w.own()
        else:
            home = w.root / "home"; (home / ".claude").mkdir(parents=True, exist_ok=True)
            if entry == "declared":
                w.write(".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {bundle}\n", home); iargs = ("install", "-g")
            else:
                iargs = ("install", "-g", "--target", "claude", str(bundle))
            root = cwd = home; g = ("-g",); w.own(); w.run(b, "config", "set", "policy-source", str(pol), cwd=cwd)
        steps = []
        for label, argv in (("install", iargs), ("uninstall plugin-name", ("uninstall", *g, P.NAME)), ("re-run install args", iargs),
                            ("uninstall key", ("uninstall", *g, P.PKG))):
            r = w.run(b, *argv, cwd=cwd)
            steps.append({"step": label, "argv": "apm " + " ".join(argv).replace(str(bundle), "<bundle>"), "rc": r.rc, "out": short(r.out, w)[-4:],
                          "state": deps_and_lock(root, g), "outcome": P.outcome(root, w, b, g)})
        return {"scope": scope, "entry": entry, "bundle": str(bundle).replace(str(w.root), "<W>"), "steps": steps}

if __name__ == "__main__":
    res = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1)
        with World("s7186seqp") as pw:
            pw.own(); bundle = P.producer(pw, b)
            res[lab] = [seq(b, bundle, sc, en) for sc in ("project", "-g") for en in ("declared", "cli")]
    json.dump(res, open(sys.argv[1], "w"), indent=1)
    for lab, cells in res.items():
        for c in cells:
            print(lab, c["scope"], c["entry"], " -> ".join(f"{s['step']}:rc{s['rc']}" for s in c["steps"]), "| final:", c["steps"][-1]["out"][-1:] if c["steps"][-1]["out"] else "")
