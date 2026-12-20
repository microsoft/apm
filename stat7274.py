"""D9-7274 statistical: D9-7235 (131 pts) + D9-7235d (176 pts) x N reps per build, alternating builds."""
import os, sys, time, re; sys.path.insert(0, "/opt/ver")
import lib
import cells
from lib import bin_for
labs = sys.argv[1].split(","); reps = int(sys.argv[2])
tot = {l: {"pts": 0, "hits": [], "rcs": {}} for l in labs}
for rep in range(1, reps + 1):
    for lab in labs:
        for cell in ("D9-7235", "D9-7235d"):
            t = time.time()
            os.environ["VER_CELL"] = cell
            lib.SIG_STATS.pop(cell, None)
            ok, rc, fact = cells.CELLS[cell](bin_for(lab))
            sent, landed = lib.sig_stats(cell)
            tot[lab].setdefault("sent", 0); tot[lab].setdefault("landed", 0)
            tot[lab]["sent"] += sent; tot[lab]["landed"] += landed
            fact = f"[SIGINT landed {landed}/{sent}] " + fact
            if sent and not landed:
                ok, fact = None, "INVALID (0 SIGINT landed) " + fact
            n = 131 if cell == "D9-7235" else 176
            tot[lab]["pts"] += n
            m = re.search(r"points=(\[.*?\])(;|$)", fact)
            pts = m.group(1) if m else "?"
            if not ok:
                tot[lab]["hits"].append((rep, cell, pts))
            h = re.search(r"Aborted!-rc-histogram=(\{[^}]*\})", fact)
            if h:
                for k, v in eval(h.group(1)).items():
                    tot[lab]["rcs"][k] = tot[lab]["rcs"].get(k, 0) + v
            print(f"rep{rep} {lab} {cell} {'PASS' if ok else 'FAIL'} [{time.time()-t:.0f}s] {fact[:260]}", flush=True)
for lab in labs:
    t = tot[lab]
    print(f"TOTAL {lab}: SIGINT landed {t.get('landed', 0)}/{t.get('sent', 0)} sent; {t['pts']} interrupt points over {reps} reps; runs with 'Exception ignored'/traceback = {len(t['hits'])}: {t['hits']}; Aborted! rc histogram (D9-7235) = {t['rcs']}", flush=True)
