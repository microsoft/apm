"""#5654 (dl1 #5650, dl2 #5651, prune ownership) cells. Imported: dl1, dl2, no-op prune (from test_rt_hk5645).

S  sibling: user files next to / inside APM's deploy dirs survive uninstall, drop and prune at project,
   HOME root and -g (byte-identical).
K  kinds: at a prune path the user put a link (dir, file) or a FIFO: no hang, the link target never deleted
   or written, user bytes kept.
O  other scope: a HOME-root prune of its orphan keeps the -g scope's entries and files (distinct package, and
   the same package recorded by -g).
C  corrupt sidecar on prune: no hang / no traceback; exit recorded for the per-ref compare with v0.39.2;
   settings.json user keys kept.
E  edited orphan (R137(b)): on drop and prune the kept edited file is named EXACTLY once ([!] + remedy),
   bytes kept, exit 0 (R132r class 3; the lock row drop ships, R134p).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hk5598s import Shared
from test_rt_hk5645 import (  # noqa: F401  (collected here as #5654 cells)
    _commands,
    _mkpkg,
    test_HK45_dl1_g_only_entry_survives_home_project_retirement,
    test_HK45_dl2_target_flip_without_reinstall_keeps_recorded_entries,
    test_HK45_noop_prune_linked_settings,
)

P = "P-LAW-ownership.preserve_unowned"
USER = {"model": "x", "permissions": {"allow": ["Bash(ls)"]}}


def _setup(tmp_path, scope):
    w = World(tmp_path, scope)
    w.hooked()
    w.manifest()
    r = w.install()
    assert r.rc == 0, r.tail()
    return w


def _orphan(w):
    w.manifest(deps=[])


def _act(w, phase):
    if phase == "uninstall":
        return w.uninstall()
    if phase == "drop":
        w.manifest(deps=[])
        return w.install()
    _orphan(w)
    return w.apm("prune")


def _deployed(w, rel_glob):
    return sorted(p for p in (w.base / ".claude").glob(rel_glob))


@pytest.mark.parametrize("scope,phase", [("project", "uninstall"), ("project", "drop"), ("project", "prune"),
                                         ("home_root", "uninstall"), ("home_root", "drop"), ("home_root", "prune"),
                                         ("user", "uninstall"), ("user", "drop")])
def test_HK54_S_sibling_user_files_survive(tmp_path, scope, phase):
    w = _setup(tmp_path, scope)
    c = w.base / ".claude"
    pk = next(iter(_deployed(w, "hooks/pkga")), None)
    assert pk is not None and pk.is_dir(), "setup: no ~/.claude/hooks/pkga dir"
    users = {c / "hooks/user-hook.sh": b"#!/bin/sh\necho mine\n", pk / "my-notes.txt": b"mine\n",
             c / "skills/mine/SKILL.md": b"---\nname: mine\ndescription: u\n---\nu\n",
             c / "skills/s/extra.md": b"user extra next to an APM skill\n"}
    for p, b in users.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    r = _act(w, phase)
    lost = [str(p.relative_to(w.base)) for p, b in users.items() if read_bytes(p) != b]
    evidence(f"5654/S/{scope}/{phase}", P, "gate", rc=r.rc, hang=r.hang, lost=lost, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not lost, f"user files deleted or changed: {lost}\n" + r.tail()


@pytest.mark.parametrize("kind", ["link_dir", "link_file", "fifo"])
@pytest.mark.parametrize("scope", ["project", "home_root"])
def test_HK54_K_special_kinds_at_prune_paths(tmp_path, scope, kind):
    w = _setup(tmp_path, scope)
    c = w.base / ".claude"
    tgt_dir = w.dot / "uskill"
    tgt_dir.mkdir()
    (tgt_dir / "SKILL.md").write_text("---\nname: s\ndescription: user\n---\nuser\n")
    tgt_file = w.dot / "uscript.py"
    tgt_file.write_text("print('user')\n")
    if kind == "link_dir":
        p = c / "skills/s"
        shutil.rmtree(p)
        os.symlink(tgt_dir, p)
    else:
        p = next(iter(_deployed(w, "hooks/pkga/hooks/scripts/pkga.py")))
        p.unlink()
        if kind == "link_file":
            os.symlink(tgt_file, p)
        else:
            os.mkfifo(p)
    before = {"dir": read_bytes(tgt_dir / "SKILL.md"), "file": read_bytes(tgt_file)}
    r = _act(w, "prune")
    after = {"dir": read_bytes(tgt_dir / "SKILL.md"), "file": read_bytes(tgt_file)}
    evidence(f"5654/K/{scope}/{kind}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             targets_same=after == before, still_link=p.is_symlink(), warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert after == before, "a link target was deleted or written by prune\n" + r.tail()
    assert tgt_dir.is_dir() and tgt_file.is_file(), "a link target was removed\n" + r.tail()


@pytest.mark.parametrize("pkgs", ["distinct", "same"])
def test_HK54_O_home_prune_keeps_g_scope(tmp_path, pkgs):
    s = Shared(tmp_path, "script", "o" + pkgs)
    g = _mkpkg(s.w.iso.root, "pkgg", ["echo g-o", "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgg.py"])
    h = g if pkgs == "same" else _mkpkg(s.w.iso.root, "pkgh", ["echo h-o", "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgh.py"])
    s.manifest("user", [str(g)])
    r1 = s.install("user")
    g_only = _commands(s)
    g_files = sorted(str(p) for p in (s.w.home / ".claude/hooks/pkgg").rglob("*") if p.is_file())
    s.manifest("project", [str(h)])
    r2 = s.install("project")
    assert r1.rc == 0 and r2.rc == 0, r1.tail() + r2.tail()
    s.manifest("project", [])
    r = s.w.apm("prune", cwd=s.w.home)
    after = _commands(s)
    lost = [x for x in g_only if x not in after]
    files_lost = [f for f in g_files if not Path(f).is_file()]
    evidence(f"5654/O/{pkgs}", "P-OWN-install-scope-authority", "gate", rc=r.rc, hang=r.hang, g_only=g_only,
             after=after, lost=lost, files_lost=files_lost, warns=r.warns()[:3])
    assert g_only and g_files, "setup: -g deployed nothing"
    assert not r.hang and r.rc == 0, r.tail()
    assert not lost and not files_lost, f"the HOME prune removed -g state: {lost} {files_lost}\n" + r.tail()
    if pkgs == "distinct":
        assert not any("h-o" in x or "pkgh.py" in x for x in after), f"the orphan was not pruned: {after}\n" + r.tail()


@pytest.mark.parametrize("scope", ["project", "home_root"])
def test_HK54_C_corrupt_sidecar_on_prune(tmp_path, scope):
    w = World(tmp_path, scope)
    w.hooked()
    w.manifest()
    w.cfg().write_text(json.dumps(USER, indent=2) + "\n")
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    w.sidecar().write_text('{"PreToolUse": [ ')
    _orphan(w)
    r = w.apm("prune")
    doc = {}
    try:
        doc = json.loads((read_bytes(w.cfg()) or b"{}").decode("utf-8-sig"))
    except ValueError:
        pass
    user_kept = all(doc.get(k) == v for k, v in USER.items())
    evidence(f"5654/C/{scope}", P, "compare-v0392", rc=r.rc, hang=r.hang, user_kept=user_kept,
             named="apm-hooks.json" in r.text, warns=r.warns()[:3])
    print(f"RT-EXIT {scope} {r.rc}")
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert user_kept, "user keys in settings.json lost\n" + r.tail()


@pytest.mark.parametrize("edited", ["script", "skill"])
@pytest.mark.parametrize("phase", ["prune", "drop"])
def test_HK54_E_edited_orphan_kept_named_once(tmp_path, phase, edited):
    w = _setup(tmp_path, "project")
    if edited == "script":
        p = next(iter(_deployed(w, "hooks/pkga/hooks/scripts/pkga.py")))
    else:
        p = w.base / ".claude/skills/s/SKILL.md"
    p.write_text(p.read_text() + "\n# user edit\n")
    edited_bytes = p.read_bytes()
    lock_before = read_bytes(w.lock())
    r = _act(w, phase)
    lines = [ln for ln in r.text.splitlines() if p.name in ln and ("[!]" in ln or "[x]" in ln)
             and str(p.relative_to(w.base).parent.name) in ln]
    evidence(f"5654/E/{phase}/{edited}", P, "gate", rc=r.rc, hang=r.hang, kept=read_bytes(p) == edited_bytes,
             named_lines=lines[:3], lock_same=read_bytes(w.lock()) == lock_before, warns=r.warns()[:4])
    assert not r.hang, r.tail()
    assert read_bytes(p) == edited_bytes, "the edited orphan file was deleted or changed\n" + r.tail()
    assert len(lines) == 1, f"R137(b): the edited file must be named exactly once, got {len(lines)}: {lines}\n" + r.tail()
    assert lines[0].lstrip().startswith("[!]"), f"R137(b): the naming line must be a [!] warning: {lines[0]}"
    assert any(w in lines[0].lower() for w in ("manually", "delete", "remove")), f"no remedy: {lines[0]}"
    assert r.rc == 0, f"R137(b)/R132r: {phase} of an edited orphan exits 0, got {r.rc}\n" + r.tail()


def test_HK54_combined_xy_r130_dl1_dl2_one_world(tmp_path):
    """One world: X->Y (new path), an unreadable other-scope source (R130), dl1 (-g-only entry naming
    $CLAUDE_PROJECT_DIR vs a HOME-project uninstall), dl2 (-g flipped to codex without reinstall)."""
    from test_rt_hk5645 import _sources, _write_pkg

    s = Shared(tmp_path, "inline", "cmb")
    X, Y = "echo cmbX", "echo cmbY"
    _write_pkg(s.w.pkgdir, X, inline_only=True)
    g = _mkpkg(s.w.iso.root, "pkgg", ["echo $CLAUDE_PROJECT_DIR-cmbG"])
    h = _mkpkg(s.w.iso.root, "pkgh", ["echo cmbH"])
    s.manifest("user", [str(s.w.pkgdir), str(g)])
    s.manifest("project", [str(s.w.pkgdir), str(h)])
    steps = {"u1": s.install("user"), "p1": s.install("project")}
    ydir = s.w.iso.root / "moved" / "pkga"
    _write_pkg(ydir, Y, inline_only=True)
    s.manifest("project", [str(ydir), str(h)])
    steps["p2_xy"] = s.install("project")
    mid = _commands(s)
    for src in _sources(s.gdir):
        hj = src / "hooks/hooks.json"
        if hj.is_file():
            hj.write_text('{"hooks": [ ')
    steps["p3_dl1"] = s.w.apm("uninstall", str(h), cwd=s.w.home)
    m = s.gdir / "apm.yml"
    m.write_text(m.read_text().replace("targets: [claude]", "targets: [codex]"))
    steps["p4_dl2"] = s.w.apm("uninstall", str(ydir), cwd=s.w.home)
    end = _commands(s)
    evidence("5654/combined", "P-OWN-install-scope-authority", "gate", rcs={k: v.rc for k, v in steps.items()},
             hang=any(v.hang for v in steps.values()), mid=mid, end=end,
             warns=steps["p4_dl2"].warns()[:4])
    assert not any(v.hang for v in steps.values()), "hang"
    assert all("Traceback" not in v.text for v in steps.values())
    assert steps["u1"].rc == 0 and steps["p1"].rc == 0 and steps["p2_xy"].rc == 0, steps["p2_xy"].tail()
    assert any("cmbY" in c for c in mid) and any("cmbX" in c for c in mid), f"X->Y mid-state wrong: {mid}"
    assert any("cmbG" in c for c in end), f"dl1/dl2: the -g-only entry was lost: {end}"
    assert any("cmbX" in c for c in end), f"dl2/R130: the -g scope's X was lost: {end}"
    for tag in ("cmbY", "cmbH"):
        if any(tag in c for c in end):  # R130 fail-closed keep is allowed only when named once per command
            for k, v in steps.items():
                notes = [w for w in v.warns() if w.startswith("[!] Kept hook entry") and tag in w]
                assert len(notes) <= 1, f"{k}: {tag} named {len(notes)} times: {notes}"
            last = [w for w in steps["p4_dl2"].warns() if w.startswith("[!] Kept hook entry") and tag in w]
            assert len(last) == 1 or tag == "cmbH", f"{tag} kept at the end without its R130 note: {last}"
    assert steps["p4_dl2"].rc in (0, 1), steps["p4_dl2"].tail()


def _all_cfgs(w):
    from hk_harness import CFG
    out = {t: w.base / c for t, c in CFG.items()}
    if w.scope == "user":
        out["windsurf"] = w.base / ".codeium/windsurf/hooks.json"
    return out


@pytest.mark.parametrize("third", ["windsurf", "antigravity"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK54_R149_removal_retires_everywhere(tmp_path, scope, third):
    """A dep's entries recorded on a target the manifest no longer selects: uninstall still retires every
    entry carrying its marker on every target, with no dangling script reference."""
    if scope == "user" and third == "antigravity":
        pytest.skip("N/A: antigravity deploys no hooks at user scope (targets.py unsupported_user_primitives)")
    for trio in (("claude", "cursor", third), ("claude", "gemini", third)):
        w = World(tmp_path / "-".join(trio), scope, targets=trio)
        w.hooked()
        w.manifest()
        r0 = w.install()
        if r0.rc == 0:
            break
    assert r0.rc == 0, r0.tail()
    cfgs = _all_cfgs(w)
    before = {t: (read_bytes(p) or b"").count(b"pkga") for t, p in cfgs.items()}
    w.targets = trio[:2]
    w.manifest()
    r = w.uninstall()
    after = {t: (read_bytes(p) or b"").count(b"pkga") for t, p in cfgs.items()}
    scripts = sorted(str(p) for root in {".claude", ".cursor", ".gemini", ".windsurf", ".codeium"}
                     for p in (w.base / root).rglob("pkga.py"))
    evidence(f"5654/R149/{scope}/{'+'.join(trio)}", "P-OWN-install-scope-authority", "gate", rc=r.rc,
             hang=r.hang, before=before, after=after, scripts=scripts[:4], warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert before.get(trio[2], 0) > 0, f"setup: nothing recorded on {trio[2]}: {before}"
    left = {t: n for t, n in after.items() if n}
    assert not left, f"R149: entries with the dep's marker remain on {left}\n" + r.tail()
    assert not scripts, f"R149: dangling/leaked scripts: {scripts}\n" + r.tail()
