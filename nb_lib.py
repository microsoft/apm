"""B2 independent native-bundle chaos kit (#7186 target 5). Real CLI only; no apm_cli imports."""
import hashlib, json, os, shutil, subprocess
from pathlib import Path
VAR = "${CLAUDE_PLUGIN_ROOT}"
SHAPES = ("hooked", "mcp", "fm", "plain")

_GRAVE = [None]; _GN = [0]
def set_grave(p):
    """r0.3.6 (VER ruling (b)): the harness never deletes; it moves a path into the graveyard of the marked world,
    which `safe_rm.sh rm` removes as one unit at the end of the run."""
    _GRAVE[0] = Path(p)

def clear(p):
    """Move *p* (file, dir or link) out of the way into the graveyard; a missing path is a no-op. Never deletes."""
    p = Path(p)
    if not (p.exists() or p.is_symlink()): return
    g = _GRAVE[0]
    if g is None: raise RuntimeError("clear(): set_grave() not called")
    g.mkdir(parents=True, exist_ok=True); _GN[0] += 1
    os.rename(p, g / f"{_GN[0]:06d}-{p.name}")

def hermetic_base() -> dict:
    """os.environ minus every git/GitHub/Copilot injection: hosts inject a credential helper via
    GIT_CONFIG_COUNT/KEY_n/VALUE_n and GIT_CONFIG_PARAMETERS, which override a private GIT_CONFIG_GLOBAL (#6961)."""
    drop = ("GIT_", "GH_", "GITHUB_", "COPILOT_", "GCM_")
    e = {k: v for k, v in os.environ.items() if not k.startswith(drop) and k not in ("CI", "PYTHONPATH")}
    e.update(GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="/usr/bin/false", SSH_ASKPASS="/usr/bin/false")
    return e

def env_for(home: Path) -> dict:
    e = hermetic_base()
    e.update(HOME=str(home), APM_HOME=str(home / ".apm"), APM_NON_INTERACTIVE="1", COLUMNS="200", NO_COLOR="1")
    return e

def run(binary, cwd, env, *args, timeout=300):
    r = subprocess.run([str(binary), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout + r.stderr

def write(p: Path, text: str, mode=None):
    p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)
    if mode: p.chmod(mode)

def source(root: Path, shape: str, script_body: str = "echo hi\n") -> Path:
    """An authored package of *shape*; packing it gives a root plugin.json bundle."""
    name = f"nb-{shape}"; src = root / f"src-{shape}"
    if src.exists(): clear(src)
    fm = ""
    if shape == "fm":
        fm = ("hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
              f"        - type: command\n          command: {VAR}/skills/s/fm.sh\n")
    write(src / ".apm/skills/s/SKILL.md", f"---\nname: s\ndescription: {shape} marker\n{fm}---\nReply {shape}.\n")
    write(src / ".apm/skills/t/SKILL.md", f"---\nname: t\ndescription: {shape} second\n---\nSecond.\n")
    if shape in ("inst", "hookinst", "hookonly"):
        write(src / ".apm/instructions/py.instructions.md", f"---\napplyTo: \"**/*.py\"\ndescription: py rule\n---\n{'Use tabs.\n' if shape in ('hookinst', 'hookonly') else script_body}")
    mcp = ""
    if shape in ("hooked", "hookinst", "hookonly"):
        write(src / "scripts/start.sh", "#!/bin/sh\n" + script_body, 0o755)
    if shape == "fm":
        write(src / ".apm/skills/s/fm.sh", "#!/bin/sh\n" + script_body, 0o755)
    if shape in ("hooked", "hookinst", "hookonly"):
        hook = {"type": "command", "command": f"{VAR}/scripts/start.sh"}
        write(src / ".apm/hooks/start.json", json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}))
    if shape in ("hooked", "mcp", "hookinst"):
        write(src / ".apm/skills/s/server.js", "// server\n")
        server = {"name": f"{name}-mcp", "registry": False, "transport": "stdio", "command": "node",
                  "args": [f"{VAR}/skills/s/server.js"]}
        mcp = f"  mcp:\n    - {json.dumps(server)}\n"
    write(src / "apm.yml", f"name: {name}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
          f"dependencies:\n  apm: []\n{mcp}")
    return src

def pack(binary, src: Path, env, archive: bool) -> Path:
    out = src / ("dist-zip" if archive else "dist")
    rc, o = run(binary, src, env, "install", "--no-policy"); assert rc == 0, o
    args = ["pack", "--format", "claude-plugin", "-o", str(out)] + (["--archive"] if archive else [])
    rc, o = run(binary, src, env, *args); assert rc == 0, o
    (b,) = sorted(out.iterdir()); return b

def manifest(root: Path, skip=(".git",)) -> dict:
    """relpath -> sha256 (files) / 'L:'+target (symlinks) / 'D' (dirs) for everything under root."""
    m = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if rel.split("/")[0] in skip: continue
        if p.is_symlink(): m[rel] = "L:" + os.readlink(p)
        elif p.is_dir(): m[rel] = "D"
        elif p.is_file(): m[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return m

def delta(a: dict, b: dict) -> dict:
    return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)),
            "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k])}

def unresolved(root: Path) -> list:
    """Files outside plugin copies / apm_modules / sources that carry the literal variable."""
    hits = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if not p.is_file() or p.is_symlink() or any(s in rel for s in ("plugins/", "apm_modules/", ".git/", "src-", "dist")): continue
        try:
            if VAR in p.read_text(errors="replace"): hits.append(rel)
        except OSError: pass
    return hits

def enabled(settings: Path) -> dict:
    if not settings.is_file(): return {}
    d = json.loads(settings.read_text())
    return {k: v for k, v in (d.get("enabledPlugins") or {}).items()}

def hook_cmds(settings: Path) -> list:
    if not settings.is_file(): return []
    hooks = json.loads(settings.read_text()).get("hooks") or {}
    return sorted(h.get("command", "") for es in hooks.values() for e in es for h in e.get("hooks", []))

USER_CLAUDE = {"permissions": {"allow": ["Bash(ls)"]}, "env": {"USER_KEY": "keep-me"}}
USER_COPILOT = {"model": "user-choice", "userKey": True}
USER_MCP = {"mcpServers": {"mine": {"command": "mine-server", "args": ["--x"]}}}
USER_FILES = {".github/my-notes.md": "# my notes\nkeep\n", ".claude/CLAUDE.md.bak": "backup\n"}

class World:
    """One mktemp world: HOME, producers (bundles) and consumer projects."""
    def __init__(self, root: Path):
        self.root = root; self.home = root / "home"; self.home.mkdir(parents=True, exist_ok=True)
        (self.home / ".apm").mkdir(exist_ok=True); (self.home / ".claude").mkdir(exist_ok=True)
        self.env = env_for(self.home)
    def trust_dialog(self, project: Path):
        p = self.home / ".claude.json"; d = json.loads(p.read_text()) if p.exists() else {"projects": {}}
        for k in (str(project), str(project.resolve())):
            d["projects"][k] = {"hasTrustDialogAccepted": True}
        p.write_text(json.dumps(d, indent=2))
    def project(self, name: str, gate=False) -> Path:
        p = self.root / name
        if p.exists(): clear(p)
        p.mkdir(parents=True)
        write(p / "apm.yml", "name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n" + ("executables: {}\n" if gate else ""))
        write(p / ".claude/settings.json", json.dumps(USER_CLAUDE, indent=2) + "\n")
        write(p / ".github/copilot/settings.json", json.dumps(USER_COPILOT, indent=2) + "\n")
        write(p / ".mcp.json", json.dumps(USER_MCP, indent=2) + "\n")
        for k, v in USER_FILES.items(): write(p / k, v)
        subprocess.run(["git", "init", "-q"], cwd=p, check=True)
        commit(p, "seed"); self.trust_dialog(p); return p

def commit(p: Path, msg: str):
    subprocess.run(["git", "add", "-A"], cwd=p, check=True)
    subprocess.run(["git", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "user.name=b2", "-c", "user.email=b2@local", "commit", "-qm", msg, "--allow-empty"], cwd=p, check=True)

def reset(p: Path):
    subprocess.run(["git", "checkout", "-q", "--", "."], cwd=p); subprocess.run(["git", "clean", "-qfdx"], cwd=p)

def user_state(p: Path) -> dict:
    """The user-owned facts that must survive every command."""
    out = {k: (p / k).read_text() if (p / k).is_file() else None for k in USER_FILES}
    def jl(rel):
        f = p / rel
        return json.loads(f.read_text()) if f.is_file() else {}
    c = jl(".claude/settings.json"); out["claude_user_keys"] = {k: c.get(k) for k in USER_CLAUDE}
    g = jl(".github/copilot/settings.json"); out["copilot_user_keys"] = {k: g.get(k) for k in USER_COPILOT}
    out["mcp_mine"] = (jl(".mcp.json").get("mcpServers") or {}).get("mine")
    return out

def expected_user_state() -> dict:
    out = dict(USER_FILES); out["claude_user_keys"] = USER_CLAUDE; out["copilot_user_keys"] = USER_COPILOT
    out["mcp_mine"] = USER_MCP["mcpServers"]["mine"]; return out

def native_facts(p: Path, name: str) -> dict:
    """Where the bundle's content is, read from disk only."""
    en_c = {k: v for k, v in enabled(p / ".claude/settings.json").items() if k.startswith(name + "@")}
    en_g = {k: v for k, v in enabled(p / ".github/copilot/settings.json").items() if k.startswith(name + "@")}
    copy = p / ".agents/plugins" / name
    loose = sorted(r for r in manifest(p) if any(r.startswith(d) for d in (".claude/skills/", ".agents/skills/", ".claude/hooks/", ".github/hooks/", ".claude/rules", ".github/instructions")) and "/" in r)
    lock = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
    mcp = (json.loads((p / ".mcp.json").read_text()).get("mcpServers") or {}) if (p / ".mcp.json").is_file() else {}
    return {"claude_enabled": en_c, "copilot_enabled": en_g, "copy": copy.is_dir(),
            "copy_manifest_json": (copy / ".claude-plugin/plugin.json").is_file(),
            "loose": loose, "lock_native_plugin": "native_plugin" in lock,
            "loose_mcp": sorted(k for k in mcp if k != "mine"), "unresolved": [u for u in unresolved(p) if u != "apm.lock.yaml"]}
