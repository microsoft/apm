"""#5690 (R179) negatives: an unrecorded user entry in the removed owner's (pkga) slot whose script words only LOOK
like the retained owner's (pkgb) recorded script must NOT count as pkgb's evidence; it stays pkga's candidate (S2),
exactly like the control (a user entry sharing nothing). Shapes: interpreter-shared (bare and absolute), env-wrapped,
a .bak sibling, a prefix (short and long). Oracle: same outcome class as control (refuse/named), the user entry and
every pre-existing non-pkga file survive, pkgb untouched.
"""

from __future__ import annotations

import json
import os
import shlex

import pytest

from hk_harness import CFG, ROOT, World, evidence, read_bytes
from test_rt_hk5645 import _mkpkg
from test_rt_hk5690 import _add_entry, _cmds, _files

P = "P-LAW-ownership.unproven_named"
PY = "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgb.py"
PKGB = {"interp_abs": "/usr/bin/python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgb.py",
        "env": "/usr/bin/env python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgb.py"}
VARIANTS = ("control", "interp_bare", "interp_abs", "env", "bak", "prefix_short", "prefix_long")
CELLS = [(v, op, t) for v in VARIANTS for op in ("drop", "uninstall", "prune") for t in ("claude", "cursor", "gemini", "codex")]


def _user_cmd(variant, w, root, pkgb_cmd):
    y = root / "hooks/user/y.py"
    y.parent.mkdir(parents=True, exist_ok=True)
    y.write_text("print('user')\n")
    rel = os.path.relpath(y, w.base)
    if variant == "control":
        z = root / "hooks/user/z.sh"
        z.write_text("#!/bin/sh\necho u\n")
        return f"sh {os.path.relpath(z, w.base)}"
    if variant == "interp_bare":
        return f"python3 {rel}"
    if variant == "interp_abs":
        return f"/usr/bin/python3 {rel}"
    if variant == "env":
        return f"/usr/bin/env python3 {rel}"
    tok = next(t for t in shlex.split(pkgb_cmd) if "pkgb.py" in t)
    new = {"bak": tok + ".bak", "prefix_short": tok[:-3], "prefix_long": tok + "c"}[variant]
    if "$" not in new:
        f = (w.base / new) if not os.path.isabs(new) else __import__("pathlib").Path(new)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("print('user-sibling')\n")
    return pkgb_cmd.replace(tok, new)


@pytest.mark.parametrize("variant,op,target", CELLS, ids=["-".join(c) for c in CELLS])
def test_HK90N_lookalike_is_not_another_owners_evidence(tmp_path, variant, op, target):
    w = World(tmp_path, "project", targets=(target,))
    a = _mkpkg(w.iso.root, "pkga", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"])
    b = _mkpkg(w.iso.root, "pkgb", [PKGB.get(variant, PY)])
    w.manifest(deps=[str(a), str(b)])
    r0 = w.install()
    cfg = w.base / CFG[target]
    if r0.rc != 0 or b"pkga" not in (read_bytes(cfg) or b"") or b"pkgb" not in (read_bytes(cfg) or b""):
        pytest.skip(f"N/A: setup on {target} (rc {r0.rc})")
    root = w.base / ROOT[target]
    pkgb_cmd = next(c for c in _cmds(json.loads(cfg.read_text())) if "pkgb.py" in c)
    user_cmd = _user_cmd(variant, w, root, pkgb_cmd)
    _add_entry(cfg, user_cmd)
    before, before_base = _files(root), _files(w.base)
    if op == "uninstall":
        r = w.apm("uninstall", str(a))
    else:
        w.manifest(deps=[str(b)])
        r = w.install() if op == "drop" else w.apm("prune")
    gone = sorted(before - _files(root))
    illegal = [p for p in gone if not (p.startswith("hooks/pkga/") or "/pkga/" in p)]
    cmds = _cmds(json.loads(cfg.read_text())) if cfg.is_file() else []
    named = [ln for ln in r.warns() if "pkga" in ln or "user" in ln or "hook entr" in ln.lower()]
    evidence(f"5690n/{variant}/{op}/{target}", P, "gate", rc=r.rc, hang=r.hang, named=len(named), illegal=illegal[:4],
             user_left=user_cmd in cmds, pkgb=any(c == pkgb_cmd for c in cmds), user_cmd=user_cmd[-60:],
             warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not illegal, f"R132r: files outside pkga's deployment were deleted: {illegal}\n" + r.tail()
    assert user_cmd in cmds, f"the user's {variant} entry was removed\n" + r.tail()
    assert any(c == pkgb_cmd for c in cmds), "pkgb's entry was removed\n" + r.tail()
    # S2: an unrecorded entry in pkga's slot stays pkga's candidate -> refused (uninstall) or named (drop/prune)
    if op == "uninstall":
        assert r.rc == 1, f"S2: {variant} counted as another owner's evidence (uninstall rc {r.rc})\n" + r.tail()
    assert named, f"S2: {variant} entry not named as pkga's candidate\n" + r.tail()
