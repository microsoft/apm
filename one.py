import sys, time; sys.path.insert(0,"/opt/ver")
import cells
from lib import bin_for
for cell in sys.argv[2].split(","):
    for lab in sys.argv[1].split(","):
        t=time.time(); __import__("os").environ["VER_CELL"]=cell
        try: ok, rc, fact = cells.CELLS[cell](bin_for(lab))
        except Exception as e:
            import traceback; traceback.print_exc(); ok, rc, fact = None, "-", f"HARNESS-ERROR {e!r}"
        print(f"{cell:8} {lab:9} {'PASS' if ok else 'FAIL'} rc={rc} [{time.time()-t:.0f}s] {fact}", flush=True)
