"""Group SIGINT pinned to the '[*] Installed' summary line (+delay ms); classify rc, output, I1/I2."""
import sys, select, fcntl; sys.path.insert(0, "/opt/ver")
import cells
from cells import *

def run_seam(w, b, delay_ms):
    w.own()
    p = subprocess.Popen([b, "install"], cwd=w.proj, env=w.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True, user="vscode", group="vscode", extra_groups=[])
    fd = p.stdout.fileno(); fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_NONBLOCK)
    buf, t0, t_line, t_sig = b"", time.time(), None, None
    while True:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                chunk = b""
            if not chunk and p.poll() is not None:
                break
            buf += chunk
            if t_line is None and b"[*] Installed" in buf:
                t_line = time.time() - t0
                if delay_ms:
                    time.sleep(delay_ms / 1000)
                try:
                    with open(f"/proc/{p.pid}/stat") as fh:
                        st = fh.read().rsplit(")", 1)[1].split()[0]
                except OSError:
                    st = "Z"
                if st != "Z":
                    try:
                        os.killpg(p.pid, signal.SIGINT); t_sig = time.time() - t0
                    except ProcessLookupError:
                        pass
        elif p.poll() is not None:
            try:
                buf += os.read(fd, 65536)
            except (BlockingIOError, OSError):
                pass
            break
    p.wait()
    return p.returncode, buf.decode("utf-8", "replace"), t_line, t_sig, time.time() - t0

def classify(lab, reps):
    b = bin_for(lab)
    with link_world() as w:
        w.run(b, "install")
        ref = nsnap(w.proj, w.root, (".apm-local",))
        rows = {}
        for d in (0, 0.2, 0.5, 1, 2, 3, 5):
            for k in range(reps):
                for q in ("apm_modules", ".claude", ".github"):
                    w.rm_in(w.proj / q)
                w.rm_in(w.proj / "apm.lock.yaml")
                rc, out, tl, ts, te = run_seam(w, b, d)
                last = ([l for l in out.splitlines() if l.strip()] or [""])[-1].strip()
                state_eq = not diff(ref, nsnap(w.proj, w.root, (".apm-local",)))
                key = (d, rc, last[:40])
                rows.setdefault(key, []).append((state_eq, ts is not None))
                if rc == 0 and ts is not None:
                    Path(f"/opt/ver/evidence/7274-tail-{lab}-d{d}-{k}.txt").write_text(
                        f"rc={rc} installed_line_at={tl:.4f}s sigint_at={ts:.4f}s exit_at={te:.4f}s state_equals_uninterrupted={state_eq}\n" + out)
                    p = invariants(w, b, None)
                    rows.setdefault(("I1I2", d), []).append(p or "ok")
    for k, v in sorted(rows.items(), key=lambda kv: str(kv[0])):
        print(f"  {lab} {k}: n={len(v)} {v[:3] if k[0]=='I1I2' else ''} state-converged={sum(1 for x in v if x is True or (isinstance(x, tuple) and x[0]))}" if k[0] != "I1I2" else f"  {lab} frozen/audit after rc-0 runs at delay {k[1]}ms: {v}", flush=True)

for lab in sys.argv[1].split(","):
    print("==", lab, flush=True)
    classify(lab, int(sys.argv[2]))
