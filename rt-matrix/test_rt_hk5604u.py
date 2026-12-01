"""#5604 / #5663: an unreadable hook config is refused before any change.

U  config kind {fifo, dir, eacces, malformed, dangling, link_fifo} x target {claude, antigravity, cursor,
   gemini} x action {uninstall, prune, drop} x scope {project, user (no prune)}: exit 1, the target root tree
   + apm.yml + lock byte-identical, the config named once with a remedy, no hang; after repairing the config
   (original bytes as a regular file) the same action completes (rc 0, the package's entry gone).
L  a user-created LINKED config (to dotfiles) APM wrote into at -g: uninstall / drop never deletes the link
   or its target, even when no hooks remain.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from hk_harness import CFG, ROOT, World, evidence, read_bytes

P = "P-LAW-transaction.failed_command_preserves_state"
KINDS = ["fifo", "dir", "eacces", "malformed", "dangling", "link_fifo"]
TARGETS = ["claude", "antigravity", "cursor", "gemini"]


def _tree(w: World, target: str) -> dict:
    out = {}
    root = w.base / ROOT[target]
    for dp, dn, fn in os.walk(root):
        for name in dn + fn:
            p = Path(dp) / name
            st = os.lstat(p)
            key = str(p.relative_to(w.base))
            if stat.S_ISREG(st.st_mode):
                try:
                    out[key] = p.read_bytes()
                except OSError:
                    out[key] = ("unreadable", stat.S_IMODE(st.st_mode))
            elif stat.S_ISLNK(st.st_mode):
                out[key] = ("link", os.readlink(p))
            else:
                out[key] = ("kind", stat.S_IFMT(st.st_mode))
    for n in ("apm.yml", "apm.lock.yaml"):
        out[n] = read_bytes(w.mroot / n)
    return out


def _break(cfg: Path, kind: str, dot: Path) -> None:
    cfg.unlink()
    if kind == "fifo":
        os.mkfifo(cfg)
    elif kind == "dir":
        cfg.mkdir()
    elif kind == "eacces":
        cfg.write_text('{"hooks": {}}\n')
        os.chmod(cfg, 0)
    elif kind == "malformed":
        cfg.write_text('{"hooks": {,}\n')
    elif kind == "dangling":
        os.symlink(dot / "gone.json", cfg)
    else:
        os.mkfifo(dot / "cfg.fifo")
        os.symlink(dot / "cfg.fifo", cfg)


def _repair(cfg: Path, original: bytes) -> None:
    if cfg.is_symlink() or cfg.is_file() or (cfg.exists() and not cfg.is_dir()):
        try:
            os.chmod(cfg, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        cfg.unlink()
    elif cfg.is_dir():
        cfg.rmdir()
    elif os.path.lexists(cfg):
        cfg.unlink()
    cfg.write_bytes(original)


def _act(w: World, action: str):
    if action == "uninstall":
        return w.uninstall()
    if action == "prune":
        w.manifest(deps=[])
        return w.apm("prune")
    w.pkg(None, version="1.1.0")
    return w.install()


CELLS = [(s, t, a, k) for s in ("project", "user") for t in TARGETS for a in ("uninstall", "prune", "drop")
         for k in KINDS if not (s == "user" and a == "prune")]


@pytest.mark.parametrize("scope,target,action,kind", CELLS, ids=["-".join(c) for c in CELLS])
def test_HK04U_unreadable_config_refused_then_repaired(tmp_path, scope, target, action, kind):
    if scope == "user" and target == "antigravity":
        pytest.skip("N/A: antigravity deploys no hooks at user scope")
    if kind == "eacces" and os.geteuid() == 0:
        pytest.skip("N/A: root")
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg = w.base / CFG[target]
    if r0.rc != 0 or not cfg.is_file() or b"pkga" not in cfg.read_bytes():
        pytest.skip(f"N/A: setup did not deploy a {target} hook at {scope} (rc {r0.rc})")
    original = cfg.read_bytes()
    _break(cfg, kind, w.dot)
    if action == "prune":
        w.manifest(deps=[])
    elif action == "drop":
        w.pkg(None, version="1.1.0")
    before = _tree(w, target)
    r = w.uninstall() if action == "uninstall" else (w.apm("prune") if action == "prune" else w.install())
    after = _tree(w, target)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    rel = CFG[target]
    named = [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln or "+-" in ln) and rel in ln]
    _repair(cfg, original)
    if action == "prune":
        r2 = w.apm("prune")
    elif action == "uninstall":
        r2 = w.uninstall()
    else:
        r2 = w.install()
    retired = b"pkga.py" not in (read_bytes(cfg) or b"")
    evidence(f"5663/{scope}/{target}/{action}/{kind}", P, "gate", rc=r.rc, hang=r.hang, changed=changed[:4],
             named=named[:3], rc2=r2.rc, retired=retired, warns=r.warns()[:3])
    assert not r.hang, f"hang on a {kind} {target} config\n" + r.tail()
    assert "Traceback" not in r.text, r.tail()
    if action == "drop" and kind in ("eacces", "malformed") and r.rc == 0:
        # R171b class 3: keep + name; never delete the scripts the kept entry references
        assert not [k for k in changed if "/hooks/pkga" in k], f"R171b: scripts deleted while the entry is kept: {changed}"
    else:
        assert r.rc == 1, f"expected a refusal (exit 1), got {r.rc}\n" + r.tail()
        assert not changed, f"refusal changed state: {changed}\n" + r.tail()
    assert len(named) == 1, f"the config must be named once, got {len(named)}: {named}\n" + r.tail()
    assert any(k in named[0].lower() for k in ("replace", "fix", "remove", "restore", "then", "retry", "make it", "next install", "repair")), \
        f"no remedy on the naming line: {named[0]}"
    assert r2.rc == 0 and retired, f"after repair the {action} did not complete (rc {r2.rc})\n" + r2.tail()


@pytest.mark.parametrize("action", ["uninstall", "drop"])
@pytest.mark.parametrize("target", ["claude", "cursor", "gemini"])
def test_HK04U_linked_config_not_created_never_deleted(tmp_path, target, action):
    w = World(tmp_path, "user", targets=(target,))
    cfg = w.base / CFG[target]
    cfg.parent.mkdir(parents=True, exist_ok=True)
    real = w.dot / f"{target}-cfg.json"
    real.write_text('{"hooks": {}}\n' if target != "claude" else '{"model": "x"}\n')
    if os.path.lexists(cfg):
        cfg.unlink()
    os.symlink(real, cfg)
    w.hooked()
    w.manifest()
    r0 = w.install()
    if r0.rc != 0 or b"pkga" not in (read_bytes(real) or b""):
        pytest.skip(f"N/A: -g did not write through the {target} link (rc {r0.rc})")
    r = _act(w, action)
    evidence(f"5663/linked/{target}/{action}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             link=cfg.is_symlink(), target_exists=real.is_file(), retired=b"pkga.py" not in (read_bytes(real) or b""),
             warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert cfg.is_symlink() and os.readlink(cfg) == str(real), "the user's link was deleted or replaced\n" + r.tail()
    assert real.is_file(), "the link target was deleted\n" + r.tail()
    assert b"pkga.py" not in real.read_bytes(), "the package entry was not retired through the link\n" + r.tail()
