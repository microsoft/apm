"""analyze.py CTRL_GLOB CAND_GLOB LABEL0 LABEL1 [plugins] : net stat/lstat deltas per owner function and per line-free chain."""
import glob, json, re, sys


def load(pat):
    agg, procs = {}, 0
    for f in sorted(glob.glob(pat)):
        procs += 1
        for fn, sites in json.load(open(f))["data"].items():
            for k, (n, plug) in sites.items():
                e = agg.setdefault(fn, {}).setdefault(k, [0, 0])
                e[0] += n; e[1] += plug
    return agg, procs


def strip(k):
    return re.sub(r":\d+(?= <- |$)", "", k)


_PLUMBING = ("install/read_set.py:wrapper", "install/read_set.py:_lstat", "utils/path_security.py:_is_link")


def owner(k):
    via = "[via realpath] " if k.startswith("[via realpath] ") else ""
    fr = strip(k[len(via):]).split(" <- ")
    for f in fr:
        if f not in _PLUMBING:
            return via + f
    return via + fr[0]


a, pa = load(sys.argv[1]); b, pb = load(sys.argv[2]); l0, l1 = sys.argv[3], sys.argv[4]
def mods(pat):
    ms, imp = set(), {}
    for f in sorted(glob.glob(pat)):
        d = json.load(open(f))
        ms |= set(d.get("modules", []))
        for k, v in d.get("imports", {}).items():
            imp.setdefault(k, v)
    return ms, imp


ma, ia = mods(sys.argv[1]); mb, ib = mods(sys.argv[2])
print(f"== sys.modules at exit: {l0}={len(ma)} {l1}={len(mb)} DELTA={len(mb) - len(ma):+}")
for m in sorted(mb - ma):
    print(f"  +MODULE {m}  first imported by: {ib.get(m, '?')}")
for m in sorted(ma - mb):
    print(f"  -MODULE {m}  first imported by: {ia.get(m, '?')}")

for fn in ("lstat", "stat", "realpath", "open"):
    A, B = a.get(fn, {}), b.get(fn, {})
    ta, tb = sum(v[0] for v in A.values()), sum(v[0] for v in B.values())
    print(f"== os.{fn}: {l0}={ta} ({pa} proc) {l1}={tb} ({pb} proc) DELTA={tb - ta:+}")
    ra = sum(v[0] for k, v in A.items() if k.startswith("[via realpath]"))
    rb = sum(v[0] for k, v in B.items() if k.startswith("[via realpath]"))
    print(f"   inside posixpath.realpath: {l0}={ra} {l1}={rb} DELTA={rb - ra:+} | direct (non-realpath) DELTA={(tb - rb) - (ta - ra):+}")
    for name, keyf in (("FUNC", owner), ("CHAIN", strip)):
        fa, fb, lines, plug = {}, {}, {}, {}
        for src, dst in ((A, fa), (B, fb)):
            for k, (n, p) in src.items():
                dst[keyf(k)] = dst.get(keyf(k), 0) + n
        for k, (n, p) in B.items():
            lines.setdefault(keyf(k), {}).setdefault(k, 0); lines[keyf(k)][k] += n
            plug[keyf(k)] = plug.get(keyf(k), 0) + p
        rows = [(fb.get(k, 0) - fa.get(k, 0), k) for k in set(fa) | set(fb)]
        for d, k in sorted((r for r in rows if r[0]), key=lambda r: -abs(r[0])):
            ex = max(lines.get(k, {"-": 0}).items(), key=lambda kv: kv[1])[0]
            print(f"  {name} {d:+5} {l0}={fa.get(k, 0):6} {l1}={fb.get(k, 0):6} plugin-path={plug.get(k, 0)} | {k}" + (f"\n        e.g. {ex}" if name == "CHAIN" else ""))
