"""#7186 re-measure set (QL 21:12 ruling). Usage: remeasure7186.py MAIN,CAND
(1) no-bundle install (local plugins, opencode + claude): module set == main's; bundle_route/bundle_trust_keys absent.
(2) claude with 23 locked non-bundle plugins: stat delta at looks_like_local_bundle / claude_manifest_path == 0.
(3) report: per-plugin native-route stat at _map_packed_bundle_instructions / _carries_instructions (justify-or-cut)."""
import glob, json, sys
sys.path.insert(0, "/opt/ver")
from lstat7186 import traced

FORBIDDEN = ("apm_cli.install.bundle_route", "apm_cli.install.bundle_trust_keys")
SITES2 = ("bundle/local_bundle.py:looks_like_local_bundle", "claude_plugins/admission.py:claude_manifest_path")
SITES3 = ("deps/plugin_parser.py:_map_packed_bundle_instructions", "install/deployment_plan.py:_carries_instructions")


def load(dest):
    mods, stat = set(), {}
    for f in glob.glob(dest + ".*"):
        d = json.load(open(f))
        mods |= set(d.get("modules", []))
        for k, (n, _) in d["data"].get("stat", {}).items():
            stat[k] = stat.get(k, 0) + n
    return mods, stat


def at(stat, site):
    return sum(n for k, n in stat.items() if site + ":" in k)


def main():
    m, c = sys.argv[1].split(",")
    ok_all = True
    runs = {}
    for target, journey in (("opencode", "g-14"), ("claude", "g-14"), ("claude", "g-23")):
        runs[(target, journey)] = {lab: load(traced(lab, journey, target)) for lab in (m, c)}
    for target in ("opencode", "claude"):
        (mm, _), (cm, _) = runs[(target, "g-14")][m], runs[(target, "g-14")][c]
        extra, loaded = sorted(cm - mm), [x for x in FORBIDDEN if x in cm]
        ok = not extra and not loaded
        ok_all &= ok
        print(f"REMEASURE (1) no-bundle install [{target} g-14]: {'PASS' if ok else 'FAIL'} modules main={len(mm)} cand={len(cm)} "
              f"extra={extra} forbidden-loaded={loaded}", flush=True)
    (_, ms), (_, cs) = runs[("claude", "g-23")][m], runs[("claude", "g-23")][c]
    for site in SITES2:
        d = at(cs, site) - at(ms, site)
        ok_all &= d == 0
        print(f"REMEASURE (2) claude 23 locked non-bundle plugins: {'PASS' if d == 0 else 'FAIL'} {site} main={at(ms, site)} cand={at(cs, site)} delta={d:+}", flush=True)
    for target, journey, n in (("opencode", "g-14", 14), ("claude", "g-14", 14), ("claude", "g-23", 23)):
        (_, ms), (_, cs) = runs[(target, journey)][m], runs[(target, journey)][c]
        for site in SITES3:
            d = at(cs, site) - at(ms, site)
            print(f"REMEASURE (3) [{target} {journey}, {n} plugins] {site}: main={at(ms, site)} cand={at(cs, site)} delta={d:+} ({d / n:+.2f}/plugin) -> justify-or-cut", flush=True)
    print(f"REMEASURE verdict (1)+(2): {'PASS' if ok_all else 'FAIL'}", flush=True)


if __name__ == "__main__":
    main()
