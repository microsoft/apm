"""QL 16:23: loose local bundle `apm uninstall producer` refusal: FULL message; run every 'Use ...' suggestion verbatim (project + -g,
policy ON): a key copied from `apm deps list`, a local path; 'owner/repo' and 'plugin-name@marketplace' are placeholders.
Usage: s7186loose.py <out.json> label=bin ..."""
import json, re, sys
sys.path.insert(0, "/opt/ver")
import parity7186 as P
from lib import World, snapshot
from s7186u import POL, delta

def run(b, bundle, scope):
    with World("s7186loose") as w:
        pol = w.root / "org-policy.yml"; pol.write_text(POL)
        dep = f"- path: {bundle}\n      skills: ['*']"
        if scope == "project":
            w.env["APM_POLICY_SOURCE"] = str(pol)
            w.write("apm.yml", f"name: cons\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    {dep}\n")
            root = cwd = w.proj; g = (); w.own(); iargs = ("install",)
        else:
            home = w.root / "home"; (home / ".claude").mkdir(parents=True, exist_ok=True)
            w.write(".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    {dep}\n", home)
            root = cwd = home; g = ("-g",); w.own(); w.run(b, "config", "set", "policy-source", str(pol), cwd=cwd); iargs = ("install", "-g")
        res = {"scope": scope}
        man = root / (".apm/apm.yml" if g else "apm.yml"); man_text = man.read_text()
        res["install_rc"] = w.run(b, *iargs, cwd=cwd).rc
        u = w.run(b, "uninstall", *g, P.NAME, cwd=cwd)
        res["refusal"] = {"argv": "apm uninstall " + " ".join(g + (P.NAME,)), "rc": u.rc, "full": u.out.replace(str(w.root), "<W>").strip()}
        dl = w.run(b, "deps", "list", *g, cwd=cwd)
        res["deps_list"] = {"argv": "apm deps list " + " ".join(g), "rc": dl.rc, "out": dl.out.replace(str(w.root), "<W>").strip()[-900:]}
        keys = sorted(set(re.findall(r"(_local/[\w.-]+)", dl.out)))
        res["suggestions"] = []
        for label, sel in [("key copied from 'apm deps list'", k) for k in keys] + [("a local path", str(bundle))]:
            # fresh install state for each suggestion
            man.write_text(man_text); w.run(b, *iargs, cwd=cwd)
            res.setdefault("pre_state", []).append(P.outcome(root, w, b, g)["lock-row"])
            s0 = snapshot(root, skip=("apm_modules",)); x = w.run(b, "uninstall", *g, sel, cwd=cwd); s1 = snapshot(root, skip=("apm_modules",))
            res["suggestions"].append({"suggestion": label, "argv": "apm uninstall " + " ".join(g) + (" " if g else "") + sel.replace(str(bundle), "<bundle>"),
                                       "rc": x.rc, "out": [l.strip()[:220] for l in x.out.replace(str(w.root), "<W>").splitlines() if l.strip().startswith(("[", "+-"))][-4:],
                                       "delta_n": delta(s0, s1)["n"], "after": P.outcome(root, w, b, g)})
        return res

if __name__ == "__main__":
    out = {}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1)
        with World("s7186loosep") as pw:
            pw.own(); bundle = P.producer(pw, b)
            out[lab] = [run(b, bundle, sc) for sc in ("project", "-g")]
    json.dump(out, open(sys.argv[1], "w"), indent=1)
    for lab, rows in out.items():
        for r in rows:
            print("#####", lab, r["scope"], "install rc", r["install_rc"], "| refusal rc", r["refusal"]["rc"])
            print("   FULL:", r["refusal"]["full"].replace("\n", " // ")[:700])
            for s in r["suggestions"]:
                print("   ->", s["suggestion"], "|", s["argv"], "| rc", s["rc"], "| delta", s["delta_n"], "| after skills", s["after"]["skills"], "lock-row", s["after"]["lock-row"], "|", s["out"][-1:])
