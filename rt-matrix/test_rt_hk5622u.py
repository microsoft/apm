"""#5622 probe: HOME project, unreadable / FIFO USER lock; a project uninstall/prune never deletes a file the
user scope could own (any path a `-g` install of the same package writes under HOME), cleans only project-only
roots, and prints one [!] with 'apm install -g' when it keeps something.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hk_harness import World, evidence

TARGETS = ["claude", "cursor", "codex", "gemini", "windsurf", "antigravity", "copilot", "opencode", "kiro"]
_USER_ROOTS: dict = {}


def _files(root: Path, skip=(".apm", "apm_modules", "apm.yml", "apm.lock.yaml", "w")) -> set[str]:
    out = set()
    for dp, dn, fn in os.walk(root):
        rel = Path(dp).relative_to(root)
        if rel.parts and rel.parts[0] in skip:
            dn[:] = []
            continue
        for f in fn:
            out.add(str(rel / f))
    return out


def _user_roots(tmp_path: Path, target: str) -> set[str]:
    if target not in _USER_ROOTS:
        w = World(tmp_path / f"probe-{target}", "user", targets=(target,))
        w.hooked()
        w.manifest()
        before = _files(w.home)
        r = w.install()
        new = _files(w.home) - before
        _USER_ROOTS[target] = {"/".join(Path(p).parts[:2]) for p in new if not p.startswith(".apm")} if r.rc == 0 else set()
    return _USER_ROOTS[target]


@pytest.mark.parametrize("kind", ["fifo", "corrupt"])
@pytest.mark.parametrize("action", ["uninstall", "prune"])
@pytest.mark.parametrize("target", TARGETS)
def test_HK22U_user_ownable_never_deleted(tmp_path, target, action, kind):
    uroots = _user_roots(tmp_path, target)
    w = World(tmp_path, "home_root", targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    if r0.rc != 0:
        pytest.skip(f"N/A: {target} project install failed at HOME root (rc {r0.rc})")
    ud = w.home / ".apm"
    ud.mkdir(exist_ok=True)
    (ud / "apm.yml").write_text("name: u\nversion: 1.0.0\ndependencies:\n  apm: []\n")
    lock = ud / "apm.lock.yaml"
    if lock.exists():
        lock.unlink()
    if kind == "fifo":
        os.mkfifo(lock)
    else:
        lock.write_text("dependencies: [ {\n")
    before = _files(w.home)
    if action == "uninstall":
        r = w.uninstall()
    else:
        w.manifest(deps=[])
        r = w.apm("prune")
    gone = sorted(before - _files(w.home))
    bad = [p for p in gone if any(p == u or p.startswith(u + "/") for u in uroots)]
    gflag = [ln for ln in r.text.splitlines() if "[!]" in ln and "apm install -g" in ln]
    evidence(f"5622u/{target}/{action}/{kind}", "P-OWN-install-scope-authority", "gate", rc=r.rc, hang=r.hang,
             user_roots=sorted(uroots), gone=gone[:6], bad=bad[:6], gflag=len(gflag), warns=r.warns()[:3])
    assert not r.hang, f"hang on a {kind} user lock\n" + r.tail()
    assert "Traceback" not in r.text, r.tail()
    assert not bad, f"{target}: deleted user-ownable paths {bad}\n" + r.tail()
    hint = [ln for ln in r.text.splitlines() if "apm install -g" in ln]
    if r.rc == 1:  # class-1 refusal: nothing changed, the hint once
        assert not gone, f"a refusal changed state: {gone[:4]}\n" + r.tail()
        assert len(hint) == 1, f"refusal must carry 'apm install -g' exactly once, got {len(hint)}\n" + r.tail()
    elif any(p for p in before - set(gone) if any(p.startswith(u) for u in uroots)):
        assert len(gflag) == 1, f"expected one [!] with 'apm install -g', got {len(gflag)}\n" + r.tail()
