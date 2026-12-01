from __future__ import annotations

import base64
import json
import subprocess
import zlib

import pytest

from hk_harness import World, read_bytes


def _z(d):
    print("ZEV " + base64.b64encode(zlib.compress(json.dumps(d).encode())).decode())


def _cmds(w):
    try:
        doc = json.loads((read_bytes(w.cfg()) or b"{}").decode("utf-8-sig") or "{}")
    except ValueError:
        return ["<unreadable>"]
    out = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("command", "bash") and isinstance(v, str):
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(doc.get("hooks") if isinstance(doc, dict) else doc)
    return out


def _run_all(w):
    env = dict(w.env, CLAUDE_PROJECT_DIR=str(w.base))
    out = ""
    for c in _cmds(w):
        p = subprocess.run(["bash", "-c", c], cwd=w.base / ".claude", env=env, capture_output=True, text=True, timeout=30)
        out += p.stdout + p.stderr
    return out


def _files(root):
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()} if root.is_dir() else set()


def _bundle(w):
    prod = w.iso.work_root / "zprod"
    (prod / ".apm/skills/zs").mkdir(parents=True)
    (prod / ".apm/hooks/scripts").mkdir(parents=True)
    (prod / "apm.yml").write_text("name: zprod\nversion: 1.0.0\ndescription: z\nlicense: MIT\ntargets: [claude]\n"
                                  "dependencies:\n  apm: []\n")
    (prod / ".apm/skills/zs/SKILL.md").write_text("---\nname: zs\ndescription: z\n---\nz\n")
    (prod / ".apm/hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}))
    sh = prod / ".apm/hooks/scripts/x.sh"
    sh.write_text("#!/bin/sh\necho ZMARK\n")
    sh.chmod(0o755)
    (prod / ".claude").mkdir()
    w.apm("install", "--no-policy", cwd=prod)
    out = w.iso.work_root / "zout"
    w.apm("pack", "-o", str(out), cwd=prod)
    b = out / "zprod-1.0.0"
    if not b.is_dir():
        return None, None
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.security.executables import local_bundle_approval_key

    info = detect_local_bundle(b)
    key = local_bundle_approval_key(info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir,
                                    info.lockfile)
    return b, key


def _manifest(w, allow):
    w.mroot.mkdir(parents=True, exist_ok=True)
    (w.mroot / "apm.yml").write_text(json.dumps({"name": "zc", "version": "1.0.0", "targets": ["claude"],
                                                 "dependencies": {"apm": []}, "executables": {"allow": allow}}))


@pytest.mark.parametrize("ed", ["a", "b"])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "i", "u", "p"])
def test_HKZ_z(tmp_path, sc, ed, op):
    if op == "p" and sc == "user":
        pytest.skip("N/A")
    w = World(tmp_path, sc)
    b, key = _bundle(w)
    rec = {"op": op, "sc": sc, "ed": ed, "bundle": bool(b)}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}})
    r1 = w.install(str(b))
    rec["dep"] = [c for c in _cmds(w) if "x.sh" in c]
    before = _files(w.base / ".claude")
    if ed == "b" and rec["dep"]:
        cfg = w.cfg()
        doc = json.loads(cfg.read_text())
        doc["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Write"
        cfg.write_text(json.dumps(doc, indent=2))
    ran0 = "ZMARK" in _run_all(w)
    _manifest(w, {})
    if op == "x":
        r = w.install(str(b))
    elif op == "i":
        r = w.install()
    elif op == "u":
        r = w.apm("update", *w.flag)
    else:
        r = w.apm("prune")
    ran = _run_all(w)
    rec.update(rc1=r1.rc, ran0=ran0, rc=r.rc, after=[c for c in _cmds(w) if "x.sh" in c], ran="ZMARK" in ran,
               new=sorted(_files(w.base / ".claude") - before)[:6], gone=sorted(before - _files(w.base / ".claude"))[:6],
               o=r.text[-600:])
    _z(rec)
