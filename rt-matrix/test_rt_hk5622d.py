"""#5622 deferred-dir probe: -g and a HOME project both install a same-name local pkga; the -g copy ships an
extra file at depth >= 2 (hooks/scripts/deep/extra.py). The project retiring pkga must not rmtree the dir that
holds the -g scope's claimed file (and the mirror). Plus the prune shared-lock refusal.
"""

from __future__ import annotations

import pytest

from hk_harness import evidence, read_bytes
from test_rt_hk5598s import Shared
from test_rt_hk5645 import _write_pkg

P = "P-OWN-install-scope-authority"


@pytest.mark.parametrize("shape", ["d2", "d3", "link_file", "link_dir"])
@pytest.mark.parametrize("op", ["uninstall", "drop", "prune"])
@pytest.mark.parametrize("retiring", ["project", "user"])
def test_HK22D_deferred_dir_keeps_other_scope_deep_file(tmp_path, retiring, op, shape):
    if shape != "d2" and retiring == "user":
        pytest.skip("N/A: variants run project-retiring only")
    if op == "prune" and retiring == "user":
        pytest.skip("N/A: prune is project scope")
    s = Shared(tmp_path, "inline", f"dd{retiring}{op}")
    gpkg = s.w.iso.root / "gsrc" / "pkga"
    _write_pkg(s.w.pkgdir, "echo dd-p")
    _write_pkg(gpkg, "echo dd-g")
    sub = "deep/er" if shape == "d3" else "deep"
    deep = gpkg / "hooks/scripts" / sub
    deep.mkdir(parents=True)
    (deep / "extra.py").write_text("print('g')\n")
    doc = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/" + sub + "/extra.py"}]}]}}
    (gpkg / "hooks/hooks.json").write_text(__import__("json").dumps(doc))
    s.manifest("user", [str(gpkg)])
    s.manifest("project", [str(s.w.pkgdir)])
    first, second = ("user", "project") if retiring == "project" else ("project", "user")
    r1, r2 = s.install(first), s.install(second)
    extra = s.w.home / ".claude/hooks/pkga/hooks/scripts" / sub / "extra.py"
    if not (r1.rc == 0 and r2.rc == 0 and extra.is_file()):
        pytest.skip(f"N/A: setup (rc {r1.rc}/{r2.rc}, deep file {extra.is_file()})")
    tgt = None
    if shape == "link_file":
        # the user replaced the -g scope's claimed file with a link to a dotfiles copy (same bytes)
        tgt = s.w.iso.root / "dotfiles/extra.py"
        tgt.parent.mkdir(parents=True, exist_ok=True)
        tgt.write_bytes(extra.read_bytes())
        extra.unlink()
        extra.symlink_to(tgt)
    elif shape == "link_dir":
        tgt = s.w.iso.root / "dotfiles/deep"
        import shutil as _sh
        _sh.copytree(extra.parent, tgt)
        _sh.rmtree(extra.parent)
        extra.parent.symlink_to(tgt, target_is_directory=True)
        tgt = tgt / "extra.py"
    tgt_before = read_bytes(tgt) if tgt else None
    keeper = "user" if retiring == "project" else "project"
    klock = (s.gdir if keeper == "user" else s.w.home) / "apm.lock.yaml"
    if retiring == "user":
        # mirror: the project's copy owns the deep file
        pass
    lock_before = read_bytes(klock)
    if op == "uninstall":
        r = s.uninstall(retiring)
    elif op == "drop":
        r = s.drop(retiring)
    else:
        s.manifest("project", [])
        r = s.w.apm("prune", cwd=s.w.home)
    survived = extra.is_file() and (shape == "d2" or shape == "d3" or extra.is_symlink() or extra.parent.is_symlink())
    tgt_ok = tgt is None or read_bytes(tgt) == tgt_before
    claimed = (sub + "/extra.py").encode() in (read_bytes(klock) or b"")
    evidence(f"5622d/{retiring}/{op}/{shape}", P, "gate", rc=r.rc, hang=r.hang, survived=survived, claimed=claimed,
             tgt_ok=tgt_ok, link_kept=extra.is_symlink() or extra.parent.is_symlink(),
             lock_same=read_bytes(klock) == lock_before, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if keeper == "user":
        assert survived, "the -g scope's deep file (or its link) was removed by the project's deferred dir removal\n" + r.tail()
        assert tgt_ok, "the link target changed or was deleted\n" + r.tail()
        assert claimed, "the keeper's claim was dropped\n" + r.tail()
        assert read_bytes(klock) == lock_before, "the keeper's lock changed\n" + r.tail()


@pytest.mark.parametrize("target", ["claude", "copilot"])
def test_HK22D_prune_shared_lock_refusal(tmp_path, target):
    s = Shared(tmp_path, "inline", f"pl{target}")
    s.w.targets = (target,)
    _write_pkg(s.w.pkgdir, "echo pl-x")
    s.manifest("project", [str(s.w.pkgdir)])
    r0 = s.install("project")
    s.gdir.mkdir(parents=True, exist_ok=True)
    (s.gdir / "apm.yml").write_text("name: u\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n")
    (s.gdir / "apm.lock.yaml").write_text("dependencies: [ {\n")
    s.manifest("project", [])
    snap = {p: read_bytes(p) for p in (s.w.home / ".claude").rglob("*") if p.is_file()} if (s.w.home / ".claude").is_dir() else {}
    r = s.w.apm("prune", cwd=s.w.home)
    changed = [str(p) for p, b in snap.items() if read_bytes(p) != b]
    evidence(f"5622d/prune-lock/{target}", P, "gate", rc0=r0.rc, rc=r.rc, hang=r.hang, changed=changed[:3],
             hint=sum("apm install -g" in ln for ln in r.text.splitlines()), warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if target == "claude":
        assert r.rc == 1 and not changed, "shared-config prune with an unreadable user lock must refuse, nothing changed\n" + r.tail()
    else:
        assert r.rc == 0, "a project-only-target prune should proceed (targets resolved first)\n" + r.tail()
