"""#5578 cells: at user scope (-g) APM writes through a user-owned link and never replaces it.

Promises: P-LAW-links.preserve_user_links (PROPOSED), P-OWN-url-path-containment-decoding.
Gate at -g: exit 0, link object unchanged (lstat ino + readlink), target stays regular, holds the
hook after install and loses it after drop/uninstall, user key kept. Project mirror: refused by
name, no write, link unchanged. Non-regular link targets: never hang, never replace the link.
"""

from __future__ import annotations

import json
import os

import pytest

from hk_harness import World, evidence, lstate, make_kind, read_bytes

PROMISE = "P-LAW-links.preserve_user_links"
USER = {"userKey": 1}
# Cursor rejects unknown top-level keys: the user's own content is a Cursor-native hook entry.
CURSOR_USER = {"version": 1, "hooks": {"beforeShellExecution": [{"command": "echo userKey"}]}}


def _layout(w: World, layout: str):
    """Return (target_name, link_object, regular_target) after creating the dotfiles layout."""
    d = w.dot
    if layout == "file":
        (d / "claude-settings.json").write_text(json.dumps(USER, indent=2) + "\n")
        w.cfg().unlink(missing_ok=True)
        os.symlink(d / "claude-settings.json", w.cfg())
        return "claude", w.cfg(), d / "claude-settings.json"
    if layout == "dir_claude":
        (d / "claude").mkdir()
        (d / "claude/settings.json").write_text(json.dumps(USER, indent=2) + "\n")
        os.rmdir(w.base / ".claude")
        os.symlink(d / "claude", w.base / ".claude")
        return "claude", w.base / ".claude", d / "claude/settings.json"
    if layout == "dir_cursor":
        (d / "cursor").mkdir()
        (d / "cursor/hooks.json").write_text(json.dumps(CURSOR_USER, indent=2) + "\n")
        os.rmdir(w.base / ".cursor")
        os.symlink(d / "cursor", w.base / ".cursor")
        return "cursor", w.base / ".cursor", d / "cursor/hooks.json"
    if layout == "file_cursor":
        (d / "cursor-hooks.json").write_text(json.dumps(CURSOR_USER, indent=2) + "\n")
        os.symlink(d / "cursor-hooks.json", w.cfg("cursor"))
        return "cursor", w.cfg("cursor"), d / "cursor-hooks.json"
    if layout == "chain":
        (d / "real.json").write_text(json.dumps(USER, indent=2) + "\n")
        os.symlink(d / "real.json", d / "hop.json")
        os.symlink(d / "hop.json", w.cfg())
        return "claude", w.cfg(), d / "real.json"
    if layout == "relative":
        (d / "claude-settings.json").write_text(json.dumps(USER, indent=2) + "\n")
        os.symlink(os.path.relpath(d / "claude-settings.json", w.cfg().parent), w.cfg())
        return "claude", w.cfg(), d / "claude-settings.json"
    raise ValueError(layout)


LAYOUTS = ("file", "dir_claude", "dir_cursor", "file_cursor", "chain", "relative")
TARGET_OF = {"dir_cursor": "cursor", "file_cursor": "cursor"}


def _world(tmp_path, scope, layout):
    w = World(tmp_path, scope, targets=(TARGET_OF.get(layout, "claude"),))
    w.hooked()
    w.manifest()
    return w


@pytest.mark.parametrize("phase", ["install", "reinstall", "drop_hooks", "uninstall"])
@pytest.mark.parametrize("layout", LAYOUTS)
def test_HK78_user_write_through(tmp_path, layout, phase):
    w = _world(tmp_path, "user", layout)
    target, link, real = _layout(w, layout)
    before = lstate(link)
    r = w.install()
    steps = [("install", r)]
    if phase == "reinstall":
        w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py --v2"], version="1.1.0")
        steps.append((phase, w.install()))
    elif phase == "drop_hooks":
        w.pkg(None, version="1.1.0")
        steps.append((phase, w.install()))
    elif phase == "uninstall":
        steps.append((phase, w.uninstall()))
    last = steps[-1][1]
    body = read_bytes(real)
    abs_rows = _absolute_lock_rows(w)
    has_hook = body is not None and b"pkga.py" in body
    evidence(f"5578/user/{layout}/{phase}", PROMISE, "gate", rcs=[s[1].rc for s in steps],
             link_before=before, link_after=lstate(link), real=lstate(real), has_hook=has_hook,
             user_key=body is not None and b"userKey" in body, abs_lock_rows=abs_rows[:3], warns=last.warns()[:3])
    for name, s in steps:
        assert not s.hang and s.rc == 0, f"{name}: " + s.tail()
    assert not abs_rows, f"lockfile records absolute or out-of-root paths: {abs_rows}\n" + last.tail()
    assert lstate(link) == before, f"link replaced: {before} -> {lstate(link)}\n" + last.tail()
    assert lstate(real)["kind"] == "file", f"link target not a regular file: {lstate(real)}"
    assert b"userKey" in body, "user key lost"
    if phase in ("install", "reinstall"):
        assert has_hook, "hook not written through the link\n" + last.tail()
        if phase == "reinstall":
            assert b"--v2" in body, "reinstall did not update the target"
    else:
        assert not has_hook, "APM entry left after " + phase + "\n" + last.tail()


def _adopt_after_install(w: World, layout: str):
    """stow --adopt shape: move the APM-written config (or its whole dir) into dotfiles, link it back."""
    t = TARGET_OF.get(layout, "claude")
    cfg = w.cfg(t)
    if layout.startswith("dir_"):
        root = cfg.parent
        dd = w.dot / root.name.lstrip(".")
        os.rename(root, dd)
        os.symlink(dd, root)
        return root, dd / cfg.name
    real = w.dot / "adopted.json"
    os.rename(cfg, real)
    if layout == "chain":
        os.symlink(real, w.dot / "hop.json")
        os.symlink(w.dot / "hop.json", cfg)
    elif layout == "relative":
        os.symlink(os.path.relpath(real, cfg.parent), cfg)
    else:
        os.symlink(real, cfg)
    return cfg, real


@pytest.mark.parametrize("phase", ["install", "uninstall"])
@pytest.mark.parametrize("layout", LAYOUTS)
def test_HK78_project_refuses_by_name(tmp_path, layout, phase):
    w = _world(tmp_path, "project", layout)
    if phase == "install":
        _t, link, real = _layout(w, layout)
    else:
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
        link, real = _adopt_after_install(w, layout)
    before, real_before = lstate(link), read_bytes(real)
    r = w.install() if phase == "install" else w.uninstall()
    evidence(f"5578/project/{layout}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang,
             link_after=lstate(link), changed=read_bytes(real) != real_before, warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert lstate(link) == before, "committed link replaced\n" + r.tail()
    assert read_bytes(real) == real_before, "wrote through a committed link\n" + r.tail()
    if phase == "install":
        assert r.rc != 0 and r.names(link.name), \
            "project link not refused by name\n" + r.tail()


@pytest.mark.parametrize("scope", ["user", "project"])
@pytest.mark.parametrize("kind", ["dangling", "dir", "loop", "link_fifo", "stdin", "devnull"])
def test_HK78_nonregular_link_target(tmp_path, kind, scope):
    w = _world(tmp_path, scope, "file")
    make_kind(w.cfg(), kind, w.dot)
    before = lstate(w.cfg())
    r = w.install(stdin_open=kind == "stdin")
    evidence(f"5578/{scope}/nonregular/{kind}", PROMISE, "gate", rc=r.rc, hang=r.hang,
             after=lstate(w.cfg()), warns=r.warns()[:3])
    assert not r.hang, "HANG " + r.tail()
    assert lstate(w.cfg()) == before, f"link replaced {before} -> {lstate(w.cfg())}\n" + r.tail()
    assert "Traceback" not in r.text, r.tail()


@pytest.mark.parametrize("ro", ["file", "dir"])
def test_HK78_readonly_target(tmp_path, ro):
    w = _world(tmp_path, "user", "file")
    target, link, real = _layout(w, "file")
    before, body = lstate(link), real.read_bytes()
    os.chmod(real if ro == "file" else real.parent, 0o444 if ro == "file" else 0o555)
    try:
        r = w.install()
    finally:
        os.chmod(real.parent, 0o755)
        os.chmod(real, 0o644)
    evidence(f"5578/user/readonly/{ro}", PROMISE, "guard", rc=r.rc, hang=r.hang, link_after=lstate(link),
             changed=real.read_bytes() != body, warns=r.warns()[:3])
    assert not r.hang and lstate(link) == before, r.tail()
    assert r.rc == 0 or real.read_bytes() == body, "failed run left a partial write\n" + r.tail()


def _absolute_lock_rows(w: World) -> list[str]:
    """Lock lines that record a path through the followed link (absolute or under the dotfiles target)."""
    lock = w.lock()
    if not lock.is_file():
        return []
    roots = {str(w.iso.root), str(w.iso.root.resolve()), str(w.dot), str(w.dot.resolve())}
    return [ln.strip() for ln in lock.read_text().splitlines() if any(r in ln for r in roots)]


@pytest.mark.parametrize("phase", ["install", "uninstall"])
def test_HK78_user_codex_agents_through_a_linked_dir(tmp_path, phase):
    """#5598 delta: -g codex agents through a dotfiles-linked ~/.codex keep LOGICAL lock rows."""
    w = World(tmp_path, "user", targets=("codex",))
    w.hooked()
    agents = w.pkgdir / ".apm/agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "hkagent.agent.md").write_text("---\nname: hkagent\ndescription: hk agent\n---\nhkagent-body\n")
    w.manifest()
    real = w.dot / "codex"
    os.rename(w.base / ".codex", real)
    os.symlink(real, w.base / ".codex")
    before = lstate(w.base / ".codex")
    r = w.install()
    steps = [r]
    if phase == "uninstall":
        steps.append(w.uninstall())
    landed = [str(p) for p in real.rglob("*") if p.is_file() and b"hkagent" in (read_bytes(p) or b"")]
    abs_rows = _absolute_lock_rows(w)
    evidence(f"5578/user/codex_agents/{phase}", PROMISE, "gate", rcs=[s.rc for s in steps],
             link_kept=lstate(w.base / ".codex") == before, landed=[os.path.relpath(p, w.dot) for p in landed],
             abs_lock_rows=abs_rows[:3], warns=steps[-1].warns()[:3])
    for s in steps:
        assert not s.hang and s.rc == 0, s.tail()
    assert lstate(w.base / ".codex") == before, "~/.codex link replaced\n" + steps[-1].tail()
    assert not abs_rows, f"lockfile records absolute or out-of-root paths: {abs_rows}\n" + steps[-1].tail()
    if phase == "install":
        assert landed, "codex agent not written through the ~/.codex link\n" + r.tail()
    else:
        assert not landed, "codex agent left after uninstall\n" + steps[-1].tail()
