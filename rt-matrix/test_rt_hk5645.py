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


def _write_pkg(d: Path, inline: str, inline_only: bool = False) -> None:
    (d / "hooks/scripts").mkdir(parents=True, exist_ok=True)
    (d / ".apm/skills/s").mkdir(parents=True, exist_ok=True)
    (d / "apm.yml").write_text("name: pkga\nversion: 1.0.0\n")
    (d / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: a\n---\nb\n")
    (d / "hooks/scripts/pkga.py").write_text("print('ok')\n")
    rows = [{"matcher": "Bash", "hooks": [{"type": "command", "command": inline}]}]
    if not inline_only:
        rows.append({"matcher": "Read", "hooks": [
            {"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"}]})
    doc = {"hooks": {"PreToolUse": rows}}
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
@pytest.mark.parametrize("how", ["new_path", "in_place"])
def test_HK45_x_to_y_other_scope_retires(tmp_path, updater, phase, how):
    tok = _tok(f"xy-{updater}-{phase}-{how}")
    s = Shared(tmp_path, "inline", tok)
    other = "user" if updater == "project" else "project"
    X, Y = f"echo hkX-{tok}", f"echo hkY-{tok}"
    _write_pkg(s.w.pkgdir, X)
    for sc in ("project", "user"):
        s.manifest(sc, [str(s.w.pkgdir)])
        r = s.install(sc)
        assert r.rc == 0, r.tail()
    if how == "new_path":
        ydir = s.w.iso.root / "packages-y" / "pkga"
        _write_pkg(ydir, Y)
        s.manifest(updater, [str(ydir)])
    else:
        _write_pkg(s.w.pkgdir, Y)  # the shared local source edited in place
    ru = s.install(updater)
    assert ru.rc == 0, ru.tail()
    mid = _commands(s)
    r = s.uninstall(other) if phase == "uninstall" else s.drop(other)
    after = _commands(s)
    script = s.w.home / ".claude/hooks/pkga/hooks/scripts/pkga.py"
    script_entries = [c for c in after if "pkga.py" in c]
    evidence(f"5645/xy/{updater}/{phase}/{how}", PROMISE, "gate", rc=r.rc, hang=r.hang, mid=mid, after=after,
             ru=ru.text[-1500:],
             script=script.is_file(), warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert any(f"hkY-{tok}" in c for c in mid), f"setup: the updater's Y was never deployed: {mid}\n" + ru.tail()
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


@pytest.mark.parametrize("how", ["corrupt", "chmod_file", "missing_root"])
@pytest.mark.parametrize("retiring", ["project", "user"])
def test_HK45_unreadable_other_source_keeps_and_names(tmp_path, retiring, how):
    if os.geteuid() == 0:
        pytest.skip("N/A: root reads chmod 000")
    tok = _tok(f"un-{retiring}-{how}")
    s = Shared(tmp_path, "inline", tok)
    other = "user" if retiring == "project" else "project"
    X = f"echo hkX-{tok}"
    _write_pkg(s.w.pkgdir, X, inline_only=True)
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
        hj = src / "hooks" / "hooks.json"
        assert hj.is_file() or how == "missing_root", f"setup: {hj} missing"
        if how == "corrupt":
            hj.write_text('{"hooks": {"PreToolUse": [ ')
        elif how == "chmod_file":
            os.chmod(hj, 0)
            locked.append(hj)
        else:
            shutil.rmtree(src)
    rroot = _root(s, retiring)
    try:
        r = s.uninstall(retiring)
    finally:
        for p in locked:
            os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)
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


# ---------------------------------------------------------------- data-loss cells (QL, after #5645)
def _mkpkg(root: Path, name: str, commands: list[str]) -> Path:
    d = root / "pk" / name
    (d / "hooks/scripts").mkdir(parents=True, exist_ok=True)
    (d / ".apm/skills" / name).mkdir(parents=True, exist_ok=True)
    (d / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n")
    (d / ".apm/skills" / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: a\n---\nb\n")
    (d / "hooks/scripts" / f"{name}.py").write_text("print('ok')\n")
    doc = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": c}
                                                                   for c in commands]}]}}
    (d / "hooks/hooks.json").write_text(json.dumps(doc, indent=2))
    return d


def _sidecar(s: Shared) -> str:
    return (read_bytes(s.w.home / ".claude/apm-hooks.json") or b"").decode("utf-8", "replace")


GONLY = {"claude_project_dir": "echo $CLAUDE_PROJECT_DIR-{t}", "settings_text": "echo .claude/settings.json-{t}",
         "braced_project_dir": "echo ${{CLAUDE_PROJECT_DIR}}-{t}"}


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("cmd", sorted(GONLY))
def test_HK45_dl1_g_only_entry_survives_home_project_retirement(tmp_path, cmd, phase):
    tok = _tok(f"dl1-{cmd}-{phase}")
    s = Shared(tmp_path, "inline", tok)
    gtext = GONLY[cmd].format(t=tok)
    gpkg = _mkpkg(s.w.iso.root, "pkgg", [gtext])
    hpkg = _mkpkg(s.w.iso.root, "pkgh", [f"echo pkgh-{tok}", "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgh.py"])
    s.manifest("user", [str(gpkg)])
    r1 = s.install("user")
    s.manifest("project", [str(hpkg)])
    r2 = s.install("project")
    assert r1.rc == 0 and r2.rc == 0, r1.tail() + r2.tail()
    g_before = [c for c in _commands(s) if tok in c and "pkgh" not in c]
    side_before = gtext in _sidecar(s) or json.dumps(gtext)[1:-1] in _sidecar(s)
    if phase == "uninstall":
        r = s.w.apm("uninstall", str(hpkg), cwd=s.w.home)
    else:
        s.manifest("project", [])
        r = s.install("project")
    after = _commands(s)
    side = _sidecar(s)
    side_after = gtext in side or json.dumps(gtext)[1:-1] in side
    evidence(f"5645/dl1/{cmd}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang, g_before=g_before, after=after,
             side_before=side_before, side_after=side_after, warns=r.warns()[:3])
    assert g_before and side_before, "setup: the -g entry or sidecar row missing\n" + r1.tail()
    assert not r.hang and r.rc == 0, r.tail()
    assert all(c in after for c in g_before), f"the -g-only entry was deleted: {after}\n" + r.tail()
    assert side_after, "the -g sidecar row was deleted\n" + r.tail()
    assert not any(f"pkgh-{tok}" in c or "pkgh.py" in c for c in after), f"pkgh left behind: {after}\n" + r.tail()


def _flip_codex(s: Shared, scope: str) -> None:
    m = _root(s, scope) / "apm.yml"
    m.write_text(m.read_text().replace("targets: [claude]", "targets: [codex]"))


@pytest.mark.parametrize("action", ["uninstall", "cleanup"])
@pytest.mark.parametrize("flipped", ["user", "project"])
@pytest.mark.parametrize("pkgs", ["same", "distinct"])
def test_HK45_dl2_target_flip_without_reinstall_keeps_recorded_entries(tmp_path, pkgs, flipped, action):
    tok = _tok(f"dl2-{pkgs}-{flipped}-{action}")
    s = Shared(tmp_path, "inline", tok)
    other = "project" if flipped == "user" else "user"
    a = _mkpkg(s.w.iso.root, "pkga2", [f"echo a2-{tok}", "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga2.py"])
    b = a if pkgs == "same" else _mkpkg(s.w.iso.root, "pkgb2",
                                        [f"echo b2-{tok}", "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgb2.py"])
    s.manifest(flipped, [str(a)])
    r1 = s.install(flipped)
    a_only = _commands(s)
    a_side = _sidecar(s)
    s.manifest(other, [str(b)])
    r2 = s.install(other)
    assert r1.rc == 0 and r2.rc == 0, r1.tail() + r2.tail()
    both = _commands(s)
    _flip_codex(s, flipped)
    if action == "uninstall":
        r = s.run(other, "uninstall", str(b))
    else:
        s.manifest(other, [])
        r = s.install(other)
    after = _commands(s)
    missing = [c for c in a_only if c not in after]
    evidence(f"5645/dl2/{pkgs}/{flipped}/{action}", PROMISE, "gate", rc=r.rc, hang=r.hang, a_only=a_only,
             both=both, after=after, missing=missing, a_side_rows=a_side.count("_apm_source"),
             side_after_rows=_sidecar(s).count("_apm_source"), warns=r.warns()[:3])
    assert a_only, "setup: the first scope deployed nothing\n" + r1.tail()
    assert not r.hang, r.tail()
    assert not missing, (f"{flipped}'s still-recorded claude entries were deleted by the {other} {action}: "
                         f"{missing}\n" + r.tail())


@pytest.mark.parametrize("phase", ["drop", "uninstall"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK45_genuine_orphan_still_retired(tmp_path, scope, phase):
    """A package removed from one scope whose marker no dependency re-renders is retired: no leak."""
    tok = _tok(f"orph-{scope}-{phase}")
    s = Shared(tmp_path, "inline", tok)
    other = "user" if scope == "project" else "project"
    _write_pkg(s.w.pkgdir, f"echo hkX-{tok}")
    keep = _mkpkg(s.w.iso.root, "pkgk", [f"echo keep-{tok}"])
    s.manifest(other, [str(keep)])
    r0 = s.install(other)
    s.manifest(scope, [str(s.w.pkgdir)])
    r1 = s.install(scope)
    assert r0.rc == 0 and r1.rc == 0, r0.tail() + r1.tail()
    before = _commands(s)
    if phase == "drop":
        s.manifest(scope, [])
        r = s.install(scope)
    else:
        r = s.uninstall(scope)
    after = _commands(s)
    side = _sidecar(s)
    evidence(f"5645/orphan/{scope}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang, before=before, after=after,
             side_has=f"hkX-{tok}" in side, warns=r.warns()[:3])
    assert any(f"hkX-{tok}" in c for c in before), "setup: pkga not deployed\n" + r1.tail()
    assert not r.hang and r.rc == 0, r.tail()
    assert not any(f"hkX-{tok}" in c or "pkga.py" in c for c in after), f"orphan entries leaked: {after}\n" + r.tail()
    assert f"hkX-{tok}" not in side, "the orphan's sidecar row leaked\n" + r.tail()
    assert any(f"keep-{tok}" in c for c in after), f"the other scope's entry was removed: {after}\n" + r.tail()


@pytest.mark.parametrize("updater", ["project", "user"])
def test_HK45_named_install_keeps_moved_same_name_dep(tmp_path, updater):
    """`apm install X` (unrelated) after the same-name dep Y moved to a new local path: Y's entries survive."""
    tok = _tok(f"named-{updater}")
    s = Shared(tmp_path, "inline", tok)
    _write_pkg(s.w.pkgdir, f"echo hkY-{tok}")
    for sc in ("project", "user"):
        s.manifest(sc, [str(s.w.pkgdir)])
        r = s.install(sc)
        assert r.rc == 0, r.tail()
    before = _commands(s)
    moved = s.w.iso.root / "packages-moved" / "pkga"
    _write_pkg(moved, f"echo hkY-{tok}")
    s.manifest(updater, [str(moved)])
    x = _mkpkg(s.w.iso.root, "pkgx", [f"echo x-{tok}"])
    r = s.run(updater, "install", "--no-policy", str(x))
    after = _commands(s)
    lost = [c for c in before if c not in after]
    evidence(f"5645/named/{updater}", PROMISE, "gate", rc=r.rc, hang=r.hang, before=before, after=after, lost=lost,
             out=r.text[-1200:])
    assert not r.hang and r.rc == 0, r.tail()
    assert any(f"x-{tok}" in c for c in after), f"X was not deployed: {after}\n" + r.tail()
    assert not lost, f"Y's entries were deleted by a named install of X: {lost}\n" + r.tail()
