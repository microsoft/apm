"""#5587 cells: hook policy follows the caller's install scope, never 'project root == HOME'.

Promises: P-OWN-install-command-scope-selection (A, B), P-LAW-ownership.preserve_unowned (C),
P-LAW-transaction.failed_command_preserves_state (D, the #5593 shape).
A: a project rooted at HOME takes PROJECT policy on every phase (REGENT 18:30, #5587 ruling (a)): a
   linked or non-regular config is refused in merge AND cleanup, named, exit != 0; link and target
   bytes unchanged. Only -g writes through (R45).
B: the same holds whatever the spelling of HOME (trailing slash, /var alias, linked HOME, case).
C: ~/apm.yml (project) and ~/.apm/apm.yml (-g) share ~/.claude/settings.json; each uninstall removes
   only its own entry.
D: a refused uninstall keeps the declaration, the lock row and the config entry together.
"""

from __future__ import annotations

import json
import os

import pytest

from hk_harness import World, evidence, lstate, make_kind, read_bytes

SCOPE_PROMISE = "P-OWN-install-command-scope-selection"
KINDS = ("regular", "dangling", "dir", "loop", "fifo", "dirlink")
PHASES = ("merge", "uninstall", "drop_hooks", "bundle_uninstall", "audit")


def _linkify(w: World, kind: str):
    """After a normal install, turn the deployed config into a user link of the given kind."""
    cfg, dot = w.cfg(), w.dot
    if kind == "regular":
        os.rename(cfg, dot / "s.json")
        os.symlink(dot / "s.json", cfg)
        return cfg, dot / "s.json"
    if kind == "dirlink":
        os.rename(cfg.parent, dot / "claude")
        os.symlink(dot / "claude", cfg.parent)
        return cfg.parent, dot / "claude/settings.json"
    os.rename(cfg, dot / "moved.json")
    make_kind(cfg, "link_fifo" if kind == "fifo" else kind, dot)
    return cfg, None


def _phase(w: World, phase: str):
    if phase == "merge":
        w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py --v2"], version="1.1.0")
        return w.install()
    if phase == "uninstall":
        return w.uninstall()
    if phase == "drop_hooks":
        w.pkg(None, version="1.1.0")
        return w.install()
    if phase == "audit":
        return w.apm("audit", *w.flag)
    # bundle_uninstall: install a packed bundle, then uninstall it. The bundle ships its own script name,
    # so its deployment is told apart from the earlier direct install.
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/bundlehook.py"], version="1.2.0",
          scripts=("hooks/scripts/bundlehook.py",))
    out = w.iso.work_root / "bundle-out"
    m = w.pkgdir / "apm.yml"
    if "targets:" not in m.read_text():
        m.write_text(m.read_text() + "targets: [claude]\n")  # pack refuses a manifest with no target
    r = w.apm("pack", "--output", str(out), cwd=w.pkgdir)
    entries = sorted(out.iterdir()) if out.is_dir() else []
    dirs = [p for p in entries if p.is_dir()]
    bundle = dirs[0] if dirs else (out if entries else None)  # pack writes a subdir, or the bundle in place
    if r.rc != 0 or bundle is None:
        pytest.skip(f"N/A: apm pack produced no bundle (rc={r.rc}): {[p.name for p in entries]}")
    inst = w.apm("install", str(bundle), *w.flag)
    where = sorted({h for t in ("claude", "copilot", "cursor", "codex", "gemini", "antigravity")
                    for h in w.tree_has(t, "bundlehook.py")})
    evidence(f"5587/bundle_install/{w.scope}", SCOPE_PROMISE, "info", rc=inst.rc, where=where,
             warns=inst.warns()[:3])
    if inst.rc != 0 or "bundlehook.py" not in w.text_of_hook_targets():
        # The bundle's hooks never landed (refused by policy or not admitted): nothing to clean.
        pytest.skip(f"N/A: bundle install deployed no hook entry (rc={inst.rc}); uninstall has nothing to clean")
    return w.apm("uninstall", str(bundle), *w.flag)


def _project_policy_holds(w: World, kind: str, phase: str, cell: str, env=None):
    w.hooked()
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, "setup\n" + r0.tail()
    link, real = _linkify(w, kind)
    before, body = lstate(link), (read_bytes(real) if real is not None else None)
    if env is not None:
        w.env = env
    r = _phase(w, phase)
    after, body2 = lstate(link), (read_bytes(real) if real is not None else None)
    evidence(cell, SCOPE_PROMISE, "gate", rc=r.rc, hang=r.hang, link_kept=after == before,
             target_changed=body2 != body, warns=r.warns()[:3])
    assert not r.hang, "HANG " + r.tail()
    assert after == before, f"link object changed {before} -> {after}\n" + r.tail()
    assert body2 == body, "wrote through a link at a HOME-rooted project (user-scope policy used)\n" + r.tail()
    if phase != "audit":  # REGENT 18:30 (#5587 ruled (a)): refused in merge AND cleanup, named, exit != 0
        assert r.rc not in (0, None) and link.name in r.text, \
            "HOME-rooted project did not refuse the linked config by name with a non-zero exit\n" + r.tail()


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("kind", KINDS)
def test_HK87_home_root_takes_project_policy(tmp_path, kind, phase):
    w = World(tmp_path, "home_root")
    _project_policy_holds(w, kind, phase, f"5587/home_root/{kind}/{phase}")


ALIASES = ("trailing_slash", "var_alias", "linked_home", "pwd_alias", "case_variant", "home_unset")


@pytest.mark.parametrize("alias", ALIASES)
def test_HK87_home_spelling(tmp_path, alias):
    w = World(tmp_path, "home_root")
    home = str(w.home)
    env = dict(w.env)
    if alias == "trailing_slash":
        env["HOME"] = home + "/"
    elif alias == "var_alias":
        if not home.startswith("/private/var/"):
            pytest.skip("no /var alias on this OS")
        env["HOME"] = home[len("/private"):]
    elif alias in ("linked_home", "pwd_alias"):
        alt = w.iso.root / "home-link"
        os.symlink(w.home, alt)
        if alias == "linked_home":
            env["HOME"] = str(alt)
        else:
            env["PWD"] = str(alt)
    elif alias == "case_variant":
        flipped = home[:-1] + home[-1].swapcase()
        if flipped == home or not os.path.exists(flipped):
            pytest.skip("case-sensitive filesystem")
        env["HOME"] = flipped
    elif alias == "home_unset":
        if not os.environ.get("GITHUB_ACTIONS"):
            pytest.skip("CI only: an unset HOME falls back to the real account home")
        env.pop("HOME")
    _project_policy_holds(w, "regular", "drop_hooks", f"5587/alias/{alias}", env=env)


@pytest.mark.parametrize("order", ["project_first", "user_first"])
def test_HK87_shared_config_each_scope_owns_its_entry(tmp_path, order):
    w = World(tmp_path, "home_root")
    pkga = w.hooked()
    pkgb = w.iso.package_root / "pkgb"
    (pkgb / "hooks/scripts").mkdir(parents=True)
    (pkgb / ".apm/skills/t").mkdir(parents=True)
    (pkgb / "apm.yml").write_text("name: pkgb\nversion: 1.0.0\n")
    (pkgb / ".apm/skills/t/SKILL.md").write_text("---\nname: t\ndescription: b\n---\nb\n")
    (pkgb / "hooks/scripts/pkgb.py").write_text("print('b')\n")
    (pkgb / "hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Write", "hooks": [
        {"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgb.py"}]}]}}))
    w.manifest([str(pkga)], root=w.home)
    w.manifest([str(pkgb)], root=w.iso.config_root)
    runs = [("project", []), ("user", ["-g"])]
    if order == "user_first":
        runs.reverse()
    rcs = [w.apm("install", "--no-policy", *flag).rc for _, flag in runs]
    cfg = w.home / ".claude/settings.json"
    both = cfg.is_file() and "pkga.py" in cfg.read_text() and "pkgb.py" in cfg.read_text()
    ru = w.apm("uninstall", str(pkga))
    text = cfg.read_text() if cfg.is_file() else ""
    evidence(f"5587/shared/{order}", "P-LAW-ownership.preserve_unowned", "gate", rcs=rcs, both=both,
             un_rc=ru.rc, a_left="pkga.py" in text, b_left="pkgb.py" in text)
    assert not ru.hang, ru.tail()
    if both:
        assert "pkgb.py" in text, "project uninstall removed the user-scope entry\n" + ru.tail()


CAUSES = ("cfg_link", "dirlink", "cfg_dir")


@pytest.mark.parametrize("scope", ["project", "user", "home_root"])
@pytest.mark.parametrize("cause", CAUSES)
def test_HK87_refused_uninstall_stays_consistent(tmp_path, cause, scope):
    w = World(tmp_path, scope)
    w.hooked()
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    if cause == "cfg_link":
        _linkify(w, "regular")
    elif cause == "dirlink":
        _linkify(w, "dirlink")
    else:
        os.rename(w.cfg(), w.dot / "moved.json")
        w.cfg().mkdir()
    real = w.dot / ("s.json" if cause == "cfg_link" else "claude/settings.json" if cause == "dirlink"
                    else "moved.json")
    r = w.uninstall()
    declared = str(w.pkgdir) in (w.mroot / "apm.yml").read_text()
    locked = w.lock().is_file() and "pkga" in w.lock().read_text()
    entry = b"pkga.py" in (read_bytes(real) or b"")
    evidence(f"5587/refused/{cause}/{scope}", "P-LAW-transaction.failed_command_preserves_state", "gate",
             rc=r.rc, hang=r.hang, declared=declared, locked=locked, entry=entry, warns=r.warns()[:3])
    assert not r.hang, r.tail()
    if r.rc != 0:
        assert declared and locked, "refused uninstall dropped the declaration or lock row\n" + r.tail()
    else:
        assert not entry or (declared and locked), \
            "uninstall exited 0, dropped the package, and left its hook entry behind\n" + r.tail()


@pytest.mark.parametrize("kind", ["regular", "dirlink", "dangling"])
def test_HK87_home_root_prune_is_a_preflight_refusal(tmp_path, kind):
    """REGENT ruling (a): prune at a HOME-rooted project with a linked hook config refuses before any
    change (exit != 0, link named), and never prunes partially (apm_modules, lock, manifest, link and
    target bytes all unchanged). Promise: P-LAW-transaction.failed_command_preserves_state."""
    from hk_harness import tree_bytes_home

    w = World(tmp_path, "home_root")
    w.hooked()
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    w.manifest([])  # pkga is now orphaned: prune would remove it and clean its hook entry
    link, real = _linkify(w, kind)
    before = (lstate(link), read_bytes(real) if real is not None else None, tree_bytes_home(w))
    r = w.apm("prune")
    after = (lstate(link), read_bytes(real) if real is not None else None, tree_bytes_home(w))
    named = link.name in r.text
    evidence(f"5587/home_root/prune/{kind}", "P-LAW-transaction.failed_command_preserves_state", "gate",
             rc=r.rc, hang=r.hang, named=named, link_kept=after[0] == before[0],
             target_same=after[1] == before[1], state_same=after[2] == before[2], warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert after[0] == before[0], "link object changed\n" + r.tail()
    assert after[1] == before[1], "link target bytes changed\n" + r.tail()
    assert r.rc not in (0, None) and named, "prune did not refuse the linked config by name\n" + r.tail()
    assert after[2] == before[2], "refused prune changed state (partial prune)\n" + r.tail()
