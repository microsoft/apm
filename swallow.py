"""Was SIGINT delivered to the live apm install, and did it still exit 0? (strace -e signal=SIGINT)"""
import sys; sys.path.insert(0, "/opt/ver")
import cells
from cells import *

def one(w, b, at):
    log = w.root / f"sig-{at}.txt"
    w.own()
    p = subprocess.Popen(["strace", "-f", "-qq", "-tt", "-e", "trace=exit_group", "-e", "signal=SIGINT", "-o", str(log), b, "install"],
                         cwd=w.proj, env=w.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True, user="vscode", group="vscode", extra_groups=[])
    child, t0 = None, time.time()
    while child is None and time.time() - t0 < 2:
        r = subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()
        child = int(r[0]) if r else None
    time.sleep(max(0, at - (time.time() - t0)))
    try:
        os.kill(child, signal.SIGINT)
    except (ProcessLookupError, TypeError):
        pass
    out = p.communicate()[0].decode("utf-8", "replace")
    s = log.read_text() if log.exists() else ""
    return p.returncode, "--- SIGINT" in s, out, s

for lab in sys.argv[1].split(","):
    b = bin_for(lab)
    sw = []
    n = 0
    with link_world() as w:
        for rep in range(int(sys.argv[2])):
            for i in range(33):
                at = round(0.66 + 0.005 * i, 3)
                for p in ("apm_modules", ".claude", ".github"):
                    w.rm_in(w.proj / p)
                w.rm_in(w.proj / "apm.lock.yaml")
                rc, got, out, s = one(w, b, at)
                n += 1
                if got and rc == 0:
                    sw.append(at)
                    Path(f"/opt/ver/evidence/7274-swallow-{lab}-{at}-{rep}.txt").write_text(out + "\n---- strace ----\n" + s)
    print(f"{lab}: {n} runs 0.660-0.820s; SIGINT delivered to live apm and exit 0 = {len(sw)} at {sw}", flush=True)
