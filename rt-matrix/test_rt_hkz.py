from __future__ import annotations

import base64
import os
import json
import subprocess
import zlib

import pytest

from hk_harness import World, read_bytes


def _z(d):
    print("ZEV " + base64.b64encode(zlib.compress(json.dumps(d).encode())).decode())


def _cfgs(w, tgt):
    if tgt == "claude":
        return [w.cfg()]
    roots = [w.base / ".github/hooks", w.home / ".copilot/hooks", w.home / ".copilot"]
    return sorted({p for r in roots if r.is_dir() for p in r.rglob("*.json") if "apm-hooks" not in p.name})


def _cmds(w, tgt="claude"):
    out = []
    for cfg in _cfgs(w, tgt):
        out += _cmds_of(cfg)
    return out


def _cmds_of(cfg):
    try:
        doc = json.loads((read_bytes(cfg) or b"{}").decode("utf-8-sig") or "{}")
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
    walk(doc)
    return out


def _run_all(w, tgt="claude"):
    env = dict(w.env, CLAUDE_PROJECT_DIR=str(w.base))
    out = ""
    for cfg in _cfgs(w, tgt):
        for c in _cmds_of(cfg):
            for cwd in (w.base, cfg.parent, w.base / ".claude"):
                if not cwd.is_dir():
                    continue
                p = subprocess.run(["bash", "-c", c], cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
                out += p.stdout + p.stderr
    return out


def _disabled(w):
    out = []
    for r in (w.base / ".apm/disabled-hooks", w.mroot / "disabled-hooks", w.home / ".apm/disabled-hooks"):
        if r.is_dir():
            out += [str(p.relative_to(r)) for p in r.rglob("*") if p.is_file()]
    return sorted(set(out))[:6]


def _files(root):
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()} if root.is_dir() else set()


_SKIP = ("cache", "logs", "apm_modules", "install-snapshots", ".apm-local")


def _scope_files(w):
    """Every file under the scope's hook roots and APM state, labelled by root (AUD: -g measured too)."""
    if w.scope == "user":
        import os as _os
        roots = {"~/.claude": w.home / ".claude", "~/.copilot": w.home / ".copilot",
                 "$APM_HOME": __import__("pathlib").Path(w.env.get("APM_HOME") or w.mroot)}
    else:
        roots = {".claude": w.base / ".claude", ".github": w.base / ".github", ".apm": w.base / ".apm"}
    out = set()
    for label, r in roots.items():
        out |= {f"{label}/{x}" for x in _files(r) if not any(k in x for k in _SKIP)}
    return out


def _bundle(w, hooks=True, version="1.0.0", inline=False):
    prod = w.iso.work_root / f"zprod-{version}"
    (prod / ".apm/skills/zs").mkdir(parents=True)
    (prod / ".apm/hooks/scripts").mkdir(parents=True)
    (prod / "apm.yml").write_text(f"name: zprod\nversion: {version}\ndescription: z\nlicense: MIT\ntargets: [claude]\n"
                                  "dependencies:\n  apm: []\n")
    (prod / ".apm/skills/zs/SKILL.md").write_text("---\nname: zs\ndescription: z\n---\nz\n")
    if not hooks:
        import shutil as _sh
        _sh.rmtree(prod / ".apm/hooks")
    elif inline:
        (prod / ".apm/hooks/scripts").rmdir()
        (prod / ".apm/hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo ZMARK-INLINE"}]}]}}))
    else:
        (prod / ".apm/hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}))
        sh = prod / ".apm/hooks/scripts/x.sh"
        sh.write_text("#!/bin/sh\necho ZMARK\n")
        sh.chmod(0o755)
    (prod / ".claude").mkdir()
    w.apm("install", "--no-policy", cwd=prod)
    out = w.iso.work_root / f"zout-{version}"
    w.apm("pack", "-o", str(out), cwd=prod)
    b = out / f"zprod-{version}"
    if not b.is_dir():
        return None, None
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.security.executables import local_bundle_approval_key

    info = detect_local_bundle(b)
    key = local_bundle_approval_key(info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir,
                                    info.lockfile)
    return b, key


def _manifest(w, allow, tgt="claude"):
    w.mroot.mkdir(parents=True, exist_ok=True)
    (w.mroot / "apm.yml").write_text(json.dumps({"name": "zc", "version": "1.0.0", "targets": [tgt],
                                                 "dependencies": {"apm": []}, "executables": {"allow": allow}}))


@pytest.mark.parametrize("tgt", ["claude", "copilot"])
@pytest.mark.parametrize("ed", ["a", "b"])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "xn", "xnp", "i", "u", "p"])
def test_HKZ_z(tmp_path, sc, ed, op, tgt):
    if op == "p" and sc == "user":
        pytest.skip("N/A")
    w = World(tmp_path, sc, targets=(tgt,))
    b, key = _bundle(w)
    rec = {"op": op, "sc": sc, "ed": ed, "tgt": tgt, "bundle": bool(b)}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}}, tgt)
    r1 = w.install(str(b))
    rec["dep"] = [c for c in _cmds(w, tgt) if "x.sh" in c]
    rec["cfgs"] = [str(p) for p in _cfgs(w, tgt)][:3]
    before = _scope_files(w)
    if ed == "b" and rec["dep"]:
        if tgt == "claude":
            cfg = w.cfg()
            doc = json.loads(cfg.read_text())
            doc["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Write"
            cfg.write_text(json.dumps(doc, indent=2))
        else:
            for cfg in _cfgs(w, tgt):
                if "x.sh" in cfg.read_text():
                    cfg.write_text(cfg.read_text() + "\n ")
    ran0 = "ZMARK" in _run_all(w, tgt)
    _manifest(w, {}, tgt)
    if op == "x":
        r = w.install(str(b))
    elif op in ("xn", "xnp"):
        bn, _k = _bundle(w, hooks=False, version="1.0.1")
        if op == "xn":
            r = w.install(str(bn)) if bn else w.install(str(b))
        else:  # policy on (no --no-policy)
            r = w.apm("install", *w.flag, str(bn or b))
    elif op == "i":
        r = w.install()
    elif op == "u":
        r = w.apm("update", *w.flag)
    else:
        r = w.apm("prune")
    ran = _run_all(w, tgt)
    after_files = _scope_files(w)
    rec.update(rc1=r1.rc, ran0=ran0, rc=r.rc, after=[c for c in _cmds(w, tgt) if "x.sh" in c], ran="ZMARK" in ran,
               new=sorted(after_files - before)[:8], gone=sorted(before - after_files)[:8], disabled=_disabled(w),
               moved=sum("Moved hook " in ln for ln in r.text.splitlines()),
               mlines=[ln.strip()[:240] for ln in r.text.splitlines() if "Moved hook " in ln][:3], o=r.text[-4000:])
    _z(rec)


def _path_of(w, cmd):
    c = cmd.strip().strip('"').replace("${CLAUDE_PROJECT_DIR}", str(w.base)).replace("$HOME", str(w.home))
    return __import__("pathlib").Path(c.split('"')[0].split()[0])


MATCHER = ("u_subst", "u_backtick", "u_hardlink", "u_copy", "u_bashc", "u_env", "u_eval", "u_sh", "u_dot",
           "u_symlink", "u_exec", "u_echo", "u_cat", "u_case", "u_newline", "u_sho")


def _zmark_cmds(w):
    env = dict(w.env, CLAUDE_PROJECT_DIR=str(w.base))
    hits = []
    for cfg in _cfgs(w, "claude"):
        for c in _cmds_of(cfg):
            try:
                p = subprocess.run(["bash", "-c", c], cwd=w.base, env=env, capture_output=True, text=True, timeout=30)
            except subprocess.TimeoutExpired:
                continue
            if "ZMARK" in p.stdout + p.stderr:
                hits.append(c.replace(str(w.base), "<B>").replace(str(w.home), "<H>")[-90:])
    return hits


@pytest.mark.parametrize("kind", ["user_entry", "lookalike", "link_script", "edited_script", *MATCHER])
@pytest.mark.parametrize("sc", ["project", "user"])
@pytest.mark.parametrize("op", ["x", "i", "u", "p"])
def test_HKZ_probe(tmp_path, kind, sc, op):
    if op == "p" and sc == "user":
        pytest.skip("N/A")
    w = World(tmp_path, sc, targets=("claude",))
    b, key = _bundle(w)
    rec = {"probe": kind, "op": op, "sc": sc, "bundle": bool(b)}
    if not b:
        _z(rec)
        pytest.skip("N/A: no bundle")
    _manifest(w, {key: {"hooks": True}})
    r1 = w.install(str(b))
    dep = [c for c in _cmds(w) if "x.sh" in c]
    rec["dep"] = dep
    if not dep:
        _z(rec)
        pytest.skip("N/A: not deployed")
    script = _path_of(w, dep[0])
    cfg = w.cfg()
    doc = json.loads(cfg.read_text())
    doc["myKey"] = {"keep": True}
    other = {"matcher": "", "hooks": [{"type": "command", "command": "echo MINE"}]}
    doc["hooks"].setdefault("UserPromptSubmit", []).append(other)
    watch = {}
    if kind == "user_entry":
        doc["hooks"].setdefault("PostToolUse", []).append(
            {"matcher": "Edit", "hooks": [{"type": "command", "command": dep[0] + " --mine"}]})
    elif kind == "lookalike":
        look = w.base / ".claude/hooks/zprod-user/scripts/x.sh"
        look.parent.mkdir(parents=True, exist_ok=True)
        look.write_text("#!/bin/sh\necho USERLOOK\n")
        look.chmod(0o755)
        watch[str(look)] = look.read_bytes()
        doc["hooks"].setdefault("PostToolUse", []).append(
            {"matcher": "Edit", "hooks": [{"type": "command", "command": str(look)}]})
    elif kind == "edited_script":
        script.write_bytes(script.read_bytes() + b"echo ZMARK-EDITED\n")
        rec["edited_sha"] = __import__("hashlib").sha256(script.read_bytes()).hexdigest()
    elif kind in MATCHER:
        S = str(script)
        udir = w.base / ".claude/hooks/user"
        udir.mkdir(parents=True, exist_ok=True)
        if kind == "u_hardlink":
            h = udir / "hl.sh"
            os.link(script, h)
            ucmd = str(h)
        elif kind == "u_copy":
            c = udir / "cp.sh"
            c.write_bytes(script.read_bytes())
            c.chmod(0o755)
            ucmd = str(c)
            watch[str(c)] = c.read_bytes()
        elif kind == "u_symlink":
            sl = udir / "sl.sh"
            sl.symlink_to(script)
            ucmd = str(sl)
        elif kind == "u_case":
            cs = script.parent / script.name.upper()
            cs.write_text("#!/bin/sh\necho USERCASE\n")
            cs.chmod(0o755)
            watch[str(cs)] = cs.read_bytes()
            ucmd = str(cs)
        else:
            ucmd = {"u_subst": f'echo "$(printf %s {S})"', "u_backtick": f"echo `printf %s {S}`",
                    "u_bashc": f"bash -c '{S}'", "u_env": f"FOO=1 {S}", "u_eval": f'eval "{S}"',
                    "u_sh": f"sh {S}", "u_dot": f". {S}", "u_exec": f"exec {S}", "u_echo": f"echo {S}",
                    "u_cat": f"cat {S}", "u_newline": f"true\n{S}", "u_sho": f"sh -o errexit {S}"}[kind]
        rec["ucmd"] = ucmd.replace(str(w.base), "<B>")
        doc["hooks"].setdefault("PostToolUse", []).append(
            {"matcher": "Edit", "hooks": [{"type": "command", "command": ucmd}]})
    else:
        tgt = w.dot / "x.sh"
        tgt.write_bytes(script.read_bytes())
        tgt.chmod(0o755)
        watch[str(tgt)] = tgt.read_bytes()
        script.unlink()
        script.symlink_to(tgt)
    cfg.write_text(json.dumps(doc, indent=2))
    pre_other = json.dumps(other, sort_keys=True)
    ucmd = locals().get("ucmd")
    ran0 = "ZMARK" in _run_all(w)
    _manifest(w, {})
    r = w.install(str(b)) if op == "x" else (w.install() if op == "i" else
                                             (w.apm("update", *w.flag) if op == "u" else w.apm("prune")))
    ran = _run_all(w)
    rec["zmark_cmds"] = _zmark_cmds(w)
    try:
        now = json.loads(cfg.read_text())
    except ValueError:
        now = {}
    flat = json.dumps(now, sort_keys=True)
    dis_text = ""
    for root in (w.base / ".apm/disabled-hooks", w.mroot / "disabled-hooks", w.home / ".apm/disabled-hooks"):
        if root.is_dir():
            dis_text += "".join(p.read_text(errors="replace") for p in root.rglob("*") if p.is_file())
    rec.update(rc1=r1.rc, ran0=ran0, rc=r.rc, ran="ZMARK" in ran, mykey=now.get("myKey") == {"keep": True},
               other_kept=pre_other in flat, user_entry_active=(dep[0] + " --mine") in flat,
               user_entry_aside=(" --mine") in dis_text,
               ucmd_active=bool(rec.get("ucmd")) and json.dumps(ucmd)[1:-1] in json.dumps(now) if kind in MATCHER else None,
               ucmd_aside=json.dumps(ucmd)[1:-1] in dis_text if kind in MATCHER else None,
               hl_exists=(w.base / ".claude/hooks/user/hl.sh").exists() if kind == "u_hardlink" else None, watch_ok={k: (read_bytes(__import__("pathlib").Path(k)) == v)
                                                                   for k, v in watch.items()},
               script_link=script.is_symlink(), script_exists=script.exists(),
               aside_scripts=[str(p) for root in (w.base / ".apm/disabled-hooks", w.mroot / "disabled-hooks", w.home / ".apm/disabled-hooks")
                              if root.is_dir() for p in root.rglob("*.disabled") if "x.sh" in p.name][:3],
               moved_script=sum("Moved hook script" in ln for ln in r.text.splitlines()), lookalike_active=("zprod-user" in flat),
               moved=sum("Moved hook " in ln for ln in r.text.splitlines()),
               mlines=[ln.strip()[:240] for ln in r.text.splitlines() if "Moved hook " in ln][:4],
               warns=r.warns()[:4], o=r.text[-3000:])
    _z(rec)
