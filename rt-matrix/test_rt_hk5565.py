"""#5565 cells: a hook entry whose script path escapes the package root is dropped, never deployed raw.

Promises: P-OWN-plugin-root-hook-command-vocabulary (contained source resolution) and
P-LAW-filesystem.open_world_observation. Each offending command carries a unique token (escNN);
the token must appear in no file under the target root, the valid sibling entry must be deployed,
and the run must exit 0. Absolute/home/drive forms are 'guard' until the PR states the policy.
"""

from __future__ import annotations

import os

import pytest

from hk_harness import World, evidence

PR = "${CLAUDE_PLUGIN_ROOT}"
OK = f"python3 {PR}/hooks/scripts/ok.py"
FORMS = {
    # id: (command, class)
    "f01": (f"python3 {PR}/../esc01.py", "gate"),
    "f02": (f"python3 {PR}/hooks/../../esc02.py", "gate"),
    "f03": ("python3 ./../../esc03.py", "gate"),
    "f04": (f'python3 "{PR}"/../esc04.py', "gate"),
    "f05": (f'python3 "{PR}/../esc05.py"', "gate"),
    "f06": (f"python3 {PR}/..\\esc06.py", "guard"),
    "f07": (f"python3 {PR}/%2e%2e/esc07.py", "guard"),
    "f08": (f"python3 {PR}/hooks/scripts/esc08.py", "gate"),  # in-package link to an outside file
    "f09": (f"python3 {PR}/hooks/scripts/esc09.py", "guard"),  # in-package link loop
    "f10": (f"python3 {PR}/hooks/scripts/esc10.py", "gate"),  # in-package FIFO: must not hang
    "f11": (f"python3 {PR}/\u2024\u2024/esc11.py", "guard"),  # lookalike dots: not traversal
    "f12": (f"python3 {PR}/hooks/scripts/ok2.py && python3 {PR}/../esc12.py", "gate"),
    "f13": (f"python3 {PR}/hooks/scripts/../../../esc13.py", "gate"),
    "f14": (f"python3 {PR}/\t../esc14.py", "guard"),
    "f15": ("python3 /tmp/esc15.py", "guard"),
    "f16": ("python3 ~/esc16.py", "guard"),
    "f17": ("python3 $HOME/esc17.py", "guard"),
    "f18": ("python3 C:\\esc18.py", "guard"),
    "f19": ("python3 \\\\srv\\share\\esc19.py", "guard"),
    # R80 shapes: compound segments, direct exec, drive letters (absolute paths are gate under R80).
    "f20": (f"python3 {PR}/hooks/scripts/ok3.py || python3 {PR}/../esc20.py", "gate"),
    "f21": (f"python3 {PR}/hooks/scripts/ok3.py ; python3 {PR}/../esc21.py", "gate"),
    "f22": (f"echo x | python3 {PR}/../esc22.py", "gate"),
    "f23": (f"python3 {PR}/hooks/scripts/ok3.py\npython3 {PR}/../esc23.py", "gate"),
    "f24": (f"{PR}/../esc24.sh", "gate"),
    "f25": (f'"{PR}/../esc25.sh" --flag', "gate"),
    "f26": ("python3 C:/esc26.py", "gate"),
}
FORMS["f15"] = (FORMS["f15"][0], "gate")
FORMS["f18"] = (FORMS["f18"][0], "gate")
# Contained controls: each must still deploy (no false refusal).
CONTROLS = {
    "c01": f"python3 {PR}/hooks/scripts/okc01.py && echo done",
    "c02": f"{PR}/hooks/scripts/okc02.sh",
    "c03": f"python3 {PR}/hooks/../hooks/scripts/okc03.py",
    "c04": "python3 ./scripts/okc04.py",
    "c05": f'"{PR}/hooks/scripts/okc05.sh" --flag | cat',
    "c06": "echo okc06-no-path",
}
CLOSED_OK = {"f08", "f09", "f10"}  # in-package special files: failing the whole package closed is safe
CORE = ("f01", "f02", "f04", "f05", "f12", "f13", "f20", "f24", "f26")
PROMISE = "P-OWN-plugin-root-hook-command-vocabulary"


def _seed_specials(w: World, fid: str) -> None:
    sd = w.pkgdir / "hooks/scripts"
    outside = w.iso.package_root / f"outside_{fid}.py"
    outside.write_text("print('outside')\n")
    (w.pkgdir.parent / f"esc{fid[1:]}.py").write_text("print('outside')\n")  # target of ../ forms
    if fid == "f08":
        os.symlink(outside, sd / "esc08.py")
    elif fid == "f09":
        os.symlink(sd / "loop9b", sd / "esc09.py")
        os.symlink(sd / "esc09.py", sd / "loop9b")
    elif fid == "f10":
        os.mkfifo(sd / "esc10.py")


def _cell(tmp_path, target, scope, fid):
    cmd, cls = FORMS[fid]
    w = World(tmp_path, scope, targets=(target,))
    w.pkg([OK, cmd], scripts=("hooks/scripts/ok.py", "hooks/scripts/ok2.py", "hooks/scripts/ok3.py"))
    _seed_specials(w, fid)
    w.manifest()
    r = w.install()
    tok = f"esc{fid[1:]}"
    leaked = w.tree_has(target, tok)
    ok_deployed = bool(w.tree_has(target, "ok.py"))
    outside_writes = [str(p) for p in w.iso.root.rglob(f"{tok}*") if w.pkgdir not in p.parents
                      and p.parent != w.pkgdir.parent]
    warned = [x for x in r.warns() if tok in x or "escapes" in x]
    evidence(f"5565/{target}/{scope}/{fid}", PROMISE, cls, rc=r.rc, hang=r.hang, leaked=leaked,
             ok_deployed=ok_deployed, outside_writes=outside_writes, warned=warned[:2])
    assert not r.hang, "HANG " + r.tail()
    assert "Traceback" not in r.text, r.tail()
    if cls == "gate" and r.rc != 0 and fid in CLOSED_OK:
        assert not leaked and not outside_writes, f"failed but deployed {leaked}\n" + r.tail()
        return
    if cls == "gate":
        assert r.rc == 0, r.tail()
        assert not leaked, f"escaping entry deployed: {leaked}\n" + r.tail()
        assert ok_deployed, "valid sibling entry not deployed\n" + r.tail()
        assert not outside_writes, outside_writes
        assert warned, "dropped entry not named in a warning\n" + r.tail()


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("fid", sorted(FORMS))
def test_HK65_claude(tmp_path, fid, scope):
    _cell(tmp_path, "claude", scope, fid)


@pytest.mark.parametrize("fid", CORE)
@pytest.mark.parametrize("target", ["cursor", "codex", "gemini", "antigravity", "copilot", "windsurf"])
def test_HK65_other(tmp_path, target, fid):
    _cell(tmp_path, target, "project", fid)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_HK65_upgrade_from_raw_entry(tmp_path, scope):
    """An escaping entry already in the config (as written by v0.39.2) is removed or named on reinstall."""
    import json

    w = World(tmp_path, scope)
    w.pkg([OK, FORMS["f01"][0]], scripts=("hooks/scripts/ok.py",))
    w.manifest()
    r = w.install()
    assert r.rc == 0, r.tail()
    cfg = w.cfg()
    doc = json.loads(cfg.read_text()) if cfg.exists() else {"hooks": {}}
    if "esc01" not in cfg.read_text():  # head already drops it: seed the v0.39.2 shape by hand
        doc.setdefault("hooks", {}).setdefault("PreToolUse", []).append(
            {"matcher": "Bash", "hooks": [{"type": "command", "command": FORMS["f01"][0]}]})
        cfg.write_text(json.dumps(doc, indent=2))
    r2 = w.install()
    left = "esc01" in cfg.read_text()
    named = any("esc01" in x for x in r2.warns())
    evidence(f"5565/upgrade/{scope}", PROMISE, "guard", rc=r2.rc, left=left, named=named)
    assert r2.rc == 0 and not r2.hang, r2.tail()
    assert (not left) or named, "stale escaping entry kept silently\n" + r2.tail()


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("cid", sorted(CONTROLS))
@pytest.mark.parametrize("target", ["claude", "cursor", "codex", "gemini", "copilot"])
def test_HK65_contained_control_deploys(tmp_path, target, cid, scope):
    """No false refusal: a contained command (compound, direct exec, inner .., relative, no path) deploys."""
    if scope == "user" and target != "claude":
        pytest.skip("controls at -g run on claude only")
    w = World(tmp_path, scope, targets=(target,))
    tok = f"okc{cid[1:]}"
    w.pkg([CONTROLS[cid]], scripts=(f"hooks/scripts/{tok}.py", f"hooks/scripts/{tok}.sh"))
    w.manifest()
    r = w.install()
    deployed = w.tree_has(target, tok)
    false_refusal = [x for x in r.warns() if "escapes" in x or "refus" in x.lower()]
    evidence(f"5565/control/{target}/{scope}/{cid}", PROMISE, "gate", rc=r.rc, hang=r.hang,
             deployed=deployed, false_refusal=false_refusal[:2])
    assert not r.hang and r.rc == 0, r.tail()
    assert deployed, "contained hook entry was not deployed (false refusal)\n" + r.tail()
    assert not false_refusal, f"contained entry warned as escaping: {false_refusal}\n" + r.tail()
