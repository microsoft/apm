"""AUD zbind3 rows (B2b-2 gate): (b) FIFO merged hook config on uninstall; (c) malformed hand edits on retire/uninstall;
(d) a refused retire keeps the script's lock row and the next install claims it once."""

from __future__ import annotations

import hashlib
import json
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
    return [ln.strip()[:220] for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and rel in ln]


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


@pytest.mark.parametrize("op", ["retire", "uninstall"])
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
    src_entry = None
    if shape == "src_int":
        doc0 = json.loads(cb)
        src_entry = json.dumps(next(e for ev in doc0["hooks"].values() for e in ev
                                    if isinstance(e, dict) and e.get("_apm_source") == 5), sort_keys=True)
    if op == "retire":
        w.pkg(None)
        r = w.install()
    else:
        r = w.uninstall()
    named = _named(r, "settings.json")
    import yaml
    lock_doc = yaml.safe_load((read_bytes(w.lock()) or b"").decode("utf-8", "replace")) or {}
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
    walk(lock_doc)
    lock_paths = sorted(found)
    lock_vs_disk = {p: (w.base / p).exists() or os.path.exists(p) for p in lock_paths}
    script = next(iter(w.base.rglob("pkga.py")), None)
    evidence(f"zb3/malformed/{shape}/{scope}/{op}", P, "gate", rc=r.rc, hang=r.hang, tb="Traceback" in r.text,
             named=named[:3], cfg_same=cfg.read_bytes() == cb, lock_paths=lock_paths[:4], lock_vs_disk=lock_vs_disk,
             script=bool(script), warns=r.warns()[:3], tail=r.text[-600:])
    assert not r.hang, "hang"
    assert "Traceback" not in r.text, f"TRACEBACK on shape {shape}\n" + r.tail()
    assert r.rc in (0, 1), f"undefined rc {r.rc}"
    assert len(named) <= 1, f"config named {len(named)} times: {named}"
    if r.rc == 1:
        assert cfg.read_bytes() == cb, "refused but the config changed"
    assert all(lock_vs_disk.values()), f"lock claims paths missing on disk: {lock_vs_disk}"
    now_txt = cfg.read_text() if cfg.is_file() else ""
    if shape == "entry_str":
        assert '"oops"' in now_txt, "(i) the user's string entry did not survive"
    if shape == "src_int" and op == "uninstall":
        try:
            kept = [json.dumps(e, sort_keys=True) for ev in json.loads(now_txt).get("hooks", {}).values() for e in ev
                    if isinstance(e, dict)]
        except (ValueError, AttributeError):
            kept = []
        assert src_entry in kept, "(ii) pkga's entry with _apm_source: 5 was removed on uninstall"
        assert len(named) == 1, f"(ii) must be named once: {named}"
    if shape == "src_dict":
        want = ".claude/settings.json" if scope == "project" else "~/.claude/settings.json"
        assert named and all(want in x and str(w.base) not in x for x in named), \
            f"(iii) not named with the relative spelling {want}: {named}"
    if shape == "hooks_list" and op == "retire":
        assert not named and "resync" not in r.text, f"(iv-retire) named {len(named)}, resync {'resync' in r.text}"
    if shape == "hooks_list" and op == "uninstall":
        assert len(named) == 1 and "resync" not in r.text, f"(iv) named {len(named)}, resync {'resync' in r.text}"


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
