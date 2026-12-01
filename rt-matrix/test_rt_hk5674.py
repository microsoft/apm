"""#5674 R158 cells.

(b) replacement with the same marker across targets: old/pkgr (targets A,B) replaced by new/pkgr with
    `install --target B`: B holds only the new entry, A holds neither (old retired), project and -g.
(a) run_install_pipeline(logger=None) with an unreadable other-scope lock and a write due: refuses (raises or
    reports failure), the shared config byte-identical, the other scope's entries kept.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hk5598s import Shared

CFGS = {"claude": ".claude/settings.json", "cursor": ".cursor/hooks.json", "codex": ".codex/hooks.json",
        "gemini": ".gemini/settings.json"}
PAIRS = [("claude", "cursor"), ("claude", "codex"), ("claude", "gemini"), ("cursor", "gemini"),
         ("codex", "gemini"), ("cursor", "codex")]


def _stop_pkg(d, cmd):
    (d / "hooks").mkdir(parents=True, exist_ok=True)
    (d / "apm.yml").write_text("name: pkgr\nversion: 1.0.0\n")
    (d / "hooks/hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": cmd}]}]}}))


def _text(w, t):
    return (read_bytes(w.base / CFGS[t]) or b"").decode("utf-8", "replace")


@pytest.mark.parametrize("pair", PAIRS, ids=["+".join(p) for p in PAIRS])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK74_R158b_replacement_retires_elsewhere(tmp_path, scope, pair):
    a, b = pair
    w = World(tmp_path, scope, targets=pair)
    old = w.iso.root / "old" / "pkgr"
    new = w.iso.root / "new" / "pkgr"
    _stop_pkg(old, "echo pkgr-old")
    _stop_pkg(new, "echo pkgr-new")
    w.manifest(deps=[str(old)])
    r0 = w.install()
    if r0.rc != 0:
        pytest.skip(f"N/A: {a}+{b} cannot both take this hook at {scope} (rc {r0.rc})")
    before = {t: "pkgr-old" in _text(w, t) for t in pair}
    w.manifest(deps=[str(new)])
    r = w.apm("install", "--no-policy", *w.flag, "--target", b)
    after = {t: ("pkgr-old" in _text(w, t), "pkgr-new" in _text(w, t)) for t in pair}
    evidence(f"5674/R158b/{scope}/{a}+{b}", "P-OWN-install-scope-authority", "gate", rc=r.rc, hang=r.hang,
             before=before, after=after, warns=r.warns()[:3])
    if not all(before.values()):
        pytest.skip(f"N/A: the old entry did not deploy on every target: {before}")
    assert not r.hang and r.rc == 0, r.tail()
    assert after[b] == (False, True), f"{b}: expected only the new entry, got old/new={after[b]}\n" + r.tail()
    assert after[a][0] is False, f"R158(b): the old entry outlived its package on {a}\n" + r.tail()


SNIPPET = r'''
import sys
from pathlib import Path
from apm_cli.models.apm_package import APMPackage
from apm_cli.install.pipeline import run_install_pipeline
pkg = APMPackage.from_apm_yml(Path("apm.yml"))
try:
    res = run_install_pipeline(pkg, logger=None, no_policy=True)
    print("RESULT", type(res).__name__, repr(res)[:600])
except BaseException as e:
    print("RAISED", type(e).__name__, str(e)[:600])
    sys.exit(3)
'''


@pytest.mark.parametrize("kind", ["corrupt", "fifo"])
def test_HK74_R158a_pipeline_logger_none_refuses(tmp_path, kind):
    import os

    s = Shared(tmp_path, "inline", "r158a" + kind)
    s.w.pkg(["echo r158a-x"])
    for sc in ("project", "user"):
        s.manifest(sc, [str(s.w.pkgdir)])
        assert s.install(sc).rc == 0
    s.w.pkg(["echo r158a-y"], version="1.1.0")  # a write to the shared config is due
    lock = s.gdir / "apm.lock.yaml"
    lock.unlink()
    if kind == "fifo":
        os.mkfifo(lock)
    else:
        lock.write_text("dependencies: [ {\n")
    cfg = s.w.home / ".claude/settings.json"
    before = read_bytes(cfg)
    try:
        p = subprocess.run([sys.executable, "-c", SNIPPET], cwd=s.w.home, env=s.w.env, capture_output=True,
                           text=True, timeout=60)
        out, rc, hang = p.stdout + p.stderr, p.returncode, False
    except subprocess.TimeoutExpired:
        out, rc, hang = "", None, True
    same = read_bytes(cfg) == before
    evidence(f"5674/R158a/{kind}", "P-LAW-transaction.failed_command_preserves_state", "gate", rc=rc, hang=hang,
             same=same, out=out[-800:])
    assert not hang, "run_install_pipeline(logger=None) hung on the other-scope lock"
    assert same, "R158(a): the shared config changed with logger=None\n" + out[-800:]
    refused = rc == 3 or ("RESULT" in out and any(k in out.lower() for k in ("refus", "unreadable", "error", "fail")))
    assert refused, "R158(a): logger=None did not refuse (silent success)\n" + out[-800:]
