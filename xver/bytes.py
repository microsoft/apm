# f0c6's no-churn script (#7410), Cloud F adaptations: git.example.test host (github.com names hit
# api.github.com validation on this seat); a fresh numbered HOME per run instead of rmtree; ASCII count.
import hashlib, os, subprocess, sys
from pathlib import Path
W = Path(sys.argv[1]); MAIN = sys.argv[2]; FIX = sys.argv[3]
W.mkdir(parents=True)
NONASCII = []
def git(cwd, *a):
    subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", *a], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"})
src = W / "src/p-linked"
(src / ".apm/skills/p-linked").mkdir(parents=True)
(src / ".apm/skills/p-linked/SKILL.md").write_text("---\nname: p-linked\ndescription: Links out.\n---\n\nRead [the guide](../../../docs/guide.md) first.\n")
(src / ".apm/skills/p-plain").mkdir(parents=True)
(src / ".apm/skills/p-plain/SKILL.md").write_text("---\nname: p-plain\ndescription: Plain.\n---\n\nNothing linked.\n")
(src / "docs").mkdir(); (src / "docs/guide.md").write_text("# Guide\n")
(src / "apm.yml").write_text("name: p-linked\nversion: 1.0.0\nlicense: MIT\ndescription: d\n")
git(src, "init", "-q", "-b", "main"); git(src, "add", "-A"); git(src, "commit", "-qm", "v1"); git(src, "tag", "v1.0.0")
(W / "bare/lifecycle").mkdir(parents=True); git(W, "clone", "-q", "--bare", str(src), str(W / "bare/lifecycle/p-linked.git"))
(W / "gitconfig").write_text(f'[url "file://{W}/bare/lifecycle/"]\n\tinsteadOf = https://git.example.test/lifecycle/\n')
def env_for(home):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_", "GITHUB_", "COPILOT_", "APM_", "CLAUDE_", "CODEX_", "XDG_")) and k != "CI"}
    e.update(HOME=str(home), APM_HOME=str(home) + "/.apm", APM_NON_INTERACTIVE="1", COLUMNS="200", NO_COLOR="1",
             GIT_CONFIG_GLOBAL=str(W / "gitconfig"), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
             HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", NO_PROXY="")
    return e
N = [0]
home = None
def fresh():
    global home
    N[0] += 1
    home = W / f"homes/h{N[0]}/home"
    (home / ".apm").mkdir(parents=True)
    for d in (".copilot", ".claude"): (home / d).mkdir()
    (home / ".apm/apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [copilot, claude]\ndependencies:\n  apm:\n    - git.example.test/lifecycle/p-linked#v1.0.0\n")
def state(h=None):
    h = h or home
    out = {}
    for p in sorted(h.rglob("*")):
        rel = p.relative_to(h).as_posix()
        if p.is_file() and (rel == ".apm/apm.lock.yaml" or rel.startswith((".agents/", ".claude/", ".copilot/", ".gemini/", ".codex/", ".config/"))):
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out
def run(apm, *args, via=None):
    r = subprocess.run([apm, *args], cwd=W, env=env_for(via or home), capture_output=True, text=True, timeout=600)
    NONASCII.append(sum(1 for b in (r.stdout + r.stderr).encode() if b > 0x7E))
    return r.returncode, (r.stdout + r.stderr).strip().splitlines()[-1:]
results = {}
for label, apm in (("main", MAIN), ("fix", FIX)):
    fresh(); print(label, "install -g", run(apm, "install", "-g")); results[label] = state()
    (W / f"{label}.lock.yaml").write_bytes((home / ".apm/apm.lock.yaml").read_bytes())
print("files compared:", len(results["main"]), sorted(results["main"]))
print("NON-SYMLINK HOME main == fix:", results["main"] == results["fix"])
for k in sorted(set(results["main"]) | set(results["fix"])):
    if results["main"].get(k) != results["fix"].get(k): print("  DIFF", k)
fresh(); run(MAIN, "install", "-g")
print("main-written lock, fix install -g --frozen:", run(FIX, "install", "-g", "--frozen"), "unchanged:", (home / ".apm/apm.lock.yaml").read_bytes() == (W / "main.lock.yaml").read_bytes())
for label, apm in (("main", MAIN), ("fix", FIX)):
    fresh(); link = home.parent / "home-link"; link.symlink_to(home, target_is_directory=True)
    print(label, "install -g via symlinked HOME", run(apm, "install", "-g", via=link))
    now = state()
    print(f"  SYMLINK HOME {label} lock+deployed == non-symlink:", now == results["fix"], sorted(k for k in set(now) | set(results["fix"]) if now.get(k) != results["fix"].get(k)))
print("non-ASCII bytes per run:", NONASCII)
