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


@pytest.mark.parametrize("action", ["install_drop", "uninstall"])
@pytest.mark.parametrize("kind", ["corrupt", "perm0000", "fifo", "dangling", "directory"])
@pytest.mark.parametrize("retiring", ["project", "user"])
def test_HK45H_L_other_scope_lock_hostile(tmp_path, retiring, kind, action):
    if kind == "perm0000" and os.geteuid() == 0:
        pytest.skip("N/A: root")
    tok = _tok(f"L-{retiring}-{kind}-{action}")
    s = _both(tmp_path, tok, {"type": "command", "command": f"echo hk-{tok}"})
    other = "user" if retiring == "project" else "project"
    lock = _root(s, other) / "apm.lock.yaml"
    cfg_before = read_bytes(_cfg(s, "claude"))
    _hostile(lock, kind, s.w.dot)
    try:
        if action == "uninstall":
            r = s.uninstall(retiring)
        else:
            s.manifest(retiring, [])
            r = s.install(retiring)
    finally:
        _restore(lock)
    named = _named_once(r, "apm.lock.yaml")
    still = _count(s, "claude", f"hk-{tok}")
    evidence(f"5645h/L/{retiring}/{kind}/{action}", PROMISE, "gate", rc=r.rc, hang=r.hang, still=still,
             cfg_same=read_bytes(_cfg(s, "claude")) == cfg_before, named=named[:3], warns=r.warns()[:3])
    assert not r.hang, "hang on a hostile other-scope lock\n" + r.tail()
    assert "Traceback" not in r.text, r.tail()
    assert still >= 1, "the other scope's entry was deleted\n" + r.tail()
    assert r.rc == 1, f"expected exit 1, got {r.rc}\n" + r.tail()
    assert len(named) == 1, f"the other-scope lock must be named exactly once, got {len(named)}: {named}\n" + r.tail()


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
