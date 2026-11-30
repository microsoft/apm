"""#5645 (fixes #5641) cells. -g and a HOME-rooted project share ~/.claude/settings.json.

(1) x_to_y: both scopes ship pkga with an identical inline hook X (+ a script hook). One scope updates pkga to
    ship Y instead of X; then the OTHER scope retires (uninstall | drop). Y kept, X removed, the shared
    script file and the updater's script entry intact. rc 0.
(2) unreadable_source (R130): both scopes ship identical inline X; the other scope's installed source of the
    marker is unreadable (chmod 000 | removed); this scope uninstalls. X KEPT, the rest of the uninstall
    committed (this scope's dep and lock row gone), exit NON-ZERO, the kept entry named exactly once with a
    reason + remedy, and the other scope's apm.yml / lock byte-identical.
(3) noop_prune: a project (or HOME-rooted project) whose .claude/settings.json is a user-owned link APM never
    wrote; `apm prune` with nothing to prune (and with a hookless orphan): exit 0, link and target untouched.
Promise: P-OWN-install-scope-authority (+ P-LAW-links.preserve_user_links for (3)).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hk5598s import Shared

PROMISE = "P-OWN-install-scope-authority"


def _tok(s: str) -> str:
    return "x" + str(abs(hash(s)) % 10**9)


def _write_pkg(d: Path, inline: str) -> None:
    (d / "hooks/scripts").mkdir(parents=True, exist_ok=True)
    (d / ".apm/skills/s").mkdir(parents=True, exist_ok=True)
    (d / "apm.yml").write_text("name: pkga\nversion: 1.0.0\n")
    (d / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: a\n---\nb\n")
    (d / "hooks/scripts/pkga.py").write_text("print('ok')\n")
    doc = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": inline},
        {"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"}]}]}}
    (d / "hooks/hooks.json").write_text(json.dumps(doc, indent=2))


def _commands(s: Shared) -> list[str]:
    cfg = read_bytes(s.w.home / ".claude/settings.json") or b"{}"
    doc = json.loads(cfg.decode("utf-8-sig") or "{}")
    out = []
    for rows in (doc.get("hooks") or {}).values():
        for row in rows:
            for h in row.get("hooks", []):
                out.append(h.get("command", ""))
    return out


def _root(s: Shared, scope: str) -> Path:
    return s.w.home if scope == "project" else s.gdir


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("updater", ["project", "user"])
def test_HK45_x_to_y_other_scope_retires(tmp_path, updater, phase):
    tok = _tok(f"xy-{updater}-{phase}")
    s = Shared(tmp_path, "inline", tok)
    other = "user" if updater == "project" else "project"
    X, Y = f"echo hkX-{tok}", f"echo hkY-{tok}"
    _write_pkg(s.w.pkgdir, X)
    ydir = s.w.iso.root / "packages-y" / "pkga"
    _write_pkg(ydir, Y)
    for sc in ("project", "user"):
        s.manifest(sc, [str(s.w.pkgdir)])
        r = s.install(sc)
        assert r.rc == 0, r.tail()
    s.manifest(updater, [str(ydir)])
    ru = s.install(updater)
    assert ru.rc == 0, ru.tail()
    mid = _commands(s)
    r = s.uninstall(other) if phase == "uninstall" else s.drop(other)
    after = _commands(s)
    script = s.w.home / ".claude/hooks/pkga/hooks/scripts/pkga.py"
    script_entries = [c for c in after if "pkga.py" in c]
    evidence(f"5645/xy/{updater}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang, mid=mid, after=after,
             script=script.is_file(), warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert any(f"hkY-{tok}" in c for c in after), f"Y was removed: {after}\n" + r.tail()
    assert not any(f"hkX-{tok}" in c for c in after), f"X left behind: {after}\n" + r.tail()
    assert script.is_file(), "the shared script was deleted\n" + r.tail()
    assert script_entries, f"the updater's script entry was removed: {after}\n" + r.tail()


def _sources(root: Path) -> list[Path]:
    hits = []
    mods = root / "apm_modules"
    for dp, dn, _fn in os.walk(mods):
        if Path(dp).name == "pkga":
            hits.append(Path(dp))
            dn[:] = []
    return hits


@pytest.mark.parametrize("how", ["chmod000", "removed"])
@pytest.mark.parametrize("retiring", ["project", "user"])
def test_HK45_unreadable_other_source_keeps_and_names(tmp_path, retiring, how):
    if os.geteuid() == 0:
        pytest.skip("N/A: root reads chmod 000")
    tok = _tok(f"un-{retiring}-{how}")
    s = Shared(tmp_path, "inline", tok)
    other = "user" if retiring == "project" else "project"
    X = f"echo hkX-{tok}"
    _write_pkg(s.w.pkgdir, X)
    for sc in ("project", "user"):
        s.manifest(sc, [str(s.w.pkgdir)])
        r = s.install(sc)
        assert r.rc == 0, r.tail()
    oroot = _root(s, other)
    other_state = {p: read_bytes(oroot / p) for p in ("apm.yml", "apm.lock.yaml")}
    srcs = _sources(oroot)
    assert srcs, "setup: the other scope's installed source not found"
    locked = []
    for src in srcs:
        hooks = src / "hooks"
        if how == "removed":
            shutil.rmtree(hooks, ignore_errors=True)
        else:
            os.chmod(hooks, 0)
            locked.append(hooks)
    rroot = _root(s, retiring)
    try:
        r = s.uninstall(retiring)
    finally:
        for p in locked:
            os.chmod(p, stat.S_IRWXU)
    after = _commands(s)
    lock_after = (read_bytes(rroot / "apm.lock.yaml") or b"").decode()
    manifest_after = (read_bytes(rroot / "apm.yml") or b"").decode()
    named = [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and (f"hkX-{tok}" in ln or "pkga" in ln)
             and ("kept" in ln.lower() or "keep" in ln.lower() or "cannot" in ln.lower() or "unreadable" in ln.lower())]
    other_same = {p: read_bytes(oroot / p) for p in other_state} == other_state
    evidence(f"5645/unreadable/{retiring}/{how}", PROMISE, "gate", rc=r.rc, hang=r.hang, after=after,
             named=named[:3], other_same=other_same, dep_gone="pkga" not in manifest_after,
             lock_row_gone="pkga" not in lock_after, warns=r.warns()[:4])
    assert not r.hang, r.tail()
    assert any(f"hkX-{tok}" in c for c in after), f"X removed though the other scope may own it: {after}\n" + r.tail()
    assert "pkga" not in manifest_after and "pkga" not in lock_after, "the rest of the uninstall was not committed\n" + r.tail()
    assert other_same, "the other scope's apm.yml / lock changed\n" + r.tail()
    assert r.rc not in (0, None), "exit 0 although an entry was kept unverified\n" + r.tail()
    assert len(named) == 1, f"kept entry must be named exactly once, got {len(named)}: {named}\n" + r.tail()
    assert any(w in named[0].lower() for w in ("run ", "fix", "restore", "then", "retry")), \
        f"no remedy on the kept-entry line: {named[0]}\n" + r.tail()


@pytest.mark.parametrize("orphan", ["noop", "hookless_orphan"])
@pytest.mark.parametrize("scope", ["project", "home_root"])
def test_HK45_noop_prune_linked_settings(tmp_path, scope, orphan):
    w = World(tmp_path, scope)
    w.pkg(None)
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    cfg = w.cfg()
    if cfg.exists() or cfg.is_symlink():
        cfg.unlink()
    target = w.dot / "settings.json"
    target.write_text(json.dumps({"model": "x", "permissions": {"allow": ["Bash(ls)"]}}, indent=2) + "\n")
    os.symlink(target, cfg)
    if orphan == "hookless_orphan":
        w.manifest(deps=[])
    before = target.read_bytes()
    r = w.apm("prune")
    evidence(f"5645/prune/{scope}/{orphan}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             link_kept=cfg.is_symlink(), target_same=read_bytes(target) == before, warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert cfg.is_symlink() and os.readlink(cfg) == str(target), "the user's link was replaced\n" + r.tail()
    assert read_bytes(target) == before, "the link target changed\n" + r.tail()
    assert r.rc == 0, "a no-op prune refused a never-written linked config\n" + r.tail()
