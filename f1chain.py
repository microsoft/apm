"""F1-hint chain: FIFO (or symlink->FIFO) in place of .claude/apm-hooks.json. Loop: audit --ci; follow every printed
command verbatim (S-rule #7324); when a followed command fails and prints a manual FIFO remedy, apply it literally;
audit again. Converged = audit --ci rc 0. Usage: f1chain.py LAB[,LAB] """
import os, re, stat, sys
sys.path.insert(0, "/opt/ver")
import cells
from cells import *

REMEDY = re.compile(r"replace the FIFO with a regular file|Replace it with a regular file or remove it", re.I)


def status_lines(out, w):
    return [re.sub(r"\s+", " ", ln.replace(str(w.root), "<W>")).strip()[:220]
            for ln in out.splitlines() if re.match(r"\s*(\[[x!i+]\]|\|\s*\[x\]|\+-)", ln)]


def chain(b, link, mcp=False):
    with World("f1c") as w:
        if mcp:
            cells._mcp_world(w)
        else:
            cells._hooks_world(w)
        w.run(b, "install")
        side = w.proj / (".mcp.json" if mcp else ".claude/apm-hooks.json")
        w.rm_in(side)
        if link:
            os.mkfifo(w.root / "fifo"); os.symlink(w.root / "fifo", side)
        else:
            os.mkfifo(side)
        log, rc_audit = [], None
        for step in range(1, 7):
            a = w.run(b, "audit", "--ci", timeout=60)
            rc_audit = a.rc
            log.append(f"  {step}a audit --ci rc={a.rc}: " + " / ".join(l for l in status_lines(a.out, w) if "[+]" not in l)[:600])
            if a.rc == 0:
                return True, log
            hs = follow(w, b, a.out)
            if not hs:
                log.append(f"  {step}b no printed command -> stuck"); return False, log
            for printed, r in hs:
                log.append(f"  {step}b followed '{printed}' rc={r.rc}: " + " / ".join(status_lines(r.out, w))[:600])
                if r.rc != 0:
                    if REMEDY.search(r.out):
                        target = os.path.realpath(side) if link else str(side)
                        if "or remove it" in r.out:
                            os.unlink(side); act = "removed it (printed: 'Replace it with a regular file or remove it, then retry')"
                        elif link and "remove the link" in r.out.lower():
                            os.unlink(side); act = "removed the link (printed: 'or remove the link')"
                        else:
                            os.unlink(target); open(target, "w").close(); act = f"replaced the FIFO with an empty regular file (printed remedy)"
                        subprocess.run(["chown", "-h", "vscode:vscode", target, str(side)])
                        log.append(f"  {step}c manual remedy applied: {act}")
                    else:
                        log.append(f"  {step}c no actionable remedy printed")
        return rc_audit == 0, log


if __name__ == "__main__":
    for lab in sys.argv[1].split(","):
        for mcp, link in ((False, False), (False, True), (True, False)):
            ok, log = chain(bin_for(lab), link, mcp)
            print(f"CHAIN {lab} {'.mcp.json' if mcp else 'hooks sidecar'} {'symlink->fifo' if link else 'fifo'}: converged={ok}", flush=True)
            for l in log:
                print(l, flush=True)
