"""#5662 (R180): `apm install --frozen` with an edited APM-managed hook entry refuses: exit 1, one named refusal
with a remedy, the same drift `apm audit` names, nothing written, no hook script changed. Control: an unedited
entry under --frozen exits 0 and changes nothing.
"""

from __future__ import annotations

import json

import pytest

from pathlib import Path

from hk_harness import World, evidence, tree_bytes_home

P = "P-LAW-refusal.changes_nothing"
TARGETS = ("claude", "cursor", "gemini", "codex", "antigravity")


def _edit(cfg, how: str) -> bool:
    doc = json.loads(cfg.read_text())
    hit = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in list(o.items()):
                if k in ("command", "bash") and isinstance(v, str) and "pkga.py" in v and not hit:
                    hit.append(1)
                    if how == "cmd":
                        o[k] = v + " --user-flag"
                    else:
                        o["timeout"] = 31
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(doc)
    cfg.write_text(json.dumps(doc, indent=2) + "\n")
    return bool(hit)


@pytest.mark.parametrize("edit", ["cmd", "key", "none"])
@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", TARGETS)
def test_HK62_frozen_refuses_edited_managed_entry(tmp_path, target, scope, edit):
    if target == "antigravity" and scope == "user":
        pytest.skip("N/A: antigravity has no user-scope hooks")
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg = w.cfg(target)
    assert r0.rc == 0 and cfg.is_file() and b"pkga.py" in cfg.read_bytes(), "setup\n" + r0.tail()
    if edit != "none":
        assert _edit(cfg, edit), "no managed entry to edit"
    before = tree_bytes_home(w)
    r = w.install("--frozen")
    after = tree_bytes_home(w)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    rel = str(cfg.relative_to(w.base))
    named = [ln.strip() for ln in r.text.splitlines() if rel in ln]
    remedy = [ln.strip() for ln in r.text.splitlines() if "apm install" in ln or "export-patch" in ln]
    import re as _re
    acwd = Path(w.env.get("APM_HOME") or w.mroot) if scope == "user" else w.base
    au = w.apm("audit", "--ci", cwd=acwd)
    au_named = [ln.strip() for ln in au.text.splitlines() if rel in ln or cfg.name in ln]
    cmds = lambda t: sorted(set(_re.findall(r"apm (?:install(?: -g)?|export-patch)", t)))
    evidence(f"5662/{target}/{scope}/{edit}", P, "gate", rc=r.rc, hang=r.hang, changed=changed[:5],
             named=named[:3], remedy=remedy[:3], full=r.text[-1500:], audit_full=au.text[-1200:], warns=r.warns()[:4], audit_rc=au.rc, audit_named=au_named[:3],
             fz_cmds=cmds(r.text), au_cmds=cmds(au.text))
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if edit == "none":
        assert r.rc == 0, "control: an unedited entry under --frozen must pass\n" + r.tail()
        assert not changed, f"control: --frozen changed files: {changed}\n" + r.tail()
        assert au.rc == 0, f"control: audit --ci fails on an unedited entry ({au.rc})\n" + au.tail()
        return
    assert r.rc == 1, f"--frozen with an edited managed entry must refuse (exit 1), got {r.rc}\n" + r.tail()
    assert not changed, f"the refusal wrote: {changed}\n" + r.tail()
    assert len(named) == 1, f"the drift must be named once, got {len(named)}: {r.warns()}\n" + r.tail()
    if scope == "user":
        assert any("apm install -g" in ln for ln in remedy), f"-g remedy must say 'apm install -g': {remedy}\n" + r.tail()
        assert not any("export-patch" in ln for ln in remedy), f"-g remedy offers a project-only command: {remedy}"
    else:
        assert remedy and not any("apm install -g" in ln for ln in remedy), f"project remedy wrong: {remedy}\n" + r.tail()
    assert au.rc == 1, f"apm audit --ci must fail on the drift, got {au.rc}\n" + au.tail()
    assert au_named and not any("untracked" in ln.lower() for ln in au_named), \
        f"audit --ci does not report the edited managed entry as drift: {au_named}\n" + au.tail()
    assert cmds(au.text) == cmds(r.text), f"remedy sets differ: audit {cmds(au.text)} vs frozen {cmds(r.text)}"
