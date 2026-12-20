"""Seam-pinned interrupt: SIGINT N ms after apm_modules/ first appears during `apm install <bundle>`."""
import sys; sys.path.insert(0,"/opt/ver")
import cells; from cells import *

def seam_run(w, b, bundle, delay_ms):
    am = w.proj / "apm_modules"
    p = subprocess.Popen([b, "install", bundle], cwd=w.proj, env=w.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True, user="vscode", group="vscode", extra_groups=[])
    hit = False
    t0 = time.time()
    while p.poll() is None and time.time() - t0 < 30:
        if am.exists():
            hit = True
            if delay_ms: time.sleep(delay_ms / 1000)
            try: os.killpg(p.pid, signal.SIGINT)
            except ProcessLookupError: pass
            break
        time.sleep(0.0005)
    out = p.communicate()[0].decode()
    return hit, p.returncode, out

def seam_cell(lab, reps=4):
    b = bin_for(lab)
    w, bundle = cells._bundle_world(b)
    with w:
        clean = snapshot(w.proj, SKIP)          # reference: clean, uninterrupted reinstall state
        assert not (w.proj / "apm_modules").exists()
        rows = []
        for d in (0, 2, 5, 10, 20, 50, 100):
            for _ in range(reps):
                hit, rc, out = seam_run(w, b, bundle, d)
                left_after_int = (w.proj / "apm_modules").exists()
                r = w.run(b, "install", bundle)
                dd = diff(clean, snapshot(w.proj, SKIP))
                rows.append((d, hit, rc, left_after_int, r.rc, dd))
                if dd:
                    w.rm_in(w.proj / "apm_modules")
        n = len(rows); hits = sum(r[1] for r in rows)
        left = [r for r in rows if r[3]]; resid = [r for r in rows if r[5]]
        return n, hits, len(left), resid

if __name__ == "__main__":
    for lab in sys.argv[1].split(","):
        n, hits, left, resid = seam_cell(lab)
        print(f"SEAM {lab}: {n} runs, seam-hit={hits}, empty apm_modules/ right after interrupt={left}, "
              f"rerun != clean-install tree={len(resid)} e.g. {[(r[0], r[2], r[4], r[5][:2]) for r in resid[:3]]}", flush=True)
