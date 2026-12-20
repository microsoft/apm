#!/usr/bin/env python3
"""Relocatable hook-root matrix (#7268 resolved / #7251 cells), black-box.

Usage: hookroot_matrix.py <out-json> <hooks-only-bundle> <label>=<bin>
Per target (claude, copilot, codex, hermes, pi, opencode) x scenario:
  unset     variable unset, default ~/.<dir> exists
  inside    variable = HOME/<t>-custom (absolute, under HOME)
  outside   variable = <base>/elsewhere/<t>-root (absolute, outside HOME)
  symroot   variable = HOME/<t>-link, a symlink to <base>/elsewhere/<t>-real
  linkhooks outside root whose hooks/ is a symlink to HOME/dotfiles/<t>-hooks
  escape    outside root whose hooks/ is a symlink to <base>/escape (outside HOME and root)
  relative  variable = "<t>-profile"
  above     variable = <base> (above HOME)
Each scenario: a dry world and a real world (install -g, then uninstall -g nb-hooked).
A user file sits in the effective root; links and their targets are checked after uninstall.
"""
import json, os, re, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap

TARGETS = {"claude": ("CLAUDE_CONFIG_DIR", ".claude", ""), "copilot": ("COPILOT_HOME", ".copilot", ""),
           "codex": ("CODEX_HOME", ".codex", ""), "hermes": ("HERMES_HOME", ".hermes", ""),
           "pi": ("PI_CODING_AGENT_DIR", ".pi/agent", ""), "opencode": ("XDG_CONFIG_HOME", ".config/opencode", "opencode")}
SCEN = ["unset", "inside", "outside", "symroot", "linkhooks", "escape", "relative", "above"]
BOOK = ("home/.apm/", "home/.apm-local/", "home/.cache/", "apmcache/")


def setup(base, t, scen):
    var, ddir, sub = TARGETS[t]
    home = base / "home"; (home / ".apm").mkdir(parents=True)
    (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
    st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
    env = env_for(base, home, None, None)
    for v, _, _ in TARGETS.values():
        env.pop(v, None)
    alias = {}  # base-relative link path -> base-relative target path
    eff = None
    val = None
    if scen == "unset":
        eff = home / ddir
    elif scen == "inside":
        val = home / f"{t}-custom"
    elif scen in ("outside", "linkhooks", "escape"):
        val = base / "elsewhere" / f"{t}-root"
    elif scen == "symroot":
        real = base / "elsewhere" / f"{t}-real"; real.mkdir(parents=True)
        val = home / f"{t}-link"; val.symlink_to(real)
        alias[f"home/{t}-link"] = f"elsewhere/{t}-real"
    elif scen == "relative":
        env[var] = f"{t}-profile"
    elif scen == "above":
        env[var] = str(base)
    if val is not None:
        env[var] = str(val)
        eff = Path(val) / sub if sub else Path(val)
    if eff is not None:
        eff.mkdir(parents=True, exist_ok=True)
        (eff / "user-own.txt").write_text("mine\n")
        if scen in ("linkhooks", "escape"):
            tgt = (home / "dotfiles" / f"{t}-hooks") if scen == "linkhooks" else (base / "escape")
            tgt.mkdir(parents=True)
            (tgt / "user-own-hooks.txt").write_text("mine\n")
            (eff / "hooks").symlink_to(tgt)
            alias[str((eff / "hooks").relative_to(base))] = str(tgt.relative_to(base))
    return home, env, eff, alias


def rel_writes(b0, b1):
    return {k: v for k, v in b1.items() if b0.get(k) != v and not k.startswith(BOOK)}


def predicted(out):
    lines = out.splitlines()
    heads = [n for n, l in enumerate(lines) if "[dry-run] Would deploy" in l or "[dry-run] Would write" in l]
    if not heads:
        return None
    res = []
    for i in heads:
        for l in lines[i + 1:]:
            l = l.strip()
            if not l or l.startswith("["):
                break
            res.append(l[len("<BASE>/"):] if l.startswith("<BASE>/") else "home/" + l)
    return res


def unalias(p, alias):
    for a, tg in sorted(alias.items(), key=lambda x: -len(x[0])):
        if p == a or p.startswith(a + "/"):
            return tg + p[len(a):]
    return p


def one(b, bundle, t, scen):
    out = {}
    for mode in ("dry", "real"):
        base = Path(saferm.new(f"vercell-hr-{t}-{scen}-{mode}-"))
        try:
            home, env, eff, alias = setup(base, t, scen)
            b0 = snap(base, base)
            args = ["install", "-g", "--target", t, bundle] + (["--dry-run"] if mode == "dry" else [])
            rc, o, _ = run(b, args, home, env)
            b1 = snap(base, base)
            w = rel_writes(b0, b1)
            rec = {"rc": rc, "out": norm(o, base), "writes": w, "deleted": sorted(k for k in b0 if k not in b1),
                   "x": [norm(l.strip(), base) for l in o.splitlines() if "[x]" in l]}
            if mode == "dry":
                p = predicted(rec["out"])
                rec["predicted"] = None if p is None else sorted(unalias(x, alias) for x in p)
            if mode == "real" and rc == 0:
                rc2, o2, _ = run(b, ["uninstall", "-g", "nb-hooked"], home, env)
                b2 = snap(base, base)
                links_ok = all((base / a).is_symlink() for a in alias)
                rec["uninstall"] = {"rc": rc2, "out": norm(o2, base),
                                    "left": sorted(k for k in w if k in b2 and not k.startswith("home/.agents/skills/")),
                                    "user_files_kept": all(k in b2 for k in b0 if k.endswith(("user-own.txt", "user-own-hooks.txt"))),
                                    "links_kept": links_ok}
            out[mode] = rec
        finally:
            saferm.rm(base)  # recorded mktemp path only
    return out


def main():
    dest, bundle, lb = sys.argv[1], sys.argv[2], sys.argv[3]
    lab, b = lb.split("=", 1)
    res = {f"{t}|{s}": one(b, bundle, t, s) for t in TARGETS for s in SCEN}
    Path(dest).write_text(json.dumps({"label": lab, "res": res}, indent=1))
    print(f"{lab}: {len(res)} cells -> {dest}")


if __name__ == "__main__":
    main()
