"""xver_hint.py <head apm> <v100 apm> <world> <A|B1>: on a v1.0.0 link-spelling-written world, v1.0.0's own
--frozen (contrast), then the head's printed tip run verbatim, then head --frozen under both spellings."""
import hashlib, json, re, subprocess, sys
from pathlib import Path
head, v100, w, form = sys.argv[1], sys.argv[2], Path(sys.argv[3]), sys.argv[4]
spell = {"link": w / "home-link", "real": w / "home"} if form == "A" else {"link": w / "alias/home", "real": w / "real/home"}
real = spell["real"]
def tree():
    return {p.relative_to(real).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()[:12] for p in sorted(real.rglob("*"))
            if p.is_file() and not p.is_symlink() and "apm_modules" not in p.as_posix() and ".cache/" not in p.relative_to(real).as_posix()}
def run(binary, which, argv, label):
    before = tree()
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(spell[which]), "GIT_CONFIG_GLOBAL": str(w / "gitconfig"),
           "APM_NON_INTERACTIVE": "1", "LANG": "C.UTF-8"}
    cp = subprocess.run([binary, *argv], cwd=str(spell[which]), env=env, capture_output=True, text=True, timeout=300)
    after = tree(); out = cp.stdout + cp.stderr
    skill = next((p for p in real.rglob("SKILL.md") if "apm_modules" not in p.as_posix()), None)
    link = re.search(r"\[the guide\]\(([^)]*)\)", skill.read_text()).group(1) if skill else None
    print(json.dumps({"form": form, "label": label, "home": which, "argv": ["apm", *argv], "rc": cp.returncode,
        "changed": sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k)),
        "lock": after.get(".apm/apm.lock.yaml"), "link": link,
        "non_ascii_bytes": sum(1 for b in out.encode() if b > 0x7E), "out_tail": out[-700:]}), flush=True)
    return out
run(v100, "link", ["install", "-g", "--frozen"], "v100-own-frozen")
run(v100, "real", ["install", "-g", "--frozen"], "v100-own-frozen")
out = run(head, "link", ["install", "-g", "--frozen"], "head-frozen")
listed = re.findall(r"^\s*-\s+(\S+): expected", out, re.M)
tip = re.search(r"run '(apm [^']+)'", out).group(1)
aside = w / "aside"; aside.mkdir(exist_ok=True)
moved = []
for rel in listed:
    q = real / rel
    q.rename(aside / rel.replace("/", "__")); moved.append(rel)
print(json.dumps({"form": form, "label": "hint", "listed": listed, "moved_aside": moved, "tip": tip}), flush=True)
run(head, "link", tip.split()[1:], "head-tip-verbatim")
run(head, "link", ["install", "-g", "--frozen"], "head-frozen-after")
run(head, "real", ["install", "-g", "--frozen"], "head-frozen-after")
