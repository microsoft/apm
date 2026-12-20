#!/usr/bin/env python3
"""INT #7156 repro: bare-filename context links in installed agents and compiled output.
Usage: a7156.py <out-json> <label>=<bin> ...
World: local packages proj -> team -> bu. bu ships .apm/context/{bu-architecture,arch}.context.md;
team ships team-conventions.context.md, an agent and an instruction linking
[BU Architecture](bu-architecture.context.md); proj has its own instruction linking [arch](arch.context.md).
CONTROL world: a second package bu2 (a direct dep of proj) also ships arch.context.md.
Per target: apm install --target t, then apm compile --target t. For every written file (outside
apm_modules/ and .apm/) that holds one of the links, report the link target and whether it exists
relative to that file. Warnings are captured verbatim."""
import json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm

TARGETS = ("opencode", "claude", "copilot", "codex")
LINK = re.compile(r"\[(BU Architecture|arch|team context)\]\(([^)]+)\)")
INSTR = '---\napplyTo: "**"\ndescription: {d}\n---\n{body}\n'


def w(p, s):
    p.parent.mkdir(parents=True, exist_ok=True); p.write_text(s)


def build(base, control):
    pk = base / "pkgs"
    w(pk / "bu/apm.yml", "name: bu\nversion: 1.0.0\n")
    w(pk / "bu/.apm/context/bu-architecture.context.md", "# BU architecture\n")
    w(pk / "bu/.apm/context/arch.context.md", "# arch (bu)\n")
    if control:
        w(pk / "bu2/apm.yml", "name: bu2\nversion: 1.0.0\n")
        w(pk / "bu2/.apm/context/arch.context.md", "# arch (bu2)\n")
    w(pk / "team/apm.yml", "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../bu\n")
    w(pk / "team/.apm/context/team-conventions.context.md", "# team conventions\n")
    w(pk / "team/.apm/agents/team-agent.agent.md", "---\nname: team-agent\ndescription: team agent\n---\n"
      "[team context](../context/team-conventions.context.md)\n[BU Architecture](bu-architecture.context.md)\n")
    w(pk / "team/.apm/instructions/team.instructions.md", INSTR.format(d="team", body="See [BU Architecture](bu-architecture.context.md)."))
    proj = base / "proj"
    deps = ["../pkgs/team"] + (["../pkgs/bu2"] if control else [])
    return proj, deps


def scan(proj):
    out = []
    for p in sorted(proj.rglob("*")):
        rel = p.relative_to(proj).as_posix()
        if not p.is_file() or rel.startswith(("apm_modules/", ".apm/")) or rel.endswith((".yml", ".yaml")):
            continue
        txt = p.read_text(errors="ignore")
        for m in LINK.finditer(txt):
            tgt = m.group(2)
            out.append({"file": rel, "text": m.group(1), "link": tgt, "exists": (p.parent / tgt).resolve().exists()})
    return out


def one(b, t, control):
    base = Path(saferm.new(f"vercell-7156-{t}-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        env = env_for(base, home, None, None)
        proj, deps = build(base, control)
        w(proj / "apm.yml", f"name: proj\nversion: 1.0.0\ntargets: [{t}]\ndependencies:\n  apm:\n" + "".join(f"    - {d}\n" for d in deps))
        w(proj / ".apm/instructions/proj.instructions.md", INSTR.format(d="proj", body="Read [arch](arch.context.md)."))
        rc1, o1, _ = run(b, ["install", "--target", t], proj, env)
        after_install = scan(proj)
        rc2, o2, _ = run(b, ["compile", "--target", t], proj, env)
        after_compile = [x for x in scan(proj) if x not in after_install]
        warn = lambda o: [l.strip() for l in norm(o, base).splitlines() if l.strip().startswith(("[!]", "[x]")) or "not found" in l.lower()]
        return {"install_rc": rc1, "install_warn": warn(o1), "installed_links": after_install,
                "compile_rc": rc2, "compile_warn": warn(o2), "compiled_links": after_compile}
    finally:
        saferm.rm(base)


def main():
    dest = sys.argv[1]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[2:]):
        for control in (False, True):
            for t in TARGETS:
                k = f"{lab}|{'CONTROL-2pkgs' if control else 'ONE-pkg'}|{t}"; r = one(b, t, control); res[k] = r
                print(f"== {k}: install rc{r['install_rc']} compile rc{r['compile_rc']}", flush=True)
                for x in r["installed_links"]:
                    print(f"   INSTALLED {x['file']}: [{x['text']}]({x['link']}) exists={x['exists']}")
                for x in r["compiled_links"]:
                    print(f"   COMPILED  {x['file']}: [{x['text']}]({x['link']}) exists={x['exists']}")
                for l in r["install_warn"]:
                    print(f"   install-warn: {l}")
                for l in r["compile_warn"]:
                    print(f"   compile-warn: {l}")
    Path(dest).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
