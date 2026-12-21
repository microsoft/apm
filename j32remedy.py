"""J32 real-user remedy convergence (QL): umask 002, user-made 0775 ~/.apm, killed install -> refused rerun ->
printed chmod remedy verbatim -> apm install ./pkg -> converged checks (install no-op, --frozen, audit --ci, I3)."""
import sys, os, re, stat, shutil, signal, subprocess, time, shlex
sys.path.insert(0, "/opt/ver")
from cells import *
os.umask(0o002)


def mode(p):
    return oct(stat.S_IMODE(os.lstat(p).st_mode)) if os.path.lexists(p) else "absent"


def show(w, label, r, keep=r"\[x\]|\[!\]|\[\+\]|\[\*\]|\[i\]|journal|chmod|No changes|up to date|Installed"):
    print(f"   $ {label}   -> rc={r.rc}")
    for l in r.out.splitlines():
        if re.search(keep, l):
            print("     |", l.replace(str(w.root), "<W>").rstrip()[:200])


for lab, desc in (("v100", "v1.0.0 release binary (sha256 5d3dcf1c8479b8da)"), ("6f0a7b47", "main 6f0a7b47")):
    b = bin_for(lab)
    print(f"##### {desc}")
    for at in [0.8 + 0.05 * i for i in range(30)]:
        with World("u2r") as w:
            home = Path(w.env["HOME"])
            if (home / ".apm").exists():
                shutil.rmtree(home / ".apm")
            os.chmod(w.root, 0o700); os.chmod(home, 0o700)
            (home / ".apm").mkdir(); os.chmod(home / ".apm", 0o775)
            w.write("apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\n")
            w.write("pkg/apm.yml", "name: pkg\nversion: 1.0.0\n")
            for i in range(80):
                w.write(f"pkg/.apm/skills/s{i}/SKILL.md", f"---\nname: s{i}\ndescription: S{i}.\n---\nS{i}.\n")
            p = subprocess.Popen([b, "install", "./pkg"], cwd=w.proj, env=w.env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, start_new_session=True)
            time.sleep(at)
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
            sd = home / ".apm/install-snapshots"
            snaps = sorted(x.name for x in sd.glob("*")) if sd.exists() else []
            if not any(s.startswith("deploy-") for s in snaps):
                continue
            print(f"   world: umask 002, ~ {mode(home)}, ~/.apm (user-made) {mode(home / '.apm')}, project {mode(w.proj)}, pkg = 80 skills")
            print(f"   $ apm install ./pkg   -> SIGKILL at {at:.2f}s; journal: {snaps[:3]}")
            r = w.run(b, "install", "./pkg"); show(w, "apm install ./pkg   (refused rerun)", r)
            m = re.search(r"Run '(chmod [^']+)'", r.out)
            if not m:
                print("   NO printed chmod remedy"); break
            c = subprocess.run(shlex.split(m.group(1)), capture_output=True, text=True)
            print(f"   $ {m.group(1).replace(str(w.root), '<W>')}   (printed remedy, verbatim) -> rc={c.returncode}; ~/.apm now {mode(home / '.apm')}")
            r = w.run(b, "install", "./pkg"); show(w, "apm install ./pkg   (after the remedy)", r)
            print(f"   journal after: {sorted(x.name for x in sd.glob('*')) if sd.exists() else []}")
            lk = (w.proj / "apm.lock.yaml").read_text() if (w.proj / "apm.lock.yaml").exists() else ""
            yml = (w.proj / "apm.yml").read_text()
            dep = sorted(q.parent.name for q in (w.proj / ".claude/skills").glob("*/SKILL.md")) if (w.proj / ".claude/skills").exists() else []
            print(f"   consistency: apm.yml declares ./pkg={'./pkg' in yml}; lock has _local/pkg={'_local/pkg' in lk}; "
                  f"deployed skills={len(dep)}/80; lock matches tree={not lock_matches_tree(w.proj)}")
            s0 = snapshot(w.proj, SKIP); h0 = snapshot(home, (".cache",))
            r = w.run(b, "install"); show(w, "apm install   (converged check)", r)
            dp, dh = diff(s0, snapshot(w.proj, SKIP)), diff(h0, snapshot(home, (".cache",)))
            print(f"     byte no-op: project={not dp} home={not dh} {dp[:2]} {[x.split(':')[0] for x in dh][:2]}")
            f = w.run(b, "install", "--frozen"); show(w, "apm install --frozen", f, r"\[x\]|\[\+\]|\[\*\]|No changes|up to date|Installed")
            a = w.run(b, "audit", "--ci"); show(w, "apm audit --ci", a, r"\[x\]|passed|failed|drift|No drift")
            print(f"   I3 frozen==audit: {(f.rc == 0) == (a.rc == 0)} (frozen rc={f.rc}, audit rc={a.rc})")
            break
