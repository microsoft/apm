#!/usr/bin/env python3
"""#7393 c7182fbc black-box. Usage: bb7393c.py <out-dir> <label>=<apm> ...
AB: org policy (block) later denies _local/hookpkg; --pending, every printed command verbatim, named approvals (key, _local form).
C: --all with a pending bundle + pinnable gitpkg + drifted driftpkg on a real PTY: decline (N) and a separate accept (y)."""
import json, os, pty, re, select, shlex, subprocess, sys, time, hashlib
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
import yaml
HOST = "git.example.invalid"
def write(p, t): p.parent.mkdir(parents=True, exist_ok=True); p.write_text(t); return p
def hooked(root, name, matcher, skill):
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\ndescription: h\nlicense: MIT\ntargets: [claude, copilot]\ndependencies:\n  apm: []\n")
    write(root / f".apm/skills/{skill}/SKILL.md", f"---\nname: {skill}\ndescription: Skill {skill}\n---\n# {skill}\n")
    write(root / ".apm/hooks/hooks.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": matcher, "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}))
    write(root / ".apm/hooks/scripts/x.sh", f"#!/bin/sh\necho {name}\n").chmod(0o755); (root / ".claude").mkdir(exist_ok=True); return root
def tree(root): return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()}
def j(t, b): return " ".join(t.replace(str(b), "<W>").split())
class World:
    def __init__(self, binary):
        self.w = L.W(binary, 0o022); self.b = self.w.base; self.binary = binary; self.w.env["GIT_ALLOW_PROTOCOL"] = "file"
        self.e = dict(self.w.env, GIT_AUTHOR_DATE="2000-01-01T00:00:00+00:00", GIT_COMMITTER_DATE="2000-01-01T00:00:00+00:00")
    def apm(self, cwd, *args): return self.w.run([self.binary, *args], cwd)
    def publish(self, name, src):
        for c in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"], ["git", "-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", "v"]):
            subprocess.run(c, cwd=src, env=self.e, check=True, capture_output=True)
        alias = Path(str(src) + ".git"); alias.symlink_to(src) if not alias.exists() else None
        gc = self.b / "gitconfig"; gc.write_text(gc.read_text() + f'[url "file://{src}.git"]\n\tinsteadOf = https://{HOST}/acme/{name}.git\n[url "file://{src}"]\n\tinsteadOf = https://{HOST}/acme/{name}\n')
    def bundle(self, name, matcher, skill):
        p = hooked(self.b / "work" / name, name, matcher, skill); out = self.b / f"out-{name}"
        for a in (["install", "--no-policy"], ["pack", "-o", str(out)]):
            rc, o = self.apm(p, *a); assert rc == 0, o[-300:]
        return out / f"{name}-1.0.0"
    def pty_run(self, cwd, answer, *args, trace=None):
        env = dict(self.w.env); [env.pop(k, None) for k in ("CI", "GITHUB_ACTIONS", "APM_NON_INTERACTIVE", "BUILD_BUILDID", "TF_BUILD", "GITLAB_CI", "CIRCLECI", "JENKINS_URL")]
        c, wk = pty.openpty(); argv = (["strace", "-f", "-qq", "-e", "trace=openat,rename,renameat,renameat2", "-o", str(trace)] if trace else []) + [self.binary, *args]; proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=wk, stdout=wk, stderr=wk, close_fds=True); os.close(wk)
        out, answered, dl = bytearray(), False, time.monotonic() + 120
        try:
            while time.monotonic() < dl:
                r, _, _ = select.select([c], [], [], 0.1)
                if r:
                    try: ch = os.read(c, 65536)
                    except OSError: break
                    if not ch: break
                    out += ch
                if not answered and b"Continue?" in out: os.write(c, answer + b"\n"); answered = True
                if not r and proc.poll() is not None: break
        finally:
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=30); os.close(c)
        return proc.returncode, out.decode("utf-8", "replace").replace("\r", ""), answered
def cell_ab(binary):
    W = World(binary); b = W.b; rec = {"cell": "AB policy-denied bundle"}
    try:
        bun = W.bundle("hookpkg", "Bash", "hs"); oth = W.bundle("otherpkg", "Grep", "os")
        gp = hooked(b / "work/gitpkg-src", "gitpkg", "Read", "gs"); W.publish("gitpkg", gp)
        cons = b / "work/consumer"; cons.mkdir(parents=True)
        cons.joinpath("apm.yml").write_text(yaml.safe_dump({"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": [{"git": f"https://{HOST}/acme/gitpkg"}]}, "executables": {}}))
        rules = 'name: org\nversion: "1.0"\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n'
        pol = write(b / "org-policy.yml", rules); W.w.env["APM_POLICY_SOURCE"] = str(pol)
        for a in (["install"], ["install", str(bun)], ["install", str(oth)]):
            rc, o = W.apm(cons, *a); assert rc == 0, (a, o[-300:])
        rc, o = W.apm(cons, "approve", "--pending"); keys_before = re.findall(r"apm approve '([^']+)'", o)
        hook_key = next((k for k in keys_before if k.startswith("hookpkg")), None); rec["hookpkg_key"] = hook_key
        write(pol, rules + "    - _local/hookpkg\n")
        rc, o = W.apm(cons, "approve", "--pending"); t = j(o, b)
        cmds = re.findall(r"(apm approve '[^']+')", o)
        rec["a"] = {"rc": rc, "denied_line_count": t.count("local bundle 'hookpkg': hooks denied by org policy"), "printed_cmds": cmds,
                    "hookpkg_cmd_printed": any("hookpkg" in c for c in cmds), "out": t[-600:], "ran": []}
        for cmd in cmds:
            rr, oo = W.apm(cons, *shlex.split(cmd)[1:]); rec["a"]["ran"].append((cmd, rr, j(oo, b)[-200:]))
        before = (cons / "apm.yml").read_bytes(); rec["b"] = []
        for name in ([hook_key] if hook_key else []) + ["_local/hookpkg"]:
            rr, oo = W.apm(cons, "approve", name); tt = j(oo, b)
            rec["b"].append({"name": name, "rc": rr, "denial": "_local/hookpkg is denied by org policy" in tt, "cannot_lift": "approving cannot lift it" in tt,
                             "run_approve_hint": "Run: apm approve" in tt, "apm_yml_unchanged": (cons / "apm.yml").read_bytes() == before, "out": tt[-300:]})
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:500]}"; return rec
    finally: rm(str(b))
def cell_c(binary, answer):
    W = World(binary); b = W.b; rec = {"cell": f"C --all impact ({answer.decode()})"}
    try:
        bun = W.bundle("hookpkg", "Bash", "hs")
        for name, m in (("gitpkg", "Read"), ("driftpkg", "Write")):
            W.publish(name, hooked(b / f"work/{name}-src", name, m, name))
        cons = b / "work/consumer"; cons.mkdir(parents=True)
        man = {"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": [{"git": f"https://{HOST}/acme/gitpkg"}, {"git": f"https://{HOST}/acme/driftpkg"}]}}
        cons.joinpath("apm.yml").write_text(yaml.safe_dump(man))
        rc, o = W.apm(cons, "install"); assert rc == 0, o[-300:]
        cons.joinpath("apm.yml").write_text(yaml.safe_dump({**man, "executables": {}}))
        rc, o = W.apm(cons, "install", str(bun)); assert rc == 0, o[-300:]
        m2 = yaml.safe_load(cons.joinpath("apm.yml").read_text()); m2.pop("executables", None); cons.joinpath("apm.yml").write_text(yaml.safe_dump(m2))
        for s in (cons / "apm_modules").rglob("x.sh"):
            if "driftpkg" in s.as_posix(): s.write_text("#!/bin/sh\necho drifted\n")
        rc, o = W.apm(cons, "approve", "--pending"); rec["pending_lists_bundle"] = "local bundle 'hookpkg'" in o
        before = tree(cons)
        tr = b / "strace.txt"; rc, t, answered = W.pty_run(cons, answer, "approve", "--all", trace=tr)
        ap = str(cons / "apm.yml"); lines = tr.read_text().splitlines()
        rec["apm_yml_writes"] = [l.split(None, 1)[1][:200] for l in lines if (ap in l and "openat" in l and ("O_WRONLY" in l or "O_RDWR" in l)) or ("rename" in l and l.rstrip().split("=")[0].rstrip().endswith(f'"{ap}")'))]
        rec["apm_yml_syscalls"] = [l[:260] for l in lines if "apm.yml" in l and "ENOENT" not in l and "O_RDONLY" not in l]; lk = str(cons / "apm.lock.yaml"); rec["lock_writes"] = [l.split(None, 1)[1][:200] for l in lines if lk in l and ("O_WRONLY" in l or ("rename" in l and l.rstrip().split("=")[0].rstrip().endswith(f'"{lk}")')))]; tt = " ".join(t.replace(str(b), "<W>").split())
        after = tree(cons)
        rec.update(rc=rc, answered=answered, warning_count=tt.count("This approval turns on the executable gate."), names_driftpkg="driftpkg (hooks)" in tt,
                   nothing_written="Nothing written." in tt, changed=sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k)), out=tt)
        if answer == b"y":
            rc2, t2, ans2 = W.pty_run(cons, b"y", "approve", "--all"); after2 = tree(cons)
            rec["rerun"] = {"rc": rc2, "asked_again": ans2, "changed": sorted(k for k in set(after) | set(after2) if after.get(k) != after2.get(k)), "out": " ".join(t2.split())}
            hint = re.findall(r"Approve them: (apm approve \S+)", tt); rec["hint_chain"] = []
            for cmd in hint[:1]:
                for step in (cmd, "apm install", cmd):
                    rr, oo = W.apm(cons, *shlex.split(step)[1:]); rec["hint_chain"].append((step, rr, j(oo, b)[-400:]))
        return rec
    except Exception as e:
        rec["harness_error"] = f"{type(e).__name__}: {str(e)[:500]}"; return rec
    finally: rm(str(b))
if __name__ == "__main__":
    od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True)
    for a in sys.argv[2:]:
        lab, bb = a.split("=", 1); res = [cell_ab(bb), cell_c(bb, b"n"), cell_c(bb, b"y")]
        (od / f"bb7393c-{lab}.json").write_text(json.dumps(res, indent=1))
        for r in res:
            if "harness_error" in r: print(lab, r["cell"], "HARNESS", r["harness_error"]); continue
            if r["cell"].startswith("AB"):
                print(f"== {lab} AB: (a) rc={r['a']['rc']} denied_line_count={r['a']['denied_line_count']} hookpkg_cmd_printed={r['a']['hookpkg_cmd_printed']} printed={r['a']['printed_cmds']} ran={[(c[:30], rc) for c, rc, _ in r['a']['ran']]}")
                for x in r["b"]: print(f"   (b) approve {x['name'][:40]}: rc={x['rc']} denial={x['denial']} cannot_lift={x['cannot_lift']} run_hint={x['run_approve_hint']} apm_yml_unchanged={x['apm_yml_unchanged']}")
            else:
                print(f"== {lab} {r['cell']}: rc={r['rc']} answered={r['answered']} warning_count={r['warning_count']} names_driftpkg={r['names_driftpkg']} nothing_written={r['nothing_written']} changed={r['changed']} rerun={r.get('rerun', {}).get('rc')},{r.get('rerun', {}).get('asked_again')},{r.get('rerun', {}).get('changed')} apm_yml_writes={len(r['apm_yml_writes'])} lock_writes={len(r['lock_writes'])} hint_chain={[(c, x) for c, x, _ in r.get('hint_chain', [])]}")
