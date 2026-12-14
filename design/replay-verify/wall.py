import subprocess, time, statistics, json, sys
env = json.load(open("/tmp/rv/env.json"))
def t(cmd, n=9):
    v = []
    for _ in range(n):
        s = time.perf_counter(); subprocess.run(cmd, env=env, capture_output=True); v.append(time.perf_counter() - s)
    return round(statistics.median(v) * 1000, 1)
P = "/tmp/rv/venv-proto/bin/python"
print("python -c pass", t([P, "-c", "pass"]))
print("import entrypoint+verdict_record+locking", t([P, "-c", "import apm_cli.entrypoint, apm_cli.install.verdict_record, apm_cli.install.local_repass_record, apm_cli.install.locking"]))
print("apm install (hit)", t(["/tmp/rv/venv-proto/bin/apm", "install"]))
print("python -c replay-only", t([P, "-c", "import sys;from apm_cli.install import verdict_record as v;sys.exit(0 if v.replay(['install']) else 1)"]))
