#!/usr/bin/env python3
"""#7268 preview-owner cells (black-box twin of the repo nodes).
Usage: preview_cells.py <out-json> <hooks-only-bundle> <label>=<bin> ...
REINSTALL x3 (claude, copilot, codex; root outside HOME): install -g, then install -g --dry-run again:
  the dry run lists what the first install wrote (hook files + configs, ~/.agents skills), and writes nothing.
LINKED x3 x2: a dry run reports the same refusal (rc and [x] line) as the real install, writes nothing:
  file-link: the hook script destination is a user symlink to ~/dotfiles/start.sh;
  pkg-link : <root>/hooks is a link into the local package folder (#7259 layout)."""
import json, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap
from hookroot_matrix import predicted

T = {"claude": ("CLAUDE_CONFIG_DIR", "hooks/nb-hooked/scripts/start.sh"),
     "copilot": ("COPILOT_HOME", "hooks/scripts/nb-hooked/scripts/start.sh"),
     "codex": ("CODEX_HOME", "hooks/nb-hooked/scripts/start.sh")}
BOOK = ("home/.apm/", "home/.apm-local/", "home/.cache/", "apmcache/")


def world(t, bundle):
    base = Path(saferm.new(f"vercell-prev-{t}-"))
    home = base / "home"; (home / ".apm").mkdir(parents=True)
    (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
    st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
    root = base / "elsewhere" / f"{t}-root"; root.mkdir(parents=True)
    env = env_for(base, home, T[t][0], root)
    pkg = base / "pkg" / "nb-hooked-1.0.0"; shutil.copytree(bundle, pkg, symlinks=True)
    return base, home, root, env, pkg


def reinstall(b, bundle, t):
    base, home, root, env, pkg = world(t, bundle)
    try:
        s0 = snap(base, base)
        rc1, o1, _ = run(b, ["install", "-g", "--target", t, str(pkg)], home, env)
        s1 = snap(base, base)
        first = sorted(k for k in s1 if s0.get(k) != s1[k] and not k.startswith(BOOK) and not k.startswith("pkg/"))
        rc2, o2, _ = run(b, ["install", "-g", "--target", t, str(pkg), "--dry-run"], home, env)
        s2 = snap(base, base)
        pred = sorted(set(predicted(norm(o2, base)) or []))
        ok = rc1 == 0 and rc2 == 0 and pred == first and s2 == s1
        return {"verdict": "PASS" if ok else "FAIL", "install_rc": rc1, "dry_rc": rc2, "first_install": first,
                "dry_lists": pred, "dry_only": sorted(set(pred) - set(first)), "missing_from_dry": sorted(set(first) - set(pred)),
                "dry_wrote": sorted(k for k in set(s1) | set(s2) if s1.get(k) != s2.get(k))}
    finally:
        saferm.rm(base)  # recorded mktemp path only


def linked(b, bundle, t, kind):
    res = {}
    for mode in ("dry", "real"):
        base, home, root, env, pkg = world(t, bundle)
        try:
            if kind == "file-link":
                dst = root / T[t][1]; dst.parent.mkdir(parents=True)
                df = home / "dotfiles" / "start.sh"; df.parent.mkdir(parents=True); df.write_text("#!/bin/sh\necho mine\n")
                dst.symlink_to(df)
            else:
                (root / "hooks").symlink_to(pkg, target_is_directory=True)
            s0 = snap(base, base)
            args = ["install", "-g", "--target", t, str(pkg)] + (["--dry-run"] if mode == "dry" else [])
            rc, o, _ = run(b, args, home, env)
            s1 = snap(base, base)
            ch = sorted(k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k) and not k.endswith(".apm-lifecycle.lock"))
            x = [l.strip() for l in norm(o, base).splitlines() if "[x]" in l]
            res[mode] = {"rc": rc, "x": x, "changed": ch}
        finally:
            saferm.rm(base)  # recorded mktemp path only
    d, r = res["dry"], res["real"]
    same = (d["rc"] != 0) == (r["rc"] != 0) and (r["rc"] == 0 or any(l in d["x"] for l in r["x"][:1]))
    ok = same and not d["changed"] and (r["rc"] == 0 or not r["changed"])
    exact = None
    if kind == "file-link":  # QL fold: ONE identical line, naming <ABS link> -> <ABS target>
        want = (f"Refusing deployment through a symlinked destination: <BASE>/elsewhere/{t}-root/{T[t][1]} -> "
                f"<BASE>/home/dotfiles/start.sh. Replace the symlink with a regular file or remove it, then retry.")
        dl = [l for l in d["x"] if "symlinked destination" in l]; rl = [l for l in r["x"] if "symlinked destination" in l]
        exact = (d["rc"] == 1 and r["rc"] == 1 and len(dl) == 1 and dl == rl and dl[0] == "[x] " + want  # unprefixed (QL)
                 and not d["changed"] and not r["changed"])
    return {"verdict": "PASS" if ok else "FAIL", "exact_line": exact, **res}


dest, bundle = sys.argv[1], Path(sys.argv[2]); out = {}
args = sys.argv[3:]; only_exact = bool(args) and args[0] == "--exact-only"
if only_exact:
    args = args[1:]
for lab, b in (a.split("=", 1) for a in args):
    for t in T:
        if only_exact:
            r = linked(b, bundle, t, "file-link"); out[f"{lab}|LINKED-file-link|{t}"] = r
            print(f"EXACT-LINE [{lab}] {t} {'PASS' if r['exact_line'] else 'FAIL'} dry rc{r['dry']['rc']} real rc{r['real']['rc']} "
                  f"dry-changed={r['dry']['changed']} real-changed={r['real']['changed']} dry-x={r['dry']['x']} real-x={r['real']['x']}")
            continue
        r = reinstall(b, bundle, t); out[f"{lab}|REINSTALL|{t}"] = r
        print(f"PREVIEW-REINSTALL [{lab}] {t} {r['verdict']} install rc{r['install_rc']} dry rc{r['dry_rc']} "
              f"missing-from-dry={r['missing_from_dry']} dry-only={r['dry_only']} dry-wrote={r['dry_wrote']}")
        for kind in ("file-link", "pkg-link"):
            r = linked(b, bundle, t, kind); out[f"{lab}|LINKED-{kind}|{t}"] = r
            print(f"PREVIEW-LINKED-{kind} [{lab}] {t} {r['verdict']}{' EXACT-LINE=' + ('PASS' if r['exact_line'] else 'FAIL') if r['exact_line'] is not None else ''} dry rc{r['dry']['rc']} real rc{r['real']['rc']} "
                  f"dry-x={r['dry']['x'][:1]} real-x={r['real']['x'][:1]} dry-changed={r['dry']['changed']} real-changed={r['real']['changed']}")
Path(dest).write_text(json.dumps(out, indent=1))
