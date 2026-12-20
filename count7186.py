"""#7186 COUNT cell: stat-family syscalls for install-g-14-plugins and install-g-23-plugins-repass."""
import hashlib, statistics, sys
sys.path.insert(0, "/opt/ver")
from lib import *
from perf_plugins import build_plugin_world

TRACE = "stat,lstat,newfstatat,statx,fstatat64"


import re
_MKT = re.compile(rb"apm-u-[0-9a-f]{8}")


def tree_digest(root, norm=False):
    d = hashlib.sha256(); files = sorted((p.relative_to(root).as_posix(), p) for p in root.rglob("*") if p.is_file())
    for rel, p in files:
        b = p.read_bytes()
        if norm:
            b = _MKT.sub(b"apm-u-X", b)
        d.update(f"{rel}\0{len(b)}\0".encode()); d.update(b)
    return d.hexdigest()[:16], len(files)


def lock_digest(path, plugins_root):
    if not path.is_file():
        return "missing"
    t = path.read_text().replace(str(plugins_root), "<plugins>").replace(str(plugins_root.parent), "<W>")
    t = re.sub(r"apm-u-[0-9a-f]{8}", "apm-u-X", t)
    kept = [l for l in t.splitlines() if not l.startswith(("apm_version:", "generated_at:"))]
    return hashlib.sha256("\n".join(kept).encode()).hexdigest()[:16]


def counted(w, b, args, cwd):
    out = w.root / "strace-c.txt"
    w.run("/usr/bin/strace", "-f", "-c", "-o", str(out), "-e", f"trace={TRACE}", b, *args, cwd=cwd, timeout=600)
    calls, per = 0, {}
    for line in out.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[-1] in TRACE.split(",") and parts[3].isdigit():
            per[parts[-1]] = int(parts[3]); calls += int(parts[3])
    return calls, per


def sample(lab, journey, target="opencode"):
    b = bin_for(lab)
    with World("cnt") as w:
        w.env["APM_GITHUB_AUTH_FIRST"] = "0"
        home = w.root / "home"
        plugins_root = w.root / "plugins"
        pw = build_plugin_world(plugins_root)
        (home / (".config/opencode" if target == "opencode" else ".claude")).mkdir(parents=True, exist_ok=True)
        base = ["install", "-g", "--target", target]
        r = w.run(b, *base, *map(str, pw.pre), cwd=home, timeout=600)
        assert r.rc == 0, r.out[-500:]
        if journey == "install-g-23-plugins-repass":
            r = w.run(b, *base, *map(str, pw.new), cwd=home, timeout=600)
            assert r.rc == 0, r.out[-500:]
            args = base + [str(p) for p in (*pw.pre, *pw.new)]
        else:
            args = base + [str(p) for p in pw.new]
        calls, per = counted(w, b, args, home)
        if target == "opencode":
            roots = [home / ".config/opencode/skills", home / ".agents/skills"]
            skills = next((p for p in roots if p.is_dir() and any(p.glob("*/SKILL.md"))), None)
            nsk = len(list(skills.glob("*/SKILL.md"))) if skills else 0
        else:  # native Claude plugins: ~/.agents/plugins (marketplace) + ~/.claude/settings.json
            skills = home / ".agents/plugins"
            skills = skills if skills.is_dir() else None
            nsk = len(list(skills.glob("*/skills/*/SKILL.md"))) if skills else 0
        dep, nfiles = tree_digest(skills, norm=target != "opencode") if skills else ("missing", 0)
        if target != "opencode" and (home / ".claude/settings.json").is_file():
            dep += ":" + hashlib.sha256((home / ".claude/settings.json").read_text().replace(str(w.root), "<W>").replace("", "")
                .translate({}).encode() if False else re.sub(r"apm-u-[0-9a-f]{8}", "apm-u-X", (home / ".claude/settings.json").read_text().replace(str(w.root), "<W>")).encode()).hexdigest()[:8]
        oracle = (str(skills.relative_to(home)) if skills else None, dep, lock_digest(w.root / "home/.apm/apm.lock.yaml", plugins_root), nsk, nfiles)
        return calls, per, oracle


def run(labs, n=3, target="opencode"):
    res = {}
    for journey in ("install-g-14-plugins", "install-g-23-plugins-repass"):
        for lab in labs:
            s = [sample(lab, journey, target) for _ in range(n)]
            calls = [x[0] for x in s]
            ors = {x[2] for x in s}
            res[(journey, lab)] = (statistics.median(calls), calls, ors, s[0][1])
            print(f"COUNT [{target}] {journey:28} {lab}: median={statistics.median(calls)} samples={calls} per-syscall(sample1)={s[0][1]} oracle={sorted(ors)}", flush=True)
        base = res[(journey, labs[0])]
        for lab in labs[1:]:
            c = res[(journey, lab)]
            print(f"DELTA [{target}] {journey:28} {lab} - {labs[0]} = {c[0] - base[0]:+} ; oracle-equal={c[2] == base[2]}", flush=True)


if __name__ == "__main__":
    run(sys.argv[1].split(","), int(sys.argv[2]) if len(sys.argv) > 2 else 3, sys.argv[3] if len(sys.argv) > 3 else "opencode")
