from __future__ import annotations

import base64
import json
import re
import subprocess
import zlib

import pytest

from hk_harness import World, make_bundle, read_bytes


def _z(d):
    print("ZEV " + base64.b64encode(zlib.compress(json.dumps(d).encode())).decode())


def _cmds(w):
    try:
        doc = json.loads((read_bytes(w.cfg()) or b"{}").decode("utf-8-sig") or "{}")
    except ValueError:
        return []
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
    walk(doc.get("hooks"))
    return out


def _run_all(w):
    env = dict(w.env, CLAUDE_PROJECT_DIR=str(w.base))
    out = ""
    for c in _cmds(w):
        p = subprocess.run(["bash", "-c", c], cwd=w.base, env=env, capture_output=True, text=True, timeout=30)
        out += p.stdout + p.stderr
    return out


def _hint(text, verb):
    m = re.search(rf"apm {verb}((?: -g)? [^\s'\"]+)", text)
    return m.group(1).split() if m else None


@pytest.mark.parametrize("ed", ["a", "b"])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "i", "u", "p"])
def test_HKZ_z(tmp_path, sc, ed, op):
    if op == "p" and sc == "user":
        pytest.skip("N/A")
    w = World(tmp_path, sc)
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"])
    (w.pkgdir / "hooks/scripts/pkga.py").write_text("print('ZMARK')\n")
    import shutil as _sh
    _sh.copytree(w.pkgdir / "hooks", w.pkgdir / ".apm/hooks", dirs_exist_ok=True)
    bundle, steps = make_bundle(w)
    rec = {"op": op, "sc": sc, "ed": ed, "bundle": bool(bundle)}
    if not bundle:
        _z(rec)
        pytest.skip("N/A: no bundle")
    w.manifest(deps=[])
    m = w.mroot / "apm.yml"
    m.write_text(m.read_text() + "executables:\n  allow: {}\n")
    r1 = w.install(str(bundle))
    ap = _hint(r1.text, "approve")
    ra = w.apm("approve", *ap) if ap else None
    r2 = w.install(str(bundle))
    rec["dep"] = any("pkga.py" in c for c in _cmds(w))
    rec["hits"] = sorted(str(p.relative_to(w.base)) for p in w.base.rglob("*.json")
                         if p.is_file() and "ZMARK" not in str(p) and b"pkga.py" in (read_bytes(p) or b"")
                         and "apm_modules" not in str(p))[:8]
    rec["o1"] = r1.text[-700:]
    rec["o2"] = r2.text[-500:]
    rec["rcs"] = [r1.rc, ra.rc if ra else None, r2.rc]
    if ed == "b" and rec["dep"]:
        cfg = w.cfg()
        cfg.write_text(cfg.read_text().replace("pkga.py", "pkga.py --zflag"))
    rd = w.apm("deny", *ap) if ap else None
    if not rd or rd.rc != 0:
        m.write_text(re.sub(r"executables:[\s\S]*", "executables:\n  allow: {}\n", m.read_text()))
    if op == "x":
        r = w.install(str(bundle))
    elif op == "i":
        r = w.install()
    elif op == "u":
        r = w.apm("update", *w.flag)
    else:
        r = w.apm("prune")
    ran = _run_all(w)
    rec.update(rd=rd.rc if rd else None, rc=r.rc, after=[c for c in _cmds(w) if "pkga" in c], ran="ZMARK" in ran,
               aside=sorted(str(p.relative_to(w.base)) for p in (w.base / ".claude").rglob("*")
                            if "aside" in p.name or p.suffix in (".bak", ".apm-aside")))
    _z(rec)
