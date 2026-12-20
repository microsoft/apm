"""#7186 lstat call-site diff: python os.lstat calls (perf-lane wrap point) per apm_cli call site, control vs candidate.
Usage: lstat7186.py CTRL,CAND [target] -> per journey: total per lab, and every call site whose count differs."""
import glob, json, os, shutil, sys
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
        if journey == "g-9r":  # scaling probe: repass of the 9 pre-installed plugins only
            args = base + [str(p) for p in pw.pre]
        elif journey == "g-23":
            r = w.run(b, *base, *map(str, pw.new), cwd=home, timeout=600)
            assert r.rc == 0, r.out[-500:]
            args = base + [str(p) for p in (*pw.pre, *pw.new)]
        elif journey == "g-14":
            args = base + [str(p) for p in pw.new]
        out = w.root / "lstat.json"
        env = {"PYTHONPATH": "/opt/ver/lstat_trace", "VER_LSTAT_OUT": str(out), "VER_LSTAT_PLUGROOT": str(plugins_root)}
        r = w.run(b, *args, cwd=home, timeout=600, env=env)
        assert r.rc == 0, r.out[-500:]
        files = glob.glob(str(out) + ".*")
        assert files, "tracer wrote nothing"
        dest = f"/opt/ver/evidence/trace/{lab}-{target}-{journey}{os.environ.get('VER_TRACE_TAG', '')}"
        os.makedirs("/opt/ver/evidence/trace", exist_ok=True)
        for old in glob.glob(dest + ".*"):
            os.unlink(old)
        for f in files:
            shutil.copy(f, dest + "." + f.rsplit(".", 1)[1])
        return dest


if __name__ == "__main__":
    import subprocess
    labs = sys.argv[1].split(",")
    target = sys.argv[2] if len(sys.argv) > 2 else "opencode"
    journeys = sys.argv[3].split(",") if len(sys.argv) > 3 else ["g-14", "g-23"]
    for journey in journeys:
        d = [traced(lab, journey, target) for lab in labs]
        print(f"######## [{target}] install-{journey}", flush=True)
        subprocess.run([sys.executable, "/opt/ver/lstat_trace/analyze.py", d[0] + ".*", d[1] + ".*", labs[0], labs[1]])
