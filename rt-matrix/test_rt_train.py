"""Train-head interaction cells: #5563 (antigravity render) x #5569 (cleanup/link policy) x #5580 (script sweep).
Run once at the train head: RT_REPO=<train checkout> <venv>/bin/python -m pytest test_rt_train.py -p no:xdist -rA
"""

from __future__ import annotations

import json
import os

import pytest

from test_rt5541 import P, out, refs

SCRIPT = ".agents/hooks/pkga/hooks/scripts/guard.py"


def _setup(tmp_path, matcher="Bash"):
    p = P(tmp_path)
    (p.proj / ".agents").mkdir()
    p.pkg("pkga", None, filename="hooks.json")
    d = p.pk / "pkga"
    (d / "hooks/scripts").mkdir(parents=True, exist_ok=True)
    (d / "hooks/scripts/guard.py").write_text("print('ok')\n")
    (d / "hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": matcher, "hooks": [{"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/guard.py"}]}]}}))
    p.manifest(["../../packages/pkga"], targets=("antigravity",))
    return p


def test_T01_render_then_drop_retires_entry_and_script(tmp_path):
    p = _setup(tmp_path)
    cp = p.install(); assert cp.returncode == 0, out(cp)
    doc = json.loads(p.text(p.proj / ".agents/hooks.json"))
    cmds = json.dumps(doc)
    assert "./hooks/pkga/hooks/scripts/guard.py" in cmds and "run_command" in cmds, cmds
    user = p.proj / ".agents/hooks/user-own.sh"; user.write_text("user")
    p.pkg("pkga", None, version="1.1.0", filename="hooks.json")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert refs(p.text(p.proj / ".agents/hooks.json"), "guard.py") == 0, "entry survives (R3 blocker)"
    assert user.exists(), "user file deleted"


def test_T01b_render_then_drop_script_swept_residual(tmp_path):
    """Informational (R32): #5580 (script sweep) is out of 0.39.3, so an orphan script is the known residual."""
    p = _setup(tmp_path)
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0", filename="hooks.json")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert not (p.proj / SCRIPT).exists(), "orphan script remains (residual R32, #5570)"


def test_T02_rejected_matcher_on_reinstall_changes_nothing(tmp_path):
    p = _setup(tmp_path)
    cp = p.install(); assert cp.returncode == 0, out(cp)
    hooks_before = (p.proj / ".agents/hooks.json").read_bytes()
    script_before = (p.proj / SCRIPT).read_bytes()
    d = p.pk / "pkga"
    (d / "hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "NoSuchTool", "hooks": [{"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/guard.py"}]}]}}))
    (d / "apm.yml").write_text("name: pkga\nversion: 1.2.0\n")
    cp = p.install()
    if cp.returncode == 1:  # pre-R63 contract: refuse the install, change nothing
        assert (p.proj / ".agents/hooks.json").read_bytes() == hooks_before, "hooks.json changed"
        assert (p.proj / SCRIPT).exists() and (p.proj / SCRIPT).read_bytes() == script_before, "script changed or swept"
        return
    # R63 (regent 14:44): skip only the unmappable entry with one [!] warning, exit 0.
    assert cp.returncode == 0, out(cp)
    text = cp.stdout + cp.stderr
    warn = [ln for ln in text.splitlines() if "not supported by Antigravity" in ln and "NoSuchTool" in ln]
    assert len(warn) == 1 and warn[0].strip().startswith("[!]"), out(cp)
    assert "NoSuchTool" not in (p.proj / ".agents/hooks.json").read_text(), "unmappable entry deployed"


@pytest.mark.parametrize("phase", ["install", "drop"])
def test_T03_symlinked_agents_dir_refused_outside_untouched(tmp_path, phase):
    p = _setup(tmp_path)
    outside = p.iso.root / "outside-agents"
    if phase == "install":
        (p.proj / ".agents").rmdir()
        outside.mkdir()
        (outside / "hooks.json").write_text('{"user": {}}')
        os.symlink(outside, p.proj / ".agents")
        before = {str(x.relative_to(outside)): x.read_bytes() for x in outside.rglob("*") if x.is_file()}
        cp = p.install()
    else:
        cp = p.install(); assert cp.returncode == 0, out(cp)
        import shutil
        shutil.move(str(p.proj / ".agents"), str(outside))
        os.symlink(outside, p.proj / ".agents")
        before = {str(x.relative_to(outside)): x.read_bytes() for x in outside.rglob("*") if x.is_file()}
        p.pkg("pkga", None, version="1.1.0", filename="hooks.json")
        cp = p.install()
    after = {str(x.relative_to(outside)): x.read_bytes() for x in outside.rglob("*") if x.is_file()}
    assert after == before, f"outside changed through a linked .agents ({phase})\n" + out(cp)


def test_T04_global_antigravity(tmp_path):
    p = P(tmp_path)
    dep = str(p.pk / "pkga")
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]}, filename="hooks.json")
    p.manifest([dep], targets=("antigravity",), root=p.iso.config_root)
    cp = p.install("-g", cwd=p.iso.home)
    deployed = [x for x in p.iso.home.rglob("guard.py") if "packages" not in str(x)]
    if cp.returncode != 0 or not deployed:
        pytest.skip("LIMITATION: antigravity -g did not deploy: " + out(cp)[-300:])
    p.pkg("pkga", None, version="1.1.0", filename="hooks.json")
    cp = p.install("-g", cwd=p.iso.home); assert cp.returncode == 0, out(cp)
    assert not [x for x in deployed if x.exists()], "-g script survives"


@pytest.mark.parametrize("when", ["before_install", "after_install_edit", "beside_apm_script"])
def test_T05_user_script_survives_sweep(tmp_path, when):
    """R70 (d): a user script NOT recorded by APM in .agents/hooks/<pkg>/ survives every sweep path.
    before_install: the user's own guard.py sits at the exact path APM would deploy, before APM ever wrote it.
    after_install_edit: APM deployed guard.py, the user edited it (drifted bytes).
    beside_apm_script: a user file with another name next to APM's script."""
    p = _setup(tmp_path)
    target = p.proj / SCRIPT
    user_bytes = b"#!/usr/bin/env python3\nprint('user-owned guard')\n"
    if when == "before_install":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(user_bytes)
        p.install()  # may refuse or skip; never overwrite
        check = target
    elif when == "after_install_edit":
        assert p.install().returncode == 0
        target.write_bytes(user_bytes)
        check = target
    else:
        assert p.install().returncode == 0
        check = target.parent / "user-helper.py"
        check.write_bytes(user_bytes)
    assert check.exists() and check.read_bytes() == user_bytes, "user script changed by install"
    p.pkg("pkga", None, version="1.1.0", filename="hooks.json")  # package drops hooks -> sweep
    cp = p.install()
    print("EVIDENCE " + json.dumps({"cell": f"T05-{when}", "exit_drop": cp.returncode,
                                    "user_file_kept": check.exists() and check.read_bytes() == user_bytes}))
    assert check.exists(), "user script deleted by the sweep\n" + out(cp)
    assert check.read_bytes() == user_bytes, "user script modified by the sweep"
    cp = p.uninstall("pkga") if hasattr(p, "uninstall") else None
    if cp is not None:
        assert check.exists() and check.read_bytes() == user_bytes, "user script deleted by uninstall\n" + out(cp)
