#!/usr/bin/env python3
"""QL oracle for #7294 dry runs: a refusing install's --dry-run exits rc 0 and prints exactly ONE
"[!] Would fail: <cause>" whose cause equals the real run's [x] text; tree unchanged apart from bookkeeping.
Usage: wouldfail.py <bundle> <label>=<bin> ..."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap

LEGS = [("codex", "user"), ("antigravity", "user"), ("opencode", "project"), ("agent-skills", "project"), ("agent-skills", "user"),
        ("grok-bot", "project"), ("grok-bot", "user"), ("grok-build", "project"), ("grok-build", "user")]


def go(b, bundle, t, scope, dry):
    base = Path(saferm.new("vercell-wf-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, None, None)
        if scope == "user":
            (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n"); cwd = home
            if t == "codex":
                (home / ".codex").mkdir()
            args = ["install", "-g", "--target", t, bundle]
        else:
            cwd = base / "proj"; cwd.mkdir(); (cwd / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{t}]\n")
            args = ["install", "--target", t, bundle]
        s0 = snap(base, base)
        rc, o, _ = run(b, args + (["--dry-run"] if dry else []), cwd, env)
        s1 = snap(base, base)
        ch = [k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k) and ".apm-lifecycle.lock" not in k]
        return rc, norm(o, base), ch
    finally:
        saferm.rm(base)


import os
bundle = sys.argv[1]
if os.environ.get("WF_LEGS"):
    LEGS = [tuple(x.split("/")) for x in os.environ["WF_LEGS"].split(",")]
for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
    for t, scope in LEGS:
        drc, do, dch = go(b, bundle, t, scope, True)
        rrc, ro, _ = go(b, bundle, t, scope, False)
        wf = [l.strip() for l in do.splitlines() if l.strip().startswith("[!] Would fail:")]
        rx = [l.strip() for l in ro.splitlines() if l.strip().startswith("[x]")]
        cause_r = rx[0][len("[x] "):].strip() if rx else ""
        cause_r2 = cause_r[len("Error installing dependencies: "):] if cause_r.startswith("Error installing dependencies: ") else cause_r
        cause_d = wf[0][len("[!] Would fail:"):].strip() if wf else ""
        match = bool(wf) and cause_d in (cause_r, cause_r2)
        ok = drc == 0 and len(wf) == 1 and match and not dch and rrc != 0
        print(f"WOULD-FAIL [{lab}] {t} {scope} {'PASS' if ok else 'FAIL'} dry rc{drc} would-fail-lines={len(wf)} cause-match={match} dry-changed={dch[:3]} real rc{rrc}")
        print(f"     dry : {wf if wf else '<no [!] Would fail line>'}")
        print(f"     real: {rx[:2]}")
