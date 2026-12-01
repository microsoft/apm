"""#5699: uninstall retires the package's own executables.allow key (trust boundary).
Probes x scope {project, user (-g, $APM_HOME/apm.yml)}:
- own: p's key goes (named once); q's key, the user's own key and lookalike keys stay byte-identical;
- reinstall: p re-added -> its hook is not deployed and nothing runs until approved;
- refused: an uninstall refused over an unproven entry in p's slot (S2/R94b) leaves apm.yml byte-identical;
- dryrun: names the key, writes nothing.
"""

from __future__ import annotations

import json
import os

import pytest
import yaml

from hk_harness import World, evidence, read_bytes
from test_rt_hkz import _run_all

P = "P-INV-I4.revoked_grant_never_outlives_package"
def _keys(w):
    if w.scope == "user":
        base = str(w.mroot / "vendor")
        return base + "/p", base + "/q", (base + "/p2", base + "/pp", base + "/p/", base + "/./p")
    return "./vendor/p", "./vendor/q", ("./vendor/p2", "./vendor/pp", "vendor/p", "./vendor/p/")


def _pkg(root, name):
    (root / ".apm/hooks/scripts").mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n")
    hooks = {"PreToolUse": [{"matcher": name, "hooks": [{"type": "command", "command": f"bash ./scripts/{name}.sh"}]}]}
    (root / ".apm/hooks" / f"{name}.json").write_text(json.dumps({"hooks": hooks}))
    sh = root / ".apm/hooks/scripts" / f"{name}.sh"
    sh.write_text(f"#!/bin/bash\necho RUN_{name.upper()}\n")
    sh.chmod(0o755)


def _world(tmp_path, scope, lookalikes=False):
    w = World(tmp_path, scope, targets=("claude",))
    for n in ("p", "q"):
        _pkg(w.mroot / "vendor" / n, n)
    kp, kq, looks = _keys(w)
    allow = {kp: {"hooks": True}, kq: {"hooks": True}, "acme/tool": {"hooks": True}}
    if lookalikes:
        allow.update({k: {"hooks": True} for k in looks})
    w.mroot.mkdir(parents=True, exist_ok=True)
    (w.mroot / "apm.yml").write_text(yaml.safe_dump({"name": "c", "version": "1.0.0", "targets": ["claude"],
                                                     "dependencies": {"apm": [kp, kq]},
                                                     "executables": {"allow": allow}}, sort_keys=False))
    r0 = w.apm("install", "--no-policy", *w.flag)
    return w, r0


def _allow(w):
    return dict(((yaml.safe_load((w.mroot / "apm.yml").read_text()) or {}).get("executables") or {}).get("allow") or {})


def _apm(w, *a):
    return w.apm(*a, *w.flag)


@pytest.mark.parametrize("probe", ["own", "reinstall", "refused", "dryrun"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK99_uninstall_retires_own_allow_key(tmp_path, scope, probe):
    w, r0 = _world(tmp_path, scope, lookalikes=probe == "own")
    if r0.rc != 0 or "p.sh" not in (read_bytes(w.cfg()) or b"").decode():
        pytest.skip(f"N/A: setup (rc {r0.rc}) {r0.text[-300:]}")
    kp, kq, looks = _keys(w)
    before_allow = _allow(w)
    if probe == "refused":
        cfg = w.cfg()
        doc = json.loads(cfg.read_text())
        doc["hooks"]["PreToolUse"].append({"matcher": "p", "hooks": [{"type": "command", "command": "bash ./user-own.sh"}]})
        cfg.write_text(json.dumps(doc, indent=2))
    mbytes = (w.mroot / "apm.yml").read_bytes()
    args = ["uninstall", kp] + (["--dry-run"] if probe == "dryrun" else [])
    r = _apm(w, *args)
    after_allow = _allow(w)
    removed = [ln.strip() for ln in r.text.splitlines() if "approval for" in ln and "executables.allow" in ln]
    rec = dict(rc=r.rc, hang=r.hang, removed=removed[:3], gone=sorted(set(before_allow) - set(after_allow)),
               bytes_same=(w.mroot / "apm.yml").read_bytes() == mbytes, warns=r.warns()[:3])
    if probe == "reinstall":
        r2 = _apm(w, "install", "--no-policy", kp)
        ran = _run_all(w)
        rec.update(rc2=r2.rc, p_deployed="p.sh" in (read_bytes(w.cfg()) or b"").decode(), ran_p="RUN_P" in ran,
                   ran_q="RUN_Q" in ran, p_key_back=kp in _allow(w), warns2=r2.warns()[:3])
    evidence(f"5699/{scope}/{probe}", P, "gate", **rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if probe == "refused":
        assert r.rc == 1, f"setup: expected the S2 refusal (rc 1), got {r.rc}\n" + r.tail()
        assert rec["bytes_same"], f"a refused uninstall changed apm.yml (allow gone: {rec['gone']})\n" + r.tail()
        return
    if probe == "dryrun":
        assert r.rc == 0 and rec["bytes_same"], "--dry-run wrote apm.yml\n" + r.tail()
        assert any(kp in ln for ln in removed), "--dry-run does not name the key\n" + r.tail()
        return
    assert r.rc == 0, r.tail()
    assert rec["gone"] == [kp], f"keys removed: {rec['gone']} (only {kp} may go)\n" + r.tail()
    assert len(removed) == 1, f"the removal must be named once: {removed}"
    for k in (kq, "acme/tool") + (looks if probe == "own" else ()):
        assert after_allow.get(k) == before_allow.get(k), f"{k} changed"
    if probe == "reinstall":
        assert rec["rc2"] == 0, "reinstall failed"
        assert not rec["p_deployed"] and not rec["ran_p"], "p's hook runs on a retired approval"
        assert rec["ran_q"], "q's still-approved hook no longer runs"


CRASH_SITE = r'''
import builtins, os, sys
_real_open, _real_replace, _real_rename = builtins.open, os.replace, os.rename
def _hit(p):
    try:
        return os.fspath(p).endswith("apm.yml")
    except TypeError:
        return False
class _Half:
    def __init__(self, f): self._f = f
    def write(self, s):
        self._f.write(s[: max(1, len(s) // 2)]); self._f.flush(); os._exit(137)
    def __getattr__(self, k): return getattr(self._f, k)
    def __enter__(self): return self
    def __exit__(self, *a): return self._f.__exit__(*a)
def _open(file, mode="r", *a, **k):
    f = _real_open(file, mode, *a, **k)
    return _Half(f) if _hit(file) and any(c in mode for c in "wa") else f
def _replace(src, dst, *a, **k):
    if _hit(dst):
        os._exit(137)
    return _real_replace(src, dst, *a, **k)
import io, pathlib
_real_io_open = io.open
def _io_open(file, mode="r", *a, **k):
    f = _real_io_open(file, mode, *a, **k)
    return _Half(f) if _hit(file) and any(c in mode for c in "wa") else f
io.open = _io_open
_real_wt = pathlib.Path.write_text
def _wt(self, data, *a, **k):
    if _hit(self):
        with _real_io_open(self, "w", encoding="utf-8") as f:
            f.write(data[: max(1, len(data) // 2)]); f.flush()
        os._exit(137)
    return _real_wt(self, data, *a, **k)
pathlib.Path.write_text = _wt
builtins.open = _open
os.replace = _replace
os.rename = lambda s, d, *a, **k: _replace(s, d)
'''


def _man(w, deps, allow):
    w.mroot.mkdir(parents=True, exist_ok=True)
    (w.mroot / "apm.yml").write_text(yaml.safe_dump({"name": "c", "version": "1.0.0", "targets": ["claude"],
                                                     "dependencies": {"apm": deps},
                                                     "executables": {"allow": allow}}, sort_keys=False))


def _exe(w):
    return (yaml.safe_load((w.mroot / "apm.yml").read_text()) or {}).get("executables", "<absent>")


@pytest.mark.parametrize("row", ["i_revoke_then_other", "ii_only_approval", "iii_seeded_empty", "iv_crash",
                                 "iv_readonly", "v_lock_identity"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK99B_empty_allow_kept(tmp_path, scope, row):
    w = World(tmp_path, scope, targets=("claude",))
    for n in ("p", "q"):
        _pkg(w.mroot / "vendor" / n, n)
    kp, kq, _ = _keys(w)
    rec = {}
    if row == "iii_seeded_empty":
        _man(w, [kp], {})
        r = _apm(w, "install", "--no-policy")
        ran = _run_all(w)
        rec.update(rc=r.rc, deployed="p.sh" in (read_bytes(w.cfg()) or b"").decode(), ran="RUN_P" in ran, exe=_exe(w),
                   warns=r.warns()[:3])
        evidence(f"5699b/{scope}/{row}", P, "gate", **rec)
        assert not r.hang and "Traceback" not in r.text, r.tail()
        assert not rec["deployed"] and not rec["ran"], "a hook was registered with an empty allow block\n" + r.tail()
        assert rec["exe"] == {"allow": {}}, f"executables changed: {rec['exe']}"
        return
    if row == "ii_only_approval":
        _man(w, [kp], {kp: {"hooks": True}})
    elif row == "v_lock_identity":
        _man(w, [kp, kq], {"_local/p": {"hooks": True}, "_local/q": {"hooks": True}, kq: {"hooks": True}})
    else:
        _man(w, [kp, kq], {kp: {"hooks": True}, kq: {"hooks": True}})
    r0 = _apm(w, "install", "--no-policy")
    rec["setup_p"] = "p.sh" in (read_bytes(w.cfg()) or b"").decode()
    if r0.rc != 0:
        evidence(f"5699b/{scope}/{row}", P, "gate", setup_rc=r0.rc, tail=r0.text[-300:])
        pytest.skip(f"N/A: setup rc {r0.rc}")
    man = w.mroot / "apm.yml"
    if row == "i_revoke_then_other":
        doc = yaml.safe_load(man.read_text())
        doc["executables"]["allow"].pop(kp)
        man.write_text(yaml.safe_dump(doc, sort_keys=False))
        r = _apm(w, "uninstall", kq)
        rec.update(rc_un=r.rc, exe_after_un=_exe(w))
        r2 = _apm(w, "install", "--no-policy")
        ran = _run_all(w)
        rec.update(rc=r2.rc, deployed="p.sh" in (read_bytes(w.cfg()) or b"").decode(), ran="RUN_P" in ran,
                   warns=r2.warns()[:3])
        evidence(f"5699b/{scope}/{row}", P, "gate", **rec)
        assert r.rc == 0 and rec["exe_after_un"] == {"allow": {}}, f"emptied allow not kept: {rec['exe_after_un']}"
        assert not rec["deployed"] and not rec["ran"], "the revoked package's hook runs after the allow emptied\n" + r2.tail()
        return
    if row == "ii_only_approval":
        r = _apm(w, "uninstall", kp)
        rec.update(rc_un=r.rc, exe_after_un=_exe(w))
        r2 = _apm(w, "install", "--no-policy", kp)
        ran = _run_all(w)
        rec.update(rc=r2.rc, deployed="p.sh" in (read_bytes(w.cfg()) or b"").decode(), ran="RUN_P" in ran,
                   exe=_exe(w), warns=r2.warns()[:3])
        evidence(f"5699b/{scope}/{row}", P, "gate", **rec)
        assert rec["exe_after_un"] == {"allow": {}}, f"after uninstall executables == {rec['exe_after_un']}"
        assert rec["exe"] == {"allow": {}}, f"after reinstall executables == {rec['exe']}"
        assert not rec["deployed"] and not rec["ran"], "the reinstalled package's hook runs without approval\n" + r2.tail()
        return
    before = man.read_bytes()
    if row == "v_lock_identity":
        allow0 = _allow(w)
        r = _apm(w, "uninstall", kp)
        after = _allow(w)
        rec.update(rc=r.rc, gone=sorted(set(allow0) - set(after)), warns=r.warns()[:3])
        evidence(f"5699b/{scope}/{row}", P, "gate", **rec)
        assert r.rc == 0, r.tail()
        assert set(rec["gone"]) <= {kp, "_local/p"}, f"a non-p key was retired: {rec['gone']}"
        assert after.get("_local/q") == allow0["_local/q"] and after.get(kq) == allow0[kq], "q's keys changed"
        return
    if row == "iv_crash":
        site = tmp_path / "crashsite"
        site.mkdir()
        (site / "sitecustomize.py").write_text(CRASH_SITE)
        env = dict(w.env, PYTHONPATH=os.pathsep.join(x for x in (str(site), w.env.get("PYTHONPATH", "")) if x))
        r = w.apm("uninstall", kp, *w.flag, env=env)
    else:
        man.chmod(0o444)
        r = _apm(w, "uninstall", kp)
        man.chmod(0o644)
    now = man.read_bytes()
    try:
        parsed = yaml.safe_load(now)
        valid = isinstance(parsed, dict)
    except yaml.YAMLError:
        parsed, valid = None, False
    same = now == before
    complete = valid and kp not in ((parsed.get("executables") or {}).get("allow") or {}) and \
        kp not in ((parsed.get("dependencies") or {}).get("apm") or [])
    kq_ok = valid and kq in ((parsed.get("dependencies") or {}).get("apm") or []) and \
        kq in ((parsed.get("executables") or {}).get("allow") or {})
    rec.update(rc=r.rc, same=same, valid=valid, complete=complete, q_kept=kq_ok, size=[len(before), len(now)],
               head=now[:400].decode("utf-8", "replace"), warns=r.warns()[:3], tail=r.text[-300:])
    evidence(f"5699b/{scope}/{row}", P, "gate", **rec)
    assert valid and (same or kq_ok), f"apm.yml torn: q's dependency/approval lost (size {len(before)}->{len(now)})"
    if row == "iv_crash":
        assert same, "a crash mid-write changed apm.yml"
    else:
        assert same or complete, "read-only apm.yml left half-applied"


@pytest.mark.parametrize("cmd", ["uninstall", "approve", "install_mcp"])
@pytest.mark.parametrize("shape", ["crash", "linked"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK99C_manifest_writes_atomic(tmp_path, scope, shape, cmd):
    """Every apm.yml writer (uninstall's allow retire, approve, install --mcp): a kill mid-write leaves apm.yml
    byte-identical with no staging file left; a LINKED apm.yml is written at its referent and stays a link."""
    w = World(tmp_path, scope, targets=("claude",))
    for n in ("p", "q"):
        _pkg(w.mroot / "vendor" / n, n)
    kp, kq, _ = _keys(w)
    allow = {kq: {"hooks": True}} if cmd == "approve" else {kp: {"hooks": True}, kq: {"hooks": True}}
    _man(w, [kp, kq], allow)
    man = w.mroot / "apm.yml"
    real = None
    if shape == "linked":
        real = w.dot / "apm.yml"
        real.write_bytes(man.read_bytes())
        man.unlink()
        man.symlink_to(real)
    r0 = _apm(w, "install", "--no-policy")
    target = real or man
    before = target.read_bytes()
    listing = sorted(os.listdir(target.parent))
    args = {"uninstall": ["uninstall", kp], "approve": ["approve", kp],
            "install_mcp": ["install", "--no-policy", "--mcp", "rtsrv", "--", "echo", "hi"]}[cmd]
    if shape == "crash":
        site = tmp_path / "crashsite"
        site.mkdir()
        (site / "sitecustomize.py").write_text(CRASH_SITE)
        env = dict(w.env, PYTHONPATH=os.pathsep.join(x for x in (str(site), w.env.get("PYTHONPATH", "")) if x))
        r = w.apm(*args, *w.flag, env=env)
    else:
        r = _apm(w, *args)
    now = target.read_bytes()
    left = sorted(set(os.listdir(target.parent)) - set(listing))
    rec = dict(rc0=r0.rc, rc=r.rc, same=now == before, staging=[x for x in left if "apm-atomic" in x or x.endswith(".tmp")],
               left=left[:5], link_kept=man.is_symlink() if shape == "linked" else None,
               changed=now != before, warns=r.warns()[:3], tail=r.text[-300:])
    if shape == "crash" and rec["staging"]:
        rs = _apm(w, "install", "--no-policy")
        rec.update(next_rc=rs.rc, staging_after_next=sorted(x for x in os.listdir(target.parent) if "apm-atomic" in x))
    evidence(f"5699c/{scope}/{shape}/{cmd}", P, "gate", **rec)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if shape == "crash":
        assert rec["same"], f"a kill mid-write changed apm.yml (rc {r.rc})\n" + r.tail()
        assert not rec.get("staging_after_next"), f"staging file never swept: {rec.get('staging_after_next')}"
    else:
        assert rec["link_kept"], "the linked apm.yml was replaced by a regular file\n" + r.tail()
        if r.rc == 0:
            assert rec["changed"], f"{cmd} through a linked apm.yml did not write the referent\n" + r.tail()
