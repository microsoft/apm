"""#5699: uninstall retires the package's own executables.allow key (trust boundary).
Probes x scope {project, user (-g, $APM_HOME/apm.yml)}:
- own: p's key goes (named once); q's key, the user's own key and lookalike keys stay byte-identical;
- reinstall: p re-added -> its hook is not deployed and nothing runs until approved;
- refused: an uninstall refused over an unproven entry in p's slot (S2/R94b) leaves apm.yml byte-identical;
- dryrun: names the key, writes nothing.
"""

from __future__ import annotations

import json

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
