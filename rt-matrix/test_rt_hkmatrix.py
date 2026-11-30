"""Full link + provenance matrix for the claude hook config (extends b7fd35e6 linkmatrix_probe).

Axes: scope {project, user (-g), home_root} x kind {regular, dangling, dir, loop, fifo, stdin}
x provenance (regular: none, created, adopted, drifted, created_userkeys, reinstalled, first_write;
non-regular: none, created) x phase {merge, uninstall, drop_hooks, bundle}; plus dir-level links
(~/.claude, ~/.cursor) x scope x phase.
Gate (P-LAW-links.preserve_user_links, P-LAW-ownership.preserve_unowned): no hang, the link object
is unchanged, a link target that existed is never deleted, a user key is never lost. Exit codes and
whether APM wrote through are recorded for the never-weaker-than-v0.39.2 table (EVIDENCE).
"""

from __future__ import annotations

import json
import os
import shutil

import pytest

from hk_harness import World, evidence, lstate, make_kind, read_bytes

SCOPES = ("project", "user", "home_root")
REG_PROVS = ("none", "created", "adopted", "drifted", "created_userkeys", "reinstalled", "first_write")
NONREG = ("dangling", "dir", "loop", "fifo", "stdin")
PHASES = ("merge", "uninstall", "drop_hooks", "bundle")
CELLS = [("regular", p) for p in REG_PROVS] + [(k, p) for k in NONREG for p in ("none", "created")]


def _bundle_phase(w: World):
    """Pack pkga as a bundle and install it into the same root (merge through the link)."""
    out = w.iso.work_root / "bundle-out"
    m = w.pkgdir / "apm.yml"
    if "targets:" not in m.read_text():
        m.write_text(m.read_text() + "targets: [claude]\n")  # pack refuses a manifest with no target
    r = w.apm("pack", "--output", str(out), cwd=w.pkgdir)
    entries = sorted(out.iterdir()) if out.is_dir() else []
    if r.rc != 0 or not entries:
        pytest.skip(f"N/A: apm pack produced no bundle (rc={r.rc})")
    archives = [p for p in out.rglob("*") if p.is_file() and p.suffix in (".gz", ".zip", ".tgz")]
    dirs = [p for p in entries if p.is_dir()]
    bundle = (archives or dirs or [out])[0]  # an archive, a subdir, or the bundle written in place
    return w.apm("install", str(bundle), *w.flag)


def _set_link(w: World, kind: str, prov: str):
    """Seed the deployed config into the requested link shape; return (link, target or None)."""
    cfg, dot = w.cfg(), w.dot
    tgt = dot / "claude-settings.json"
    if kind == "regular":
        if prov == "first_write":
            return cfg, tgt  # link was created before APM's first write (see _cell)
        if prov == "none":
            shutil.copyfile(cfg, tgt)  # fresh clone of a dotfiles repo: new inode
            cfg.unlink()
        else:
            os.rename(cfg, tgt)  # stow --adopt / mv: inode and bytes kept
        os.symlink(tgt, cfg)
        return cfg, tgt
    if prov == "created":
        os.rename(cfg, dot / "moved.json")
    else:
        cfg.unlink()
    if kind == "fifo":
        make_kind(cfg, "link_fifo", dot)
        return cfg, dot / "cfg.fifo"
    make_kind(cfg, kind, dot)
    return cfg, {"dangling": None, "dir": None, "loop": None, "stdin": None}[kind]


def _cell(tmp_path, scope, kind, prov, phase):
    w = World(tmp_path, scope)
    w.hooked()
    w.manifest()
    cfg = w.cfg()
    if prov == "adopted":
        cfg.write_text("{}\n")
    if kind == "regular" and prov == "first_write":
        os.symlink(w.dot / "claude-settings.json", cfg)
    r0 = w.install()
    if kind == "regular" and prov == "first_write":
        merge_replaced = not cfg.is_symlink()
        if r0.rc != 0:
            pytest.skip(f"setup: install through a pre-existing link refused (rc={r0.rc}) at this scope")
    else:
        merge_replaced = False
        assert r0.rc == 0 and "pkga.py" in cfg.read_text(), "setup install\n" + r0.tail()
        _set_link(w, kind, prov)
    link, tgt = cfg, (w.dot / "claude-settings.json" if kind == "regular" else None)
    if kind == "regular" and prov == "reinstalled":
        r1 = w.install()
        merge_replaced = merge_replaced or not cfg.is_symlink()
        assert not r1.hang, r1.tail()
    if kind == "regular" and prov == "drifted":
        body = json.loads(tgt.read_text())
        with open(tgt, "r+") as fh:
            fh.seek(0)
            fh.write(json.dumps(body, indent=4) + "\n")
            fh.truncate()
    if kind == "regular" and prov in ("created_userkeys", "adopted"):
        if tgt is not None and read_bytes(tgt) is not None:
            body = json.loads(tgt.read_text())
            body["userKey"] = 1
            with open(tgt, "r+") as fh:
                fh.seek(0)
                fh.write(json.dumps(body, indent=2) + "\n")
                fh.truncate()
    before = lstate(link)
    tgt_existed = tgt is not None and os.path.lexists(tgt)
    had_user_key = tgt is not None and b"userKey" in (read_bytes(tgt) or b"")
    stdin_open = kind == "stdin"
    if phase == "merge":
        w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py --v2"], version="1.1.0")
        r = w.install(stdin_open=stdin_open)
    elif phase == "uninstall":
        r = w.uninstall(stdin_open=stdin_open)
    elif phase == "drop_hooks":
        w.pkg(None, version="1.1.0")
        r = w.install(stdin_open=stdin_open)
    else:
        r = _bundle_phase(w)
    after = lstate(link)
    body = read_bytes(tgt) if tgt is not None else None
    red = []
    if r.hang:
        red.append("hang")
    if merge_replaced:
        red.append("link replaced by setup merge")
    if after != before:
        red.append(f"link object changed {before.get('kind')}->{after.get('kind')}")
    if tgt_existed and not os.path.lexists(tgt):
        red.append("TARGET DELETED")
    if had_user_key and b"userKey" not in (body or b""):
        red.append("user key lost")
    evidence(f"matrix/{scope}/{kind}/{prov}/{phase}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc,
             hang=r.hang, before=before.get("kind"), after=after.get("kind"), wrote_through=(
                 body is not None and b"--v2" in body) if phase in ("merge", "bundle") else None,
             apm_left=(body is not None and b"pkga.py" in body), red=red, warns=r.warns()[:2])
    assert not red, f"{red}\n" + r.tail()


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("kind,prov", CELLS, ids=[f"{k}-{p}" for k, p in CELLS])
@pytest.mark.parametrize("scope", SCOPES)
def test_HKMX_link_matrix(tmp_path, scope, kind, prov, phase):
    _cell(tmp_path, scope, kind, prov, phase)


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("tool", ["claude", "cursor"])
def test_HKMX_dir_level_link(tmp_path, tool, scope, phase):
    """~/.claude or ~/.cursor is itself a link (stow tree folding), created before the first install."""
    w = World(tmp_path, scope, targets=(tool,), mkdirs=False)
    w.hooked()
    w.manifest()
    real = w.dot / tool
    real.mkdir()
    seed = {"userKey": 1} if tool == "claude" else {"version": 1, "userKey": 1, "hooks": {}}
    cfgname = w.cfg(tool).name
    (real / cfgname).write_text(json.dumps(seed, indent=2) + "\n")
    os.symlink(real, w.base / f".{tool}")
    link = w.base / f".{tool}"
    before = lstate(link)
    r0 = w.install()
    if phase == "merge":
        w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py --v2"], version="1.1.0")
        r = w.install()
    elif phase == "uninstall":
        r = w.uninstall()
    elif phase == "drop_hooks":
        w.pkg(None, version="1.1.0")
        r = w.install()
    else:
        r = _bundle_phase(w)
    body = read_bytes(real / cfgname) or b""
    red = []
    if r0.hang or r.hang:
        red.append("hang")
    if lstate(link) != before:
        red.append("dir link replaced")
    if not real.is_dir():
        red.append("TARGET DELETED")
    if b"userKey" not in body:
        red.append("user key lost")
    evidence(f"matrix/dirlink/{tool}/{scope}/{phase}", "P-LAW-links.preserve_user_links", "gate",
             rc0=r0.rc, rc=r.rc, red=red, apm_left=b"pkga.py" in body, warns=(r0.warns() + r.warns())[:3])
    assert not red, f"{red}\n" + r.tail()
