#!/usr/bin/env python3
"""#7384 black-box. A THREE-LEVEL nested package (apm-fixture-org/demo-catalog -> plugins/sub -> plugins/sub/deep, plus a
hook) served from a local git repo via insteadOf. The lock is WRITTEN BY v1.0.0 (untouched), then on each build:
`apm install --frozen --parallel-downloads 0` (rc, snapshot), `apm audit --ci`, `apm approve <pkg>` if hinted.
T1 arms: after the v1.0.0 install, add a SYMLINK (or a FIFO) inside apm_modules/<pkg>/plugins/sub; frozen must refuse.
Usage: bb7384.py <out-dir> <v1-apm> <label>=<apm> ..."""
import json, os, re, shlex, subprocess, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
import yaml
OWNER, NAME = "apm-fixture-org", "demo-catalog"
def skill(n): return f"---\nname: {n}\ndescription: fixture {n}\n---\n# {n}\n"
HOOK = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo nested-catalog"}]}]}}
def w_(p, data): p.parent.mkdir(parents=True, exist_ok=True); p.write_text(data)
def snap_all(b): return {k: v for k, v in L.snap(b, True).items() if not k.startswith(("tmp", "apmcache", "xdgcache")) and "lifecycle.lock" not in k}
def cell(v1, label, binary, arm, od):
    w = L.W(v1, 0o022); b = w.base; rec = {"build": label, "arm": arm, "steps": []}; log = []
    try:
        e = dict(w.env, GIT_AUTHOR_DATE="2000-01-01T00:00:00+00:00", GIT_COMMITTER_DATE="2000-01-01T00:00:00+00:00")
        src = b / "src" / NAME
        w_(src / "plugins/sub/.claude-plugin/plugin.json", json.dumps({"name": "sub", "version": "1.0.0", "description": "Nested plugin"}))
        w_(src / "plugins/sub/skills/sub-skill/SKILL.md", skill("sub-skill"))
        w_(src / ".apm/hooks/pretool.json", json.dumps(HOOK))
        w_(src / "plugins/sub/apm.yml", yaml.safe_dump({"name": "sub", "version": "1.0.0", "dependencies": {"apm": [{"path": "./deep"}]}}))
        w_(src / "plugins/sub/deep/.claude-plugin/plugin.json", json.dumps({"name": "deep", "version": "1.0.0", "description": "Deeper plugin"}))
        w_(src / "plugins/sub/deep/skills/deep-skill/SKILL.md", skill("deep-skill"))
        w_(src / "apm.yml", yaml.safe_dump({"name": NAME, "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/sub"}]}}))
        for c in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"], ["git", "-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", "seed"]):
            subprocess.run(c, cwd=src, env=e, check=True, capture_output=True)
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, env=e, capture_output=True, text=True).stdout.strip()
        gc = b / "gitconfig"; gc.write_text(gc.read_text() + f'[url "file://{src}"]\n\tinsteadOf = https://github.com/{OWNER}/{NAME}\n[url "file://{src}"]\n\tinsteadOf = https://github.com/{OWNER}/{NAME}.git\n')
        w.env.update(GIT_ALLOW_PROTOCOL="file", CLAUDE_CONFIG_DIR=str(w.home / ".claude"))
        cons = b / "work/consumer"; cons.mkdir(parents=True)
        (cons / "apm.yml").write_text(yaml.safe_dump({"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": [f"{OWNER}/{NAME}#{sha}"]}}))
        def run(binr, argv, name):
            s0 = snap_all(b); rc, out = w.run([binr, *argv], cons); s1 = snap_all(b); t = " ".join(out.replace(str(b), "<W>").split())
            rec["steps"].append({"step": name, "argv": "apm " + " ".join(argv), "rc": rc, "writes": L.delta(s0, s1), "out": t[-700:],
                                 "mismatch": re.findall(r"Content hash mismatch for \S+", t), "passed": ("passed" in t.lower()) if "audit" in name else None})
            log.append((name, argv, rc, t)); return rc, out
        writer = binary if os.environ.get("WRITER") == "self" else v1
        rec["lock_writer"] = "self" if writer == binary else "v1.0.0"
        rc, out = run(writer, ["install", "--no-policy", "--parallel-downloads", "0"], f"{rec['lock_writer']} install (writes the lock)")
        lock = yaml.safe_load((cons / "apm.lock.yaml").read_text())
        rec["lock_rows"] = [d.get("virtual_path") for d in lock.get("dependencies", [])]
        legacy = (cons / "apm.lock.yaml").read_bytes()
        pkg = cons / "apm_modules" / OWNER / NAME
        if arm == "symlink":
            (pkg / "plugins/sub/evil-link").symlink_to("/etc/hostname"); rec["t1"] = "symlink plugins/sub/evil-link -> /etc/hostname"
        elif arm == "fifo":
            os.mkfifo(pkg / "plugins/sub/evil-fifo"); rec["t1"] = "fifo plugins/sub/evil-fifo"
        run(binary, ["install", "--frozen", "--no-policy", "--parallel-downloads", "0"], "frozen")
        rec["lock_unchanged_after_frozen"] = (cons / "apm.lock.yaml").read_bytes() == legacy
        rc, out = run(binary, ["audit", "--ci", "--no-policy"], "audit --ci")
        hint = re.search(r"apm approve [^\s'\"]+", out)
        rc, out = run(binary, shlex.split(hint.group(0))[1:] if hint else ["approve", f"{OWNER}/{NAME}"], "approve" + (" (as printed)" if hint else f" {OWNER}/{NAME}"))
        (od / f"bb7384-{label}-{arm}-{rec['lock_writer']}.log").write_text("".join(f"### {n}: $ apm {' '.join(a)}\nrc={rc}\n{t}\n" for n, a, rc, t in log) + json.dumps(rec, indent=1) + "\n")
        return rec
    except Exception as ex:
        rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:500]}"; return rec
    finally:
        rm(str(b))
if __name__ == "__main__":
    od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True); v1 = sys.argv[2]
    for a in sys.argv[3:]:
        lab, bb = a.split("=", 1)
        for arm in os.environ.get("ARMS", "clean,symlink,fifo").split(","):
            r = cell(v1, lab, bb, arm, od)
            if "harness_error" in r: print(lab, arm, "HARNESS", r["harness_error"]); continue
            print(f"== {lab} [{arm}] lock_rows={r['lock_rows']} lock_unchanged={r['lock_unchanged_after_frozen']}")
            for s in r["steps"]: print(f"   {s['step']}: rc={s['rc']} writes={s['writes'][:5]} mismatch={s['mismatch']} | {s['out'][-160:]}")
