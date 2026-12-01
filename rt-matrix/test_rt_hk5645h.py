"""#5645 hostile cells (Copilot T1-T3). -g and a HOME-rooted project share ~/.claude (and ~/.cursor).

L  other-scope LOCK hostile {corrupt, 0000, fifo, dangling link, directory} x this scope's action
   {install_drop (install/update path), uninstall} x retiring {project, user}: the other scope's entries and
   lock untouched, exit 1, the lock named once (R130), no hang.
K  command KEY forms {command, bash, powershell, bash+powershell} x target {claude, cursor} x retiring
   {project, user}: both scopes ship the identical inline entry; one retires; the other's entry stays; after
   both retire, none remain.
F  a FIFO or socket at the other scope's installed SOURCE hook file: no hang; kept, exit 1, named once.
"""

from __future__ import annotations

import json
import os
import socket
import stat
from pathlib import Path

import pytest

from hk_harness import evidence, read_bytes
from test_rt_hk5598s import Shared
from test_rt_hk5645 import _root, _sources

PROMISE = "P-OWN-install-scope-authority"
_SOCKS: list = []


def _tok(s: str) -> str:
    return "h" + str(abs(hash(s)) % 10**9)


def _pkg(d: Path, hook: dict) -> None:
    (d / "hooks").mkdir(parents=True, exist_ok=True)
    (d / ".apm/skills/s").mkdir(parents=True, exist_ok=True)
    (d / "apm.yml").write_text("name: pkga\nversion: 1.0.0\n")
    (d / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: a\n---\nb\n")
    (d / "hooks/hooks.json").write_text(json.dumps(
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}, indent=2))


def _cfg(s: Shared, target: str) -> Path:
    return s.w.home / (".claude/settings.json" if target == "claude" else ".cursor/hooks.json")


def _count(s: Shared, target: str, tok: str) -> int:
    return (read_bytes(_cfg(s, target)) or b"").decode("utf-8", "replace").count(tok)


def _both(tmp_path, tok, hook, target="claude"):
    s = Shared(tmp_path, "inline", tok)
    if target != "claude":
        s.w.targets = (target,)
        (s.w.home / ".cursor").mkdir(exist_ok=True)
    _pkg(s.w.pkgdir, hook)
    for sc in ("project", "user"):
        s.manifest(sc, [str(s.w.pkgdir)])
        r = s.install(sc)
        assert r.rc == 0, r.tail()
    return s


def _hostile(p: Path, kind: str, dot: Path) -> None:
    if p.is_symlink() or p.is_file():
        p.unlink()
    if kind == "corrupt":
        p.write_text("dependencies: [ {\n")
    elif kind == "perm0000":
        p.write_text("lockfile_version: '1'\n")
        os.chmod(p, 0)
    elif kind == "fifo":
        os.mkfifo(p)
    elif kind == "dangling":
        os.symlink(dot / "missing.lock.yaml", p)
    elif kind == "directory":
        p.mkdir()
    elif kind == "socket":
        cwd = os.getcwd()
        os.chdir(p.parent)
        try:
            sk = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sk.bind(p.name)
            _SOCKS.append(sk)
        finally:
            os.chdir(cwd)


def _restore(p: Path) -> None:
    try:
        if p.exists() and not p.is_symlink() and p.is_file():
            os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _named_once(r, needle: str) -> list[str]:
    return [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and needle in ln]


def _scope_files(s: Shared, scope: str) -> dict:
    root = _root(s, scope)
    return {n: read_bytes(root / n) for n in ("apm.yml", "apm.lock.yaml")}


@pytest.mark.parametrize("action", ["install", "install_drop", "update", "uninstall"])
@pytest.mark.parametrize("kind", ["corrupt", "perm0000", "fifo", "dangling", "directory"])
@pytest.mark.parametrize("retiring", ["project", "user"])
def test_HK45H_L_other_scope_lock_hostile(tmp_path, retiring, kind, action):
    """T1 (R139): refuse before any write: exit 1, the other-scope lock named once, nothing written, no hang."""
    if kind == "perm0000" and os.geteuid() == 0:
        pytest.skip("N/A: root")
    tok = _tok(f"L-{retiring}-{kind}-{action}")
    s = _both(tmp_path, tok, {"type": "command", "command": f"echo hk-{tok}"})
    other = "user" if retiring == "project" else "project"
    lock = _root(s, other) / "apm.lock.yaml"
    if action == "install":
        _pkg(s.w.pkgdir, {"type": "command", "command": f"echo hk2-{tok}"})
    elif action == "install_drop":
        s.manifest(retiring, [])
    side = s.w.home / ".claude/apm-hooks.json"
    before = {"cfg": read_bytes(_cfg(s, "claude")), "side": read_bytes(side), **_scope_files(s, retiring)}
    _hostile(lock, kind, s.w.dot)
    try:
        if action == "uninstall":
            r = s.uninstall(retiring)
        elif action == "update":
            r = s.run(retiring, "update")
        else:
            r = s.install(retiring)
    finally:
        _restore(lock)
    after = {"cfg": read_bytes(_cfg(s, "claude")), "side": read_bytes(side), **_scope_files(s, retiring)}
    written = sorted(k for k in before if before[k] != after[k])
    named = _named_once(r, "apm.lock.yaml")
    still = _count(s, "claude", f"hk-{tok}")
    evidence(f"5645h/L/{retiring}/{kind}/{action}", PROMISE, "gate", rc=r.rc, hang=r.hang, still=still,
             written=written, named=named[:3], warns=r.warns()[:3])
    assert not r.hang, "hang on a hostile other-scope lock\n" + r.tail()
    assert "Traceback" not in r.text, r.tail()
    assert still >= 1, "the other scope's entry was deleted\n" + r.tail()
    assert not written, f"T1: wrote despite the refusal: {written}\n" + r.tail()
    assert r.rc == 1, f"expected exit 1, got {r.rc}\n" + r.tail()
    assert len(named) == 1, f"the other-scope lock must be named exactly once, got {len(named)}: {named}\n" + r.tail()
    assert "aside" in named[0].lower() or "move" in named[0].lower(), f"no 'move it aside' remedy: {named[0]}"


@pytest.mark.parametrize("acting", ["project", "user"])
def test_HK45H_R139_control_no_shared_config(tmp_path, acting):
    """R139 scope control: the other scope's lock is corrupt but no shared hook config exists: exit 0, normal
    deploy (skill-only package), the corrupt lock byte-identical."""
    s = Shared(tmp_path, "inline", _tok(f"ctl-{acting}"))
    s.w.pkg(None)
    other = "user" if acting == "project" else "project"
    lock = _root(s, other) / "apm.lock.yaml"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("dependencies: [ {\n")
    before = lock.read_bytes()
    for c in (s.w.home / ".claude/settings.json", s.w.home / ".claude/apm-hooks.json"):
        if c.exists():
            c.unlink()
    s.manifest(acting, [str(s.w.pkgdir)])
    r = s.install(acting)
    skill = (s.w.home / ".claude/skills/s/SKILL.md").is_file()
    evidence(f"5645h/R139/{acting}", PROMISE, "gate", rc=r.rc, hang=r.hang, skill=skill,
             lock_same=read_bytes(lock) == before, warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert r.rc == 0, "R139: a corrupt other-scope lock with no shared config refused (shipped-exit regression)\n" + r.tail()
    assert skill, "the skill was not deployed\n" + r.tail()
    assert read_bytes(lock) == before, "the other scope's corrupt lock was rewritten\n" + r.tail()


KEYS = {
    "command": lambda c: {"type": "command", "command": c},
    "bash": lambda c: {"type": "command", "bash": c},
    "powershell": lambda c: {"type": "command", "powershell": c},
    "bash_powershell": lambda c: {"type": "command", "bash": c, "powershell": c},
}


@pytest.mark.parametrize("retiring", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "cursor"])
@pytest.mark.parametrize("key", sorted(KEYS))
def test_HK45H_K_command_key_forms(tmp_path, key, target, retiring):
    tok = _tok(f"K-{key}-{target}-{retiring}")
    if target == "cursor" and key != "command":
        pytest.skip("N/A: cursor refuses bash/powershell keys at install by design")
    s = _both(tmp_path, tok, KEYS[key](f"echo hk-{tok}"), target)
    deployed = _count(s, target, f"hk-{tok}")
    if deployed == 0:
        pytest.skip(f"N/A: {target} does not deploy a '{key}'-key hook")
    other = "user" if retiring == "project" else "project"
    r1 = s.uninstall(retiring)
    mid = _count(s, target, f"hk-{tok}")
    r2 = s.uninstall(other)
    end = _count(s, target, f"hk-{tok}")
    evidence(f"5645h/K/{key}/{target}/{retiring}", PROMISE, "gate", rc1=r1.rc, rc2=r2.rc,
             hang=r1.hang or r2.hang, deployed=deployed, mid=mid, end=end, warns=(r1.warns() + r2.warns())[:3])
    assert not (r1.hang or r2.hang), r1.tail() + r2.tail()
    assert r1.rc == 0 and r2.rc == 0, r1.tail() + r2.tail()
    assert mid >= 1, f"retiring {retiring} deleted the {other} scope's '{key}' entry\n" + r1.tail()
    assert end == 0, f"a '{key}' entry remained after both scopes retired\n" + r2.tail()


@pytest.mark.parametrize("kind", ["fifo", "socket"])
@pytest.mark.parametrize("retiring", ["project", "user"])
def test_HK45H_F_special_file_at_source(tmp_path, retiring, kind):
    tok = _tok(f"F-{retiring}-{kind}")
    s = _both(tmp_path, tok, {"type": "command", "command": f"echo hk-{tok}"})
    other = "user" if retiring == "project" else "project"
    srcs = _sources(_root(s, other))
    assert srcs, "setup: the other scope's installed copy not found"
    for src in srcs:
        _hostile(src / "hooks" / "hooks.json", kind, s.w.dot)
    r = s.uninstall(retiring)
    still = _count(s, "claude", f"hk-{tok}")
    named = [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and f"hk-{tok}" in ln]
    evidence(f"5645h/F/{retiring}/{kind}", PROMISE, "gate", rc=r.rc, hang=r.hang, still=still, named=named[:3],
             warns=r.warns()[:3])
    assert not r.hang, f"hang on a {kind} at the other scope's source\n" + r.tail()
    assert still >= 1, "the shared entry was deleted\n" + r.tail()
    assert r.rc == 1 and len(named) == 1, f"expected exit 1 + named once, got rc={r.rc} named={named}\n" + r.tail()


@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK45H_T_mid_pipeline_failure_full_rollback(tmp_path, scope):
    """targets [claude, windsurf]; the windsurf hooks config is a DIRECTORY, so integration fails after the
    claude merge: the whole install rolls back (claude config, sidecar, lock, deployed files)."""
    tok = _tok(f"T-{scope}")
    s = _both(tmp_path, tok, {"type": "command", "command": f"echo hk-{tok}"})
    root = _root(s, scope)
    ws = s.w.home / (".codeium/windsurf/hooks.json" if scope == "user" else ".windsurf/hooks.json")
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "keep.txt").write_text("user\n")
    _pkg(s.w.pkgdir, {"type": "command", "command": f"echo hk2-{tok}"})
    m = root / "apm.yml"
    m.write_text(m.read_text().replace("targets: [claude]", "targets: [claude, windsurf]"))

    def state():
        out = {str(p): read_bytes(p) for p in (_cfg(s, "claude"), s.w.home / ".claude/apm-hooks.json",
                                              root / "apm.lock.yaml")}
        hooks = s.w.home / ".claude/hooks"
        out["tree"] = sorted(str(p.relative_to(hooks)) for p in hooks.rglob("*")) if hooks.is_dir() else []
        return out

    before = state()
    r = s.install(scope)
    after = state()
    changed = sorted(k for k in before if before[k] != after[k])
    evidence(f"5645h/T/{scope}", "P-LAW-transaction.failed_command_preserves_state", "gate", rc=r.rc,
             hang=r.hang, changed=changed, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if r.rc == 0:
        pytest.skip("N/A: the directory config did not fail the install at this ref")
    assert not changed, f"a failed install left partial state: {changed}\n" + r.tail()


def _bindings(s: Shared, needle: str) -> list[tuple[str, str]]:
    doc = json.loads((read_bytes(_cfg(s, "claude")) or b"{}").decode("utf-8-sig") or "{}")
    out = []
    for event, rows in (doc.get("hooks") or {}).items():
        for row in rows:
            if needle in json.dumps(row.get("hooks", [])):
                out.append((event, row.get("matcher", "")))
    return sorted(out)


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("updater", ["project", "user"])
@pytest.mark.parametrize("change", ["matcher", "event"])
def test_HK45H_T4_full_binding_keep(tmp_path, change, updater, phase):
    """#5659: both scopes ship 'echo t4' on PreToolUse/Bash; the updater moves it (same command) to matcher Read
    or event PostToolUse; the other scope retires. Exactly the updater's binding remains; no obsolete entry."""
    tok = _tok(f"T4-{change}-{updater}-{phase}")
    cmd = f"echo t4-{tok}"
    s = _both(tmp_path, tok, {"type": "command", "command": cmd})
    other = "user" if updater == "project" else "project"
    moved = s.w.iso.root / "moved" / "pkga"
    (moved / "hooks").mkdir(parents=True)
    (moved / ".apm/skills/s").mkdir(parents=True)
    (moved / "apm.yml").write_text("name: pkga\nversion: 1.1.0\n")
    (moved / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: a\n---\nb\n")
    event, matcher = ("PreToolUse", "Read") if change == "matcher" else ("PostToolUse", "Bash")
    (moved / "hooks/hooks.json").write_text(json.dumps(
        {"hooks": {event: [{"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]}]}}))
    s.manifest(updater, [str(moved)])
    ru = s.install(updater)
    mid = _bindings(s, cmd)
    r = s.uninstall(other) if phase == "uninstall" else s.drop(other)
    end = _bindings(s, cmd)
    evidence(f"5645h/T4/{change}/{updater}/{phase}", PROMISE, "gate", rcu=ru.rc, rc=r.rc, hang=r.hang, mid=mid,
             end=end, warns=r.warns()[:3])
    assert ru.rc == 0, ru.tail()
    assert (event, matcher) in mid, f"setup: the updater's new binding not deployed: {mid}\n" + ru.tail()
    assert not r.hang and r.rc == 0, r.tail()
    assert end == [(event, matcher)], f"#5659: expected only the updater's binding, got {end}\n" + r.tail()
