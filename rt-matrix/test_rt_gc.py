"""R63 G-C: a Claude+Antigravity hook package with Glob, mcp__.* and run_.* matchers.

Antigravity skips ONLY each unmappable entry with an exact [!] warning, keeps the mappable entries, exits 0.
Claude and every other target are byte-identical (exit code + deployed tree) to v0.39.2.
Needs RT_REF_REPO (a v0.39.2 checkout with its own .venv). Run:
RT_REPO=<train> RT_REF_REPO=<v0.39.2> <venv>/bin/python -m pytest test_rt_gc.py -p no:xdist -rA
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
REF = Path(os.environ.get("RT_REF_REPO", "")).resolve() if os.environ.get("RT_REF_REPO") else None
sys.path.insert(0, str(REPO))
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402

MATCHERS = {"Bash": "ok_bash", "Glob": "bad_glob", "mcp__.*": "bad_mcp", "run_.*": "bad_run"}
ROOTS = {"claude": ".claude", "antigravity": ".agents", "cursor": ".cursor", "codex": ".codex",
         "gemini": ".gemini", "windsurf": ".windsurf", "copilot": ".github"}


LINK = "https://microsoft.github.io/apm/reference/targets-matrix/#antigravity-hooks"


def _write_pkg(pk: Path, matchers: dict[str, str]) -> None:
    (pk / ".apm/skills/s").mkdir(parents=True, exist_ok=True)
    (pk / "apm.yml").write_text("name: gcpkg\nversion: 1.0.0\n")
    (pk / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: s\n---\nb\n")
    (pk / "hooks/scripts").mkdir(parents=True, exist_ok=True)
    entries = []
    for m, name in matchers.items():
        (pk / f"hooks/scripts/{name}.py").write_text("print('ok')\n")
        entries.append({"matcher": m, "hooks": [{"type": "command",
                        "command": f"python3 ${{CLAUDE_PLUGIN_ROOT}}/hooks/scripts/{name}.py"}]})
    (pk / "hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": entries}}, indent=2))


def _setup(tmp: Path, targets: tuple[str, ...], matchers=None):
    iso = IsolatedApmEnvironment.create(tmp, base_env=dict(os.environ))
    env = iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "400"})
    for v in ("CI", "GITHUB_ACTIONS"):
        env.pop(v, None)
    pk = iso.package_root / "gcpkg"
    _write_pkg(pk, matchers or MATCHERS)
    proj = iso.work_root / "proj"
    proj.mkdir()
    for t in targets:
        (proj / ROOTS[t]).mkdir(exist_ok=True)
    (proj / "apm.yml").write_text(f"name: p\nversion: 1.0.0\ntargets: [{', '.join(targets)}]\n"
                                  f"dependencies:\n  apm:\n    - {json.dumps(str(pk))}\n")
    return proj, pk, env


def _install(proj: Path, env, python: str):
    return subprocess.run([python, "-m", "apm_cli.cli", "install", "--no-policy"], cwd=proj, env=env,
                          capture_output=True, text=True, timeout=180)


def _world(tmp: Path, targets: tuple[str, ...], python: str, matchers=None):
    proj, _pk, env = _setup(tmp, targets, matchers)
    return proj, _install(proj, env, python)


def _tree(proj: Path, targets) -> dict[str, bytes]:
    out = {}
    for t in targets:
        root = proj / ROOTS[t]
        for f in sorted(root.rglob("*")):
            if f.is_file():
                out[str(f.relative_to(proj))] = f.read_bytes()
    return out


def _both(tmp: Path, targets):
    if REF is None:
        pytest.skip("LIMITATION: RT_REF_REPO (v0.39.2) not provided")
    head = _world(tmp / "head", targets, sys.executable)
    ref = _world(tmp / "ref", targets, str(REF / ".venv/bin/python"))
    return head, ref


@pytest.mark.parametrize("target", ["claude", "cursor", "codex", "gemini", "windsurf", "copilot"])
def test_GC_target_byte_identical_to_v0392(tmp_path, target):
    (hp, hc), (rp, rc) = _both(tmp_path, (target,))
    ht, rt = _tree(hp, (target,)), _tree(rp, (target,))
    diff = sorted(k for k in set(ht) | set(rt) if ht.get(k) != rt.get(k))
    print("EVIDENCE " + json.dumps({"cell": f"GC-{target}", "exit_head": hc.returncode, "exit_ref": rc.returncode,
                                    "diff_files": diff[:8]}))
    assert hc.returncode == rc.returncode, f"exit {hc.returncode} != v0.39.2 {rc.returncode}\n" + (hc.stdout + hc.stderr)[-800:]
    assert not diff, f"deployed bytes differ from v0.39.2: {diff}"


def _skip_warnings(out: str) -> list[str]:
    return [ln.strip() for ln in out.splitlines() if "not supported by antigravity" in ln.lower()]


def _warning_shape(out: str, matcher: str) -> list[str]:
    """Regent 14:44 + QL: exactly one [!] line per skipped entry naming package, file, event and matcher,
    saying 'not supported by Antigravity', with the targets-matrix link, never 'remove'."""
    msgs = []
    lines = [ln for ln in _skip_warnings(out) if f"'{matcher}'" in ln or f'"{matcher}"' in ln]
    if len(lines) != 1:
        return [f"{len(lines)} skip warnings for matcher {matcher}, expected exactly 1"]
    ln = lines[0]
    if not ln.startswith("[!]"):
        msgs.append(f"warning for {matcher} lacks the [!] prefix: {ln[:90]!r}")
    for token, what in (("gcpkg", "package"), ("hooks.json", "file"), ("PreToolUse", "event"), (LINK, "targets-matrix link")):
        if token not in ln:
            msgs.append(f"warning for {matcher} does not name the {what}")
    if re.search(r"\bremov", ln, re.I):
        msgs.append(f"warning for {matcher} tells the user to remove it")
    return msgs


def _antigravity_checks(proj: Path, cp, matchers=None) -> list[str]:
    matchers = matchers or MATCHERS
    msgs = []
    out = cp.stdout + cp.stderr
    if cp.returncode != 0:
        msgs.append(f"exit {cp.returncode}, expected 0")
    hooks = (proj / ".agents/hooks.json").read_text() if (proj / ".agents/hooks.json").exists() else ""
    if "ok_bash" not in hooks or "run_command" not in hooks:
        msgs.append("mappable Bash entry not kept as run_command")
    bad = [m for m in matchers if m not in ("Bash", "browser_.*")]
    for m in bad:
        if matchers[m] in hooks:
            msgs.append(f"unmappable entry {m} deployed")
        msgs += _warning_shape(out, m)
    if len(_skip_warnings(out)) != len(bad):
        msgs.append(f"{len(_skip_warnings(out))} skip warnings in total, expected {len(bad)}")
    return msgs


def test_GC_antigravity_skips_only_unmappable(tmp_path):
    proj, cp = _world(tmp_path / "head", ("antigravity",), sys.executable)
    msgs = _antigravity_checks(proj, cp)
    print("EVIDENCE " + json.dumps({"cell": "GC-antigravity", "exit": cp.returncode,
          "warn": [ln.strip()[:220] for ln in (cp.stdout + cp.stderr).splitlines() if "[!]" in ln or "[x]" in ln][:6]}))
    assert not msgs, "; ".join(msgs) + "\n" + (cp.stdout + cp.stderr)[-1500:]


def test_GC_claude_plus_antigravity_one_install(tmp_path):
    (hp, hc), (rp, rc) = _both(tmp_path, ("claude", "antigravity"))
    msgs = _antigravity_checks(hp, hc)
    ht, rt = _tree(hp, ("claude",)), _tree(rp, ("claude",))
    diff = sorted(k for k in set(ht) | set(rt) if ht.get(k) != rt.get(k))
    if diff:
        msgs.append(f"claude bytes differ from v0.39.2: {diff}")
    print("EVIDENCE " + json.dumps({"cell": "GC-claude+antigravity", "exit_head": hc.returncode,
                                    "exit_ref": rc.returncode, "claude_diff": diff[:6]}))
    assert not msgs, "; ".join(msgs) + "\n" + (hc.stdout + hc.stderr)[-1500:]


def _ev(cell, cp, **kw):
    print("EVIDENCE " + json.dumps({"cell": cell, "exit": cp.returncode,
          "warn": [ln[:240] for ln in _skip_warnings(cp.stdout + cp.stderr)][:4], **kw}))


def test_GC_browser_pattern_verbatim(tmp_path):
    """(a) browser_.* is a documented Antigravity pattern: rendered verbatim, no warning."""
    m = {"Bash": "ok_bash", "browser_.*": "ok_browser"}
    proj, cp = _world(tmp_path / "head", ("antigravity",), sys.executable, m)
    doc = json.loads((proj / ".agents/hooks.json").read_text()) if (proj / ".agents/hooks.json").exists() else {}
    matchers = [e.get("matcher") for grp in doc.values() if isinstance(grp, dict)
                for es in grp.values() if isinstance(es, list) for e in es]
    _ev("GC-a-browser", cp, matchers=matchers)
    msgs = []
    if cp.returncode != 0:
        msgs.append(f"exit {cp.returncode}")
    if "browser_.*" not in matchers:
        msgs.append(f"browser_.* not rendered verbatim: {matchers}")
    if _skip_warnings(cp.stdout + cp.stderr):
        msgs.append("warning emitted for a documented pattern")
    assert not msgs, "; ".join(msgs) + "\n" + (cp.stdout + cp.stderr)[-1200:]


def test_GC_only_unmappable_no_skeleton(tmp_path):
    """(b) a package whose ONLY hook entry is unmappable: .agents/hooks.json absent, exit 0, one warning."""
    proj, cp = _world(tmp_path / "head", ("antigravity",), sys.executable, {"Glob": "bad_glob"})
    f = proj / ".agents/hooks.json"
    _ev("GC-b-only-unmappable", cp, hooks_json=f.read_text()[:300] if f.exists() else None)
    msgs = [] if cp.returncode == 0 else [f"exit {cp.returncode}"]
    if f.exists():
        msgs.append(f"skeleton written: {f.read_text()[:200]!r}")
    msgs += _warning_shape(cp.stdout + cp.stderr, "Glob")
    assert not msgs, "; ".join(msgs) + "\n" + (cp.stdout + cp.stderr)[-1200:]


def test_GC_only_unmappable_existing_file_unchanged(tmp_path):
    """(b') same, over a pre-existing user-authored .agents/hooks.json: unchanged byte-for-byte."""
    proj, _pk, env = _setup(tmp_path / "head", ("antigravity",), {"Glob": "bad_glob"})
    f = proj / ".agents/hooks.json"
    before = json.dumps({"mine": {"PreToolUse": [{"matcher": "run_command",
                         "hooks": [{"type": "command", "command": "echo user"}]}]}}, indent=1) + "\n"
    f.write_text(before)
    cp = _install(proj, env, sys.executable)
    after = f.read_text() if f.exists() else None
    _ev("GC-b-existing", cp, unchanged=after == before)
    msgs = [] if cp.returncode == 0 else [f"exit {cp.returncode}"]
    if after != before:
        msgs.append(f"user hooks.json changed: {after!r:.300}")
    msgs += _warning_shape(cp.stdout + cp.stderr, "Glob")
    assert not msgs, "; ".join(msgs) + "\n" + (cp.stdout + cp.stderr)[-1200:]


def test_GC_reinstall_keeps_mappable_and_user_entries(tmp_path):
    """(c) v1 deployed a mappable entry; the user added their own group; v2 adds an unmappable entry.
    Reinstall: the mappable entry stays, the unmappable one is not added, the user group is byte-identical,
    exit 0, exactly one warning."""
    proj, pk, env = _setup(tmp_path / "head", ("antigravity",), {"Bash": "ok_bash"})
    first = _install(proj, env, sys.executable)
    assert first.returncode == 0, (first.stdout + first.stderr)[-800:]
    f = proj / ".agents/hooks.json"
    doc = json.loads(f.read_text())
    user = {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "echo user"}]}]}
    doc["mine"] = user
    f.write_text(json.dumps(doc, indent=2) + "\n")
    user_text = json.dumps({"mine": user}, indent=2)[2:-2]
    _write_pkg(pk, {"Bash": "ok_bash", "Glob": "bad_glob"})
    cp = _install(proj, env, sys.executable)
    text = f.read_text() if f.exists() else ""
    after = json.loads(text) if text else {}
    _ev("GC-c-reinstall", cp, keys=sorted(after), user_kept=after.get("mine") == user,
        user_bytes_kept=user_text in text)
    msgs = [] if cp.returncode == 0 else [f"exit {cp.returncode}"]
    if "ok_bash" not in text:
        msgs.append("previously installed mappable entry dropped")
    if "bad_glob" in text:
        msgs.append("unmappable entry added")
    if after.get("mine") != user:
        msgs.append(f"user group changed: {after.get('mine')}")
    elif user_text not in text:
        msgs.append("user group re-serialized (not byte-identical)")
    msgs += _warning_shape(cp.stdout + cp.stderr, "Glob")
    assert not msgs, "; ".join(msgs) + "\n" + (cp.stdout + cp.stderr)[-1200:]


# ---------------- QL 18:xx: a user-edited / user-authored hook file survives every path (#5590)

def _apm(cwd, env, *args):
    return subprocess.run([sys.executable, "-m", "apm_cli.cli", *args], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=240)


class _UW:
    """Consumer project with an antigravity target; the hook package arrives by a dependency or a packed bundle."""

    def __init__(self, tmp: Path, route: str):
        self.iso = IsolatedApmEnvironment.create(tmp, base_env=dict(os.environ))
        self.env = self.iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "400"})
        for v in ("CI", "GITHUB_ACTIONS"):
            self.env.pop(v, None)
        self.route = route
        self.pk = self.iso.package_root / "gcpkg"
        self.proj = self.iso.work_root / "proj"
        (self.proj / ".agents").mkdir(parents=True)
        self.n = 0

    def deploy(self, matchers):
        if self.pk.exists():
            import shutil
            shutil.rmtree(self.pk)
        _write_pkg(self.pk, matchers) if matchers else _write_nohook_pkg(self.pk)
        if self.route == "dependency":
            (self.proj / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [antigravity]\n"
                                               f"dependencies:\n  apm:\n    - {json.dumps(str(self.pk))}\n")
            return _apm(self.proj, self.env, "install", "--no-policy")
        self.n += 1
        prod = self.iso.work_root / f"producer{self.n}"
        prod.mkdir()
        (prod / "apm.yml").write_text("name: bundled\nversion: 1.0.%d\ntargets: [antigravity]\n" % self.n
                                      + f"dependencies:\n  apm:\n    - {json.dumps(str(self.pk))}\n")
        cp = _apm(prod, self.env, "install", "--no-policy")
        if cp.returncode:
            return cp
        cp = _apm(prod, self.env, "pack", "--format", "apm", "--archive", "-o", str(prod / "dist"))
        zips = sorted((prod / "dist").glob("*.zip")) if (prod / "dist").exists() else []
        if cp.returncode or not zips:
            pytest.skip("LIMITATION: could not pack a bundle: " + (cp.stdout + cp.stderr)[-300:])
        if not (self.proj / "apm.yml").exists():
            (self.proj / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [antigravity]\n")
        return _apm(self.proj, self.env, "install", str(zips[0]), "--no-policy")

    def uninstall(self):
        if self.route == "dependency":
            return _apm(self.proj, self.env, "uninstall", str(self.pk))
        return _apm(self.proj, self.env, "uninstall", "bundled")


def _write_nohook_pkg(pk: Path) -> None:
    (pk / ".apm/skills/s").mkdir(parents=True, exist_ok=True)
    (pk / "apm.yml").write_text("name: gcpkg\nversion: 2.0.0\n")
    (pk / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: s\n---\nb\n")


FMT = {"lf": lambda t: t.encode(), "crlf": lambda t: t.replace("\n", "\r\n").encode(),
       "bom": lambda t: b"\xef\xbb\xbf" + t.encode()}
PATHS = {"reinstall_same": {"Bash": "ok_bash"}, "drop_hooks": None, "all_refused": {"Glob": "bad_glob"},
         "partly_refused": {"Bash": "ok_bash", "Glob": "bad_glob"}, "uninstall": "UNINSTALL"}
USER_GROUP = {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "echo user"}]}]}


@pytest.mark.parametrize("fmt", ["lf", "crlf", "bom"])
@pytest.mark.parametrize("path", list(PATHS))
@pytest.mark.parametrize("kind", ["edited_script", "user_group_in_hooks_json"])
@pytest.mark.parametrize("route", ["dependency", "bundle_zip"])
def test_GC_user_edited_file_survives(tmp_path, route, kind, path, fmt):
    if kind == "edited_script" and fmt == "bom":
        pytest.skip("not a script variant")
    w = _UW(tmp_path / "w", route)
    cp = w.deploy({"Bash": "ok_bash"})
    assert cp.returncode == 0, (cp.stdout + cp.stderr)[-800:]
    hooks = w.proj / ".agents/hooks.json"
    scripts = sorted(w.proj.glob(".agents/hooks/**/ok_bash.py"))
    if kind == "edited_script":
        if not scripts:
            pytest.skip("LIMITATION: no deployed script found")
        target = scripts[0]
        user = FMT[fmt]("#!/usr/bin/env python3\n# edited by the user\nprint('mine')\n")
        target.write_bytes(user)
    else:
        target = hooks
        doc = json.loads(hooks.read_text(encoding="utf-8-sig")) if hooks.exists() else {}
        doc["mine"] = USER_GROUP
        target.write_bytes(FMT[fmt](json.dumps(doc, indent=1) + "\n"))
        user = target.read_bytes()
    nxt = PATHS[path]
    cp = w.uninstall() if nxt == "UNINSTALL" else w.deploy(nxt)
    after = target.read_bytes() if target.exists() else None
    print("EVIDENCE " + json.dumps({"cell": f"GCuser-{route}-{kind}-{path}-{fmt}", "exit": cp.returncode,
          "exists": after is not None, "byte_identical": after == user,
          "warn": [ln[:160] for ln in (cp.stdout + cp.stderr).splitlines() if "[!]" in ln or "[x]" in ln][:3]}))
    msgs = []
    if after is None:
        msgs.append("user file DELETED")
    elif kind == "edited_script":
        if after != user:
            msgs.append("edited script bytes changed")
    else:
        try:
            got = json.loads(after.decode("utf-8-sig"))
        except Exception as e:  # noqa: BLE001
            got = None
            msgs.append(f"hooks.json no longer valid JSON: {e}")
        if got is not None and got.get("mine") != USER_GROUP:
            msgs.append(f"user group changed: {got.get('mine')}")
        if got is not None and "bad_glob" in after.decode("utf-8-sig"):
            msgs.append("unmappable entry deployed")
        if path == "reinstall_same" and after != user:
            msgs.append("no-op reinstall rewrote the user's hooks.json bytes")
    assert not msgs, "; ".join(msgs) + "\n" + (cp.stdout + cp.stderr)[-1000:]
