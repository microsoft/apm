"""#5695 879e2c29 edited-script guard: on withdrawal every EDITED bundle script moves to
<state>/disabled-hooks/<stamp>/...disabled (0600, byte-identical, named once, rc 0) and no active entry runs it,
whatever form the user entry uses. Plus: a pre-planted aside root that is a link outside -> refused, nothing written
outside; the restore remedy works; the user's own files are untouched; a cost line (edited vs unedited withdrawal).
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

import pytest

from hk_harness import World, read_bytes
from test_rt_hkz import _bundle, _cmds, _manifest, _path_of, _z, _zmark_cmds

FORMS = {"eval": 'eval "{S}"', "exec": "exec {S}", "newline": "true\n{S}", "sho": "sh -o errexit {S}",
         "bashc": "bash -c '{S}'", "backtick": "echo `printf %s {S}`", "subst": 'echo "$(printf %s {S})"'}


def _state(w):
    return (w.base / ".apm") if w.scope == "project" else Path(w.env.get("APM_HOME") or w.mroot)


def _asides(w):
    out = []
    for r in (w.base / ".apm/disabled-hooks", w.mroot / "disabled-hooks", w.home / ".apm/disabled-hooks",
              _state(w) / "disabled-hooks"):
        if r.is_dir() and not r.is_symlink():
            out += [p for p in r.rglob("*") if p.is_file() and "x.sh" in p.name]
    return sorted(set(out))


def _op(w, op, b):
    return (w.install(str(b)) if op == "x" else w.install() if op == "i" else
            w.apm("update", *w.flag) if op == "u" else w.apm("prune"))


@pytest.mark.parametrize("variant", ["edited", "unedited", "plant"])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "i", "u", "p"])
def test_HKZE_edited_script_guard(tmp_path, op, sc, variant):
    if op == "p" and sc == "user":
        pytest.skip("N/A")
    w = World(tmp_path, sc, targets=("claude",))
    b, key = _bundle(w)
    rec = {"ze": variant, "op": op, "sc": sc}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}})
    r1 = w.install(str(b))
    dep = [c for c in _cmds(w) if "x.sh" in c]
    if r1.rc or not dep:
        _z(dict(rec, rc1=r1.rc))
        pytest.skip("N/A: not deployed")
    script = _path_of(w, dep[0])
    cfg = w.cfg()
    doc = json.loads(cfg.read_text())
    mine = w.base / ".claude/hooks/user/mine.sh"
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text("#!/bin/sh\necho MINE\n")
    doc["myKey"] = {"keep": True}
    if variant != "unedited":
        script.write_bytes(script.read_bytes() + b"echo ZMARK-EDITED\n")
    edited = script.read_bytes()
    for name, f in FORMS.items():
        doc["hooks"].setdefault("PostToolUse", []).append(
            {"matcher": "Edit", "hooks": [{"type": "command", "command": f.format(S=script)}]})
    cfg.write_text(json.dumps(doc, indent=2))
    outside = w.dot / "outside"
    outside.mkdir()
    if variant == "plant":
        st = _state(w)
        st.mkdir(parents=True, exist_ok=True)
        (st / "disabled-hooks").symlink_to(outside, target_is_directory=True)
    mine_b = mine.read_bytes()
    _manifest(w, {})
    t0 = time.perf_counter()
    r = _op(w, op, b)
    dt = round(time.perf_counter() - t0, 3)
    hits = _zmark_cmds(w)
    asides = _asides(w)
    moved = [ln.strip()[:220] for ln in r.text.splitlines() if "Moved hook script" in ln]
    try:
        now = json.loads(cfg.read_text())
    except ValueError:
        now = {}
    rec.update(rc=r.rc, dt=dt, zmark=hits, n_aside=len(asides), moved=len(moved), mlines=moved[:2],
               aside_same=[read_bytes(p) == edited for p in asides][:3],
               aside_mode=[oct(stat.S_IMODE(os.lstat(p).st_mode)) for p in asides][:3],
               script_exists=script.exists(), outside=sorted(os.listdir(outside)), mine_ok=mine.read_bytes() == mine_b,
               mykey=now.get("myKey") == {"keep": True}, warns=r.warns()[:4], o=r.text[-2500:])
    if variant == "edited" and asides and op in ("x", "i"):
        # restore remedy: put the aside back, re-approve, install -> the hook runs again
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_bytes(read_bytes(asides[0]))
        script.chmod(0o755)
        _manifest(w, {key: {"hooks": True}})
        r3 = w.install(str(b))
        rec.update(restore_rc=r3.rc, restore_runs=bool(_zmark_cmds(w)))
    _z(rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not hits, f"an active entry still runs a retired bundle script: {hits}\n" + r.tail()
    assert rec["mine_ok"] and rec["mykey"], "the user's own file or key changed\n" + r.tail()
    assert not rec["outside"], f"wrote outside through a planted aside link: {rec['outside']}\n" + r.tail()
    if variant == "edited":
        assert r.rc == 0, r.tail()
        assert len(asides) == 1 and rec["aside_same"] == [True], f"aside {asides} not byte-identical"
        assert rec["aside_mode"] == ["0o600"], f"aside mode {rec['aside_mode']}"
        assert len(moved) == 1, f"'Moved hook script' must appear once: {moved}\n" + r.tail()
    if variant == "plant":
        assert r.rc != 0, "a linked aside root must be refused\n" + r.tail()
