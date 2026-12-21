"""repro_7410.py <apm> <workdir> <form A|B1> <order link-first|real-first>

Black-box #7410 repro on Linux: one hermetic world, git package lifecycle/p-linked served from a
local bare repo via GIT_CONFIG_GLOBAL url.<bare>.insteadOf, a skill whose SKILL.md links
../../../docs/guide.md. Installs -g under two spellings of the same HOME. Prints JSON lines.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

apm, work, form, order = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4]
writer = sys.argv[5]  # v1.0.0 binary; apm = the head binary
# order here: writer spelling, link|real
work.mkdir(parents=True)
LINK_RE = re.compile(r"\[the guide\]\(([^)]*)\)")


def sh(*args, cwd=None, env=None):
    subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True)


# -- package source, bare repo, tag v1.0.0 --------------------------------------------------
src = work / "pkg"
(src / ".apm" / "skills" / "guide-skill").mkdir(parents=True)
(src / "docs").mkdir()
(src / "apm.yml").write_text("name: p-linked\nversion: 1.0.0\ndescription: d\nlicense: MIT\n")
(src / ".apm" / "skills" / "guide-skill" / "SKILL.md").write_text(
    "---\nname: guide-skill\ndescription: Guide skill.\n---\n\n"
    "Read [the guide](../../../docs/guide.md) first.\n"
)
(src / "docs" / "guide.md").write_text("# Guide\n\nThe guide.\n")
gitenv = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": str(work),
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}
sh("git", "init", "-q", "-b", "main", cwd=src, env=gitenv)
sh("git", "add", "-A", cwd=src, env=gitenv)
sh("git", "commit", "-q", "-m", "p-linked 1.0.0", cwd=src, env=gitenv)
sh("git", "tag", "v1.0.0", cwd=src, env=gitenv)
bare = work / "p-linked.git"
sh("git", "clone", "-q", "--bare", str(src), str(bare), env=gitenv)
gitconfig = work / "gitconfig"
gitconfig.write_text(
    f'[url "file://{bare}"]\n\tinsteadOf = https://git.example.test/lifecycle/p-linked\n'
    "[user]\n\tname = t\n\temail = t@t\n"
)

# -- the two HOME spellings ---------------------------------------------------------------------
if form == "A":
    real_home = work / "home"
    real_home.mkdir()
    link_home = work / "home-link"
    link_home.symlink_to(real_home)
else:  # B1: a symlinked ancestor
    (work / "real" / "home").mkdir(parents=True)
    (work / "alias").symlink_to(work / "real")
    real_home = work / "real" / "home"
    link_home = work / "alias" / "home"
spell = {"link": str(link_home), "real": str(real_home)}
first, second = ("link", "real") if order == "link" else ("real", "link")
steps = [
    (first, ["install", "-g", "git.example.test/lifecycle/p-linked#v1.0.0", "--target", "copilot"], writer),
    (first, ["install", "-g", "--frozen"], apm),
    (second, ["install", "-g", "--frozen"], apm),
]


def observe():
    home = real_home
    links = {}
    for p in sorted(home.rglob("SKILL.md")):
        rel = p.relative_to(home).as_posix()
        if "apm_modules" in rel or rel.startswith(".cache/"):
            continue
        m = LINK_RE.search(p.read_text(errors="replace"))
        links[rel] = m.group(1) if m else None
    lock = home / ".apm" / "apm.lock.yaml"
    lockinfo = {}
    if lock.is_file():
        text = lock.read_text()
        lockinfo["sha256"] = hashlib.sha256(text.encode()).hexdigest()[:12]
        lockinfo["content_hash"] = re.findall(r"content_hash:\s*(\S+)", text)
        dfh = re.search(r"deployed_file_hashes:\n((?:\s+\S.*\n)+)", text)
        lockinfo["deployed_file_hashes"] = dfh.group(1).strip().splitlines() if dfh else None
    return links, lockinfo



def tree():
    out = {}
    for p in sorted(real_home.rglob("*")):
        rel = p.relative_to(real_home).as_posix()
        if p.is_file() and not p.is_symlink() and not rel.startswith((".cache/", ".apm/apm_modules/")) and "apm_modules" not in rel:
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return out

prev = None
for i, (which, argv, binary) in enumerate(steps, 1):
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": spell[which], "GIT_CONFIG_GLOBAL": str(gitconfig),
           "APM_NON_INTERACTIVE": "1", "LANG": "C.UTF-8"}
    cp = subprocess.run([binary, *argv], cwd=spell[which], env=env, capture_output=True, text=True, timeout=300)
    links, lockinfo = observe()
    now = tree()
    rec = {"leg": "xver", "form": form, "writer_spelling": order, "step": i, "home": which,
           "binary": "v1.0.0" if binary == writer else "head", "argv": ["apm", *argv], "rc": cp.returncode,
           "links": links, "lock": lockinfo,
           "changed_vs_prev": None if prev is None else sorted(k for k in set(prev) | set(now) if prev.get(k) != now.get(k)),
           "non_ascii_bytes": sum(1 for b in (cp.stdout + cp.stderr).encode("utf-8") if b > 0x7E),
           "out_tail": (cp.stdout + cp.stderr)[-500:]}
    prev = now
    print(json.dumps(rec), flush=True)
