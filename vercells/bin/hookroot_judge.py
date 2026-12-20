#!/usr/bin/env python3
"""Judge hookroot_matrix results. Usage: hookroot_judge.py <control.json> <cand.json> [<cand2.json> ...]"""
import json, re, sys
from pathlib import Path

_B = re.compile(r"/tmp/vercell-bundle-[A-Za-z0-9]+")


def _n(o):
    """Normalize the per-run bundle dir in every captured output string."""
    if isinstance(o, str):
        return _B.sub("<BUNDLE>", o)
    if isinstance(o, dict):
        return {k: _n(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_n(v) for v in o]
    return o


ctl = _n(json.load(open(sys.argv[1])))
EQ_TARGETS = ("claude", "copilot", "hermes", "pi", "opencode")
SCEN = ["unset", "inside", "outside", "symroot", "linkhooks", "escape", "relative", "above"]
EFF = {"unset": "home/.codex/", "inside": "home/codex-custom/", "outside": "elsewhere/codex-root/",
       "symroot": "elsewhere/codex-real/", "linkhooks": "elsewhere/codex-root/", "escape": "elsewhere/codex-root/"}


# Intended deltas between main bb21d378 and later trains, normalized before comparing:
#  #7285 "<name> is not installed" replaces "Invalid package format: <name>";
#  #7287 adds a "[dry-run] Would write N config file(s)" group header;
#  #7268 lists hook files under a relocated root in the dry run (and bumps "Would deploy N").
_KNOWN = [(re.compile(r"\[x\] Invalid package format: (\S+)\."), r"[x] <NOT-INSTALLED \1>."),
          (re.compile(r"\[x\] (\S+) is not installed: no apm.yml dependency or local bundle has that name\."), r"[x] <NOT-INSTALLED \1>.")]


def _out(o):
    lines = []
    for l in o.splitlines():
        if "[dry-run] Would write" in l or "[dry-run] Would deploy" in l:
            continue
        if re.search(r"(^|/)[\w.-]*hooks(/|\.json$)|settings\.json$", l.strip()) and not l.strip().startswith("["):
            continue
        for rx, rep in _KNOWN:
            l = rx.sub(rep, l)
        lines.append(l)
    return "\n".join(lines)


def eq(a, c):
    a = json.loads(json.dumps(a)); c = json.loads(json.dumps(c))
    for r in (a, c):
        for m in ("dry", "real"):
            r[m]["out"] = _out(r[m]["out"])
            if r[m].get("uninstall"):
                r[m]["uninstall"]["out"] = _out(r[m]["uninstall"]["out"])
    diffs = []
    for m in ("dry", "real"):
        for k in ("rc", "out", "writes", "deleted"):
            if a[m][k] != c[m][k]:
                diffs.append(f"{m}.{k}")
        if m == "real" and (a[m].get("uninstall") or {}) != (c[m].get("uninstall") or {}):
            diffs.append("uninstall")
    return diffs


for cf in sys.argv[2:]:
    cand = _n(json.load(open(cf))); L = cand["label"]; R = cand["res"]; C = ctl["res"]
    # (1)+(3) equality with the train
    for t in EQ_TARGETS:
        bad = {s: eq(R[f"{t}|{s}"], C[f"{t}|{s}"]) for s in SCEN}
        bad = {s: d for s, d in bad.items() if d}
        cell = "CELL1" if t in ("claude", "copilot") else "CELL3"
        print(f"{cell} [{L}] {t} == train {ctl['label']}: {'PASS' if not bad else 'FAIL'} {bad if bad else ''}")
    # (2) codex properties
    for s in SCEN:
        r = R[f"codex|{s}"]; d, real = r["dry"], r["real"]
        hookw = {k for k in real["writes"] if not k.startswith("home/.agents/skills/")}
        if s in EFF:
            allowed = (EFF[s],) + (("home/dotfiles/codex-hooks/",) if s == "linkhooks" else ())
            if s == "escape":  # QL F3 ruling: documented write-through (install.md:407)
                un = real.get("uninstall") or {}
                through = [k for k in real["writes"] if k.startswith("escape/")]
                ok = (real["rc"] == 0 and bool(through) and un.get("rc") == 0 and not un.get("left")
                      and un.get("links_kept") and un.get("user_files_kept"))
                note = (f"real rc{real['rc']} written-through={through} uninstall rc{un.get('rc')} left={un.get('left')} "
                        f"links-kept={un.get('links_kept')} x={real['x'][:1]}")
            else:
                under = all(k.startswith(allowed) for k in hookw)
                pred = set(d.get("predicted") or [])
                act = set(real["writes"])
                parity = pred == act
                un = real.get("uninstall") or {}
                ok = (real["rc"] == 0 and under and any(k.endswith("start.sh") for k in hookw) and parity
                      and not d["writes"] and un.get("rc") == 0 and not un.get("left")
                      and un.get("user_files_kept") and un.get("links_kept"))
                note = (f"real rc{real['rc']} hooks-only-under-root={under} hook-files={sorted(hookw)} parity={parity}"
                        f"{'' if parity else ' pred-only=' + str(sorted(pred - act)) + ' actual-only=' + str(sorted(act - pred))}"
                        f" uninstall rc{un.get('rc')} left={un.get('left')} user-files-kept={un.get('user_files_kept')} links-kept={un.get('links_kept')}"
                        f" x={real['x'][:1]}")
        else:  # relative / above: clean refusal like claude/copilot
            cl = [R[f"{t}|{s}"]["real"] for t in ("claude", "copilot")]
            ok = real["rc"] != 0 and not real["writes"] and all(c["rc"] != 0 and not c["writes"] for c in cl)
            note = f"real rc{real['rc']} writes={len(real['writes'])} dry rc{d['rc']} x={real['x'][:1]} | claude/copilot rc={[c['rc'] for c in cl]} writes={[len(c['writes']) for c in cl]}"
        print(f"CELL2 [{L}] codex {s}: {'PASS' if ok else 'FAIL'} {note}")
