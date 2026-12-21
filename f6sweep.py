"""F6 sweep (QL 10:12): every install flag v1.0.0 refuses for a local bundle (commands/install.py rejected_flags),
run as `apm install <bundle> <flag> [value]` (+ --dry-run) per binary. One line per flag x binary.
Usage: f6sweep.py LAB[,LAB...]"""
import sys, re
sys.path.insert(0, "/opt/ver")
import parity7186 as P
from cells import *

FLAGS = [("--update",), ("--only", "apm"), ("--runtime", "claude"), ("--exclude", "copilot"), ("--dev",), ("--ssh",),
         ("--https",), ("--allow-protocol-fallback",), ("--auth-first",), ("--mcp", "echo-srv"),
         ("--registry", "https://example.invalid/registry"), ("--skill", "*"), ("--parallel-downloads", "2"),
         ("--allow-insecure",), ("--allow-insecure-host", "example.invalid")]


def main():
    labs = sys.argv[1].split(",")
    print("flag\tbinary\tmode\trc\trefused-as-1.0.0\twrote\tfirst-line")
    with World("f6s") as base:
        b0 = bin_for(labs[0])
        bundle = P.producer(base, b0)
        for flag in FLAGS:
            for lab in labs:
                b = bin_for(lab)
                for mode in ("real", "dry"):
                    with World("f6s") as w:
                        w.write("apm.yml", "name: cons\nversion: 1.0.0\ntargets: [claude]\n")
                        s0 = snapshot(w.proj, SKIP)
                        args = ("install", str(bundle), *flag) + (("--dry-run",) if mode == "dry" else ())
                        r = w.run(b, *args, timeout=120)
                        wrote = diff(s0, snapshot(w.proj, SKIP))
                        refused = r.rc == 2 and "not valid with a local bundle install" in r.out and flag[0] in r.out
                        first = next((l.strip() for l in r.out.splitlines() if re.search(r"Error|\[x\]", l)), r.out.strip().splitlines()[-1] if r.out.strip() else "")
                        print(f"{' '.join(flag)}\t{lab}\t{mode}\t{r.rc}\t{refused}\t{len(wrote)}\t{first.replace(str(w.root), '<W>').replace(str(base.root), '<B>')[:150]}", flush=True)


if __name__ == "__main__":
    main()
