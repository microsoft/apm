"""#7573 9417d72b red-first (QL 21:12): RESTORED (head) vs MUTANT (fast_entry.py hunk reverted). Policy-ON (config policy-source).
Seed: `apm install -g` of a local package (lock in APM_HOME). Then from APM_HOME: `apm install` twice (the repeat is the fast
path, lock present). APM_HOME snapshot before/after each run; rc + full output. Then the printed remedy run verbatim.
World in /tmp (not a git tree), owner-marked. Usage: s7573m.py <out.json> label=bin ..."""
import hashlib, json, os, re, shlex, subprocess, sys, tempfile
sys.path.insert(0, "/opt/ver")
import safe_rm

POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
REMEDY = re.compile(r"'(apm [^']*)'")


def snap(root, base):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(base))
            if re.search(r"\.apm/verdicts/[^/]+\.json$|\.apm/verdict\.key$", rel):
                continue
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
        elif p.is_dir():
            out[str(p.relative_to(base)) + "/"] = "d"
    return out


def one(lab, b):
    w = tempfile.mkdtemp(prefix=f"ver-m7573-{lab}-", dir="/tmp"); open(os.path.join(w, safe_rm.MARK), "w").write(safe_rm.OWNER_ID + "\n")
    from pathlib import Path
    W = Path(w)
    try:
        home = W / "home"; ah = home / ".apm"; ah.mkdir(parents=True); other = W / "elsewhere"; other.mkdir()
        pk = W / "pkgs" / "lp"; (pk / ".apm" / "skills" / "lp-skill").mkdir(parents=True)
        (pk / "apm.yml").write_text("name: lp\nversion: 1.0.0\n")
        (pk / ".apm" / "skills" / "lp-skill" / "SKILL.md").write_text("---\nname: lp-skill\ndescription: lp\n---\nlp\n")
        (W / "pol.yml").write_text(POLICY)
        env = {"HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "COLUMNS": "400",
               "XDG_CONFIG_HOME": str(home / ".config"), "XDG_CACHE_HOME": str(W / "xc"), "GIT_CONFIG_NOSYSTEM": "1"}
        if os.environ.get("VER_FAST"):
            env["APM_INSTALL_FAST_PATH"] = "1"
        def run(argv, cwd):
            r = subprocess.run([b, *argv], cwd=cwd, env=env, capture_output=True, text=True, timeout=180)
            t = (r.stdout + r.stderr).replace(w, "<W>")
            return r.returncode, t
        steps = []
        for argv, cwd in ((["config", "set", "policy-source", str(W / "pol.yml")], other), (["policy", "status", "-g"], other),
                          (["install", "-g", str(pk)], other)):
            rc, t = run(argv, cwd); steps.append({"argv": "apm " + " ".join(argv).replace(w, "<W>"), "cwd": str(cwd).replace(w, "<W>"), "rc": rc,
                                                  "tail": [l.strip() for l in t.splitlines() if l.strip()][-3:]})
        pre = os.environ.get("VER_PRESEED_BIN")
        if pre:  # an older binary already ran the wrong-scope `apm install` in APM_HOME (project state there)
            r = subprocess.run([pre, "install"], cwd=ah, env=env, capture_output=True, text=True, timeout=180)
            steps.append({"argv": "apm install  (PRESEED by " + pre.split("/")[3] + ", from APM_HOME)", "rc": r.returncode,
                          "tail": [l.strip().replace(w, "<W>") for l in (r.stdout + r.stderr).splitlines() if l.strip()][-2:]})
        for i in (1, 2):
            s0 = snap(home, W); rc, t = run(["install"], ah); s1 = snap(home, W)
            steps.append({"argv": "apm install", "cwd": "<W>/home/.apm (APM_HOME)", "n": i, "rc": rc,
                          "changed": sorted(k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k)),
                          "out": [l.rstrip() for l in t.splitlines() if l.strip()][-12:], "remedies": REMEDY.findall(t)})
        last = steps[-1]
        for cmd in last["remedies"]:
            if cmd.startswith("apm install"):
                s0 = snap(home, W); rc, t = run(shlex.split(cmd)[1:], ah); s1 = snap(home, W)
                steps.append({"argv": cmd + "  (verbatim, from APM_HOME)", "rc": rc, "changed": sorted(k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k)),
                              "tail": [l.strip() for l in t.splitlines() if l.strip()][-3:]})
        return steps
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, w)


res = {s.split("=", 1)[0]: one(*s.split("=", 1)) for s in sys.argv[2:]}
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, steps in res.items():
    print("=====", lab)
    for st in steps:
        print(f"  rc={st['rc']} {st['argv']}" + (f"  [run {st['n']}]" if 'n' in st else "") + (f" changed={st['changed']}" if 'changed' in st else ""))
        for l in st.get("out", st.get("tail", []))[-8:]: print("      |", l[:300])
