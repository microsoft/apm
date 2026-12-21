"""#7585 1e292109 x #7573 9417d72b compose (685bbef5, tree 9e15c7b3) vs main 3b47f627. sshworld (roots /tmp), policy-ON
(project: APM_POLICY_SOURCE; user: config policy-source), prefer-ssh true so printed installs resolve git deps over SSH.
Shapes x scope {user (audited from APM_HOME), project} x CI {1, unset}:
  ref    : acme/tools installed, then a newly declared dep (acme/tools/prompts/hello.prompt.md) -> ref-consistency
  subset : local multi-skill package skills [first] installed, then [first, second] -> skill-subset
  mcp    : installed, then a late stdio MCP server declared -> config-consistency
Every printed remedy is run VERBATIM where audit ran; then audit --ci must be clean. Guard leg: from APM_HOME `apm install`
and `apm install --root <APM_HOME>` from elsewhere refuse with 0 bytes; their remedy run verbatim converges.
Usage: s7585.py <out.json> label=bin ..."""
import hashlib, json, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm

BODY = b"---\ndescription: hello prompt\n---\nSay hello.\n"
REMEDY = re.compile(r"'(apm [^']*)'|\((apm install[^)]*)\)")
SKIP = re.compile(r"(^|/)(\.cache|cache|tmp|git_trace\.log|strace\.log|shims\.jsonl|\.local/state/gh)(/|$)|\.apm/verdicts/[^/]+\.json$|\.apm/verdict\.key$")


WROOT = [None]


def tree(*roots):
    out = {}
    for r in roots:
        for p in sorted(r.rglob("*")):
            rel = str(p.relative_to(WROOT[0]))
            if p.is_file() and not SKIP.search(rel):
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return out


def multi(w):
    root = w.root / "pkgs" / "multi"
    if not root.exists():
        for n in ("first", "second"):
            (root / ".apm" / "skills" / n).mkdir(parents=True)
            (root / ".apm" / "skills" / n / "SKILL.md").write_text(f"---\nname: {n}\ndescription: {n} skill.\n---\n{n}\n")
        (root / "apm.yml").write_text("name: multi\nversion: 1.0.0\n")
    return root


def manifest(name, deps=None, mcp=None):
    y = f"name: {name}\nversion: 1.0.0\ntargets:\n  - copilot\ndependencies:\n  apm:\n"
    y += "".join(f"    - {d}\n" for d in (deps or [])) or ""
    if not deps:
        y = y.replace("  apm:\n", "  apm: []\n")
    if mcp:
        y += "  mcp:\n" + "".join(f"    - name: {m}\n      registry: false\n      transport: stdio\n      command: echo\n" for m in mcp)
    return y


def run(w, b, argv, cwd, env, name, verbatim=None):
    if verbatim:
        r = w.run(b, shlex.split(verbatim)[1:], cwd, env, name)
    else:
        r = w.run(b, argv, cwd, env, name)
    t = w.norm(r["stdout"] + "\n" + r["stderr"], b)
    return r["rc"], t


def shape_cell(w, b, shape, scope, ci):
    name = f"{shape}-{scope}-{'ci' if ci else 'noci'}"
    extra = {"CI": "1", "COLUMNS": "400"} if ci else {"COLUMNS": "400"}
    if scope == "project":
        extra["APM_POLICY_SOURCE"] = w.policy
    env = w.env(name, extra)
    home = sshworld.Path(env["HOME"]); apm_home = home / ".apm"
    proj = w.root / "work" / name; proj.mkdir(parents=True); (proj / ".github").mkdir()
    root = apm_home if scope == "user" else proj
    where = apm_home if scope == "user" else proj
    g = ["-g"] if scope == "user" else []
    rc0, _ = run(w, b, ["config", "set", "prefer-ssh", "true"], proj, env, name + "-pre")
    pol = None
    if scope == "user":
        run(w, b, ["config", "set", "policy-source", w.policy], proj, env, name + "-pol")
        _, st = run(w, b, ["policy", "status", "-g"], proj, env, name + "-pst")
        pol = [l.split("|")[2].strip() for l in st.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")]
    apm_home.mkdir(parents=True, exist_ok=True)
    mp = multi(w)
    first = {"ref": manifest("u", ["acme/tools"]), "subset": manifest("u", [f"path: {mp}\n      skills: [first]"]), "mcp": manifest("u", ["acme/tools"])}[shape]
    second = {"ref": manifest("u", ["acme/tools", "acme/tools/prompts/hello.prompt.md"]),
              "subset": manifest("u", [f"path: {mp}\n      skills: [first, second]"]),
              "mcp": manifest("u", ["acme/tools"], mcp=["late-srv"])}[shape]
    (root / "apm.yml").write_text(first)
    # the seed install runs without CI (a CI install with no lock is fine too, but keep the seed identical across cells)
    env_seed = {k: v for k, v in env.items() if k != "CI"}
    rcs, ts = run(w, b, ["install", *g], proj if scope == "user" else proj, env_seed, name + "-seed")
    (root / "apm.yml").write_text(second)
    rca, ta = run(w, b, ["audit", "--ci"], where, env, name + "-audit")
    lines = [l.strip() for l in ta.splitlines() if l.strip()]
    remedies = list(dict.fromkeys(q or p for q, p in REMEDY.findall(ta)))
    check_lines = [l[:400] for l in lines if re.search(r"\[x\]|mismatch|regenerate|update lockfile|intended selection", l)]
    ran = []
    for cmd in [c for c in remedies if c.startswith("apm install")]:
        rc, t = run(w, b, None, where, env, name + f"-rem{len(ran)}", verbatim=cmd)
        ran.append({"cmd": cmd, "rc": rc, "tail": [l.strip()[:220] for l in t.splitlines() if l.strip().startswith(("[x]", "[!]", "[*]"))][-3:]})
    rcc, tc = run(w, b, ["audit", "--ci"], where, env, name + "-clean")
    before = tree(proj, home)
    rci, _ = run(w, b, ["audit", "--ci"], where, env, name + "-clean2")
    after = tree(proj, home)
    allt = ts + ta + tc
    return {"cell": name, "shape": shape, "scope": scope, "ci": ci, "policy_g": pol, "seed_rc": rcs, "audit_rc": rca, "audit_lines": check_lines[-8:],
            "remedies": remedies, "ran": ran, "clean_audit_rc": rcc, "clean_tail": [l.strip()[:200] for l in tc.splitlines() if "[x]" in l][-3:],
            "I2_audit_noop": sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k)),
            "non_ascii": any(ord(c) > 126 for c in allt), "audit_sig": hashlib.sha256((str(rca) + ta.replace(str(w.root), "<W>")).encode()).hexdigest()[:16],
            "audit_text": ta.replace(str(w.root), "<W>")[-3000:]}


def guard_cells(w, b):
    out = []
    for form in ("fast-from-apm-home", "root-from-elsewhere"):
        name = f"guard-{form}"; env = w.env(name, {"COLUMNS": "400"})
        home = sshworld.Path(env["HOME"]); apm_home = home / ".apm"
        proj = w.root / "work" / name; proj.mkdir(parents=True); (proj / ".github").mkdir()
        run(w, b, ["config", "set", "prefer-ssh", "true"], proj, env, name + "-pre")
        run(w, b, ["config", "set", "policy-source", w.policy], proj, env, name + "-pol")
        apm_home.mkdir(parents=True, exist_ok=True)
        (apm_home / "apm.yml").write_text(manifest("u", ["acme/tools"]))
        run(w, b, ["install", "-g"], proj, env, name + "-seed")
        before = tree(home, proj)
        argv = ["install"] if form == "fast-from-apm-home" else ["install", "--root", str(apm_home)]
        cwd = apm_home if form == "fast-from-apm-home" else proj
        rc, t = run(w, b, argv, cwd, env, name)
        after = tree(home, proj)
        lines = [l.strip() for l in t.splitlines() if l.strip()]
        rem = list(dict.fromkeys(q or p for q, p in REMEDY.findall(t)))
        res = {"cell": name, "argv": "apm " + " ".join(argv).replace(str(w.root), "<W>"), "rc": rc, "changed": sorted(k.replace(str(w.root), "<W>") for k in set(before) | set(after) if before.get(k) != after.get(k)),
               "lines": [l.replace(str(w.root), "<W>")[:400] for l in lines][-8:], "remedies": rem}
        res["ran"] = []
        for cmd in [c for c in rem if c.startswith("apm ")]:
            rc2, t2 = run(w, b, None, cwd, env, name + f"-rem{len(res['ran'])}", verbatim=cmd)
            res["ran"].append({"cmd": cmd.replace(str(w.root), "<W>"), "rc": rc2, "tail": [l.strip().replace(str(w.root), "<W>")[:200] for l in t2.splitlines() if l.strip().startswith(("[x]", "[*]", "[+]"))][-2:]})
        out.append(res)
    return out


if __name__ == "__main__":
    res = {}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7585"); WROOT[0] = w.root
        sshworld._Proxy.overrides = [("raw.githubusercontent.com", "/acme/tools/", 200, BODY)]
        try:
            rows = [shape_cell(w, b, sh, sc, ci) for sh in ("ref", "subset", "mcp") for sc in ("user", "project") for ci in (True, False)]
            res[lab] = {"cells": rows, "guard": guard_cells(w, b)}
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1)
    labs = list(res)
    for i, c in enumerate(res[labs[0]]["cells"]):
        print("#####", c["cell"])
        for lab in labs:
            x = res[lab]["cells"][i]
            print(f"  {lab:5} seed={x['seed_rc']} audit={x['audit_rc']} remedies={x['remedies']} ran={[(r['cmd'], r['rc']) for r in x['ran']]} clean={x['clean_audit_rc']} I2={x['I2_audit_noop'] or 'noop'} ascii={not x['non_ascii']} pol={x['policy_g']} sig={x['audit_sig']}")
            for l in x["audit_lines"][-3:]: print("        |", l[:300])
            if x["clean_audit_rc"]: print("        clean-fail:", x["clean_tail"])
    for i, g in enumerate(res[labs[0]]["guard"]):
        print("#####", g["cell"])
        for lab in labs:
            x = res[lab]["guard"][i]
            print(f"  {lab:5} {x['argv']} rc={x['rc']} changed={x['changed']} remedies={x['remedies']} ran={[(r['cmd'], r['rc']) for r in x['ran']]}")
            for l in x["lines"]: print("        |", l[:300])
