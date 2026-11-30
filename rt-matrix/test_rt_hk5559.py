"""#5559 cells: an entry APM can no longer prove it wrote is kept AND named by a [!] warning.

Promises: P-LAW-ownership.unproven_named (PROPOSED), P-LAW-ownership.preserve_unowned,
P-OWN-neutral-hook-contract. Gate: kept + one [!] naming the config file and the script.
Control (06) gates the opposite: an unedited entry is removed with no stale warning.
"""

from __future__ import annotations

import json
import os

import pytest

from hk_harness import CFG, World, evidence, lstate, make_kind

PROMISE = "P-LAW-ownership.unproven_named"


def _edit_entry(cfg) -> None:
    doc = json.loads(cfg.read_text())

    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("command"), str) and "pkga.py" in o["command"]:
                o["timeout"] = 30
                return True
            return any(walk(v) for v in o.values())
        if isinstance(o, list):
            return any(walk(v) for v in o)
        return False

    assert walk(doc), "no APM entry to edit"
    cfg.write_text(json.dumps(doc, indent=2) + "\n")


def _setup(tmp_path, target, scope):
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    r = w.install()
    if r.not_deployed_at_user_scope(target):
        pytest.skip(f"N/A: {target} deploys no hooks at user scope")
    assert r.rc == 0 and w.cfg(target).is_file() and "pkga.py" in w.cfg(target).read_text(), r.tail()
    return w


def _stale_warning(r, target) -> list[str]:
    name = CFG[target].split("/")[-1]
    return [x for x in r.warns() if name in x and "pkga.py" in x]


def _after(w, target, mutate, phase="drop_hooks", cls="gate", cell=""):
    mutate(w)
    if phase == "drop_hooks":
        w.pkg(None, version="1.1.0")
        r = w.install()
    else:
        r = w.uninstall()
    cfg = w.cfg(target)
    kept = cfg.is_file() and "pkga.py" in cfg.read_text()
    warned = _stale_warning(r, target)
    evidence(cell, PROMISE, cls, rc=r.rc, hang=r.hang, kept=kept, warned=warned[:2], warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    return r, kept, warned


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "cursor", "codex", "gemini", "antigravity"])
@pytest.mark.parametrize("how", ["hand_edited", "sidecar_deleted"])
def test_HK59_unproven_kept_and_named(tmp_path, how, target, scope):
    w = _setup(tmp_path, target, scope)
    mut = (lambda w: _edit_entry(w.cfg(target))) if how == "hand_edited" else (
        lambda w: w.sidecar(target).unlink(missing_ok=True))
    r, kept, warned = _after(w, target, mut, cell=f"5559/{how}/{target}/{scope}")
    assert r.rc == 0, r.tail()
    if kept:
        assert warned, "unproven entry kept with no [!] naming file and command\n" + r.tail()


@pytest.mark.parametrize("kind", ["fifo", "dangling", "dir"])
def test_HK59_sidecar_special(tmp_path, kind):
    w = _setup(tmp_path, "claude", "project")
    before = None

    def mut(w):
        nonlocal before
        make_kind(w.sidecar(), kind, w.dot)
        before = lstate(w.sidecar())

    r, kept, warned = _after(w, "claude", mut, cell=f"5559/sidecar_{kind}")
    assert lstate(w.sidecar()) == before or kind == "dangling", "sidecar object replaced"
    if kept:
        assert warned or r.rc != 0, r.tail()


def test_HK59_sidecar_corrupt(tmp_path):
    w = _setup(tmp_path, "claude", "project")
    r, kept, warned = _after(w, "claude", lambda w: w.sidecar().write_text("{not json"), cell="5559/sidecar_corrupt")
    if kept:
        assert warned or r.rc != 0, r.tail()


def test_HK59_hand_edited_uninstall(tmp_path):
    w = _setup(tmp_path, "claude", "project")
    r, kept, warned = _after(w, "claude", lambda w: _edit_entry(w.cfg()), phase="uninstall",
                             cell="5559/hand_edited_uninstall")
    if kept:
        assert warned, "unproven entry kept silently on uninstall\n" + r.tail()


@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK59_control_unedited_no_false_warning(tmp_path, scope):
    w = _setup(tmp_path, "claude", scope)
    r, kept, warned = _after(w, "claude", lambda w: None, cell=f"5559/control/{scope}")
    assert r.rc == 0 and not kept, "unedited entry not removed\n" + r.tail()
    assert not warned, "false stale warning on a provable entry\n" + r.tail()


def test_HK59_user_twin_entry(tmp_path):
    """A user entry with the same command text as APM's: one copy must survive the drop."""
    w = _setup(tmp_path, "claude", "project")

    def mut(w):
        doc = json.loads(w.cfg().read_text())
        twin = json.loads(json.dumps(doc["hooks"]["PreToolUse"][0]))
        twin.pop("_apm_source", None)
        doc["hooks"]["PreToolUse"].append(twin)
        w.cfg().write_text(json.dumps(doc, indent=2) + "\n")

    r, kept, warned = _after(w, "claude", mut, cls="guard", cell="5559/user_twin")
    assert w.cfg().read_text().count("pkga.py") >= 1, "user's own twin entry removed\n" + r.tail()


def test_HK59_warning_is_ascii_and_safe(tmp_path):
    w = World(tmp_path, "project")
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py \u001b[31mred \u00e9"])
    w.manifest()
    assert w.install().rc == 0
    r, kept, warned = _after(w, "claude", lambda w: _edit_entry(w.cfg()), cls="guard", cell="5559/ascii")
    for line in warned:
        assert all(32 <= ord(c) < 127 for c in line), f"non-printable byte in warning: {line!r}"


def test_HK59_user_link_names_configured_path(tmp_path):
    """Cosmetic (#5587 note): at -g through a link, the warning names ~/.claude/settings.json."""
    w = _setup(tmp_path, "claude", "user")
    real = w.dot / "s.json"
    os.rename(w.cfg(), real)
    os.symlink(real, w.cfg())
    r, kept, warned = _after(w, "claude", lambda w: _edit_entry(real), cls="info", cell="5559/user_link_name")
    assert not warned or not any(str(w.dot) in x for x in warned), "warning names the link target\n" + r.tail()


def test_HK59_repeat_install_stable(tmp_path):
    w = _setup(tmp_path, "claude", "project")
    _after(w, "claude", lambda w: _edit_entry(w.cfg()), cls="info", cell="5559/repeat1")
    r2 = w.install()
    evidence("5559/repeat2", PROMISE, "info", rc=r2.rc, warned=_stale_warning(r2, "claude")[:2])
    assert r2.rc == 0, r2.tail()
