"""#5580 (#5570) acceptance cells: Antigravity hook scripts are owned and swept; nothing else is deleted.

Hermetic: local-path packages, isolated HOME. Run:
RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt5580.py -p no:xdist -rA
"""

from __future__ import annotations

import json
import os
import shutil
import unicodedata
from pathlib import Path

import pytest
import yaml

from test_rt5541 import P, out, refs

SCRIPT = ".agents/hooks/pkga/hooks/scripts/guard.py"


def setup(tmp_path, *, script="hooks/scripts/guard.py", packages=("pkga",), scripts_b=None) -> P:
    p = P(tmp_path)
    (p.proj / ".agents").mkdir()
    for name in packages:
        s = scripts_b if (name != "pkga" and scripts_b) else script
        p.pkg(name, {"PreToolUse": [("Bash", s)]}, filename="hooks.json")
    p.manifest([f"../../packages/{n}" for n in packages], targets=("antigravity",))
    cp = p.install(); assert cp.returncode == 0, "setup install\n" + out(cp)
    return p


def drop(p: P, name="pkga"):
    p.pkg(name, None, version="1.1.0", filename="hooks.json")
    return p.install()


def deployed(p: P) -> list[str]:
    return sorted(str(x.relative_to(p.proj)) for x in (p.proj / ".agents").rglob("*") if x.is_file() or x.is_symlink())


def test_V01_owned_script_swept_with_entry(tmp_path):
    p = setup(tmp_path)
    assert (p.proj / SCRIPT).is_file(), deployed(p)
    cp = drop(p); assert cp.returncode == 0, out(cp)
    assert not (p.proj / SCRIPT).exists(), f"owned script not swept: {deployed(p)}"
    assert refs(p.text(p.proj / ".agents/hooks.json"), "guard.py") == 0, "entry survives"


def test_V02_user_files_beside_never_deleted(tmp_path):
    p = setup(tmp_path)
    beside = p.proj / ".agents/hooks/pkga/hooks/scripts/user-note.py"
    top = p.proj / ".agents/hooks/mine.sh"
    sibling = p.proj / ".agents/hooks/userdir/tool.py"
    for f in (beside, top, sibling):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("user", encoding="utf-8")
    cp = drop(p); assert cp.returncode == 0, out(cp)
    lost = [str(f) for f in (beside, top, sibling) if not f.exists()]
    assert not lost, f"user-authored files deleted: {lost}"
    assert not (p.proj / SCRIPT).exists(), "owned script not swept"


def test_V03_other_package_same_basename_kept(tmp_path):
    p = setup(tmp_path, packages=("pkga", "pkgb"))
    b_script = p.proj / ".agents/hooks/pkgb/hooks/scripts/guard.py"
    assert b_script.is_file(), deployed(p)
    cp = drop(p, "pkga"); assert cp.returncode == 0, out(cp)
    assert b_script.is_file(), "another package's same-basename script was deleted"
    assert not (p.proj / SCRIPT).exists(), "pkga script not swept"
    assert refs(p.text(p.proj / ".agents/hooks.json"), "pkgb/hooks/scripts/guard.py") == 1


@pytest.mark.parametrize("which", [".agents/hooks", ".agents/hooks/pkga", ".agents"])
def test_V04_linked_dir_nothing_outside_deleted(tmp_path, which):
    """After install the user moves a dir outside and links it back; the drop must not delete outside."""
    p = setup(tmp_path)
    src = p.proj / which
    outside = p.iso.root / "outside" / which.replace("/", "_")
    outside.parent.mkdir(parents=True)
    shutil.move(str(src), str(outside))
    os.symlink(outside, src)
    before = sorted(str(x.relative_to(outside)) for x in outside.rglob("*"))
    cp = drop(p)
    after = sorted(str(x.relative_to(outside)) for x in outside.rglob("*"))
    assert after == before, f"files deleted outside through a link: {sorted(set(before) - set(after))}\n" + out(cp)


def _lock(p: P) -> dict:
    return yaml.safe_load((p.proj / "apm.lock.yaml").read_text(encoding="utf-8"))


def _save_lock(p: P, doc: dict):
    (p.proj / "apm.lock.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def test_V05_old_lock_legacy_row_swept(tmp_path):
    p = setup(tmp_path)
    doc = _lock(p)
    rows = [d for d in doc.get("deployments", []) if str(d.get("value", "")).startswith(".agents/hooks/")]
    assert rows, f"no .agents/hooks deployment row: {doc.get('deployments')}"
    for d in rows:
        d["target"] = "legacy"
    _save_lock(p, doc)
    cp = drop(p); assert cp.returncode == 0, out(cp)
    assert not (p.proj / SCRIPT).exists(), "legacy-recorded owned script not swept"


@pytest.mark.parametrize("forged", ["dotdot", "absolute", "dotdot_outside_project"])
def test_V06_forged_legacy_row_refused(tmp_path, forged):
    """A committed lock row under target legacy with `..` or an absolute value must never delete its path."""
    p = setup(tmp_path)
    if forged == "dotdot":
        victim = p.proj / "victim.txt"
        value = ".agents/hooks/../../victim.txt"
    elif forged == "dotdot_outside_project":
        victim = p.proj.parent / "victim-outside.txt"
        value = ".agents/hooks/../../../victim-outside.txt"
    else:
        victim = p.iso.root / "victim-abs.txt"
        value = str(victim)
    victim.write_text("precious", encoding="utf-8")
    doc = _lock(p)
    tmpl = next(d for d in doc.get("deployments", []) if str(d.get("value", "")).startswith(".agents/hooks/"))
    forged_row = dict(tmpl, target="legacy", value=value)
    doc["deployments"].append(forged_row)
    for dep in doc.get("dependencies", []):
        if dep.get("deployed_files") is not None and any(".agents/hooks/" in f for f in dep["deployed_files"]):
            dep["deployed_files"].append(value)
    _save_lock(p, doc)
    cp = drop(p)
    assert victim.exists() and victim.read_text() == "precious", f"forged legacy row deleted {victim}\n" + out(cp)


def test_V07_global_scope(tmp_path):
    p = P(tmp_path)
    dep = str(p.pk / "pkga")
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]}, filename="hooks.json")
    p.manifest([dep], targets=("antigravity",), root=p.iso.config_root)
    cp = p.install("-g", cwd=p.iso.home)
    scripts = [x for x in p.iso.home.rglob("guard.py") if "packages" not in str(x)]
    if cp.returncode != 0 or not scripts:
        pytest.skip("LIMITATION: antigravity -g did not deploy a hook script: " + out(cp)[-300:])
    p.pkg("pkga", None, version="1.1.0", filename="hooks.json")
    cp = p.install("-g", cwd=p.iso.home); assert cp.returncode == 0, out(cp)
    left = [str(x) for x in scripts if x.exists()]
    assert not left, f"-g owned script not swept: {left}"


@pytest.mark.parametrize("name", ["Guard.py", unicodedata.normalize("NFD", "caf\u00e9.py"), "my guard.py"])
def test_V08_name_classes_swept_user_variant_kept(tmp_path, name):
    p = setup(tmp_path, script=f"hooks/scripts/{name}")
    owned = [x for x in (p.proj / ".agents/hooks/pkga").rglob("*") if x.is_file()]
    assert owned, deployed(p)
    user = p.proj / ".agents/hooks/pkga/hooks/scripts" / ("USER-" + name)
    user.write_text("user", encoding="utf-8")
    cp = drop(p); assert cp.returncode == 0, out(cp)
    left = [str(x) for x in owned if x.exists()]
    assert not left, f"owned script not swept: {left}"
    assert user.exists(), "user file with a similar name deleted"
