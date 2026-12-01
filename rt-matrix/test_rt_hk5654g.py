"""#5654 approval-gate cells (I4-X2) + run-time proof, and R149 with windsurf/antigravity.

G1 revoke: gate on (executables.allow), approve (printed hint) -> hook deployed; the user EDITS the deployed
   script; deny (printed spec) + install -> the hook entry is retired from the active config, the edited
   script bytes are KEPT and announced once as "Kept <path>"; RUN every command in the active config: the
   edited script's marker never prints.
G2 never approved: gate on, install only -> no hook entry in the active config; running every config command
   never prints the package script's marker.
"""

from __future__ import annotations

import json
import re
import subprocess

import pytest

from hk_harness import World, evidence, read_bytes

P = "P-LAW-exec.gate_controls_execution"


def _gate(w: World):
    m = w.mroot / "apm.yml"
    m.write_text(m.read_text() + "executables:\n  allow: {}\n")


def _cmds(w: World) -> list[str]:
    try:
        doc = json.loads((read_bytes(w.cfg()) or b"{}").decode("utf-8-sig") or "{}")
    except ValueError:
        return []
    return [h.get("command", "") for rows in (doc.get("hooks") or {}).values() for row in rows
            for h in row.get("hooks", [])]


def _run_all(w: World) -> str:
    out = ""
    env = dict(w.env, CLAUDE_PROJECT_DIR=str(w.base))
    for c in _cmds(w):
        p = subprocess.run(["bash", "-c", c], cwd=w.base, env=env, capture_output=True, text=True, timeout=30)
        out += p.stdout + p.stderr
    return out


def _hint(text: str, verb: str) -> list[str] | None:
    m = re.search(rf"(apm {verb} [^\s'\"]+(?: [^\s'\"]+)*)", text)
    return m.group(1).split()[1:] if m else None


@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK54G_revoke_keeps_edit_and_never_runs(tmp_path, scope):
    w = World(tmp_path, scope)
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"])
    (w.pkgdir / "hooks/scripts/pkga.py").write_text("print('PKG-RAN')\n")
    w.manifest()
    _gate(w)
    r1 = w.install()
    parked = not any("pkga.py" in c for c in _cmds(w))
    ap = _hint(r1.text, "approve") or ["approve", *w.flag, str(w.pkgdir)]
    ra = w.apm(*ap)
    r2 = w.install()
    deployed = [c for c in _cmds(w) if "pkga.py" in c]
    scripts = list((w.base / ".claude/hooks").rglob("pkga.py")) if (w.base / ".claude/hooks").is_dir() else []
    assert r1.rc == 0 and parked, "setup: the gate did not park the unapproved hook\n" + r1.tail()
    assert ra.rc == 0 and r2.rc == 0 and deployed and scripts, f"setup: approve/deploy failed {ap}\n" + ra.tail() + r2.tail()
    script = scripts[0]
    script.write_text("print('EDITED-RAN')\n")
    edited = script.read_bytes()
    rd = w.apm("deny", *w.flag, ap[-1])
    r3 = w.install()
    after = _cmds(w)
    kept_lines = [ln for ln in r3.text.splitlines() if "Kept" in ln and script.name in ln]
    ran = _run_all(w)
    evidence(f"5654g/revoke/{scope}", P, "gate", rcs=[r1.rc, ra.rc, r2.rc, rd.rc, r3.rc], approve=ap,
             after=after, kept_lines=kept_lines[:3], ran=ran[-200:], bytes_kept=read_bytes(script) == edited,
             warns=r3.warns()[:4])
    assert rd.rc == 0, "deny failed\n" + rd.tail()
    assert not r3.hang, r3.tail()
    assert read_bytes(script) == edited, "I4-X2: the edited bytes were deleted or changed\n" + r3.tail()
    assert len(kept_lines) == 1, f"I4-X2: the edit must be announced once as 'Kept <path>': {kept_lines}\n" + r3.tail()
    assert not any("pkga.py" in c for c in after), f"a revoked hook is still in the active config: {after}"
    assert "EDITED-RAN" not in ran and "PKG-RAN" not in ran, f"a revoked hook RAN: {ran[-200:]}"


@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK54G_never_approved_never_runs(tmp_path, scope):
    w = World(tmp_path, scope)
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"])
    (w.pkgdir / "hooks/scripts/pkga.py").write_text("print('PKG-RAN')\n")
    w.manifest()
    _gate(w)
    r = w.install()
    ran = _run_all(w)
    cmds = _cmds(w)
    evidence(f"5654g/never/{scope}", P, "gate", rc=r.rc, cmds=cmds, ran=ran[-200:], warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert not any("pkga.py" in c for c in cmds), f"an unapproved hook is in the active config: {cmds}"
    assert "PKG-RAN" not in ran, "an unapproved hook RAN"
