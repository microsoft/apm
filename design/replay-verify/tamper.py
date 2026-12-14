import json, os, subprocess, shutil, time
W = "/tmp/rv/w2/runs/tree-50/project-proto"
env = json.load(open("/tmp/rv/w2/env-v.json")); env["APM_HOME"] += "-proto"
def run():
    r = subprocess.run(["/tmp/rv/venv-proto/bin/apm", "install"], cwd=W, env=env, capture_output=True, text=True)
    return [l[20:] for l in r.stderr.splitlines() if l.startswith("[i] verdict record")]
def converge():
    for _ in range(5):
        tr = run()
        if "hit" in tr and any("hashed=0" in x for x in tr): return
        time.sleep(2.1)
    raise SystemExit("no converge")
import yaml
lock = yaml.safe_load(open(f"{W}/apm.lock.yaml"))
dep = lock["dependencies"][0]
deployed = os.path.join(W, sorted(dep["deployed_file_hashes"])[0])
pkg = os.path.join(W, "apm_modules", *dep["repo_url"].split("/"))
pkgfile = next(os.path.join(dp, f) for dp, _, fs in os.walk(pkg) for f in fs if f.endswith(".md"))
def same_size_same_mtime(path):
    st = os.stat(path); data = bytearray(open(path, "rb").read())
    data[-2] = ord("X") if data[-2] != ord("X") else ord("Y")
    with open(path, "r+b") as f: f.write(data)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    st2 = os.stat(path); return f"size {st.st_size}->{st2.st_size} mtime same={st.st_mtime_ns==st2.st_mtime_ns} ctime same={st.st_ctime_ns==st2.st_ctime_ns}"
cases = {
 "deployed: same-size edit, mtime restored (utime)": lambda: same_size_same_mtime(deployed),
 "deployed: truncate": lambda: open(deployed, "r+b").truncate(1),
 "package: same-size edit, mtime restored": lambda: same_size_same_mtime(pkgfile),
 "package: file added": lambda: open(os.path.join(pkg, "extra.md"), "w").write("x"),
 "deployed: cp -p from tampered copy (rename over)": lambda: (shutil.copy2(deployed, "/tmp/rv/t"), open("/tmp/rv/t","r+b").write(b"Z"), shutil.copystat(deployed, "/tmp/rv/t"), os.replace("/tmp/rv/t", deployed)),
}
backup = "/tmp/rv/proj-backup"; shutil.rmtree(backup, ignore_errors=True); shutil.copytree(W, backup, symlinks=True)
for name, act in cases.items():
    converge()
    info = act()
    tr = run()
    verdict = "CAUGHT (miss, engine re-judged)" if "hit" not in tr else "SILENT REPLAY"
    print(f"{name}: {verdict} | {tr} | {info or ''}", flush=True)
    shutil.rmtree(W); shutil.copytree(backup, W, symlinks=True)
