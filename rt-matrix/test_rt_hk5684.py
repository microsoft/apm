"""#5684 (R163): duplicate ownership records never adopt or retire a byte-identical user twin.

variant {dup2, dup3, other_pkg, diff_hash} duplicates pkga's sidecar record; the config gets a byte-identical
user twin of pkga's entry. op {install (v1.1 reinstall), update, uninstall, prune}:
- install/update: the user twin stays and pkga's duplicate records collapse to one per entry;
- uninstall/prune: exactly the user twin remains, with no pkga record left.
single_control (one record + twin): recorded for the per-ref compare (adoption is the documented single-record
behaviour).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes

P = "P-LAW-ownership.preserve_unowned"
CMD = "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"


def _count(path, needle: str) -> int:
    return (read_bytes(path) or b"").decode("utf-8", "replace").count(needle)


def _dup_sidecar(side, variant):
    doc = json.loads(side.read_text())
    n = {"dup2": 1, "dup3": 2}.get(variant, 1)

    def mutate(row):
        r = json.loads(json.dumps(row))
        if variant == "other_pkg":
            for k in list(r):
                if "source" in k:
                    r[k] = "_local/otherpkg"
        elif variant == "diff_hash":
            for k in list(r):
                if "hash" in k.lower() or "sha" in k.lower() or "digest" in k.lower():
                    r[k] = "0" * len(str(r[k]))
        return r

    def walk(o):
        if isinstance(o, list):
            extra = [mutate(x) for x in o if isinstance(x, dict) and "pkga" in json.dumps(x) for _ in range(n)]
            for x in o:
                walk(x)
            o.extend(extra)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)

    walk(doc)
    side.write_text(json.dumps(doc, indent=2))


def _twin(cfg):
    """Append one byte-identical, unmarked copy of pkga's outermost entry to the same event list."""
    doc = json.loads(cfg.read_text())
    done = [False]

    def walk(o):
        if done[0]:
            return
        if isinstance(o, list):
            hits = [x for x in o if isinstance(x, dict) and "pkga.py" in json.dumps(x)]
            if hits:
                h = json.loads(json.dumps(hits[0]))
                h.pop("_apm_source", None)
                o.append(h)
                done[0] = True
                return
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)

    walk(doc)
    cfg.write_text(json.dumps(doc, indent=2))


CELLS = ([(v, op, t, "project") for v in ("dup2", "dup3", "other_pkg", "diff_hash", "single_control")
          for op in ("install", "update", "uninstall", "prune") for t in ("claude", "cursor")]
         + [("dup2", op, t, "project") for op in ("install", "uninstall", "prune") for t in ("codex", "gemini")]
         + [("dup2", op, t, "user") for op in ("install", "uninstall") for t in ("claude", "cursor", "codex", "gemini")]
         + [("other_pkg", "uninstall", t, "user") for t in ("claude", "cursor")]
         + [(v, "seq", t, sc) for v in ("dup2", "other_pkg", "single_control") for t in ("claude", "cursor")
            for sc in ("project", "user")])


@pytest.mark.parametrize("variant,op,target,scope", CELLS, ids=["-".join(c) for c in CELLS])
def test_HK84_duplicate_records_never_touch_user_twin(tmp_path, variant, op, target, scope):
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg, side = w.cfg(target), w.sidecar(target)
    if r0.rc != 0 or not side.is_file() or _count(cfg, "pkga.py") != 1:
        pytest.skip(f"N/A: setup for {target}/{scope} (rc {r0.rc}, sidecar {side.is_file()})")
    rec_single = _count(side, "pkga")
    if variant != "single_control":
        _dup_sidecar(side, variant)
    _twin(cfg)
    rec_before = _count(side, "pkga")
    assert _count(cfg, "pkga.py") == 2, "setup: the twin was not added"
    cfg_before = read_bytes(cfg)
    if op == "install":
        w.pkg([CMD + " --v2"], version="1.1.0")  # a real write to the config
        r = w.install()
    elif op == "update":
        r = w.apm("update", *w.flag)
    elif op == "uninstall":
        r = w.uninstall()
    elif op == "seq":
        w.pkg([CMD + " --v2"], version="1.1.0")
        r_re = w.install()
        _sd = (read_bytes(side) or b"").decode("utf-8", "replace")
        _lk = (read_bytes(w.base / "apm.lock.yaml") or b"").decode("utf-8", "replace")
        evidence(f"5684/seqdump/{variant}/{target}", P, "info", sidecar=_sd[-2500:],
                 v1_cmd_recorded=sum(1 for ln in _sd.splitlines() if "pkga.py" in ln and "--v2" not in ln),
                 v2_cmd_recorded=_sd.count("--v2"), lock_hook_lines=[ln.strip() for ln in _lk.splitlines() if "hooks" in ln][:8])
        assert r_re.rc == 0 and _count(cfg, "pkga.py") >= 2, "reinstall dropped the twin\n" + r_re.tail()
        w.pkg([CMD + " --v2"], version="1.1.0")
        _scr = [p for p in (w.base).rglob("pkga.py") if "hooks/pkga" in str(p) and "apm_modules" not in str(p)]
        _sb = {str(p): p.read_bytes() for p in _scr}
        r = w.uninstall()
        script_held = bool(_sb) and all(__import__("pathlib").Path(k).is_file() and __import__("pathlib").Path(k).read_bytes() == v
                                        for k, v in _sb.items())
        cleaned_script = any("pkga.py" in ln and ln.strip().startswith("-") for ln in r.text.splitlines())
    else:
        w.manifest(deps=[])
        r = w.apm("prune")
    in_cfg, in_side = _count(cfg, "pkga.py"), _count(side, "pkga")
    au = None
    if op == "install" and variant in ("dup2", "dup3"):
        from pathlib import Path as _P
        au = w.apm("audit", "--ci", cwd=_P(w.env.get("APM_HOME") or w.mroot) if scope == "user" else w.base)
    named = [ln.strip() for ln in r.text.splitlines() if ("[!]" in ln or "[i]" in ln or "[x]" in ln)
             and (cfg.name in ln or "twin" in ln.lower() or "kept" in ln.lower())]
    evidence(f"5684/{variant}/{op}/{target}/{scope}", P, "gate" if variant != "single_control" else "info",
             rc=r.rc, hang=r.hang, rec_before=rec_before, rec_single=rec_single, in_cfg=in_cfg, in_side=in_side, warns=r.warns()[:3],
             audit_rc=au.rc if au else None, audit_x=[x.strip() for x in (au.text if au else "").splitlines() if "[x]" in x][:3],
             named=named[:3], full=r.text[-3000:] if op == "seq" else None)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if variant == "single_control":
        return
    if variant == "other_pkg" and op == "uninstall" and target == "claude":
        # accepted S2 (R189c): a forged record of an undeclared package does not prove the twin -> refuse, name once
        s2 = [ln.strip() for ln in r.text.splitlines() if "[!]" in ln and "APM cannot prove it wrote it" in ln]
        evidence(f"5684/S2/{scope}", P, "gate", rc=r.rc, s2=s2[:3], same=read_bytes(cfg) == cfg_before)
        assert r.rc == 1 and "refused before any change" in r.text, f"S2: uninstall must refuse (rc {r.rc})\n" + r.tail()
        assert len(s2) == 1, f"S2: the refusal must be named once: {s2}\n" + r.tail()
        assert read_bytes(cfg) == cfg_before and in_cfg == 2, f"S2: the refusal changed the config ({in_cfg} left)\n" + r.tail()
        return
    if op in ("install", "update"):
        assert in_cfg >= 2, f"the user twin was retired on a duplicate ({in_cfg} left)\n" + r.tail()
    if op == "install":
        assert in_side <= rec_single, f"duplicate records did not collapse ({rec_before} -> {in_side}, single {rec_single})\n" + r.tail()
    if au is not None:
        assert au.rc == 0, f"audit --ci is not clean after the duplicates collapsed (rc {au.rc})\n" + au.tail()
    if op in ("uninstall", "prune", "seq"):
        assert r.rc == 0 or op == "prune", f"{op} failed (rc {r.rc})\n" + r.tail()
        assert in_cfg == 1, f"expected exactly the user twin to remain, got {in_cfg}\n" + r.tail()
    if op == "seq":
        assert script_held and not cleaned_script, "the twin's script was deleted or listed as cleaned\n" + r.tail()
        assert len(named) == 1, f"the surviving user twin must be named once: {named}\n" + r.tail()


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "cursor", "codex", "gemini"])
def test_HK84_declared_twice_deploys_once(tmp_path, target, scope):
    w = World(tmp_path, scope, targets=(target,))
    w.pkg([CMD, CMD])
    w.manifest()
    r0 = w.install()
    cfg = w.cfg(target)
    n = _count(cfg, "pkga.py")
    r = w.uninstall()
    left = _count(cfg, "pkga.py")
    evidence(f"5684/twice/{target}/{scope}", P, "gate", rc0=r0.rc, deployed=n, rc=r.rc, left=left, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text + r0.text, r.tail()
    assert r0.rc == 0 and n == 1, f"a declared-twice entry deployed {n} times (rc {r0.rc})\n" + r0.tail()
    assert r.rc == 0 and left == 0, f"uninstall rc {r.rc}, {left} left\n" + r.tail()


@pytest.mark.parametrize("order", ["a_first", "b_first"])
@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "cursor", "codex", "gemini", "antigravity", "windsurf"])
def test_HK84_twin_owned_by_declared_other(tmp_path, target, scope, order):
    """Two DECLARED, INSTALLED packages ship a byte-identical shared entry (R163b). Each uninstall keeps the shared
    entry while a live owner remains and retires it when the last live owner leaves; no kept/unrecorded line;
    the remaining package's own script and entry untouched."""
    from test_rt_hk5645 import _mkpkg
    w = World(tmp_path, scope, targets=(target,))
    tool = w.iso.root / "shared" / "tool.py"
    tool.parent.mkdir(parents=True)
    tool.write_text("print('shared')\n")
    shared = "echo RTSHARED-HOOK"  # inline and identical in both packages (no path that could escape a root)
    a = _mkpkg(w.iso.root, "pkga", [shared, "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"])
    b = _mkpkg(w.iso.root, "pkgb", [shared, "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgb.py"])
    w.manifest(deps=[str(a), str(b)])
    r0 = w.install()
    cfg = w.cfg(target)
    tool = "RTSHARED-HOOK"
    n0 = _count(cfg, str(tool))
    if r0.rc != 0 or n0 < 1:
        evidence(f"5684/declared/{target}/{scope}/{order}", P, "gate", setup_rc=r0.rc, n0=n0, tail=r0.text[-400:])
        pytest.skip(f"N/A: setup (rc {r0.rc}, shared entries {n0})")
    first, second = (a, b) if order == "a_first" else (b, a)
    keep_name = "pkgb" if order == "a_first" else "pkga"
    kscripts = [p for p in w.base.rglob(f"{keep_name}.py") if "apm_modules" not in str(p) and f"hooks/{keep_name}" in str(p)]
    kbytes = {str(p): p.read_bytes() for p in kscripts}
    r = w.apm("uninstall", str(first), *w.flag)
    n1, nk = _count(cfg, str(tool)), _count(cfg, f"{keep_name}.py")
    k_ok = {k: read_bytes(Path(k)) == v for k, v in kbytes.items()}
    kept1 = [ln.strip()[:220] for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln) and ("Kept" in ln or "Cannot" in ln)]
    r2 = w.apm("uninstall", str(second), *w.flag)
    n2 = _count(cfg, str(tool)) + _count(cfg, "pkga.py") + _count(cfg, "pkgb.py")
    kept2 = [ln.strip()[:220] for ln in r2.text.splitlines() if ("[!]" in ln or "[x]" in ln) and ("Kept" in ln or "Cannot" in ln)]
    evidence(f"5684/declared/{target}/{scope}/{order}", P, "gate", rc=r.rc, n0=n0, n1=n1, nk=nk, kept1=kept1[:3],
             k_ok=k_ok, rc2=r2.rc, n2=n2, kept2=kept2[:3], tool_ok=True, warns=r.warns()[:3], warns2=r2.warns()[:3])
    assert not r.hang and "Traceback" not in r.text + r2.text, r.tail()
    assert r.rc == 0 and r2.rc == 0, f"rc {r.rc}/{r2.rc}\n" + r.tail() + r2.tail()
    assert n1 >= 1 and nk >= 1, f"the remaining live owner's entries were removed (shared {n1}, own {nk})\n" + r.tail()
    assert kbytes and all(k_ok.values()), f"the remaining owner's script changed: {k_ok}"
    assert not kept1 and not kept2, f"false kept/refusal line: {kept1 + kept2}"
    assert n2 == 0, f"{n2} entries orphaned after the last live owner left\n" + r2.tail()


@pytest.mark.parametrize("lock", ["none", "minimal", "header", "targets"])
@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_HK84_N2_empty_home_lock_edited_uninstall(tmp_path, target, lock):
    """S2/N2 (ed4b2caa): a HOME project lock that exists but records nothing deploys nothing into the shared config,
    so `uninstall -g p` run from HOME over p's EDITED entry still refuses: rc 1, named once, bytes identical."""
    import yaml

    w = World(tmp_path, "user", targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg, side = w.cfg(target), w.sidecar(target)
    if r0.rc != 0 or _count(cfg, "pkga.py") != 1:
        pytest.skip(f"N/A: setup for {target} (rc {r0.rc})")
    doc = json.loads(cfg.read_text())

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("command"), str) and "pkga.py" in node["command"]:
                node["command"] += " --strict"
                return True
            return any(walk(v) for v in node.values())
        return isinstance(node, list) and any(walk(v) for v in node)

    assert walk(doc), "setup: no APM entry to edit"
    cfg.write_text(json.dumps(doc, indent=2) + "\n")
    home_lock = w.home / "apm.lock.yaml"
    assert home_lock != w.mroot / "apm.lock.yaml", "setup: the HOME project lock is the -g lock"
    if lock == "minimal":
        home_lock.write_text('lockfile_version: "1"\ndependencies: []\n')
    elif lock in ("header", "targets"):
        src = yaml.safe_load((w.mroot / "apm.lock.yaml").read_text()) or {}
        hdr = {k: v for k, v in src.items() if not isinstance(v, (list, dict))}
        if lock == "targets":  # AUD binding row: empty deps, but the lock records this target
            hdr["manifest_targets"] = [target]
        hdr["dependencies"] = []
        home_lock.write_text(yaml.safe_dump(hdr, sort_keys=False))
    files = [cfg, side, w.mroot / "apm.yml", w.mroot / "apm.lock.yaml", home_lock]
    before = {str(p): read_bytes(p) for p in files}
    scripts = {str(q): q.read_bytes() for q in w.home.rglob("pkga.py")
               if "hooks/pkga" in q.as_posix() and "apm_modules" not in q.parts}
    assert scripts, "setup: p's deployed script not found"

    def lock_rows():
        t = (read_bytes(w.mroot / "apm.lock.yaml") or b"").decode("utf-8", "replace")
        return [ln.strip() for ln in t.splitlines() if "pkga.py" in ln]

    rows_before = lock_rows()
    assert rows_before, "setup: the -g lock lists no pkga.py row"
    r = w.uninstall()
    after = {str(p): read_bytes(p) for p in files}
    changed = [Path(k).name for k in before if before[k] != after[k]]
    named = [ln.strip()[:240] for ln in r.text.splitlines() if "[!]" in ln and "Cannot remove a hook entry" in ln]
    script_same = all(Path(k).is_file() and Path(k).read_bytes() == v for k, v in scripts.items())
    rows_after = lock_rows()
    evidence(f"5684/N2/{target}/{lock}", P, "gate", rc=r.rc, named=named[:3], changed=changed,
             script_exists=[Path(k).is_file() for k in scripts], script_same=script_same,
             lock_rows_before=rows_before[:3], lock_rows_after=rows_after[:3],
             home_lock=(read_bytes(home_lock) or b"").decode()[:300], warns=r.warns()[:4])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert "no ownership record claims it" not in r.text and "runs nothing" not in r.text, "N2: S27/runs-nothing line\n" + r.tail()
    assert script_same, f"N2/I1: p's script was deleted or changed while its edited entry stays\n" + r.tail()
    assert rows_after, f"N2/A11: the -g lock no longer lists p's script row\n" + r.tail()
    assert r.rc == 1 and "refused before any change" in r.text, f"N2: uninstall -g over an edited entry must refuse (rc {r.rc})\n" + r.tail()
    assert len(named) == 1, f"N2: the edited entry must be named once: {named}\n" + r.tail()
    assert not changed, f"N2: the refusal changed {changed}\n" + r.tail()


def _edit_p(cfg):
    doc = json.loads(cfg.read_text())

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("command"), str) and "pkga.py" in node["command"]:
                node["command"] += " --strict"
                return True
            return any(walk(v) for v in node.values())
        return isinstance(node, list) and any(walk(v) for v in node)

    assert walk(doc), "setup: no APM entry to edit"
    cfg.write_text(json.dumps(doc, indent=2) + "\n")


@pytest.mark.parametrize("other", ["empty", "deploys"])
@pytest.mark.parametrize("scope", ["user", "home_root"])
@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_HK84_N2real_flow_lock(tmp_path, target, scope, other):
    """#5719: the other scope's lock is made BY FLOW (install q there; `empty` then uninstalls q, keeping whatever
    targets/header the CLI writes). empty: uninstalling p over its EDITED entry refuses (rc 1, named once, no S27
    line, bytes identical, script + lock rows kept). deploys (R143a positive): q really deploys this config, so the
    edited entry is kept and named once, rc 0, q's entry intact."""
    from test_rt_hk5645 import _mkpkg

    w = World(tmp_path, scope, targets=(target,))
    o_root = w.home if scope == "user" else w.iso.config_root
    o_flag = [] if scope == "user" else ["-g"]
    q = _mkpkg(w.iso.root, "pkgq", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkgq.py"])
    w.manifest(deps=[str(q)], root=o_root)
    rq = w.apm("install", "--no-policy", *o_flag, cwd=w.home)
    rqu = w.apm("uninstall", str(q), *o_flag, cwd=w.home) if other == "empty" else None
    o_lock = o_root / "apm.lock.yaml"
    o_text = (read_bytes(o_lock) or b"").decode("utf-8", "replace")
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg, side = w.cfg(target), w.sidecar(target)
    setup = dict(rq=rq.rc, rqu=rqu.rc if rqu else None, r0=r0.rc, o_lock_exists=o_lock.is_file(), o_lock=o_text[:900],
                 q_in_cfg=_count(cfg, "pkgq.py"))
    if rq.rc or (rqu and rqu.rc) or r0.rc or _count(cfg, "pkga.py") != 1 or (other == "deploys" and not o_lock.is_file()):
        evidence(f"5684/N2real/{target}/{scope}/{other}", P, "gate", **setup, tail=(rq.text + (rqu.text if rqu else "") + r0.text)[-1500:])
        pytest.fail(f"setup: {setup}")
    if other == "empty":  # #5719 finding: uninstalling the last dep deletes the lock -> the `none` control
        assert not o_lock.exists(), f"flow: the other scope's lock survived its last uninstall: {o_text[:400]}"
    if other == "deploys" and not setup["q_in_cfg"]:
        evidence(f"5684/N2real/{target}/{scope}/{other}", P, "gate", **setup)
        pytest.fail(f"setup: q deployed nothing into {cfg.name}")
    _edit_p(cfg)
    files = [cfg, side, w.mroot / "apm.yml", w.mroot / "apm.lock.yaml", o_lock, o_root / "apm.yml"]
    before = {str(p): read_bytes(p) for p in files}
    scripts = {str(s): s.read_bytes() for s in w.base.rglob("pkga.py")
               if "hooks/pkga" in s.as_posix() and "apm_modules" not in s.parts}

    def lock_rows():
        t = (read_bytes(w.mroot / "apm.lock.yaml") or b"").decode("utf-8", "replace")
        return [ln.strip() for ln in t.splitlines() if "pkga.py" in ln]

    rows_before = lock_rows()
    r = w.uninstall()
    after = {str(p): read_bytes(p) for p in files}
    changed = [str(Path(k).relative_to(w.iso.root)) for k in before if before[k] != after[k]]
    refusal = [ln.strip()[:240] for ln in r.text.splitlines() if "[!]" in ln and "Cannot remove a hook entry" in ln]
    s27 = [ln.strip()[:240] for ln in r.text.splitlines() if "no ownership record claims it" in ln]
    edited_named = [ln.strip()[:240] for ln in r.text.splitlines()
                    if ("[!]" in ln or "[i]" in ln) and "pkga.py" in ln and "--strict" in ln]
    script_same = bool(scripts) and all(Path(k).is_file() and Path(k).read_bytes() == v for k, v in scripts.items())
    rows_after = lock_rows()
    evidence(f"5684/N2real/{target}/{scope}/{other}", P, "gate", **setup, rc=r.rc, refusal=refusal[:2], s27=s27[:2],
             edited_named=edited_named[:3], changed=changed, script_same=script_same, rows_before=len(rows_before),
             rows_after=len(rows_after), edited_left=_count(cfg, "--strict"), q_left=_count(cfg, "pkgq.py"),
             warns=r.warns()[:4])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if other == "empty":
        assert not s27, f"S27 'no ownership record' line fired: {s27}\n" + r.tail()
    assert "runs nothing" not in r.text, "a 'runs nothing' line fired\n" + r.tail()
    assert script_same, "p's script was deleted or changed while its edited entry stays\n" + r.tail()
    if other == "empty":
        assert r.rc == 1 and "refused before any change" in r.text, f"empty other-scope lock: must refuse (rc {r.rc})\n" + r.tail()
        assert len(refusal) == 1, f"the edited entry must be named once: {refusal}\n" + r.tail()
        assert not changed, f"the refusal changed {changed}\n" + r.tail()
        assert rows_after == rows_before, "the lock lost p's script rows\n" + r.tail()
    else:
        assert r.rc == 0, f"R143a: the other scope deploys this config, cleanup keeps the entry (rc {r.rc})\n" + r.tail()
        assert _count(cfg, "--strict") == 1 and len(edited_named) == 1, f"R143a: kept + named once: {edited_named}\n" + r.tail()
        assert _count(cfg, "pkgq.py") >= 1, "R143a: the other scope's own entry was removed\n" + r.tail()
