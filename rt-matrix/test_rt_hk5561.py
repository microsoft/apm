"""#5561 cells: no command blocks on a non-regular hook config; it refuses naming the path.

Promise: P-LAW-io.no_block_on_special_files (PROPOSED). Gate: no hang within 60 s, the path object
is not replaced, and (for kinds that must be refused) exit != 0 with the config named.
"""

from __future__ import annotations

import pytest

from hk_harness import CFG, STDIN_KINDS, World, evidence, lstate, make_kind

PROMISE = "P-LAW-io.no_block_on_special_files"
MUST_REFUSE = {"fifo", "link_fifo", "stdin", "devnull", "socket", "dir", "loop"}
CLAUDE_KINDS = ("fifo", "link_fifo", "stdin", "devnull", "socket", "dir", "loop", "dangling")


def _cell(tmp_path, target, scope, kind, phase):
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    cfg = w.cfg(target)
    if phase == "uninstall":
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
        if r0.not_deployed_at_user_scope(target):
            pytest.skip(f"N/A: {target} deploys no hooks at user scope")
    make_kind(cfg, kind, w.dot)
    before = lstate(cfg)
    r = w.install(stdin_open=kind in STDIN_KINDS) if phase == "install" else w.uninstall(stdin_open=kind in STDIN_KINDS)
    after = lstate(cfg)
    if r.not_deployed_at_user_scope(target):
        evidence(f"5561/{target}/{scope}/{kind}/{phase}", PROMISE, "na", rc=r.rc)
        pytest.skip(f"N/A: {target} deploys no hooks at user scope")
    named = r.names(CFG[target].split("/")[-1])
    evidence(f"5561/{target}/{scope}/{kind}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang, named=named,
             before=before, after=after, warns=r.warns()[:3])
    assert not r.hang, "HANG " + r.tail()
    assert after == before, f"config path object changed {before} -> {after}\n" + r.tail()
    assert "Traceback" not in r.text, r.tail()
    if kind in MUST_REFUSE and phase == "install":
        assert r.rc != 0 and named, "non-regular config not refused by name\n" + r.tail()


@pytest.mark.parametrize("phase", ["install", "uninstall"])
@pytest.mark.parametrize("scope", ["project", "user", "home_root"])
@pytest.mark.parametrize("kind", CLAUDE_KINDS)
def test_HK61_claude(tmp_path, kind, scope, phase):
    _cell(tmp_path, "claude", scope, kind, phase)


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("kind", ["fifo", "stdin", "socket"])
@pytest.mark.parametrize("target", ["cursor", "codex", "gemini", "antigravity"])
def test_HK61_other(tmp_path, target, kind, scope):
    _cell(tmp_path, target, scope, kind, "install")
