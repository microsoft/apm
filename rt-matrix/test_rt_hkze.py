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
    disabled_inplace = script.with_name(script.name + ".disabled")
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
    refusing = [ln.strip()[:200] for ln in r.text.splitlines() if "Refusing deployment through a symlinked path component" in ln]
    rec.update(refusing=len(refusing), rlines=refusing[:2], inplace=disabled_inplace.exists(),
               inplace_same=read_bytes(disabled_inplace) == edited if disabled_inplace.exists() else None)
    if variant == "plant" and disabled_inplace.exists():
        # remedy: remove the planted link, put the script back, re-approve, install -> runs again
        (_state(w) / "disabled-hooks").unlink()
        disabled_inplace.rename(script)
        _manifest(w, {key: {"hooks": True}})
        r3 = w.install(str(b))
        rec.update(restore_rc=r3.rc, restore_runs=bool(_zmark_cmds(w)))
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
        assert len(refusing) == 1, f"the refusal must be named once: {refusing}"
        assert rec["inplace"] and rec["inplace_same"], "the script was not renamed in place to .disabled (byte-identical)"


def _hook_cfgs(w, tgt):
    from test_rt_hkz import _cfgs
    return {str(p): read_bytes(p) for p in _cfgs(w, tgt)}


@pytest.mark.parametrize("mode", ["nogate", "denied"])
@pytest.mark.parametrize("ed", ["a", "b"])
@pytest.mark.parametrize("tgt", ["claude", "copilot"])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "i", "u", "p"])
def test_HKZW_withdrawn_vs_denied(tmp_path, op, sc, tgt, ed, mode):
    """nogate: the executables block is removed entirely (no gate) -> config active, unchanged, nothing aside,
    no Moved/Retired line, rc 0. denied: an explicit deny -> edited moved aside (line ==1), unedited removed, rc 0."""
    if op == "p" and sc == "user":
        pytest.skip("N/A")
    w = World(tmp_path, sc, targets=(tgt,))
    b, key = _bundle(w)
    rec = {"zw": mode, "op": op, "sc": sc, "tgt": tgt, "ed": ed}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}}, tgt)
    r1 = w.install(str(b))
    from test_rt_hkz import _cfgs
    dep = [c for c in _cmds(w, tgt) if "x.sh" in c]
    if r1.rc or not dep:
        _z(dict(rec, rc1=r1.rc))
        pytest.skip("N/A: not deployed")
    if ed == "b":
        if tgt == "claude":
            cfg = w.cfg()
            doc = json.loads(cfg.read_text())
            doc["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Write"
            cfg.write_text(json.dumps(doc, indent=2))
        else:
            for cfg in _cfgs(w, tgt):
                if "x.sh" in cfg.read_text():
                    cfg.write_text(cfg.read_text() + "\n ")
    before = _hook_cfgs(w, tgt)
    m = w.mroot / "apm.yml"
    data = json.loads(m.read_text())
    if mode == "nogate":
        data.pop("executables", None)
    else:
        data["executables"] = {"deny": {key: {"hooks": True}}}
    m.write_text(json.dumps(data))
    r = _op(w, op, b)
    after = _hook_cfgs(w, tgt)
    from test_rt_hkz import _disabled, _run_all
    ran = "ZMARK" in _run_all(w, tgt)
    lines = [ln.strip()[:200] for ln in r.text.splitlines() if "Moved hook" in ln or "Retired hooks" in ln]
    rec.update(rc=r.rc, same=after == before, ran=ran, dis=_disabled(w), lines=lines[:3],
               after=[c for c in _cmds(w, tgt) if "x.sh" in c], warns=r.warns()[:3], o=r.text[-2000:])
    _z(rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert r.rc == 0, r.tail()
    if mode == "nogate" and op == "x":
        assert not lines, f"gate off: no Moved/Retired line expected: {lines}"
    elif mode == "nogate":
        assert rec["same"] and not rec["dis"] and not lines, f"gate off must leave the config alone: {lines} {rec['dis']}"
    else:
        assert not ran and not rec["after"], "a denied bundle's hook is still active\n" + r.tail()
        if ed == "b":
            assert len(rec["dis"]) >= 1 and sum("Moved hook" in x for x in lines) == 1, f"edited not moved once: {lines}"


@pytest.mark.parametrize("var", ["plain", "edited", "foreign"])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "i", "u", "p"])
def test_HKZL_linked_parent_dir(tmp_path, op, sc, var):
    """The bundle script's parent dir replaced by a user link to an outside copy; withdraw -> rc 1, one [x]
    'Kept hook script ... a user link replaced ...', no 'Moved hook script', link and outside files unchanged."""
    if op == "p" and sc == "user":
        pytest.skip("N/A")
    w = World(tmp_path, sc, targets=("claude",))
    b, key = _bundle(w)
    rec = {"zl": "parent", "op": op, "sc": sc, "var": var}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}})
    r1 = w.install(str(b))
    dep = [c for c in _cmds(w) if "x.sh" in c]
    if r1.rc or not dep:
        _z(dict(rec, rc1=r1.rc))
        pytest.skip("N/A: not deployed")
    import shutil
    script = _path_of(w, dep[0])
    out = w.dot / "scripts-out"
    shutil.copytree(script.parent, out)
    shutil.rmtree(script.parent)
    script.parent.symlink_to(out, target_is_directory=True)
    if var == "edited":
        (out / script.name).write_bytes((out / script.name).read_bytes() + b"echo ZMARK-EDITED\n")
    if var == "foreign":
        w.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(sorted({str(out), os.path.realpath(out)}))
    snap = {p.name: p.read_bytes() for p in out.iterdir()}
    _manifest(w, {})
    r = _op(w, op, b)
    x = [ln.strip() for ln in r.text.splitlines() if ln.strip().startswith(("[x]", "Error"))]
    kept = [ln for ln in x if "Kept hook script" in ln and "user link" in ln]
    rec.update(rc=r.rc, kept=len(kept), x=x[:3], moved=sum("Moved hook script" in ln for ln in r.text.splitlines()),
               link=script.parent.is_symlink(), out_same={p.name: p.read_bytes() for p in out.iterdir()} == snap,
               zmark=_zmark_cmds(w), o=r.text[-1500:])
    _z(rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    asides = sorted({p.resolve() for root in (w.base / ".apm/disabled-hooks", _state(w) / "disabled-hooks") if root.is_dir()
                     for p in root.rglob("*") if p.is_file() and "x.sh" in p.name})
    rec.update(asides=len(asides), aside_same=[read_bytes(p) == snap.get(script.name) for p in asides][:2])
    _z(dict(rec, phase="post"))
    assert rec["link"], "the user's link was replaced\n" + r.tail()
    if sc == "user" and var == "plain":
        assert r.rc == 0 and not rec["zmark"], r.tail()  # #5578: unedited script retired through a user-owned link
        return
    if sc == "user" and var == "edited":
        assert rec["asides"] == 1 and rec["aside_same"] == [True] and rec["moved"] == 1, \
            f"-g edited script behind a user link must be moved aside once: {rec}\n" + r.tail()
        return
    assert rec["out_same"], "the outside files changed\n" + r.tail()
    assert r.rc == 1 and len(kept) == 1 and rec["moved"] == 0, f"rc {r.rc} kept {len(kept)} moved {rec['moved']}: {x}"
    assert not any(ln.startswith("Error") for ln in x), "bare click Error line"


CHMOD_SITE = r'''
import os
_real = os.chmod
def _chmod(path, mode, *a, **k):
    if "disabled-hooks" in os.fspath(path):
        raise PermissionError(1, "chmod refused by test", os.fspath(path))
    return _real(path, mode, *a, **k)
os.chmod = _chmod
'''


def _lock_path(w):
    return (Path(w.env.get("APM_HOME") or w.mroot) if w.scope == "user" else w.base) / "apm.lock.yaml"


@pytest.mark.parametrize("kind", ["chmodfail", "backslash"])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "i"])
def test_HKZR_per_file_config_edge(tmp_path, op, sc, kind):
    import yaml
    from test_rt_hkz import _cfgs, _run_all
    w = World(tmp_path, sc, targets=("copilot",))
    b, key = _bundle(w)
    rec = {"zr": kind, "op": op, "sc": sc}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}}, "copilot")
    r1 = w.install(str(b))
    cfgs = [p for p in _cfgs(w, "copilot") if "x.sh" in p.read_text()]
    if r1.rc or not cfgs:
        _z(dict(rec, rc1=r1.rc))
        pytest.skip("N/A: not deployed")
    cfg = cfgs[0]
    cfg.write_text(cfg.read_text() + "\n ")
    edited = cfg.read_bytes()
    lock = _lock_path(w)
    rel = None
    if kind == "backslash":
        doc = yaml.safe_load(lock.read_text())
        added = []

        def walk(o):
            if isinstance(o, list):
                extra = [x.replace("/", "\\") for x in o if isinstance(x, str) and cfg.name in x and "/" in x]
                o.extend(extra)
                added.extend(extra)
                for x in o:
                    walk(x)
            elif isinstance(o, dict):
                for v in o.values():
                    walk(v)
        walk(doc)
        lock.write_text(yaml.safe_dump(doc, sort_keys=False))
        rec["added"] = added[:3]
    env = None
    if kind == "chmodfail":
        site = tmp_path / "chsite"
        site.mkdir()
        (site / "sitecustomize.py").write_text(CHMOD_SITE)
        env = dict(w.env, PYTHONPATH=os.pathsep.join(x for x in (str(site), w.env.get("PYTHONPATH", "")) if x))
    _manifest(w, {}, "copilot")
    r = (w.apm("install", "--no-policy", *w.flag, str(b), env=env) if op == "x" else
         w.apm("install", "--no-policy", *w.flag, env=env))
    asides = sorted({p.resolve() for root in (w.base / ".apm/disabled-hooks", Path(w.env.get("APM_HOME") or w.mroot) / "disabled-hooks")
                     if root.is_dir() for p in root.rglob("*") if p.is_file() and cfg.name in p.name})
    lock_txt = (read_bytes(lock) or b"").decode("utf-8", "replace")
    named_aside = [ln.strip()[:220] for ln in r.text.splitlines() if asides and asides[0].name in ln]
    rec.update(rc=r.rc, n_aside=len(asides), aside_same=[read_bytes(p) == edited for p in asides][:2],
               cfg_exists=cfg.exists(), claim_left=cfg.name in lock_txt,
               lock_lines=[ln.strip()[:160] for ln in lock_txt.splitlines() if cfg.name in ln][:6], named=len(named_aside),
               incomplete=[ln.strip()[:200] for ln in r.text.splitlines() if "incomplete" in ln.lower()][:2],
               ran="ZMARK" in _run_all(w, "copilot"), warns=r.warns()[:4], o=r.text[-2000:])
    _z(rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert len(asides) == 1 and rec["aside_same"] == [True] and not rec["cfg_exists"], f"not moved once: {rec}"
    assert not rec["ran"], "the withdrawn config still runs"
    assert not rec["claim_left"], "the moved config (some spelling) is still claimed in the lock (R186b)"
    assert rec["named"] == 1, f"the aside path must be named once, got {rec['named']}\n" + r.tail()
    assert not rec["incomplete"], f"spurious incomplete-retirement line: {rec['incomplete']}"


XDEV_SITE = r'''
import errno, glob, json, os, stat
_rn, _rp, _ul = os.rename, os.replace, os.unlink
LOG = os.environ.get("RT_XDEV_LOG")
def _hit(dst):
    return "disabled-hooks" in os.fspath(dst)
def _staged(src):
    return os.path.basename(os.fspath(src)).startswith("apm-atomic-")
def _rename(src, dst, *a, **k):
    if _hit(dst) and not _staged(src):
        raise OSError(errno.EXDEV, "cross-device link (test)", os.fspath(dst))
    return _rn(src, dst, *a, **k)
def _replace(src, dst, *a, **k):
    if _hit(dst) and not _staged(src):
        raise OSError(errno.EXDEV, "cross-device link (test)", os.fspath(dst))
    return _rp(src, dst, *a, **k)
def _unlink(path, *a, **k):
    p = os.fspath(path)
    if LOG and ("hooks" in p) and not _hit(p):
        modes = {}
        for root in json.loads(os.environ.get("RT_XDEV_ROOTS", "[]")):
            for dp, dn, fn in os.walk(root):
                for f in fn:
                    if f.endswith(".disabled"):
                        q = os.path.join(dp, f)
                        modes[q] = oct(stat.S_IMODE(os.lstat(q).st_mode))
        with open(LOG, "a") as fh:
            fh.write(json.dumps({"unlink": p, "aside_modes": modes}) + "\n")
    return _ul(path, *a, **k)
os.rename, os.replace, os.unlink = _rename, _replace, _unlink
'''


@pytest.mark.parametrize("tgt", ["copilot", "claude"])
@pytest.mark.parametrize("sc", ["project", "user"])
def test_HKZF_copy_fallback_mode_before_unlink(tmp_path, sc, tgt):
    """move_aside's copy fallback (rename forced to fail with EXDEV): the aside is 0600 BEFORE the source is
    unlinked, byte-identical, named once, nothing runs."""
    from test_rt_hkz import _cfgs, _run_all
    w = World(tmp_path, sc, targets=(tgt,))
    b, key = _bundle(w)
    rec = {"zf": tgt, "sc": sc}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}}, tgt)
    r1 = w.install(str(b))
    if tgt == "copilot":
        srcs = [p for p in _cfgs(w, tgt) if "x.sh" in p.read_text()]
        if r1.rc or not srcs:
            _z(dict(rec, rc1=r1.rc))
            pytest.skip("N/A: not deployed")
        src = srcs[0]
        src.write_text(src.read_text() + "\n ")
    else:
        dep = [c for c in _cmds(w) if "x.sh" in c]
        if r1.rc or not dep:
            _z(dict(rec, rc1=r1.rc))
            pytest.skip("N/A: not deployed")
        src = _path_of(w, dep[0])
        src.write_bytes(src.read_bytes() + b"echo ZMARK-EDITED\n")
    edited = src.read_bytes()
    site = tmp_path / "xdev"
    site.mkdir()
    (site / "sitecustomize.py").write_text(XDEV_SITE)
    log = tmp_path / "xdev.log"
    roots = [str(w.base / ".apm"), str(_state(w))]
    env = dict(w.env, RT_XDEV_LOG=str(log), RT_XDEV_ROOTS=json.dumps(roots),
               PYTHONPATH=os.pathsep.join(x for x in (str(site), w.env.get("PYTHONPATH", "")) if x))
    _manifest(w, {}, tgt)
    r = w.apm("install", "--no-policy", *w.flag, env=env)
    events = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    at_unlink = [e for e in events if os.path.realpath(e["unlink"]) == os.path.realpath(src)]
    asides = sorted({Path(p).resolve() for root in roots if Path(root, "disabled-hooks").is_dir()
                     for p in Path(root, "disabled-hooks").rglob("*.disabled")})
    moved = sum("Moved hook" in ln for ln in r.text.splitlines())
    rec.update(rc=r.rc, n_aside=len(asides), aside_same=[read_bytes(p) == edited for p in asides][:2],
               mode_at_unlink=[list(e["aside_modes"].values()) for e in at_unlink][:2],
               final_mode=[oct(stat.S_IMODE(os.lstat(p).st_mode)) for p in asides][:2], src_exists=src.exists(),
               moved=moved, ran="ZMARK" in _run_all(w, tgt), o=r.text[-1500:])
    _z(rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert r.rc == 0 and not rec["src_exists"] and rec["n_aside"] == 1 and rec["aside_same"] == [True], f"{rec}"
    assert at_unlink and all(m == ["0o600"] for m in rec["mode_at_unlink"]), f"aside not 0600 at unlink: {rec['mode_at_unlink']}"
    assert moved == 1 and not rec["ran"], f"moved {moved}, ran {rec['ran']}"


@pytest.mark.parametrize("mode", ["noop2", "bundle_intact", "recheck", "f2_dryrun"])
def test_HKZP_prune_linked_config(tmp_path, mode):
    """Project prune with a linked .claude/settings.json: a no-op prune is not refused; a local-bundle re-check prune
    (approval withdrawn) refuses before any change and the snapshot (project tree + link target) is unchanged."""
    import shutil
    rec = {"zp": mode}
    if mode == "noop2":
        # no local bundle: one package without hooks, a linked settings.json, nothing to prune
        w = World(tmp_path, "project", targets=("claude",))
        w.pkg(None)
        w.manifest()
        r1 = w.install()
        cfg = w.cfg()
        real = w.dot / "settings.json"
        real.write_text('{"model": "x"}\n')
        if cfg.exists() or cfg.is_symlink():
            cfg.unlink()
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.symlink_to(real)
        return _zp_finish(w, cfg, real, rec, mode, r1)
    w = World(tmp_path, "project", targets=("claude",))
    b, key = _bundle(w)
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}})
    r1 = w.install(str(b))
    cfg = w.cfg()
    if r1.rc or not cfg.is_file():
        _z(dict(rec, rc1=r1.rc))
        pytest.skip("N/A: not deployed")
    real = w.dot / "settings.json"
    shutil.copy2(cfg, real)
    cfg.unlink()
    cfg.symlink_to(real)
    if mode in ("recheck", "f2_dryrun"):
        _manifest(w, {})
    return _zp_finish(w, cfg, real, rec, mode, r1)


@pytest.mark.parametrize("case", ["t1_codex", "t1_dropped", "t2_inline"])
def test_HKZP_t12_prune_linked_config(tmp_path, case):
    """T1: a bundle packed with targets [claude] installed for codex, linked .codex/hooks.json; T2: an inline-only
    bundle (no script files), linked .claude/settings.json. Approval withdrawn -> prune refuses (rc 1), names the
    linked config once, and the project tree + link target digests are unchanged."""
    import shutil
    tgt = "codex" if case.startswith("t1") else "claude"
    rec = {"zp": case}
    w = World(tmp_path, "project", targets=("claude", "codex") if case == "t1_dropped" else (tgt,))
    b, key = _bundle(w, inline=case == "t2_inline")
    if not b:
        _z(rec)
        pytest.fail("setup: no bundle")
    _manifest(w, {key: {"hooks": True}}, tgt)
    if case == "t1_dropped":
        m = w.mroot / "apm.yml"
        m.write_text(json.dumps(dict(json.loads(m.read_text()), targets=["claude", "codex"])))
    r1 = w.install(str(b))
    cfg = w.cfg(tgt)
    mark = "ZMARK-INLINE" if case == "t2_inline" else "x.sh"
    deployed = cfg.is_file() and mark in cfg.read_text()
    if r1.rc or not deployed:
        _z(dict(rec, rc1=r1.rc, cfg=str(cfg), exists=cfg.exists(), o=r1.text[-1500:]))
        pytest.fail(f"setup: bundle hooks not deployed to {cfg.name} (rc {r1.rc})\n" + r1.tail())
    real = w.dot / f"{tgt}-{cfg.name}"
    shutil.copy2(cfg, real)
    cfg.unlink()
    cfg.symlink_to(real)
    _manifest(w, {}, "claude" if case == "t1_dropped" else tgt)
    return _zp_finish(w, cfg, real, rec, case, r1, rel=str(cfg.relative_to(w.base)))


def _zp_finish(w, cfg, real, rec, mode, r1, rel=None):
    def snap():
        out = {}
        for p in sorted(w.base.rglob("*")):
            if "apm_modules" in p.parts or ".cache" in p.parts:
                continue
            out[str(p.relative_to(w.base))] = ("L", os.readlink(p)) if p.is_symlink() else (
                read_bytes(p) if p.is_file() else "D")
        out["<real>"] = read_bytes(real)
        return out

    before = snap()
    r = w.apm("prune", "--dry-run") if mode == "f2_dryrun" else w.apm("prune")
    after = snap()
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    import hashlib

    def dig(d, only_real):
        items = sorted((k, v) for k, v in d.items() if (k == "<real>") == only_real)
        return hashlib.sha256(repr(items).encode()).hexdigest()[:16]
    rel = rel or ".claude/settings.json"
    named = [ln.strip()[:240] for ln in r.text.splitlines()
             if ("[!]" in ln or "[x]" in ln) and (rel in ln or real.name in ln)]
    rec.update(rc=r.rc, changed=changed[:6], warns=r.warns()[:4], o=r.text[-1500:], named=named[:4],
               tree_before=dig(before, False), tree_after=dig(after, False),
               real_before=dig(before, True), real_after=dig(after, True))
    _z(rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if mode == "noop2":
        assert r.rc == 0 and "Prune stopped" not in r.text, f"a no-op prune (no bundle) with a linked config was refused\n" + r.tail()
        assert not changed, f"no-op prune changed state: {changed}"
    else:
        assert r.rc == 1, f"a re-check prune with a linked config must refuse (rc {r.rc})\n" + r.tail()
        assert not changed, f"the refusal changed state: {changed}\n" + r.tail()
        if mode.startswith("t") or mode == "f2_dryrun":
            assert len(named) == 1, f"the linked config {rel} must be named once: {named}\n" + r.tail()
