"""#7186 lstat call-site diff: python os.lstat calls (perf-lane wrap point) per apm_cli call site, control vs candidate.
Usage: lstat7186.py CTRL,CAND [target] -> per journey: total per lab, and every call site whose count differs."""
import glob, json, sys
sys.path.insert(0, "/opt/ver")
from lib import *
from perf_plugins import build_plugin_world


def traced(lab, journey, target):
    b = bin_for(lab)
    with World("lst") as w:
        w.env["APM_GITHUB_AUTH_FIRST"] = "0"
        home = w.root / "home"
        plugins_root = w.root / "plugins"
        pw = build_plugin_world(plugins_root)
        (home / (".config/opencode" if target == "opencode" else ".claude")).mkdir(parents=True, exist_ok=True)
        w.own()
        base = ["install", "-g", "--target", target]
        r = w.run(b, *base, *map(str, pw.pre), cwd=home, timeout=600)
        assert r.rc == 0, r.out[-500:]
        if journey == "g-23":
            r = w.run(b, *base, *map(str, pw.new), cwd=home, timeout=600)
            assert r.rc == 0, r.out[-500:]
            args = base + [str(p) for p in (*pw.pre, *pw.new)]
        else:
            args = base + [str(p) for p in pw.new]
        out = w.root / "lstat.json"
        env = {"PYTHONPATH": "/opt/ver/lstat_trace", "VER_LSTAT_OUT": str(out), "VER_LSTAT_PLUGROOT": str(plugins_root)}
        r = w.run(b, *args, cwd=home, timeout=600, env=env)
        assert r.rc == 0, r.out[-500:]
        sites, cls = {}, {}
        files = glob.glob(str(out) + ".*")
        assert files, "tracer wrote nothing"
        for f in files:
            d = json.load(open(f))
            for k, v in d["sites"].items():
                sites[k] = sites.get(k, 0) + v
            for k, v in d["cls"].items():
                for c, n in v.items():
                    cls.setdefault(k, {}).setdefault(c, 0)
                    cls[k][c] += n
        return sites, cls, len(files)


if __name__ == "__main__":
    labs = sys.argv[1].split(",")
    target = sys.argv[2] if len(sys.argv) > 2 else "opencode"
    for journey in ("g-14", "g-23"):
        res = {lab: traced(lab, journey, target) for lab in labs}
        (s0, c0, n0), (s1, c1, n1) = res[labs[0]], res[labs[1]]
        print(f"LSTAT [{target}] {journey}: {labs[0]}={sum(s0.values())} ({n0} proc) {labs[1]}={sum(s1.values())} ({n1} proc) "
              f"DELTA={sum(s1.values()) - sum(s0.values()):+}", flush=True)
        def owner(k):
            fr = [x for x in k.split(" <- ") if not x.startswith("<")]
            return fr[0].rsplit(":", 1)[0] if fr else k
        f0, f1 = {}, {}
        for src, dst in ((s0, f0), (s1, f1)):
            for k, v in src.items():
                dst[owner(k)] = dst.get(owner(k), 0) + v
        for o in sorted(set(f0) | set(f1), key=lambda o: (-(f1.get(o, 0) - f0.get(o, 0)), -f1.get(o, 0))):
            print(f"  FUNC {o:70} {labs[0]}={f0.get(o, 0):6} {labs[1]}={f1.get(o, 0):6} delta={f1.get(o, 0) - f0.get(o, 0):+}", flush=True)
        for k in sorted(set(s0) | set(s1), key=lambda k: -(abs(s1.get(k, 0) - s0.get(k, 0)))):
            d = s1.get(k, 0) - s0.get(k, 0)
            if d:
                print(f"  SITE {d:+5} ({s0.get(k, 0)}->{s1.get(k, 0)}) cls={c1.get(k) or c0.get(k)} {k}", flush=True)
