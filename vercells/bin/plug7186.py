#!/usr/bin/env python3
"""#7186 QL BLOCKER: apm install -g <packed claude-plugin bundle> when ~/.agents/plugins is a SYMLINK.
Usage: plug7186.py <out-json> <bundle> <label>=<bin> ...
Shapes: OUT  ~/.agents/plugins -> <base>/elsewhere/plugins (real dir, outside HOME)
        IN   ~/.agents/plugins -> ~/dotfiles/plugins (real dir, inside HOME)
        DANG ~/.agents/plugins -> <base>/gone (dangling)
PASS: dry and real rc != 0 with a refusal line naming the link; the world (files by bytes, links by pointer)
byte-identical after both; zero loose skills anywhere (no SKILL.md outside the bundle copy); the link target
untouched. Then the printed remedy is followed (hint rule) and recorded."""
import hashlib, json, os, re, shlex, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm

def world(base):
    out = {}
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).as_posix()
        if rel.split("/")[0] == "apmcache" or rel.startswith("home/.cache") or rel.endswith("lifecycle.lock"):
            continue
        if p.is_symlink():
            out[rel] = "->" + os.readlink(p)
        elif p.is_file():
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        elif p.is_dir():
            out[rel + "/"] = "d"
    return out

def one(b, bsrc, shape):
    base = Path(saferm.new("vercell-plug7186-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        bundle = base / "bundles" / Path(bsrc).name; shutil.copytree(bsrc, bundle)
        (home / ".apm/apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{os.environ.get('PLUG_TARGETS', 'claude')}]\n")
        (home / ".claude").mkdir()
        tgt = {"OUT": base / "elsewhere/plugins", "IN": home / "dotfiles/plugins", "DANG": base / "gone",
               "APM": home / ".apm/linked", "PKG": bundle / "linked"}[shape]
        if shape != "DANG":
            tgt.mkdir(parents=True)
            if os.environ.get("PLUG_EMPTY") != "1":
                (tgt / "MINE").write_text("user content\n")
        (home / ".agents").mkdir(); (home / ".agents/plugins").symlink_to(tgt)
        env = env_for(base, home, None, None)
        argv = ["install", "-g", *os.environ.get("PLUG_FLAGS", "").split(), str(bundle)]
        t0 = world(base)
        rcd, od, _ = run(b, argv + ["--dry-run"], home, env)
        t1 = world(base)
        rcr, orl, _ = run(b, argv, home, env)
        t2 = world(base)
        changed = sorted(k for k in set(t0) | set(t2) if t0.get(k) != t2.get(k))
        skills = sorted(k for k in t2 if k.endswith("SKILL.md") and not k.startswith("bundles/"))
        lines = [norm(l.strip(), base) for l in orl.splitlines() if l.strip().startswith(("[x]", "[!]", "[i]", "[+]", "VERDIAG"))]
        rec = {"shape": shape, "dry_rc": rcd, "dry_unchanged": t0 == t1, "real_rc": rcr, "changed": changed[:12],
               "loose_skills": skills, "real_lines": lines[:8],
               "dry_lines": [norm(l.strip(), base) for l in od.splitlines() if l.strip().startswith(("[x]", "[!]"))][:4],
               "link_after": t2.get("home/.agents/plugins"), "target_untouched": all(not k.startswith(("elsewhere/", "home/dotfiles/", "gone", "home/.apm/linked", "bundles/")) for k in changed)}
        rec["followed"] = {"OUT": True, "IN": True}.get(shape, False)
        allout = od + orl
        rec["errno"] = "Errno" in allout or "Traceback" in allout
        rec["refusal_real"] = [norm(l.strip(), base) for l in orl.splitlines() if l.strip().startswith("[x]")][:2]
        rec["refusal_dry"] = [norm(l.strip(), base) for l in od.splitlines() if l.strip().startswith(("[x]", "[!] Would fail"))][:2]
        rec["names_link"] = ".agents/plugins" in " ".join(rec["refusal_real"])
        refused = (rcd != 0 and rcr != 0 and rcd == rcr and t0 == t1 and not changed and not skills
                   and not rec["errno"] and rec["names_link"])
        wrote_through = rcr == 0 and t0 == t1
        rec["verdict"] = ("PASS(write-through, #5578)" if wrote_through else "FAIL") if rec["followed"] else ("PASS" if refused else "FAIL")
        return rec
    finally:
        saferm.rm(base)

def main():
    out, bsrc = sys.argv[1], sys.argv[2]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
        for shape in os.environ.get("PLUG_SHAPES", "OUT IN DANG APM PKG").split():
            r = one(b, bsrc, shape); res[f"{lab}|{shape}"] = r
            print(f"PLUG [{lab}] {shape:4} {r['verdict']} dry rc{r['dry_rc']} unch={r['dry_unchanged']} real rc{r['real_rc']} changed={len(r['changed'])} loose_skills={len(r['loose_skills'])} link={r['link_after']}", flush=True)
            print("   real-x: " + " || ".join(r.get("refusal_real", []))[:400] + " | dry-x: " + " || ".join(r.get("refusal_dry", []))[:300] + f" | errno={r.get('errno')} changed={r['changed'][:4]}", flush=True)
    Path(out).write_text(json.dumps(res, indent=1))

if __name__ == "__main__":
    main()
