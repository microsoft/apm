"""#5604 cells: #5577 bare-string entries, #5584 unknown Claude events, R94 kept edited scripts,
and the all-refused retire claim check.

A (#5577, promise P-LAW-hooks.untranslatable_fail_closed): a bare-string hook entry next to a valid
  object entry is never written raw to any target config; the valid sibling deploys; skip-targets
  exit 0 with one [!] naming the package and entry; cursor/copilot may refuse (exit != 0, named).
B (#5584): an unknown PascalCase event (PreToolUseX) is never written to .claude/settings.json,
  is named in a [!], the sibling event deploys, exit 0; an entry the package already owns is not
  retired by the refusal; the lower-case refusal (#3226) is unchanged.
C (R94 S2/S4): a user-edited deployed script that APM stops deploying (drop hooks, uninstall) is kept
  byte-identical, named by exactly one [!] line that says it is no longer managed, unclaimed by the
  lockfile, exit 0.
D (R86/R94): after an all-refused retire the unedited script is either still claimed by the lock,
  or named by a [!]: never an unclaimed silent orphan.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hk_harness import ROOT, World, evidence, read_bytes

PR = "${CLAUDE_PLUGIN_ROOT}"
OK = f"python3 {PR}/hooks/scripts/ok.py"
TARGETS_A = ("antigravity", "claude", "codex", "gemini", "windsurf", "cursor", "copilot")
REFUSERS = {"cursor", "copilot"}


def _entry(cmd: str, matcher: str = "Bash") -> dict:
    return {"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]}


def _lock_text(w: World) -> str:
    return w.lock().read_text() if w.lock().is_file() else ""


@pytest.mark.parametrize("target", TARGETS_A)
def test_HK04_bare_string_never_written_raw(tmp_path, target):
    w = World(tmp_path, "project", targets=(target,))
    w.pkg(None, raw={"hooks": {"PreToolUse": [f"{PR}/hooks/scripts/bare.sh", _entry(OK)]}},
          scripts=("hooks/scripts/ok.py", "hooks/scripts/bare.sh"))
    w.manifest()
    r = w.install()
    raw = w.tree_has(target, "bare.sh")
    ok = bool(w.tree_has(target, "ok.py"))
    named = [x for x in r.warns() if "bare.sh" in x or "pkga" in x and ("string" in x or "entry" in x)]
    evidence(f"5604/A/{target}", "P-LAW-hooks.untranslatable_fail_closed", "gate", rc=r.rc, hang=r.hang,
             raw=raw, ok_deployed=ok, named=named[:2], warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not raw, f"bare-string entry written raw: {raw}\n" + r.tail()
    if target in REFUSERS and r.rc not in (0, None):
        assert "bare.sh" in r.text or "pkga" in r.text, "refusal does not name the entry\n" + r.tail()
        return
    assert r.rc == 0, r.tail()
    assert ok, "valid sibling entry not deployed\n" + r.tail()
    assert named, "skipped bare-string entry not named in a [!]\n" + r.tail()


@pytest.mark.parametrize("target", ("claude", "antigravity", "codex", "gemini", "cursor"))
def test_HK04_unknown_claude_event(tmp_path, target):
    w = World(tmp_path, "project", targets=(target,))
    w.pkg(None, raw={"hooks": {"PreToolUseX": [_entry(f"python3 {PR}/hooks/scripts/x.py")],
                               "PreToolUse": [_entry(OK)]}},
          scripts=("hooks/scripts/ok.py", "hooks/scripts/x.py"))
    w.manifest()
    r = w.install()
    in_cfg = w.tree_has(target, "PreToolUseX")
    ok = bool(w.tree_has(target, "ok.py"))
    named = [x for x in r.warns() if "PreToolUseX" in x]
    evidence(f"5604/B/{target}", "P-LAW-hooks.untranslatable_fail_closed", "gate" if target == "claude" else "info",
             rc=r.rc, hang=r.hang, in_cfg=in_cfg, ok_deployed=ok, named=named[:2], warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if target == "claude":
        assert not in_cfg, f"unknown event written to the Claude config: {in_cfg}\n" + r.tail()
        assert r.rc == 0 and ok, "sibling event not deployed or install failed\n" + r.tail()
        assert named, "unknown event not named in a [!]\n" + r.tail()


def test_HK04_unknown_event_never_retires_an_owned_entry(tmp_path):
    w = World(tmp_path, "project")
    w.pkg(None, raw={"hooks": {"PreToolUse": [_entry(OK)]}}, scripts=("hooks/scripts/ok.py",))
    w.manifest()
    assert w.install().rc == 0
    w.pkg(None, version="1.1.0", raw={"hooks": {"PreToolUse": [_entry(OK)],
                                                "PreToolUseX": [_entry(f"python3 {PR}/hooks/scripts/x.py")]}},
          scripts=("hooks/scripts/ok.py", "hooks/scripts/x.py"))
    r = w.install()
    kept = "ok.py" in (w.cfg().read_text() if w.cfg().is_file() else "")
    evidence("5604/B/owned_kept", "P-LAW-ownership.preserve_unowned", "gate", rc=r.rc, kept=kept)
    assert r.rc == 0 and kept, "the package's existing entry was retired by the unknown-event refusal\n" + r.tail()


def test_HK04_lowercase_event_refusal_unchanged(tmp_path):
    w = World(tmp_path, "project")
    w.pkg(None, raw={"hooks": {"preToolUse": [_entry(OK)]}}, scripts=("hooks/scripts/ok.py",))
    w.manifest()
    r = w.install()
    in_cfg = "preToolUse" in (w.cfg().read_text() if w.cfg().is_file() else "")
    evidence("5604/B/lowercase", "P-LAW-hooks.untranslatable_fail_closed", "guard", rc=r.rc, in_cfg=in_cfg)
    assert not in_cfg, r.tail()


def _deployed_script(w: World, target: str) -> Path | None:
    for dp, _dn, fn in os.walk(w.base / ROOT[target]):
        if "pkga.py" in fn:
            return Path(dp) / "pkga.py"
    return None


@pytest.mark.parametrize("target", ["antigravity", "copilot", "claude"])
def test_HK04_kept_edited_script_drop_is_named_and_unclaimed(tmp_path, target):
    """R94b drop path: kept byte-identical, ONE [!] saying "no longer managed", unclaimed, exit 0."""
    w, script, rel, before = _edited_script_world(tmp_path, target)
    w.pkg(None, version="1.1.0")
    r = w.install()
    kept = read_bytes(script) == before
    lines = [x for x in r.warns() if rel in x]
    says = [x for x in lines if "no longer managed" in x.lower()]
    claimed = rel in _lock_text(w)
    evidence(f"5604/C/{target}/drop_hooks", "P-LAW-ownership.unproven_named", "gate", rc=r.rc, kept=kept,
             lines=lines[:3], says_unmanaged=bool(says), claimed=claimed)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert kept, "user-edited script changed or deleted\n" + r.tail()
    assert r.rc == 0, r.tail()
    assert len(lines) == 1, f"expected exactly one [!] naming {rel}, got {lines}\n" + r.tail()
    assert says, "the kept script is not called 'no longer managed'\n" + r.tail()
    assert not claimed, f"the lockfile still claims the kept script {rel}\n" + r.tail()


@pytest.mark.parametrize("target", ["antigravity", "copilot", "claude"])
def test_HK04_uninstall_of_an_edited_script_is_a_preflight_refusal(tmp_path, target):
    """R94b uninstall: exit 1, one named line + remedy, apm.yml/lock/sidecar/deployed unchanged;
    after the user resolves it (deletes the edited script) a rerun completes."""
    from hk_harness import tree_bytes_home

    w, script, rel, before = _edited_script_world(tmp_path, target)
    state_before = tree_bytes_home(w)
    r = w.uninstall()
    state_after = tree_bytes_home(w)
    named = [ln.strip() for ln in r.text.splitlines() if rel in ln]
    remedy = any(v in r.text.lower() for v in ("delete", "remove", "move", "restore", "rerun", "re-run", "then run"))
    changed = sorted(k for k in set(state_before) | set(state_after) if state_before.get(k) != state_after.get(k))
    evidence(f"5604/C/{target}/uninstall", "P-LAW-transaction.failed_command_preserves_state", "gate", rc=r.rc,
             named=named[:3], remedy=remedy, changed=changed[:6])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert r.rc == 1, f"expected a preflight refusal (exit 1), got {r.rc}\n" + r.tail()
    assert len(named) == 1, f"expected exactly one line naming {rel}, got {named}\n" + r.tail()
    assert remedy, "the refusal gives no remedy\n" + r.tail()
    assert not changed, f"the refused uninstall changed state: {changed}\n" + r.tail()
    script.unlink()  # the user resolves it: drops the edited copy
    rerun = w.uninstall()
    declared = str(w.pkgdir) in (w.mroot / "apm.yml").read_text()
    locked = "pkga" in _lock_text(w)
    cfg_left = any(w.tree_has(target, "pkga.py"))
    evidence(f"5604/C/{target}/uninstall_rerun", "P-LAW-transaction.failed_command_preserves_state", "gate",
             rc=rerun.rc, declared=declared, locked=locked, cfg_left=cfg_left)
    assert rerun.rc == 0, "rerun after resolving did not complete\n" + rerun.tail()
    assert not declared and not locked and not cfg_left, "rerun left the package behind\n" + rerun.tail()


def _edited_script_world(tmp_path, target):
    w = World(tmp_path, "project", targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    script = _deployed_script(w, target)
    if script is None:
        pytest.skip(f"N/A: {target} deployed no script")
    rel = script.relative_to(w.base).as_posix()
    script.write_text("print('user edited')\n")
    return w, script, rel, script.read_bytes()


def test_HK04_all_refused_retire_never_leaves_a_silent_orphan(tmp_path):
    w = World(tmp_path, "project", targets=("antigravity",))
    w.pkg(None, raw={"hooks": {"PreToolUse": [_entry(f"python3 {PR}/hooks/scripts/pkga.py")]}},
          scripts=("hooks/scripts/pkga.py",))
    w.manifest()
    assert w.install().rc == 0
    script = _deployed_script(w, "antigravity")
    if script is None:
        pytest.skip("N/A: no Antigravity script deployed")
    rel = script.relative_to(w.base).as_posix()
    w.pkg(None, version="1.1.0", raw={"hooks": {"PreToolUse": [_entry(f"python3 {PR}/hooks/scripts/pkga.py",
                                                                       "Glob")]}},
          scripts=("hooks/scripts/pkga.py",))
    r = w.install()
    left = script.exists()
    claimed = rel in _lock_text(w)
    named = [x for x in r.warns() if rel in x]
    evidence("5604/D/all_refused_retire", "P-LAW-ownership.unproven_named", "gate", rc=r.rc, left=left,
             claimed=claimed, named=named[:2], warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert (not left) or claimed or named, \
        f"silent orphan: {rel} left on disk, unclaimed by the lock, not named\n" + r.tail()
