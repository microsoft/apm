"""AUD zbind3 rows (B2b-2 gate): (b) FIFO merged hook config on uninstall; (c) malformed hand edits on retire/uninstall;
(d) a refused retire keeps the script's lock row and the next install claims it once."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import os
import shutil
import stat
import time

import pytest

from hk_harness import CFG, World, evidence, read_bytes

P = "P-LAW-io.no_block_on_special_files"


def _snap(w):
    out = {}
    for p in sorted(list(w.base.rglob("*")) + [w.lock()]):
        if any(x in p.parts for x in ("apm_modules", ".cache", "logs")) or not (p.exists() or p.is_symlink()):
            continue
        st = os.lstat(p)
        if stat.S_ISFIFO(st.st_mode):
            out[str(p)] = "FIFO"
        elif stat.S_ISLNK(st.st_mode):
            out[str(p)] = "L:" + os.readlink(p)
        elif stat.S_ISREG(st.st_mode):
            out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        else:
            out[str(p)] = "D"
    return out


def _dig(s):
    return hashlib.sha256(repr(sorted(s.items())).encode()).hexdigest()[:16]


def _named(r, rel):
    return [ln.strip() for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and rel in ln]


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "gemini"])
def test_ZB3_fifo_merged_config_uninstall(tmp_path, target, scope):
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg = w.cfg(target)
    if r0.rc or not cfg.is_file():
        pytest.skip(f"N/A: setup rc {r0.rc}")
    cfg.unlink()
    os.mkfifo(cfg)
    before = _snap(w)
    t0 = time.perf_counter()
    r = w.uninstall()
    dt = round(time.perf_counter() - t0, 2)
    after = _snap(w)
    rel = CFG[target]
    named = _named(r, rel.split("/")[-1])
    regular = [x for x in named if "not a regular file" in x]
    evidence(f"zb3/fifo/{target}/{scope}", P, "gate", rc=r.rc, hang=r.hang, dt=dt, named=named[:3], n_regular=len(regular),
             dig_before=_dig(before), dig_after=_dig(after), changed=sorted(k for k in set(before) | set(after)
                                                                            if before.get(k) != after.get(k))[:5],
             tb="Traceback" in r.text)
    assert not r.hang and dt < 30, f"hang ({dt}s)"
    assert "Traceback" not in r.text, r.tail()
    assert r.rc == 1, f"rc {r.rc}\n" + r.tail()
    assert len(regular) == 1 and len(named) == 1, f"must be named once with 'not a regular file': {named}\n" + r.tail()
    assert before == after, "a refused uninstall changed state"


SHAPES = ("src_int", "src_dict", "event_str", "entry_str", "hooks_list")


def _mangle(cfg, shape):
    doc = json.loads(cfg.read_text())
    hooks = doc.get("hooks")
    if shape == "hooks_list":
        doc["hooks"] = []
    elif shape == "event_str":
        ev = next(iter(hooks))
        hooks[ev] = "oops"
    elif shape == "entry_str":
        ev = next(iter(hooks))
        hooks[ev].append("oops")
    else:
        ev = next(iter(hooks))
        entry = hooks[ev][0]
        entry["_apm_source"] = 5 if shape == "src_int" else {}
    cfg.write_text(json.dumps(doc, indent=2))


def _lock_paths(w):
    import yaml
    doc = yaml.safe_load((read_bytes(w.lock()) or b"").decode("utf-8", "replace")) or {}
    found = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(k, str) and "hooks/pkga/" in k:
                    found.add(k)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str) and "hooks/pkga/" in o and not o.startswith("sha256:"):
            found.add(o)
    walk(doc)
    return sorted(found)


def _act(w, op):
    if op == "retire":
        w.pkg(None)
        return w.install()
    if op == "drop":
        w.manifest(deps=[])
        return w.install()
    return w.uninstall()


def _spelling_ok(named, w, scope, fname):
    want = f".claude/{fname}" if scope == "project" else f"~/.claude/{fname}"
    return all(want in x and str(w.base / ".claude") not in x for x in named)


@pytest.mark.parametrize("op", ["retire", "uninstall", "drop"])
@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("shape", SHAPES)
def test_ZB3_malformed_hand_edit(tmp_path, shape, scope, op):
    w = World(tmp_path, scope, targets=("claude",))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg = w.cfg()
    if r0.rc or not cfg.is_file():
        pytest.skip(f"N/A: setup rc {r0.rc}")
    _mangle(cfg, shape)
    cb = cfg.read_bytes()
    side = w.sidecar()
    sb = read_bytes(side)
    scripts = {str(p): p.read_bytes() for p in w.base.rglob("*") if p.is_file() and "hooks/pkga/" in str(p)
               and "apm_modules" not in str(p)}
    r = _act(w, op)
    named = _named(r, "settings.json")
    lock_paths = _lock_paths(w)
    lock_vs_disk = {p: (w.base / p).exists() or os.path.exists(p) for p in lock_paths}
    now_txt = cfg.read_text() if cfg.is_file() else ""
    evidence(f"zb3/malformed/{shape}/{scope}/{op}", P, "gate", rc=r.rc, hang=r.hang, tb="Traceback" in r.text,
             unhashable="unhashable" in r.text, named=[x[:300] for x in named[:3]], cfg_same=cfg.read_bytes() == cb if cfg.is_file() else None,
             lock_paths=lock_paths[:4], lock_vs_disk=lock_vs_disk, resync="resync" in r.text, tail=r.text[-700:])
    assert not r.hang, "hang"
    assert "Traceback" not in r.text and "unhashable" not in r.text, f"crash on {shape}/{op}\n" + r.tail()
    assert r.rc in (0, 1), f"undefined rc {r.rc}"
    assert len(named) <= 1, f"config named {len(named)} times: {named}"
    assert _spelling_ok(named, w, scope, "settings.json"), f"spelling: {named}"
    assert all(lock_vs_disk.values()), f"lock claims paths missing on disk: {lock_vs_disk}"
    if r.rc == 1:
        assert cfg.read_bytes() == cb, "refused but the config changed"
    if shape in ("src_int", "src_dict"):
        assert cfg.read_bytes() == cb, f"C2: the non-text-marker config changed ({op})\n" + r.tail()
        assert len(named) == 1, f"C2: must be named once: {named}\n" + r.tail()
        if op == "uninstall":
            assert r.rc == 1, f"C2: uninstall must refuse before any change (rc {r.rc})\n" + r.tail()
        if op == "retire":
            assert r.rc == 0, f"C2: retire keeps and names (rc {r.rc})\n" + r.tail()
    if shape == "entry_str":
        assert '"oops"' in now_txt, "the user's string entry did not survive"
    if shape == "event_str":
        assert '"oops"' in now_txt, "the user's string event value did not survive"
    if shape == "hooks_list":
        assert "resync" not in r.text, "resync line"
        if op == "uninstall":
            assert r.rc == 1 and len(named) == 1 and "found an array" in named[0], f"C1: {named}\n" + r.tail()
        if op == "retire":
            assert r.rc == 0 and len(named) == 1 and "found an array" in named[0], f"C1 retire: rc {r.rc} named {named}"
            assert cfg.read_bytes() == cb, "C1 retire changed the config"
    if op == "retire" and shape in ("src_int", "src_dict", "hooks_list"):
        lp = set(_lock_paths(w))
        held = {k: read_bytes(Path(k)) == v for k, v in scripts.items()}
        rel = {k: os.path.relpath(k, w.base) for k in scripts}
        in_lock = {rel[k]: rel[k] in lp for k in scripts}
        evidence(f"zb3/a11/{shape}/{scope}", P, "gate", held=held, in_lock=in_lock, side_same=read_bytes(side) == sb)
        assert scripts and all(held.values()), f"A11: hook scripts deleted/changed on a kept retire: {held}"
        assert all(in_lock.values()), f"A11: kept scripts dropped from apm.lock.yaml: {in_lock}"
        assert read_bytes(side) == sb, "A11: apm-hooks.json changed on a kept retire"
    if op == "retire" and shape in ("event_str", "entry_str"):
        removed = [os.path.relpath(k, w.base) for k in scripts if not Path(k).exists()]
        lp = set(_lock_paths(w))
        dangling = [x for x in removed if x in now_txt or x.split("/")[-1] in now_txt]
        stale = [x for x in removed if x in lp]
        evidence(f"zb3/i1/{shape}/{scope}", P, "gate", removed=removed, dangling=dangling, stale=stale)
        assert not dangling, f"I1: an entry still references a retired script: {dangling}"
        assert not stale, f"I1: the lock still claims a retired script: {stale}"


@pytest.mark.parametrize("op", ["retire", "uninstall", "drop"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_ZB3_sidecar_nontext_marker(tmp_path, scope, op):
    """apm-hooks.json record with _apm_source: 5: kept, named once, settings.json and apm-hooks.json byte-identical."""
    w = World(tmp_path, scope, targets=("claude",))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg, side = w.cfg(), w.sidecar()
    if r0.rc or not side.is_file():
        pytest.skip(f"N/A: setup rc {r0.rc}")
    doc = json.loads(side.read_text())
    hit = False
    for ev, recs in doc.items():
        if isinstance(recs, list):
            for rec in recs:
                if isinstance(rec, dict) and "_apm_source" in rec and not hit:
                    rec["_apm_source"] = 5
                    hit = True
    side.write_text(json.dumps(doc, indent=2))
    cb, sb = cfg.read_bytes(), side.read_bytes()
    r = _act(w, op)
    named = [ln.strip()[:220] for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln)
             and ("settings.json" in ln or "apm-hooks.json" in ln)]
    evidence(f"zb3/sidecar5/{scope}/{op}", P, "gate", rc=r.rc, tb="Traceback" in r.text, named=named[:3],
             cfg_same=read_bytes(cfg) == cb, side_same=read_bytes(side) == sb, tail=r.text[-600:])
    assert "Traceback" not in r.text and "unhashable" not in r.text, r.tail()
    assert r.rc in (0, 1)
    assert len(named) == 1, f"must be named once: {named}\n" + r.tail()
    assert read_bytes(cfg) == cb and read_bytes(side) == sb, "settings.json or apm-hooks.json changed"


@pytest.mark.parametrize("why", ["linked", "unparseable"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_ZB3_refused_retire_keeps_claim(tmp_path, why, scope):
    if why == "linked" and scope == "user":
        pytest.skip("N/A: -g writes through user-owned links (#5578)")
    w = World(tmp_path, scope, targets=("claude",))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg = w.cfg()
    if r0.rc or not cfg.is_file():
        pytest.skip(f"N/A: setup rc {r0.rc}")
    if why == "linked":
        real = w.dot / "settings.json"
        shutil.copy2(cfg, real)
        cfg.unlink()
        cfg.symlink_to(real)
    else:
        cfg.write_text(cfg.read_text()[:-5] + "{{{\n")
    script = next(p for p in w.base.rglob("pkga.py") if "apm_modules" not in str(p))
    rel = os.path.relpath(script, w.base)
    w.pkg(None)
    r1 = w.install()
    lock1 = (read_bytes(w.lock()) or b"").decode()
    r2 = w.install()
    lock2 = (read_bytes(w.lock()) or b"").decode()
    evidence(f"zb3/claim/{why}/{scope}", P, "gate", rc1=r1.rc, rc2=r2.rc, script=script.exists(),
             n1=lock1.count(rel), n2=lock2.count(rel), w1=r1.warns()[:3], w2=r2.warns()[:3])
    assert "Traceback" not in r1.text + r2.text
    assert script.exists(), "the kept script was deleted"
    assert lock1.count(rel) >= 1, f"the kept script's lock row was dropped after the refused retire\n" + r1.tail()
    assert lock2.count(rel) == lock1.count(rel), f"the next install re-claimed it ({lock1.count(rel)} -> {lock2.count(rel)})"
