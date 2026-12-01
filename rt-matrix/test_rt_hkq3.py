"""Queued hook PRs after #5645: #5660 (R94d kept-entry scripts), #5622 (FIFO/link/dir other-scope lock,
windsurf -g foreign link naming, read-only local package #5544), #5656 (R138 root-local retirement).

Common oracle: no hang, no Traceback, and NO DANGLING ENTRY: every remaining hook command that names a
deployed script under the harness root points at a file that exists.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hk5598s import Shared
from test_rt_hk5645 import _mkpkg, _root

P_OWN = "P-LAW-ownership.preserve_unowned"
SCRIPT_RE = re.compile(r"((?:\$HOME/)?\.(?:claude|cursor|agents|gemini|windsurf)/hooks/[^\s\"']+)")


def _walk_cmds(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("command", "bash", "powershell") and isinstance(v, str):
                out.append(v)
            else:
                _walk_cmds(v, out)
    elif isinstance(o, list):
        for v in o:
            _walk_cmds(v, out)
    return out


def _cmds(cfg: Path) -> list[str]:
    try:
        doc = json.loads((read_bytes(cfg) or b"{}").decode("utf-8-sig") or "{}")
    except ValueError:
        return []
    return _walk_cmds(doc, [])


def _dangling(w: World, cfg: Path) -> list[str]:
    bad = []
    for c in _cmds(cfg):
        for m in SCRIPT_RE.findall(c):
            rel = m.replace("$HOME/", "")
            p = (w.home if m.startswith("$HOME") else w.base) / rel
            if not (p.exists() or p.is_symlink()):
                bad.append(c)
        for m in re.findall(r"\./hooks/[^\s\"']+", c):
            p = cfg.parent / m
            if not (p.exists() or p.is_symlink()):
                bad.append(c)
    return bad


def _two_script_pkg(w: World):
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/a.py", "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/b.py"],
          scripts=("hooks/scripts/a.py", "hooks/scripts/b.py"))


def _edit_entry(cfg: Path, needle: str) -> None:
    doc = json.loads(cfg.read_text())

    def walk(o):
        if isinstance(o, dict):
            for k, v in list(o.items()):
                if k in ("command", "bash") and isinstance(v, str) and needle in v:
                    o[k] = v + " --user-flag"
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(doc)
    cfg.write_text(json.dumps(doc, indent=2))


def _act(w: World, phase: str):
    if phase == "uninstall":
        return w.uninstall()
    w.pkg(None, version="1.1.0")
    return w.install()


# ------------------------------------------------------------------ #5660 R94d
@pytest.mark.parametrize("target", ["claude", "cursor", "antigravity"])
@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("script", ["regular", "link", "fifo", "edited"])
def test_HK60_kept_entry_script_kinds(tmp_path, script, phase, target):
    from hk_harness import ROOT

    w = World(tmp_path, "project", targets=(target,))
    _two_script_pkg(w)
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    cfg = w.cfg(target)
    _edit_entry(cfg, "a.py")
    hroot = w.base / ROOT[target]
    a = next(iter(hroot.rglob("a.py")))
    b = next(iter(hroot.rglob("b.py")))
    b_entry_before = [c for c in _cmds(cfg) if "b.py" in c]
    user = w.dot / "user-a.py"
    user.write_text("print('user')\n")
    if script == "link":
        a.unlink()
        os.symlink(user, a)
    elif script == "fifo":
        a.unlink()
        os.mkfifo(a)
    elif script == "edited":
        a.write_text(a.read_text() + "# user edit\n")
    a_before = None if script == "fifo" else read_bytes(a)
    r = _act(w, phase)
    kept = [c for c in _cmds(cfg) if "a.py" in c]
    a_ok = (a.is_fifo() if script == "fifo" else (a.is_symlink() if script == "link" else read_bytes(a) == a_before))
    dangling = _dangling(w, cfg)
    evidence(f"5660/kept/{target}/{script}/{phase}", P_OWN, "gate", rc=r.rc, hang=r.hang, kept=kept, a_ok=a_ok,
             b_gone=not b.exists(), user_same=read_bytes(user) == b"print('user')\n", dangling=dangling,
             warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert kept, "the edited (kept) entry was removed\n" + r.tail()
    assert a_ok, "the kept entry's script was removed or changed\n" + r.tail()
    assert read_bytes(user) == b"print('user')\n", "a link target was written\n" + r.tail()
    if r.rc == 1:  # a refusal (preflight or transaction rollback) must change nothing
        assert b.exists() and [c for c in _cmds(cfg) if "b.py" in c] == b_entry_before, \
            "a refusal changed state (partial)\n" + r.tail()
    else:
        assert not [c for c in _cmds(cfg) if "b.py" in c], "the retired entry stayed\n" + r.tail()
        assert not b.exists(), "the retired entry's script leaked\n" + r.tail()
    assert not dangling, f"dangling entry: {dangling}\n" + r.tail()


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
def test_HK60_mixed_target_claims_independent(tmp_path, phase):
    w = World(tmp_path, "project", targets=("claude", "gemini", "windsurf"))
    w.hooked()
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    _edit_entry(w.cfg("claude"), "pkga.py")
    gem = w.cfg("gemini")
    gem.write_bytes(b'{"hooks": {,}\n')
    gem_before = gem.read_bytes()
    cur_before = [c for c in _cmds(w.cfg("windsurf")) if "pkga.py" in c]
    r = _act(w, phase)
    claude_kept = [c for c in _cmds(w.cfg("claude")) if "pkga.py" in c]
    cursor_left = [c for c in _cmds(w.cfg("windsurf")) if "pkga.py" in c]
    claude_script = [p for p in (w.base / ".claude/hooks").rglob("pkga.py")]
    cursor_script = [p for p in (w.base / ".windsurf/hooks").rglob("pkga.py")] if (w.base / ".windsurf/hooks").is_dir() else []
    dangling = _dangling(w, w.cfg("claude"))
    evidence(f"5660/mixed/{phase}", P_OWN, "gate", rc=r.rc, hang=r.hang, claude_kept=claude_kept,
             claude_script=[str(p) for p in claude_script], cursor_before=cur_before, cursor_left=cursor_left,
             cursor_script=[str(p) for p in cursor_script], gem_same=gem.read_bytes() == gem_before,
             dangling=dangling, warns=r.warns()[:4])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert gem.read_bytes() == gem_before, "the malformed gemini config was rewritten\n" + r.tail()
    assert claude_kept and claude_script, "claude's kept entry or its script was removed\n" + r.tail()
    assert not dangling, f"dangling claude entry: {dangling}\n" + r.tail()
    assert cur_before, "setup: windsurf deployed nothing"
    if r.rc == 1:
        assert cursor_left == cur_before, "a refused uninstall changed windsurf\n" + r.tail()
    else:
        assert not cursor_left and not cursor_script, "windsurf's claims were not retired independently\n" + r.tail()


# ------------------------------------------------------------------ #5622
@pytest.mark.parametrize("action", ["install", "uninstall"])
@pytest.mark.parametrize("kind", ["fifo", "link_fifo", "link_dir", "dir"])
@pytest.mark.parametrize("acting", ["project", "user"])
def test_HK22_other_scope_lock_special(tmp_path, acting, kind, action):
    s = Shared(tmp_path, "inline", f"l22{acting}{kind}{action}")
    s.w.pkg([f"echo l22-{acting}{kind}{action}"])
    for sc in ("project", "user"):
        s.manifest(sc, [str(s.w.pkgdir)])
        assert s.install(sc).rc == 0
    other = "user" if acting == "project" else "project"
    lock = _root(s, other) / "apm.lock.yaml"
    saved = lock.read_bytes()
    lock.unlink()
    if kind == "fifo":
        os.mkfifo(lock)
    elif kind == "dir":
        lock.mkdir()
    elif kind == "link_fifo":
        os.mkfifo(s.w.dot / "l.fifo")
        os.symlink(s.w.dot / "l.fifo", lock)
    else:
        (s.w.dot / "ldir").mkdir()
        os.symlink(s.w.dot / "ldir", lock)
    cfg = s.w.home / ".claude/settings.json"
    other_entries = _cmds(cfg)
    other_files = {n: read_bytes(_root(s, other) / n) for n in ("apm.yml",)}
    if action == "uninstall":
        r = s.uninstall(acting)
    else:
        s.w.pkg([f"echo l22b-{acting}{kind}{action}"], version="1.1.0")
        r = s.install(acting)
    still = [c for c in other_entries if c in _cmds(cfg)]
    same_kind = (lock.is_fifo() if kind == "fifo" else lock.is_dir() if kind == "dir" else lock.is_symlink())
    evidence(f"5622/lock/{acting}/{kind}/{action}", P_OWN, "gate", rc=r.rc, hang=r.hang, still=len(still),
             same_kind=same_kind, other_same={n: read_bytes(_root(s, other) / n) for n in other_files} == other_files,
             warns=r.warns()[:3])
    _ = saved
    assert not r.hang, "hang on a special other-scope lock\n" + r.tail()
    assert "Traceback" not in r.text, r.tail()
    assert same_kind, "the other scope's lock object was replaced\n" + r.tail()
    assert still, "the other scope's entries were deleted\n" + r.tail()


def test_HK22_windsurf_g_foreign_link_named_once(tmp_path):
    if os.name == "nt" or not shutil.which("sudo") or subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        pytest.skip("N/A: no passwordless sudo")
    w = World(tmp_path, "user", targets=("windsurf",), mkdirs=False)
    cfg = w.home / ".codeium/windsurf/hooks.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    fdir = w.dot / "f"
    fdir.mkdir()
    tgt = fdir / "hooks.json"
    tgt.write_text("{}\n")
    os.chmod(tgt, 0o666)
    os.chmod(fdir, 0o777)
    subprocess.run(["sudo", "-n", "chown", "-R", "65534", str(fdir)], check=True)
    os.symlink(tgt, cfg)
    w.hooked()
    w.manifest()
    r = w.install()
    full = str(cfg)
    tilde = "~/" + str(cfg.relative_to(w.home))
    lines = [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and (full in ln or tilde in ln)]
    short = [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and "hooks.json" in ln]
    evidence("5622/windsurf-foreign", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             full_lines=lines[:3], short_lines=short[:3], tgt_same=tgt.read_text() == "{}\n", link=cfg.is_symlink())
    assert not r.hang, r.tail()
    assert tgt.read_text() == "{}\n" and cfg.is_symlink(), "the foreign target was written or the link replaced\n" + r.tail()
    assert r.rc not in (0, None), "a foreign-owned link target was not refused\n" + r.tail()
    assert len(lines) == 1, f"the full path must be named exactly once, got {len(lines)}: {short}\n" + r.tail()


@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK22_read_only_local_package(tmp_path, scope):
    w = World(tmp_path, scope)
    w.hooked()
    w.manifest()
    for dp, dn, fn in os.walk(w.pkgdir):
        for f in fn:
            os.chmod(Path(dp) / f, 0o444)
        for d in dn:
            os.chmod(Path(dp) / d, 0o555)
    os.chmod(w.pkgdir, 0o555)
    try:
        r = w.install()
        deployed = bool(list((w.base / ".claude/hooks").rglob("pkga.py"))) if (w.base / ".claude/hooks").is_dir() else False
        ru = w.uninstall() if r.rc == 0 else r
    finally:
        for dp, dn, fn in os.walk(w.pkgdir):
            os.chmod(dp, 0o755)
            for f in fn:
                os.chmod(Path(dp) / f, 0o644)
    evidence(f"5622/readonly/{scope}", "P-OWN-install-scope-authority", "gate", rc=r.rc, rcu=ru.rc, hang=r.hang,
             deployed=deployed, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert "missing required argument" not in r.text, "#5544 open() flags crash\n" + r.tail()
    assert r.rc == 0 and deployed, "a read-only local package did not install\n" + r.tail()
    assert ru.rc == 0, "uninstall of a read-only local package failed\n" + ru.tail()


# ------------------------------------------------------------------ #5656 R138
@pytest.mark.parametrize("phase", ["uninstall", "drop"])
def test_HK56_same_basename_dep_scripts(tmp_path, phase):
    w = World(tmp_path, "project")
    a = _mkpkg(w.iso.root, "depa", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/run.py"])
    b = _mkpkg(w.iso.root, "depb", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/run.py"])
    for d in (a, b):
        (d / "hooks/scripts/run.py").write_text(f"print('{d.name}')\n")
    w.manifest(deps=[str(a), str(b)])
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    runs = {p.parent.parent.parent.name: p for p in (w.base / ".claude/hooks").rglob("run.py")}
    if phase == "uninstall":
        r = w.apm("uninstall", str(a))
    else:
        w.manifest(deps=[str(b)])
        r = w.install()
    left = sorted(str(p.relative_to(w.base)) for p in (w.base / ".claude/hooks").rglob("run.py"))
    cmds = _cmds(w.cfg())
    dangling = _dangling(w, w.cfg())
    evidence(f"5656/basename/{phase}", P_OWN, "gate", rc=r.rc, hang=r.hang, before=sorted(runs), left=left,
             cmds=cmds, dangling=dangling, warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert any("depb" in x for x in left) and not any("depa" in x for x in left), f"wrong run.py retired: {left}"
    assert len([c for c in cmds if "run.py" in c]) == 1, f"expected exactly depb's entry: {cmds}"
    assert not dangling, f"dangling entry: {dangling}\n" + r.tail()


def _root_local(w: World, tok: str) -> None:
    h = w.base / ".apm/hooks"
    (h / "scripts").mkdir(parents=True, exist_ok=True)
    (h / "scripts" / f"own{tok}.sh").write_text("#!/bin/bash\nexit 0\n")
    (h / "home.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": f"bash ./scripts/own{tok}.sh"}]}]}}))


@pytest.mark.parametrize("retire", ["dep", "root"])
def test_HK56_dep_marker_collides_with_root_marker(tmp_path, retire):
    """The project is named 'p' and a local dep dir is also named 'p' (both could mark _local/p)."""
    tok = "c" + retire
    w = World(tmp_path, "project")
    _root_local(w, tok)
    dep = _mkpkg(w.iso.root / "x", "p", [f"echo dep-{tok}"])
    w.manifest(deps=[str(dep)])
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    before = _cmds(w.cfg())
    evidence(f"5656/collide-setup/{retire}", P_OWN, "info", rc=r0.rc, before=before, warns=r0.warns()[:4])
    if retire == "dep":
        r = w.apm("uninstall", str(dep))
        want_gone, want_kept = f"dep-{tok}", f"own{tok}"
    else:
        shutil.rmtree(w.base / ".apm/hooks")
        r = w.install()
        want_gone, want_kept = f"own{tok}", f"dep-{tok}"
    after = _cmds(w.cfg())
    dangling = _dangling(w, w.cfg())
    evidence(f"5656/collide/{retire}", P_OWN, "gate", rc=r.rc, hang=r.hang, before=before, after=after,
             dangling=dangling, warns=r.warns()[:3])
    assert any(want_kept in c for c in before) and any(want_gone in c for c in before), f"setup: {before}"
    assert not r.hang and r.rc == 0, r.tail()
    assert any(want_kept in c for c in after), f"{want_kept} was removed by retiring the other: {after}\n" + r.tail()
    assert not any(want_gone in c for c in after), f"{want_gone} leaked: {after}\n" + r.tail()
    assert not dangling, f"dangling entry: {dangling}\n" + r.tail()


@pytest.mark.parametrize("phase", ["install", "uninstall"])
@pytest.mark.parametrize("shape", ["dir0000", "json0000", "malformed", "fifo", "dangling", "socket"])
def test_HK56_unreadable_root_wipes_with_one_warning(tmp_path, shape, phase):
    if os.geteuid() == 0 and shape.endswith("0000"):
        pytest.skip("N/A: root")
    tok = "u" + phase + shape
    w = World(tmp_path, "project")
    _root_local(w, tok)
    w.hooked()
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    hooks = w.base / ".apm/hooks"
    hj = hooks / "home.json"
    restore = None
    if shape == "dir0000":
        os.chmod(hooks, 0)
        restore = hooks
    elif shape == "json0000":
        os.chmod(hj, 0)
        restore = hj
    elif shape == "malformed":
        hj.write_text('{"hooks": {,}')
    else:
        hj.unlink()
        if shape == "fifo":
            os.mkfifo(hj)
        elif shape == "dangling":
            os.symlink(w.dot / "missing.json", hj)
        else:
            import socket as _sk
            cwd = os.getcwd()
            os.chdir(hooks)
            try:
                sk = _sk.socket(_sk.AF_UNIX, _sk.SOCK_STREAM)
                sk.bind("home.json")
                _SOCKS.append(sk)
            finally:
                os.chdir(cwd)
    try:
        r = w.install() if phase == "install" else w.uninstall()
    finally:
        if restore is not None:
            os.chmod(restore, stat.S_IRWXU)
    after = _cmds(w.cfg())
    warn = [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and ".apm/hooks" in ln]
    kept = any(f"own{tok}" in c for c in after)
    dangling = _dangling(w, w.cfg())
    evidence(f"5656/unreadable/{shape}/{phase}", P_OWN, "gate", rc=r.rc, hang=r.hang, kept=kept, warn=warn[:3],
             dangling=dangling, warns=r.warns()[:4])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if phase == "install":
        assert not kept, f"R138: the unreadable root's entries were not wiped: {after}"
    assert len(warn) == 1, f"R138: expected exactly one line naming .apm/hooks, got {warn}\n" + r.tail()
    assert not dangling, f"dangling entry: {dangling}\n" + r.tail()


_SOCKS: list = []
