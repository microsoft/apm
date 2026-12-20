#!/usr/bin/env python3
"""Second `apm uninstall -g nb-hooked` after the bundle is already uninstalled.
Usage: second_uninstall.py <hooks-only-bundle> <label>=<bin> ...
Worlds: plain (default ~/.copilot, no links) and linked (~/.copilot/hooks -> ~/dotfiles/copilot-hooks).
Uninstall is repeated until one succeeds (max 2), then run once more: that call is reported.
U-GONE PASS (#7279): the repeat prints a line saying nb-hooked is not installed, no
"Invalid package format", and changes nothing. Its rc is reported, to be checked against
the exit contract the PR documents (none is documented on main bb21d378)."""
import shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap
bundle = sys.argv[1]
for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
    for kind in ("plain", "linked"):
        base = Path(saferm.new(f"vercell-2nd-{kind}-"))
        try:
            home = base / "home"; (home / ".apm").mkdir(parents=True)
            (home / ".apm" / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [copilot]\n")
            (home / ".copilot").mkdir()
            if kind == "linked":
                t = home / "dotfiles" / "copilot-hooks"; t.mkdir(parents=True); (home / ".copilot" / "hooks").symlink_to(t)
            env = env_for(base, home, None, None); env.pop("COPILOT_HOME", None)
            rc0, _, _ = run(b, ["install", "-g", "--target", "copilot", bundle], home, env)
            seq = []
            for _ in range(2):
                rc, o, _ = run(b, ["uninstall", "-g", "nb-hooked"], home, env); seq.append(rc)
                if rc == 0:
                    break
            s1 = snap(home, base)
            rc, o, _ = run(b, ["uninstall", "-g", "nb-hooked"], home, env)
            s2 = snap(home, base)
            x = [norm(l.strip(), base) for l in o.splitlines() if l.strip().startswith("[")]
            named = [l for l in o.splitlines() if "not installed" in l.lower() and "nb-hooked" in l]
            ok = (0 in seq) and not any("Invalid package format" in l for l in o.splitlines()) and bool(named) and s1 == s2
            print(f"U-GONE [{lab}] {kind} {'GREEN' if ok else 'RED'}: install rc{rc0}, uninstall rcs {seq}, REPEAT uninstall rc{rc} "
                  f"state-changed={s1 != s2} not-installed-line={bool(named)} msgs={x[:3]}")
        finally:
            saferm.rm(base)  # recorded mktemp path only
