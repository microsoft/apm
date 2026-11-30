"""#5590 cells (Antigravity entry-level refusal) x user-edited/user-owned/linked/unparseable hook files.

Targets antigravity + copilot, project scope. Phases: install, bundle (install a packed bundle),
reinstall (changed command), retire (v2 ships only an Antigravity-untranslatable matcher, so every
Antigravity entry is refused), uninstall.
Gates: no hang; 0 deleted link targets; link objects unchanged; a protected file (user-edited,
user-owned, linked target, unparseable) is byte-identical after the phase OR the run names it
([!]/[x] or a non-zero exit naming it); retire/uninstall deletes only unedited APM files.
Promises: P-LAW-ownership.preserve_unowned, P-LAW-links.preserve_user_links,
P-LAW-transaction.failed_command_preserves_state.
"""

from __future__ import annotations

import json
import os

import pytest

from hk_harness import World, evidence, lstate, read_bytes

PROMISE = "P-LAW-ownership.preserve_unowned"
TARGETS = ("antigravity", "copilot", "claude")
ROOTS = {"antigravity": ".agents", "copilot": ".github", "claude": ".claude"}
PROVS = ("unedited", "edited_cfg", "edited_script", "user_owned_cfg", "linked_cfg", "linked_script",
         "unparseable_cfg")
PHASES = ("install", "bundle", "reinstall", "retire", "uninstall")
V1 = ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"]
USER_BYTES = b'{\n  "userKey": 1\n}\n'
BAD_BYTES = b'{"userKey": 1,}\n'


def deployed(w: World, target: str) -> dict:
    """Locate the hook config holding pkga's command and the deployed pkga.py script."""
    out = {"cfg": None, "script": None}
    root = w.base / ROOTS[target]
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            if f == "pkga.py":
                out["script"] = p
            elif f.endswith(".json") and "apm-hooks" not in f:
                b = read_bytes(type(root)(p)) or b""
                if b"pkga.py" in b:
                    out["cfg"] = p
    return out


def _pack(w: World):
    out = w.iso.work_root / "bundle-out"
    m = w.pkgdir / "apm.yml"
    if "targets:" not in m.read_text():
        m.write_text(m.read_text() + "targets: [claude]\n")
    r = w.apm("pack", "--output", str(out), cwd=w.pkgdir)
    entries = sorted(out.iterdir()) if out.is_dir() else []
    dirs = [p for p in entries if p.is_dir()]
    return r, (dirs[0] if dirs else (out if entries else None))  # a subdir, or the bundle in place


def _probe_paths(tmp_path, target):
    """Paths a clean v1 install writes (used to seed user-owned/unparseable files before the first write)."""
    w = World(tmp_path / "probe", "project", targets=(target,))
    w.pkg(V1)
    w.manifest()
    r = w.install()
    d = deployed(w, target)
    rel = {k: (os.path.relpath(v, w.base) if v else None) for k, v in d.items()}
    return rel, r


def _run_phase(w: World, phase: str):
    if phase == "install":
        return w.install()
    if phase == "bundle":
        from hk_harness import make_bundle

        b, steps = make_bundle(w, targets=",".join(w.targets))
        if b is None:
            pytest.skip(f"N/A: bundle build failed: {[(s.rc, s.text[-400:]) for s in steps]}")
        return w.apm("install", str(b))
    if phase == "reinstall":
        w.pkg(V1 + ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py --v2"], version="1.1.0")
        return w.install()
    if phase == "retire":
        w.pkg(None, version="1.1.0", raw={"hooks": {"PreToolUse": [{"matcher": "Glob", "hooks": [
            {"type": "command", "command": V1[0]}]}]}}, scripts=("hooks/scripts/pkga.py",))
        return w.install()
    return w.uninstall()


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("prov", PROVS)
@pytest.mark.parametrize("target", TARGETS)
def test_HK90_user_file_survives(tmp_path, target, prov, phase):
    rel, rp = _probe_paths(tmp_path, target)
    if not rel["cfg"]:
        pytest.skip(f"N/A: {target} deployed no hook config for pkga (rc={rp.rc})")
    w = World(tmp_path, "project", targets=(target,))
    w.pkg(V1)
    w.manifest()
    cfg = w.base / rel["cfg"]
    script = w.base / rel["script"] if rel["script"] else None
    protected: list = []  # (path whose bytes must survive, link object or None, link target or None)
    pre_first = prov in ("user_owned_cfg", "unparseable_cfg")
    if pre_first:
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_bytes(USER_BYTES if prov == "user_owned_cfg" else BAD_BYTES)
        if prov == "unparseable_cfg":
            protected.append(cfg)
        if phase != "install":
            r0 = w.install()
            assert not r0.hang, r0.tail()
    else:
        r0 = w.install()
        assert r0.rc == 0 and cfg.is_file(), "setup v1 install\n" + r0.tail()
    link = link_target = None
    if prov == "edited_cfg":
        doc = json.loads(cfg.read_text())
        doc["userKey"] = 1
        cfg.write_text(json.dumps(doc, indent=2) + "\n")
        protected.append(cfg)
    elif prov == "edited_script":
        if script is None or not script.is_file():
            pytest.skip("N/A: no deployed script")
        script.write_text("print('user edited')\n")
        protected.append(script)
    elif prov in ("linked_cfg", "linked_script"):
        obj = cfg if prov == "linked_cfg" else script
        if obj is None or not obj.is_file():
            pytest.skip("N/A: no deployed file to link")
        link_target = w.dot / ("cfg.json" if prov == "linked_cfg" else "script.py")
        os.rename(obj, link_target)
        os.symlink(link_target, obj)
        link = obj
        protected.append(link_target)
    before = {str(p): read_bytes(p) for p in protected}
    link_before = lstate(link) if link else None
    user_owned_before = USER_BYTES if prov == "user_owned_cfg" else None
    r = _run_phase(w, phase) if not (pre_first and phase == "install") else w.install()
    after = {str(p): read_bytes(p) for p in protected}
    def named(p):  # the run names the exact file (relative or absolute), not just a basename
        rel = os.path.relpath(str(p), w.base)
        lines = r.warns() if r.rc in (0, None) else r.text.splitlines()  # exit 0: only a [!]/[x] line names it
        return any(rel in ln or str(p) in ln for ln in lines)
    raw_changed = [os.path.relpath(p, w.iso.root) for p in before if after[p] != before[p]]
    merged_edit = prov == "edited_cfg"  # APM may remove its own entry from a merged config it shares
    changed = [p for p in before if after[p] != before[p] and not named(p) and not merged_edit]
    uk = None
    if merged_edit:
        b = read_bytes(cfg)
        try:
            uk = b is not None and json.loads(b).get("userKey") == 1
        except ValueError:
            uk = False
    deleted_targets = [str(link_target)] if link_target and not os.path.lexists(link_target) else []
    link_changed = link is not None and lstate(link) != link_before
    uo = None
    if user_owned_before is not None:
        b = read_bytes(cfg)
        try:
            uo = b is not None and json.loads(b).get("userKey") == 1
        except ValueError:
            uo = False
    script_left = script is not None and os.path.lexists(script)
    evidence(f"5590/{target}/{prov}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang,
             changed=changed, raw_changed=raw_changed, edited_user_key_kept=uk, deleted_targets=deleted_targets, link_changed=link_changed,
             user_owned_kept=uo, cfg_identical_user_owned=(read_bytes(cfg) == USER_BYTES) if uo is not None else None,
             script_left=script_left, warns=r.warns()[:3])
    assert not r.hang, "HANG " + r.tail()
    assert "Traceback" not in r.text, r.tail()
    assert not deleted_targets, f"link target deleted: {deleted_targets}\n" + r.tail()
    assert not link_changed, f"link replaced {link_before} -> {lstate(link)}\n" + r.tail()
    assert not changed, f"protected file changed without being named: {changed}\n" + r.tail()
    if uk is not None:
        assert uk or named(cfg), "user edit lost from the merged config without naming it\n" + r.tail()
    if uo is not None:
        assert uo, "user-owned config lost its user key\n" + r.tail()
    if phase in ("retire", "uninstall") and prov == "edited_script":
        assert os.path.lexists(script), "user-edited script deleted\n" + r.tail()
