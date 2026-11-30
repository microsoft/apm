"""#5648 (fixes #5646 + nested stow) cells.

(i)  once: a HOME-rooted project's own .apm/hooks hook is deployed ONCE (no duplicate user-form entry), for
     project-first and user-first install orders, and survives the -g scope's uninstall of its own dep.
(ii) stow: ~/.claude -> dotfiles/claude and dotfiles/claude/skills -> dotfiles/skills: -g install deploys
     (rc 0, the skill lands in dotfiles/skills, both links kept, the hook merged into dotfiles/claude).
(iii) pkgpath: an inner link ~/.claude/skills -> a package path (the package source or its apm_modules copy)
     stays REFUSED by name; package bytes unchanged.
R117 foreign-uid and the escape matrix run from test_rt_hkq.py.
Promise: P-LAW-links.preserve_user_links (+ P-OWN-install-scope-authority for (i)).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hk5598s import Shared
from test_rt_hk5645 import _commands, _mkpkg


def _tok(s: str) -> str:
    return "m" + str(abs(hash(s)) % 10**9)


def _snap(root):
    out = {}
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            out[os.path.relpath(os.path.join(dp, f), root)] = read_bytes(Path(dp) / f)
    return out


@pytest.mark.parametrize("own", ["script", "inline"])
@pytest.mark.parametrize("order", ["project_first", "user_first"])
def test_HK48_home_root_local_hook_once(tmp_path, order, own):
    tok = _tok(f"once-{order}-{own}")
    s = Shared(tmp_path, "inline", tok)
    home = s.w.home
    hooks = home / ".apm/hooks"
    (hooks / "scripts").mkdir(parents=True)
    if own == "script":
        (hooks / "scripts" / f"own{tok}.sh").write_text("#!/bin/bash\nexit 0\n")
        command = f"bash ./scripts/own{tok}.sh"
    else:
        command = f"echo own{tok}"
    (hooks / "home.json").write_text(json.dumps(
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}))
    gdep = _mkpkg(s.w.iso.root, "pkgg", [f"echo g-{tok}"])
    s.manifest("project", [])
    s.manifest("user", [str(gdep)])
    seq = ["project", "user"] if order == "project_first" else ["user", "project"]
    rs = [s.install(sc) for sc in seq]
    assert all(r.rc == 0 for r in rs), "".join(r.tail() for r in rs)
    own_after_both = [c for c in _commands(s) if f"own{tok}" in c]
    ru = s.w.apm("uninstall", str(gdep), "-g", cwd=home)
    own_after = [c for c in _commands(s) if f"own{tok}" in c]
    evidence(f"5648/once/{order}/{own}", "P-OWN-install-scope-authority", "gate", rcs=[r.rc for r in rs],
             rcu=ru.rc, own_after_both=own_after_both, own_after=own_after, warns=ru.warns()[:3])
    assert len(own_after_both) == 1, f"the HOME project's own hook is not deployed exactly once: {own_after_both}"
    assert ru.rc == 0 and not ru.hang, ru.tail()
    assert own_after == own_after_both, f"the -g uninstall changed the project's own hook: {own_after}\n" + ru.tail()
    assert not any(f"g-{tok}" in c for c in _commands(s)), "the -g dep's entry was not removed\n" + ru.tail()


@pytest.mark.parametrize("phase", ["install", "uninstall"])
def test_HK48_nested_stow_chain_deploys(tmp_path, phase):
    w = World(tmp_path, "user")
    claude = w.base / ".claude"
    shutil.rmtree(claude)
    dc = w.dot / "claude"
    ds = w.dot / "skills"
    dc.mkdir()
    ds.mkdir()
    (dc / "settings.json").write_text(json.dumps({"model": "x"}, indent=2) + "\n")
    (ds / "mine").mkdir()
    (ds / "mine/SKILL.md").write_text("---\nname: mine\ndescription: u\n---\nu\n")
    os.symlink(dc, claude)
    os.symlink(ds, dc / "skills")
    w.hooked()
    w.manifest()
    r = w.install()
    deployed = (ds / "s/SKILL.md").is_file()
    merged = b"pkga.py" in (read_bytes(dc / "settings.json") or b"")
    if phase == "uninstall":
        r = w.uninstall() if r.rc == 0 else r
    links = claude.is_symlink() and (dc / "skills").is_symlink()
    user_ok = (ds / "mine/SKILL.md").is_file() and json.loads((dc / "settings.json").read_text()).get("model") == "x"
    evidence(f"5648/stow/{phase}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             deployed=deployed, merged=merged, links=links, user_ok=user_ok,
             skill_after=(ds / "s/SKILL.md").exists(), warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert deployed and merged, "the nested stow chain did not deploy (skill or hook)\n" + r.tail()
    assert links and user_ok, "a link or user content changed\n" + r.tail()
    if phase == "uninstall":
        assert not (ds / "s").exists(), "the skill was not removed through the chain\n" + r.tail()
        assert b"pkga.py" not in (read_bytes(dc / "settings.json") or b""), "the hook entry was left\n" + r.tail()


@pytest.mark.parametrize("where", ["source"])  # apm_modules is APM-owned and rewritten by install; not a clean oracle
def test_HK48_inner_link_to_package_path_refused(tmp_path, where):
    w = World(tmp_path, "user")
    w.hooked()
    w.manifest()
    if where == "apm_modules":
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
        cands = [p for p in (w.mroot / "apm_modules").rglob("skills") if p.is_dir() and "pkga" in str(p)]
        assert cands, "setup: no apm_modules copy"
        tgt = cands[0]
        shutil.rmtree(w.base / ".claude/skills", ignore_errors=True)
    else:
        tgt = w.pkgdir / ".apm/skills"
    skills = w.base / ".claude/skills"
    if skills.exists() or skills.is_symlink():
        shutil.rmtree(skills) if skills.is_dir() and not skills.is_symlink() else skills.unlink()
    os.symlink(tgt, skills)
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"], version="1.1.0")
    (w.pkgdir / ".apm/skills/s2").mkdir(parents=True, exist_ok=True)
    (w.pkgdir / ".apm/skills/s2/SKILL.md").write_text("---\nname: s2\ndescription: a\n---\nb\n")
    before = _snap(tgt)
    r = w.install()
    after = _snap(tgt)
    named = str(skills) in r.text or ".claude/skills" in r.text
    evidence(f"5648/pkgpath/{where}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             named=named, unchanged=after == before, link=skills.is_symlink(), warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert after == before, f"wrote into a package path through an inner link: {sorted(set(after) ^ set(before))}\n" + r.tail()
    assert r.rc not in (0, None) and named, "an inner link to a package path was not refused by name\n" + r.tail()
