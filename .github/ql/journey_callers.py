"""Probe only: per-journey top apm_cli callers of os.lstat / os.path.realpath / os.stat (tree-10)."""
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.getcwd())
import tests.integration.test_perf_count_budgets as t
import tests.fixtures.perf.counters as counters

SITE = r'''
import atexit, collections, json, os, os.path, traceback
_c = {"lstat": collections.Counter(), "realpath": collections.Counter(), "stat": collections.Counter()}
def _key():
    st = traceback.extract_stack(limit=14)[:-2]
    for fr in reversed(st):
        if "apm_cli" in fr.filename:
            return fr.filename.split("apm_cli/", 1)[-1] + ":" + fr.name + ":" + str(fr.lineno)
    return "<non-apm>"
def _wrap(mod, name, label):
    real = getattr(mod, name)
    def w(*a, **k):
        _c[label][_key()] += 1
        return real(*a, **k)
    setattr(mod, name, w)
_wrap(os, "lstat", "lstat"); _wrap(os, "stat", "stat"); _wrap(os.path, "realpath", "realpath")
@atexit.register
def _dump():
    with open(os.environ["QL_CALLER_LOG"], "a") as f:
        f.write(json.dumps({k: dict(v) for k, v in _c.items()}) + "\n")
'''
work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir="/tmp"))
site = work / "site"; site.mkdir(); (site / "sitecustomize.py").write_text(SITE)
out = {}
def fake_run_counted(argv, *, cwd, env, log, fs=True):
    journey = Path(log).stem
    clog = work / f"{journey}.callers"
    e = {**env, "PYTHONPATH": str(site), "QL_CALLER_LOG": str(clog)}
    r = subprocess.run(argv, cwd=cwd, env=e, capture_output=True, text=True)
    agg = {"lstat": {}, "realpath": {}, "stat": {}}
    if clog.exists():
        for line in clog.read_text().splitlines():
            d = json.loads(line)
            for k, v in d.items():
                for site_, n in v.items():
                    agg[k][site_] = agg[k].get(site_, 0) + n
    out[journey] = agg
    return r, {}
t.run_counted = fake_run_counted
t._run_journeys(work / "j", [sys.executable, "-m", "apm_cli.cli"])
print("CALLERS " + json.dumps(out))
