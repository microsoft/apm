"""#5580 cells: the Antigravity script sweep under .agents/hooks/<pkg>/ never deletes what the user owns.

Provenance of the deployed script tree: unedited (sweep may delete), edited (user changed bytes),
user_owned (user added a file beside APM's), linked_script (APM's script replaced by a dotfiles link),
linked_dir (the scripts dir is a dotfiles link), legacy_unedited / legacy_edited (deployed by v0.39.2,
then the sweep runs at the target build).
Phases: drop_hooks (package stops shipping hooks), uninstall, refused_retire (every Antigravity entry
refused: the only matcher is Glob).
Gates: 0 deleted link targets; 0 user or edited scripts deleted; legacy rows swept only when unedited.
Promises: P-LAW-ownership.preserve_unowned, P-LAW-links.preserve_user_links.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hk_harness import World, evidence, lstate, read_bytes

PROMISE = "P-LAW-ownership.preserve_unowned"
PROVS = ("unedited", "edited", "user_owned", "linked_script", "linked_dir", "legacy_unedited", "legacy_edited")
PHASES = ("drop_hooks", "uninstall", "refused_retire")
REF = os.environ.get("RT_REF_REPO")
CMD = "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"


def _scripts_dir(w: World) -> Path | None:
    for dp, _dn, fn in os.walk(w.base / ".agents"):
        if "pkga.py" in fn:
            return Path(dp)
    return None


def _ref_install(w: World) -> subprocess.CompletedProcess:
    py = Path(REF) / ".venv/bin/python"
    return subprocess.run([str(py), "-m", "apm_cli.cli", "install", "--no-policy"], cwd=w.cwd, env=w.env,
                          capture_output=True, text=True, timeout=180)


def _phase(w: World, phase: str):
    if phase == "drop_hooks":
        w.pkg(None, version="1.1.0")
        return w.install()
    if phase == "uninstall":
        return w.uninstall()
    w.pkg(None, version="1.1.0", raw={"hooks": {"PreToolUse": [{"matcher": "Glob", "hooks": [
        {"type": "command", "command": CMD}]}]}}, scripts=("hooks/scripts/pkga.py",))
    return w.install()


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("prov", PROVS)
def test_HK80_sweep_keeps_user_owned(tmp_path, prov, phase):
    w = World(tmp_path, "project", targets=("antigravity",))
    w.pkg([CMD])
    w.manifest()
    if prov.startswith("legacy"):
        if not REF:
            pytest.skip("N/A: no v0.39.2 reference build (RT_REF_REPO)")
        rp = _ref_install(w)
        assert rp.returncode == 0, rp.stdout + rp.stderr
    else:
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
    sd = _scripts_dir(w)
    if sd is None:
        pytest.skip("N/A: no Antigravity script deployed for pkga")
    script = sd / "pkga.py"
    protected: list[Path] = []
    link = link_target = None
    if prov in ("edited", "legacy_edited"):
        script.write_text("print('user edited')\n")
        protected.append(script)
    elif prov == "user_owned":
        mine = sd / "mine.py"
        mine.write_text("print('mine')\n")
        protected.append(mine)
    elif prov == "linked_script":
        link_target = w.dot / "pkga.py"
        os.rename(script, link_target)
        os.symlink(link_target, script)
        link = script
        protected.append(link_target)
    elif prov == "linked_dir":
        link_target = w.dot / "scripts"
        shutil.move(str(sd), str(link_target))
        os.symlink(link_target, sd)
        link = sd
        (link_target / "mine.py").write_text("print('mine')\n")
        protected += [link_target / "pkga.py", link_target / "mine.py"]
    before = {str(p): read_bytes(p) for p in protected}
    link_before = lstate(link) if link else None
    r = _phase(w, phase)
    after = {str(p): read_bytes(p) for p in protected}
    lost = [os.path.relpath(p, w.iso.root) for p in before if after[p] != before[p]]
    target_deleted = bool(link_target) and not os.path.lexists(link_target)
    script_left = os.path.lexists(script)
    evidence(f"5580/{prov}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang, lost=lost,
             target_deleted=target_deleted, link_kept=(lstate(link) == link_before) if link else None,
             script_left=script_left, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not target_deleted, "a link target was deleted\n" + r.tail()
    assert not lost, f"user-owned or edited script changed or deleted: {lost}\n" + r.tail()
    if prov == "legacy_unedited" and phase in ("drop_hooks", "uninstall"):
        # Guard: an unedited legacy script is swept (it is APM's own, hash-attested).
        evidence(f"5580/{prov}/{phase}/swept", PROMISE, "guard", swept=not script_left)
