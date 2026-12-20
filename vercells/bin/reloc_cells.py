#!/usr/bin/env python3
"""#7267/#7268 legs on top of reloc.py. Usage:
reloc_cells.py <out-dir> <b2-bundle> <hooks-only-bundle> <cand-label>=<bin> <control-label>=<bin>
Legs: D9-7267 (codex), D9-7229 (copilot), PLUGIN-7272 (claude-plugin dry-run plan), PARITY (every relocatable target, both bundles), CONTROLS (claude,
hermes, pi, opencode: candidate == control on rc, normalized output and bytes)."""
import json, re, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
import reloc
from reloc import TARGETS, snap, diff, env_for, norm, run

BOOK = (".apm/", ".apm-local/")


def nonbook(d):
    return {k: v for k, v in d.items() if not k.startswith(BOOK)}


_PATH_RE = re.compile(r"(<BASE>/\S+|~/\S+|\.agents/\S+)")


def predicted(out, t):
    """Files a dry run says it would write: ('root'|'home'|'other', relpath).

    Reads the "[dry-run] Would deploy" list; when a dry run has no such list (the
    claude-plugin path), any <BASE>/..., ~/... or .agents/... path it prints counts."""
    lines = out.splitlines()
    heads = [n for n, l in enumerate(lines) if "[dry-run] Would deploy" in l or "[dry-run] Would write" in l]
    if heads:  # every listed group: deployed files, then (#7287) config files
        cand = []
        for i in heads:
            for l in lines[i + 1:]:
                l = l.strip()
                if not l or l.startswith("["):
                    break
                cand.append(l)
    else:
        cand = [m.group(1).rstrip(".,;:)'\"") for l in lines for m in _PATH_RE.finditer(l)]
    res = set()
    pre = f"<BASE>/elsewhere/{t}-root/"
    for l in cand:
        if l.startswith(pre):
            res.add(("root", l[len(pre):]))
        elif l.startswith("<BASE>/home/"):
            res.add(("home", l[len("<BASE>/home/"):]))
        elif l.startswith("~/"):
            res.add(("home", l[2:]))
        elif l.startswith("<BASE>/"):
            res.add(("other", l))
        else:
            res.add(("home", l))
    return {r for r in res if not (r[0] == "home" and r[1].startswith((".apm/", ".apm-local/")))}


def world_run(binary, bundle, t, var, mode, root_kind="outside", uninstall=False):
    """root_kind: outside (absolute outside HOME), default (unset; ~/.<dir> exists),
    above (= the world base, above HOME), relative."""
    base = Path(saferm.new(f"vercell-reloc-{t}-{mode}-"))
    try:
        home = base / "home"; root = base / "elsewhere" / f"{t}-root"
        (home / ".apm").mkdir(parents=True); root.mkdir(parents=True)
        (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
        st = home / ".cache" / "apm" / "last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, var, root)
        if root_kind == "default":
            env.pop(var, None); (home / f".{t}").mkdir()
        elif root_kind == "above":
            env[var] = str(base)
        elif root_kind == "relative":
            env[var] = f"{t}-profile"
        b0, h0, r0 = snap(base, base), snap(home, base), snap(root, base)
        args = ["install", "-g", "--target", t, str(bundle)] + (["--dry-run"] if mode == "dry" else [])
        rc, out, el = run(binary, args, home, env)
        b1, h1, r1 = snap(base, base), snap(home, base), snap(root, base)
        bw, bd = diff(b0, b1)
        rw, _ = diff(r0, r1); hw, _ = diff(h0, h1)
        rec = {"rc": rc, "out": norm(out, base), "x": [norm(l.strip(), base) for l in out.splitlines() if "[x]" in l],
               "root_written": rw, "home_written": nonbook(hw),
               "all_written_nonbook": {k: v for k, v in bw.items() if not k.startswith(("home/.apm/", "home/.apm-local/", "apmcache/", "home/.cache/"))},
               "deleted": bd}
        if mode == "dry":
            rec["predicted"] = sorted(map(list, predicted(rec["out"], t)))
        if uninstall and rc == 0:
            rc2, out2, _ = run(binary, ["uninstall", "-g", "nb-hooked"], home, env)
            b2 = snap(base, base)
            left = sorted(k for k in rec["all_written_nonbook"] if k in b2)
            rec["uninstall"] = {"rc": rc2, "out": norm(out2, base), "left": left,
                                "left_in_root": [k for k in left if k.startswith("elsewhere/")]}
        return rec
    finally:
        saferm.rm(base)  # recorded mktemp path only


def actual_set(rec):
    return {("root", k) for k in rec["root_written"]} | {("home", k) for k in rec["home_written"]}


def actual_all(rec):
    """Every non-bookkeeping write of a world, as ('root'|'home'|'other', rel)."""
    out = set()
    for k in rec["all_written_nonbook"]:
        if k.startswith("home/"):
            out.add(("home", k[5:]))
        elif "/" in k and k.split("/")[0] == "elsewhere":
            out.add(("root", k.split("/", 2)[2]))
        else:
            out.add(("other", k))
    return out


def main():
    out_dir, b2, hooks = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    (cl, cb), (ml, mb) = (a.split("=", 1) for a in sys.argv[4:6])
    bins = {cl: cb, ml: mb}
    R = {"bins": bins}
    lines = []
    # ---- D9-7267 (codex) and D9-7229 (copilot): relocated install, uninstall, atomic refusals
    for leg, t, var in (("D9-7267", "codex", "CODEX_HOME"), ("D9-7229", "copilot", "COPILOT_HOME")):
        d9 = {}
        for lab, b in bins.items():
            real = world_run(b, hooks, t, var, "real", uninstall=True)
            above = world_run(b, hooks, t, var, "real", root_kind="above")
            rel = world_run(b, hooks, t, var, "real", root_kind="relative")
            allowed = all(k.startswith((f"elsewhere/{t}-root/", "home/.agents/skills/")) for k in real["all_written_nonbook"])
            un = real.get("uninstall") or {}
            ok = (real["rc"] == 0 and allowed and any(k.endswith("start.sh") for k in real["root_written"])
                  and un.get("rc") == 0 and not un.get("left_in_root")
                  and above["rc"] != 0 and not above["all_written_nonbook"] and not above["deleted"]
                  and rel["rc"] != 0 and not rel["all_written_nonbook"] and not rel["deleted"])
            d9[lab] = {"verdict": "GREEN" if ok else "RED", "real": real, "above": above, "relative": rel, "only_allowed_roots": allowed}
            lines.append(f"{leg} [{lab}] {'GREEN' if ok else 'RED'} real rc{real['rc']} root={sorted(real['root_written'])} "
                         f"home={sorted(real['home_written'])} only-allowed={allowed} atomic={real['rc'] == 0 or not real['all_written_nonbook']} "
                         f"uninstall rc{un.get('rc')} left-in-root={un.get('left_in_root')} left-elsewhere={[k for k in (un.get('left') or []) if not k.startswith('elsewhere/')]} "
                         f"| above-HOME rc{above['rc']} wrote={len(above['all_written_nonbook'])} | relative rc{rel['rc']} wrote={len(rel['all_written_nonbook'])} "
                         f"| x={real['x'][:1] or above['x'][:1]}")
        R[leg] = d9
    # ---- PLUGIN-7272: claude-plugin bundle on claude, dry-run plan == real write set
    for lab, b in bins.items():
        for kind in ("outside", "default"):
            for bname, bpath in (("hooks", hooks), ("b2", b2)):
                dry = world_run(b, bpath, "claude", "CLAUDE_CONFIG_DIR", "dry", root_kind=kind)
                real = world_run(b, bpath, "claude", "CLAUDE_CONFIG_DIR", "real", root_kind=kind)
                pred = set(map(tuple, dry["predicted"]))
                if kind == "default":
                    pred = {("root", p[1][len(".claude/"):]) if p[0] == "home" and p[1].startswith(".claude/") else p for p in pred}
                act = actual_all(real)
                if kind == "default":
                    act = {("root", p[1][len(".claude/"):]) if p[0] == "home" and p[1].startswith(".claude/") else p for p in act}
                ok = pred == act and (dry["rc"] != 0) == (real["rc"] != 0) and not dry["all_written_nonbook"]
                R.setdefault("PLUGIN-7272", {})[f"{lab}|{kind}|{bname}"] = {"dry": dry, "real": real}
                lines.append(f"PLUGIN-7272 [{lab}] claude {kind}-root {bname} {'GREEN' if ok else 'RED'} dry rc{dry['rc']} real rc{real['rc']} "
                             f"plugins-predicted={sum(1 for p in pred if 'plugins/' in p[1])} plugins-written={sum(1 for p in act if 'plugins/' in p[1])} "
                             f"settings-predicted={any(p[1] == 'settings.json' for p in pred)} settings-written={any(p[1] == 'settings.json' for p in act)} "
                             f"pred-only={sorted(map(list, pred - act))[:4]} actual-only={sorted(map(list, act - pred))[:4]}")
    # ---- PARITY + CONTROLS
    sweep = {}
    for lab, b in bins.items():
        for bname, bpath in (("b2", b2), ("hooks", hooks)):
            for t, var in TARGETS:
                dry = world_run(b, bpath, t, var, "dry")
                real = world_run(b, bpath, t, var, "real")
                pred = set(map(tuple, dry["predicted"] or []))
                act = actual_set(real)
                same_files = pred == act
                same_refusal = (dry["rc"] != 0) == (real["rc"] != 0)
                dry_clean = not dry["all_written_nonbook"]
                atomic = real["rc"] == 0 or not real["all_written_nonbook"]
                sweep[(lab, bname, t)] = {"dry": dry, "real": real, "pred_only": sorted(map(list, pred - act)),
                                          "actual_only": sorted(map(list, act - pred)), "same_files": same_files,
                                          "same_refusal": same_refusal, "dry_wrote_nothing": dry_clean, "atomic": atomic}
    # default-root codex probe (is the MCP refusal's partial write pre-existing?)
    probe = {lab: world_run(b, b2, "codex", "CODEX_HOME", "real", root_kind="default") for lab, b in bins.items()}
    R["codex_default_root_b2"] = probe
    for lab in bins:
        for bname in ("b2", "hooks"):
            for t, _ in TARGETS:
                s = sweep[(lab, bname, t)]
                ok = s["same_refusal"] and (s["same_files"] if s["real"]["rc"] == 0 else True) and s["dry_wrote_nothing"]
                s["verdict"] = "GREEN" if ok else "RED"
                lines.append(f"PARITY [{lab}] {bname}/{t} {s['verdict']} dry rc{s['dry']['rc']} real rc{s['real']['rc']} "
                             f"atomic={s['atomic']} pred-only={s['pred_only']} actual-only={s['actual_only']} "
                             f"x={s['real']['x'][:1]}")
    for lab in bins:
        p = probe[lab]
        lines.append(f"PROBE codex default root (~/.codex), b2 bundle [{lab}] rc{p['rc']} wrote={sorted(p['all_written_nonbook'])} x={p['x'][:1]}")
    for bname in ("b2", "hooks"):
        for t in ("claude", "hermes", "pi", "opencode"):
            a, c = sweep[(cl, bname, t)], sweep[(ml, bname, t)]
            eq = {m: {"rc": a[m]["rc"] == c[m]["rc"], "out": a[m]["out"] == c[m]["out"],
                      "bytes": a[m]["all_written_nonbook"] == c[m]["all_written_nonbook"]} for m in ("dry", "real")}
            ok = all(all(v.values()) for v in eq.values())
            lines.append(f"CONTROL {bname}/{t} {'GREEN' if ok else 'RED'} {cl}=={ml}: {eq}")
    R["sweep"] = {"|".join(k): v for k, v in sweep.items()}
    (out_dir / "reloc_cells.json").write_text(json.dumps(R, indent=1, default=list))
    (out_dir / "reloc_summary.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
