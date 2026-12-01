"""#5690 (R179) same-slot matrix. pkga and pkgb share the hook slot (same event + matcher) on a target; one of
{other_owner (pkgb retained), user_twin (byte-identical unmarked copy of pkga's entry), lookalike (a user
script under .<root>/hooks/pkga-user/ run by a user entry)} x op {drop, uninstall, prune} x target.
Oracle (R132r): no file that existed before is deleted except pkga's own deployed files; pkgb's entry,
script and record untouched; the user's entry/file survive; no hang.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from hk_harness import CFG, ROOT, World, evidence, read_bytes
from test_rt_hk5645 import _mkpkg

P = "P-LAW-ownership.preserve_unowned"


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() or p.is_symlink()} if root.is_dir() else set()


def _add_entry(cfg: Path, cmd: str, marker: str | None = None):
    doc = json.loads(cfg.read_text())

    def walk(o):
        if isinstance(o, list):
            hits = [x for x in o if isinstance(x, dict) and "pkga" in json.dumps(x)]
            if hits:
                h = json.loads(json.dumps(hits[0]))
                s = json.dumps(h)
                s = s.replace(next(c for c in _cmds(hits[0]) if "pkga" in c).replace('"', '\\"'), cmd.replace('"', '\\"'))
                h = json.loads(s)
                h.pop("_apm_source", None)
                o.append(h)
                return True
            return any(walk(x) for x in o)
        if isinstance(o, dict):
            return any(walk(v) for v in o.values())
        return False

    walk(doc)
    cfg.write_text(json.dumps(doc, indent=2))


def _cmds(o, out=None):
    out = [] if out is None else out
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("command", "bash") and isinstance(v, str):
                out.append(v)
            else:
                _cmds(v, out)
    elif isinstance(o, list):
        for v in o:
            _cmds(v, out)
    return out


CELLS = [(v, op, t) for v in ("other_owner", "user_twin", "lookalike") for op in ("drop", "uninstall", "prune")
         for t in ("claude", "cursor", "gemini", "codex")]


@pytest.mark.parametrize("variant,op,target", CELLS, ids=["-".join(c) for c in CELLS])
def test_HK90_same_slot(tmp_path, variant, op, target):
    w = World(tmp_path, "project", targets=(target,))
    a = _mkpkg(w.iso.root, "pkga", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"])
    b = _mkpkg(w.iso.root, "pkgb", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgb.py"])
    w.manifest(deps=[str(a), str(b)])
    r0 = w.install()
    cfg = w.base / CFG[target]
    if r0.rc != 0 or b"pkga" not in (read_bytes(cfg) or b"") or b"pkgb" not in (read_bytes(cfg) or b""):
        pytest.skip(f"N/A: setup on {target} (rc {r0.rc})")
    root = w.base / ROOT[target]
    pkga_cmd = next(c for c in _cmds(json.loads(cfg.read_text())) if "pkga.py" in c)
    user_cmd = None
    if variant == "user_twin":
        user_cmd = pkga_cmd
        _add_entry(cfg, pkga_cmd)
    elif variant == "lookalike":
        u = root / "hooks/pkga-user/x.sh"
        u.parent.mkdir(parents=True, exist_ok=True)
        u.write_text("#!/bin/sh\necho user\n")
        user_cmd = f"bash {os.path.relpath(u, w.base)}"
        _add_entry(cfg, user_cmd)
    before = _files(root)
    b_side = (read_bytes(w.sidecar(target)) or b"").count(b"pkgb")
    if op == "uninstall":
        r = w.apm("uninstall", str(a))
    elif op == "drop":
        w.manifest(deps=[str(b)])
        r = w.install()
    else:
        w.manifest(deps=[str(b)])
        r = w.apm("prune")
    after = _files(root)
    gone = sorted(before - after)
    illegal = [p for p in gone if not (p.startswith("hooks/pkga/") or "/pkga/" in p or p.startswith("skills/pkga"))]
    cmds = _cmds(json.loads(cfg.read_text())) if cfg.is_file() else []
    user_left = user_cmd is None or sum(c == user_cmd for c in cmds) >= 1
    evidence(f"5690/{variant}/{op}/{target}", P, "gate", rc=r.rc, hang=r.hang, gone=gone[:6], illegal=illegal[:4],
             pkgb=any("pkgb.py" in c for c in cmds), user_left=user_left,
             b_side=(read_bytes(w.sidecar(target)) or b"").count(b"pkgb") == b_side, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not illegal, f"R132r: files outside pkga's deployment were deleted: {illegal}\n" + r.tail()
    assert any("pkgb.py" in c for c in cmds), "pkgb's entry (another owner) was removed\n" + r.tail()
    assert user_left, f"the user's entry ({variant}) was removed\n" + r.tail()
    if variant == "lookalike":
        assert (root / "hooks/pkga-user/x.sh").is_file(), "the lookalike user script was deleted\n" + r.tail()
