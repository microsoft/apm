"""-g Ctrl-C: did SIGINT reach a live process, and how did it end? strace -e signal=SIGINT."""
import sys; sys.path.insert(0,"/opt/ver")
from cells import *

def one(w, b, home, at):
    log = w.root / f"sig-{at}.txt"
    p = subprocess.Popen(["strace","-f","-qq","-tt","-e","trace=none","-e","signal=SIGINT","-o",str(log),b,"install","-g"],
                         cwd=home, env=w.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True, user="vscode", group="vscode", extra_groups=[])
    child = None; t0 = time.time()
    while child is None and time.time() - t0 < 2:
        r = subprocess.run(["pgrep","-P",str(p.pid)],capture_output=True,text=True).stdout.split()
        child = int(r[0]) if r else None
    time.sleep(max(0, at - (time.time() - t0)))
    sent = True
    try: os.kill(child, signal.SIGINT)
    except (ProcessLookupError, TypeError): sent = False
    out = p.communicate()[0].decode()
    s = log.read_text() if log.exists() else ""
    got = "--- SIGINT" in s
    exit_line = ([l for l in s.splitlines() if "+++" in l and str(child) in l] or [""])[0]
    if has_tb(out) or (got and p.returncode == 0):
        (Path("/opt/ver/evidence/7248g") ).mkdir(exist_ok=True)
        Path(f"/opt/ver/evidence/7248g/{os.path.basename(os.path.dirname(os.path.dirname(b)))}-{at}-{int(time.time()*1000)%100000}.txt").write_text(out + "\n----strace----\n" + s)
    return p.returncode, sent, got, exit_line.split("+++")[-1].strip(), ([l for l in out.splitlines() if l.strip()] or [""])[-1][:60], has_tb(out)

def sweep(lab, load):
    b = bin_for(lab); burners = []
    if load: burners = [subprocess.Popen(["sh","-c","while :; do :; done"]) for _ in range(2)]
    try:
        with World("gsig") as w:
            pg=w.root/"pkgg"; w.write("apm.yml","name: pg\nversion: 1.0.0\n",pg); instr(w,pg,"pg"); home=w.root/"home"
            w.run(b,"install","-g",str(pg),cwd=home)
            rows=[one(w,b,home,round(0.02+0.03*i,3)) for i in range(40)]
    finally:
        for x in burners: x.kill()
    for at_i, r in enumerate(rows):
        std = (r[2] and r[0]==1 and r[4].strip()=="Aborted!" and not r[5]) or (not r[2] and r[0]==0)
        if not std:
            print(f"   ANOMALY at={round(0.02+0.03*at_i,3)} rc={r[0]} delivered={r[2]} exit='{r[3]}' last='{r[4]}' tb={r[5]}", flush=True)
    swallowed=[r for r in rows if r[2] and r[0]==0]
    aborted=[r for r in rows if r[2] and r[0]==1 and r[4].strip()=="Aborted!"]
    notdelivered=[r for r in rows if not r[2]]
    tb=[r for r in rows if r[5]]
    print(f"{lab} load={load}: 40 points 0.02-1.19s; SIGINT delivered to live apm={40-len(notdelivered)}; "
          f"ended Aborted! rc1={len(aborted)}; delivered-but-exit-0 (swallowed)={len(swallowed)} e.g. {[r[3:5] for r in swallowed[:2]]}; "
          f"not delivered (already exited)={len(notdelivered)}; tracebacks={len(tb)}", flush=True)

for lab in sys.argv[1].split(","):
    for load in (False, True):
        sweep(lab, load)
