import sys, time, statistics, os, json
T0 = time.perf_counter()
from apm_cli.install import verdict_record as v
T_IMPORT = time.perf_counter() - T0
import yaml
acc = {}
def wrap(mod, name, label):
    f = getattr(mod, name)
    def g(*a, **k):
        t = time.perf_counter()
        try: return f(*a, **k)
        finally: acc[label] = acc.get(label, 0) + time.perf_counter() - t
    setattr(mod, name, g)
wrap(v, "_inputs", "inputs(HMAC)")
wrap(v, "_deployed_intact", "deployed_intact")
wrap(yaml, "load", "lock yaml")
wrap(v, "_owner_surfaces", "owner_surfaces")
from apm_cli.install import locking
t = time.perf_counter(); ok = v.replay(["install"]); total = time.perf_counter() - t
acc["import apm_cli+verdict"] = T_IMPORT; acc["replay() total"] = total
print(json.dumps({k: round(x*1000, 1) for k, x in acc.items()}), file=sys.stderr)
