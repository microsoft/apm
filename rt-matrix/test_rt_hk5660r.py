"""#5660 R187 probes on a v0.39.2-shaped lock (antigravity hook-script rows recorded under target "legacy").
(a) another package's .agents/hooks/q/ rows and scripts are never retired by p's drop/uninstall;
(b) p's deployed script, edited by the user, is kept (bytes) and named;
(c) a linked .agents/hooks/p pointing outside the root never has its target deleted.
"""

from __future__ import annotations

import os
import shutil

import pytest
import yaml

from hk_harness import World, evidence, read_bytes
from test_rt_hk5645 import _mkpkg

P = "P-LAW-ownership.preserve_unowned"


def _legacy(w: World) -> int:
    path = w.base / "apm.lock.yaml"
    lock = yaml.safe_load(path.read_text())
    rows = [r for r in (lock.get("deployments") or []) if str(r.get("value", "")).startswith(".agents/hooks/")]
    for r in rows:
        r["target"] = "legacy"
    path.write_text(yaml.safe_dump(lock, sort_keys=False))
    return len(rows)


def _tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()} if root.is_dir() else {}


@pytest.mark.parametrize("op", ["drop", "uninstall"])
@pytest.mark.parametrize("probe", ["other_pkg", "edited_script", "linked_dir"])
def test_HK60R_v0392_lock(tmp_path, probe, op):
    w = World(tmp_path, "project", targets=("antigravity",))
    w.hooked()
    q = _mkpkg(w.iso.root, "pkgq", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgq.py"])
    w.manifest(deps=[str(w.pkgdir), str(q)])
    r0 = w.install()
    hooks = w.base / ".agents/hooks"
    pdir, qdir = hooks / "pkga", hooks / "pkgq"
    if r0.rc != 0 or not pdir.is_dir() or not qdir.is_dir():
        pytest.skip(f"N/A: setup (rc {r0.rc}, p {pdir.is_dir()}, q {qdir.is_dir()})")
    q_before = _tree(qdir)
    watch = {}
    if probe == "edited_script":
        s = next(p for p in pdir.rglob("pkga.py"))
        s.write_bytes(s.read_bytes() + b"# user edit\n")
        watch[s] = s.read_bytes()
    elif probe == "linked_dir":
        out = w.dot / "pkga-hooks"
        shutil.copytree(pdir, out, symlinks=True)
        shutil.rmtree(pdir)
        os.symlink(out, pdir, target_is_directory=True)
        for p in out.rglob("*"):
            if p.is_file():
                watch[p] = p.read_bytes()
    n = _legacy(w)
    if not n:
        pytest.skip("N/A: no .agents/hooks rows in the lock at this ref")
    if op == "drop":
        w.pkg(None)
        r = w.install()
    else:
        r = w.apm("uninstall", str(w.pkgdir))
    lock = (read_bytes(w.base / "apm.lock.yaml") or b"").decode()
    q_rows = lock.count(".agents/hooks/pkgq/")
    watch_ok = {str(k): read_bytes(k) == v for k, v in watch.items()}
    named = [ln.strip() for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln or "Kept" in ln) and
             ("pkga" in ln or ".agents" in ln)]
    evidence(f"5660r/{probe}/{op}", P, "gate", rc=r.rc, hang=r.hang, legacy_rows=n, q_rows=q_rows,
             q_same=_tree(qdir) == q_before, watch_ok=watch_ok, link_kept=pdir.is_symlink() if probe == "linked_dir" else None,
             named=named[:3], warns=r.warns()[:4])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert _tree(qdir) == q_before and q_rows > 0, "another package's .agents/hooks/pkgq/ rows or scripts were retired\n" + r.tail()
    assert all(watch_ok.values()), f"a kept/outside file was deleted or changed: {watch_ok}\n" + r.tail()
    if probe == "edited_script":
        assert named, "the edited script that is kept is not named\n" + r.tail()
