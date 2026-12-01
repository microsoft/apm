"""#5685 H8 shape: a dropped (undeclared) package whose hook config is a LINK (in-root or outside-root target).
Project scope refuses to rewrite a linked config, so the drop keeps the entries AND the scripts they run
(cc167c48), names the config once, exits 0, and the link and its target stay byte-identical.
"""

from __future__ import annotations

import os

import pytest

from hk_harness import CFG, ROOT, World, evidence, read_bytes

P = "P-LAW-links.preserve_user_links"


def _scripts(w, target):
    d = w.base / ROOT[target] / "hooks/pkga"
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()} if d.is_dir() else {}


@pytest.mark.parametrize("where", ["in_root", "outside"])
@pytest.mark.parametrize("target", ["claude", "cursor", "gemini", "antigravity"])
def test_HK85L_dropped_package_linked_config(tmp_path, target, where):
    w = World(tmp_path, "project", targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg = w.base / CFG[target]
    if r0.rc != 0 or b"pkga" not in (read_bytes(cfg) or b""):
        pytest.skip(f"N/A: setup (rc {r0.rc})")
    real = (w.base / "cfgs" / cfg.name) if where == "in_root" else (w.dot / f"{target}-{cfg.name}")
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_bytes(cfg.read_bytes())
    cfg.unlink()
    os.symlink(real, cfg)
    tbytes, scripts = real.read_bytes(), _scripts(w, target)
    w.manifest(deps=[])
    r = w.install()
    named = [ln.strip() for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and cfg.name in ln]
    evidence(f"5685l/{target}/{where}", P, "gate", rc=r.rc, hang=r.hang, link=cfg.is_symlink(),
             tgt_same=read_bytes(real) == tbytes, scripts_same=_scripts(w, target) == scripts, n_scripts=len(scripts),
             named=named[:3], warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert cfg.is_symlink() and os.readlink(cfg) == str(real), "the link was replaced or removed\n" + r.tail()
    assert read_bytes(real) == tbytes, "the link target changed\n" + r.tail()
    assert scripts and _scripts(w, target) == scripts, "scripts run by the kept entries were removed or changed\n" + r.tail()
    assert r.rc == 0, f"expected exit 0 (kept + named), got {r.rc}\n" + r.tail()
    assert len(named) == 1, f"the linked config must be named once: {named}\n" + r.tail()
